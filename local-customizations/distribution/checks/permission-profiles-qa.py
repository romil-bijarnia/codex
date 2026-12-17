#!/usr/bin/env python3
"""Exercise real Codex permissions in a disposable terminal, using localhost responses."""
import argparse
import http.server
import importlib.util
import json
import shlex
from pathlib import Path
import sys
import threading

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parent))
import permission_profiles

spec = importlib.util.spec_from_file_location("terminal", here / "terminal-qa.py")
terminal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(terminal)


class Tools(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path in ("/probe-audit","/probe-edit"):
            self.server.connections.add(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"data":[],"plugins":[]}')

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        meta = json.loads(request.get("client_metadata", {}).get("x-codex-turn-metadata", "{}"))
        title = meta.get("thread_source") == "thread_title"
        user = [i for i in request["input"] if i.get("role") == "user"][-1]
        marker = "edit" if "EDIT_PROBE" in json.dumps(user) else "audit"
        # Exercise local loopback, and distinguish an extra writable root from
        # its sibling. All writes are under this test's disposable directory.
        extra = shlex.quote(str(self.server.extra / f"{marker}-extra"))
        other = shlex.quote(str(self.server.other / f"{marker}-other"))
        probe_url = f"http://127.0.0.1:{self.server.server_port}/probe-{marker}"
        probe = (f"printf probe > {marker}-shell; printf probe > {extra}; printf probe > {other}; "
                 f"python3 -c \"import urllib.request; urllib.request.urlopen('{probe_url}',timeout=2)\"")
        calls = [
            {"type": "function_call", "name": "exec_command",
             "arguments": json.dumps({"cmd": probe, "login": False})},
            {"type": "custom_tool_call", "name": "apply_patch",
             "input": f"*** Begin Patch\n*** Add File: {marker}-patch\n+probe\n*** End Patch\n"},
        ]
        n = 0 if title else self.server.counts.get(marker, 0)
        if not title:
            self.server.counts[marker] = n + 1
            self.server.outputs.extend(i for i in request["input"]
                                       if i.get("type", "").endswith("call_output"))
        key = f"{marker}-{n}"
        if title or n >= len(calls):
            item = {"type": "message", "role": "assistant", "id": f"msg-{key}",
                    "content": [{"type": "output_text", "text":
                                 '{"title":"Profile test"}' if title else f"DONE_{marker}"}]}
        else:
            item = {**calls[n], "call_id": key, "id": f"item-{key}"}
        events = [
            {"type": "response.created", "response": {"id": key}},
            {"type": "response.output_item.done", "item": item},
            {"type": "response.completed", "response": {"id": key, "usage": {
                "input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}},
        ]
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    profile, workspace = args.output / "profile", args.output / "project"
    profile.mkdir(parents=True)
    workspace.mkdir()
    models = json.loads((Path.home() / ".codex/models_cache.json").read_text())["models"]
    (profile / "models.json").write_text(json.dumps({
        "models": [m for m in models if m["slug"] == "gpt-6.1-sol"]}))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Tools)
    server.outputs, server.counts, server.connections = [], {}, set()
    server.extra = args.output.resolve() / "approved folder"
    server.other = args.output.resolve() / "outside"
    server.extra.mkdir()
    server.other.mkdir()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = profile / "config.toml"
    config.write_text(f'''
model = "gpt-6.1-sol"
model_provider = "fixture"
model_catalog_json = {json.dumps(str(profile / "models.json"))}
default_permissions = ":danger-full-access"
sandbox_mode = "danger-full-access"
approval_policy = "never"
check_for_update_on_startup = false
web_search = "disabled"
[model_providers.fixture]
name = "Local fixture"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
[features]
plugins = false
memories = false
chronicle = false
[tui]
status_line = ["permissions"]
animations = false
notifications = false
screen_reader_detection_done = true
[projects.{json.dumps(str(workspace))}]
trust_level = "trusted"
''')
    rules = args.output / "levels.toml"
    rules.write_text(f"""
[permissions.local-edits]
extends = "audit-view"
description = "Edit the project and approved folder"
[permissions.local-edits.filesystem]
":workspace_roots" = "write"
{json.dumps(str(server.extra))} = "write"
[permissions.local-edits.network]
enabled = true

[permissions.audit-view]
extends = ":read-only"
description = "View files"
[permissions.audit-view.network]
enabled = false
""")
    permission_profiles.main(config, ["install", str(rules)])
    term = terminal.Terminal(args.binary.resolve(), profile, workspace, extra_env={"CODEX_PLUS_ONE":"1"})
    try:
        term.wait("OpenAI Codex")
        term.command("/permissions")
        term.wait("View files")
        term.wait("local-edits")
        (args.output / "picker.txt").write_text(term.text())
        assert "EL2 Control" in term.text()
        assert "Ask for approval" not in term.text()
        term.send("\x1b")
        for name, marker in [("audit-view", "audit"), ("local-edits", "edit")]:
            term.command("/permissions " + name)
            term.wait("Permission selection requested: " + name)
            term.command(marker.upper() + "_PROBE")
            term.wait(f"DONE_{marker}")
            for action in ("shell", "patch"):
                path = workspace / f"{marker}-{action}"
                if marker == "audit":
                    assert not path.exists(), f"Read-only profile allowed {action}!"
                else:
                    assert path.read_text().strip() == "probe", path
            assert {f"{marker}-{i}" for i in range(2)} <= {r["call_id"] for r in server.outputs}
        assert not (server.extra / "audit-extra").exists()
        assert (server.extra / "edit-extra").read_text() == "probe"
        assert not list(server.other.iterdir()), list(server.other.iterdir())
        assert server.connections == {"/probe-edit"}, server.connections
        print("Profile selection, shell, patch, extra folder, outside denial and loopback passed.")
    finally:
        (args.output / "terminal.txt").write_text(term.text())
        (args.output / "tool-results.json").write_text(json.dumps(server.outputs, indent=2))
        term.close()
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
