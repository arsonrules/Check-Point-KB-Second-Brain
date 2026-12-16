"""Tiny OpenAI-compatible server for testing sk-api's LLM path without a real provider: python3 tests/fake_llm.py [port]."""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sysmsg = body["messages"][0]["content"]
        if "JSON only" in sysmsg:
            txt = '{"queries": ["R81.20 Jumbo Hotfix Take 158 internet connectivity after upgrade", "HTTPS Inspection slow"]}'
        else:
            txt = "**Conclusion** Turning SecureXL off is a temporary fix: `fwaccel off`; also `fwaccel nonexistent --flag`. [sk1000007]"
        out = {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
               "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": txt}}],
               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        b = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


HTTPServer(("0.0.0.0", int(sys.argv[1]) if len(sys.argv) > 1 else 9999), H).serve_forever()
