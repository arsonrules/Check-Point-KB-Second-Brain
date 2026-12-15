# Claude Code

Register the container's MCP server once (user scope = every project):

```bash
claude mcp add --transport http --scope user chkp-sk http://127.0.0.1:8765/mcp \
  --header "Authorization: Bearer $(sed -n -E 's/^MCP_TOKEN=//p' .env)"
```

(`SK_PORT` in `.env` changes the port.) Or paste `claude-code.mcp.json` into a project's `.mcp.json` and put the token in.
Then `claude mcp list` should show `chkp-sk` connected. Tools: `search_sk get_sk related_sk get_sk_file recent_sk sync_status`
(plus `summarize_sk ask_sk` only if you set `LLM_MODEL`; Claude summarizes itself, so you normally do not need them).

Add the rules from `CLAUDE.md` in this folder to the CLAUDE.md of the project/vault where you ask Check Point questions.
Fetching new SKs is Hermes' job (it has the `chkp_sk_fetch` tools and the login window); from Claude Code you read the KB only.
