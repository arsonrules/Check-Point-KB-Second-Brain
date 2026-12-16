#!/usr/bin/env python3
"""Install the Hermes side: MCP servers, skill, weekly cron shim + job. Default = preview only (changes nothing).
  make hermes-install                                              # preview
  make hermes-install ARGS="--apply --deliver discord:<chat_id>"   # backs up config.yaml first, then writes
Run it with .venv-hermes/bin/python (needs ruamel.yaml, which keeps the comments in config.yaml)."""
import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import time

from ruamel.yaml import YAML

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HH = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
TS = time.strftime("%Y%m%dT%H%M%S")
yaml = YAML()
yaml.preserve_quotes = True
yaml.width = 4096


def env():
    out = {}
    for line in open(os.path.join(REPO, ".env")):
        m = re.match(r"([A-Z_]+)=(.*)", line.strip())
        if m:
            out[m[1]] = re.sub(r"\s+#.*$", "", m[2]).strip()
    return out


def backup(path):
    if os.path.exists(path):
        b = f"{path}.bak-{TS}"
        shutil.copy2(path, b)
        os.chmod(b, 0o600)
        return b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write changes (default: preview)")
    ap.add_argument("--deliver", help="where the weekly report goes, e.g. discord:<chat_id> (not 'origin': a cron job has no chat)")
    ap.add_argument("--force", action="store_true", help="overwrite MCP entries that already exist")
    a = ap.parse_args()
    E = env()
    if not E.get("MCP_TOKEN"):
        sys.exit("MCP_TOKEN missing: run make init")
    data = os.path.abspath(os.path.join(REPO, E.get("SK_DATA_DIR") or "./data"))
    snippet = open(os.path.join(REPO, "hermes", "config.snippet.yaml")).read()
    for k, v in (("<MCP_TOKEN>", E["MCP_TOKEN"]), ("<REPO>", REPO), ("<SK_DATA_DIR>", data), ("<SK_PORT>", E.get("SK_PORT") or "8765")):
        snippet = snippet.replace(k, v)
    want = yaml.load(snippet)["mcp_servers"]
    cfg_path = os.path.join(HH, "config.yaml")
    cfg = (yaml.load(open(cfg_path)) if os.path.exists(cfg_path) else None) or {}
    servers = cfg.get("mcp_servers") or {}
    todo = [n for n in want if n not in servers or a.force]
    plan = [f"config.yaml: {'add ' + ', '.join(todo) if todo else 'MCP servers already present (use --force to overwrite)'}"]
    skill_src = os.path.join(REPO, "hermes", "skills", "chkp-sk", "SKILL.md")
    skill_dst = os.path.join(HH, "skills", "chkp-sk", "SKILL.md")
    same_skill = os.path.exists(skill_dst) and open(skill_dst).read() == open(skill_src).read()
    plan.append(f"skill: {'unchanged' if same_skill else 'install ' + skill_dst}")
    shim = os.path.join(HH, "scripts", "cpsk_weekly.sh")
    shim_text = f'#!/bin/bash\n# Installed by hermes/install.py: runs the repo\'s weekly sync (settings come from the repo\'s .env).\nexec bash "{REPO}/hermes/scripts/cpsk_weekly.sh" "$@"\n'
    same_shim = os.path.exists(shim) and open(shim).read() == shim_text
    plan.append(f"cron shim: {'unchanged' if same_shim else 'write ' + shim}")
    rc = subprocess.run(["hermes", "cron", "list"], capture_output=True, text=True).stdout if shutil.which("hermes") else ""
    has_job = "cpsk_weekly.sh" in rc
    if has_job:
        plan.append("cron job: exists (check its delivery with: hermes cron list)")
    elif a.deliver:
        plan.append(f"cron job: create 'Sundays 03:00', no-agent, catch-up, deliver={a.deliver}")
    else:
        plan.append("cron job: NOT created (pass --deliver discord:<chat_id> so the report reaches your chat)")
    print("\n".join("- " + p for p in plan))
    if not a.apply:
        print("\npreview only. Add --apply to write. Nothing outside this repo is touched until then.")
        return
    if todo:
        print("backup:", backup(cfg_path))
        servers = cfg.setdefault("mcp_servers", {})
        for n in todo:
            servers[n] = want[n]
        buf = io.StringIO()
        yaml.dump(cfg, buf)
        os.makedirs(HH, exist_ok=True)
        tmp = cfg_path + ".tmp"                                   # holds the token: 0600 from creation, then atomic swap
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(buf.getvalue())
        os.chmod(tmp, 0o600)
        os.replace(tmp, cfg_path)
    if not same_skill:
        os.makedirs(os.path.dirname(skill_dst), exist_ok=True)
        backup(skill_dst)
        shutil.copy2(skill_src, skill_dst)
    if not same_shim:
        os.makedirs(os.path.dirname(shim), exist_ok=True)
        backup(shim)
        open(shim, "w").write(shim_text)
        os.chmod(shim, 0o755)
    if not has_job and a.deliver:
        subprocess.run(["hermes", "cron", "create", "0 3 * * 0", "--name", "Check Point SK weekly check", "--script", "cpsk_weekly.sh",
                        "--no-agent", "--catch-up", "on", "--deliver", a.deliver], check=True)
    print("done. Restart the gateway so it loads the new tools:  hermes gateway restart   then: make doctor")


if __name__ == "__main__":
    main()
