"""Run the Scorer agent on Claude through master's Claude subscription.

There is no Anthropic API key on this machine, so the model is reached through
`claude -p` (Claude Code, signed in with the subscription). Claude Code runs the
tool loop; Scorer's tools reach it through a small MCP server (this file, run
with `serve`) that keeps the same rules as agent.py:

  - the same six tools from spec/tools.yaml, through the same read-only role
  - refs r1, r2, ... on every result
  - final_answer runs the grounding check; on a miss it answers once with
    the same "check failed" message, and the second final_answer stands
  - the final answer and every step go to a JSONL file the caller reads back

Not the same as agent.py: Claude Code's own turn handling replaces the forced
last turn, and every question pays the CLI's start-up time.

    uv run python -m scorer.claude_bridge ask haiku "How many runs did Kohli score in IPL 2016?"
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEADLINE_S = float(os.environ.get("SCORER_CLAUDE_DEADLINE_S", "180"))   # CLI start-up included
MAX_TURNS = 12

EXTRA = """

Tools are named mcp__scorer__<name> (for example mcp__scorer__run_sql). You have no other tools.
When mcp__scorer__final_answer returns "ok", the answer has been delivered: stop and reply with nothing more."""


# ---------- MCP server side (runs inside claude -p) ----------

def _send(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, default=str) + "\n")
    sys.stdout.flush()


def serve() -> int:
    from . import grounding
    from .agent import RESULT_CHARS, _call_tool, tool_specs

    out_path = Path(os.environ["SCORER_TRACE_OUT"])
    question = os.environ.get("SCORER_QUESTION", "")
    specs = [{"name": s["function"]["name"], "description": s["function"]["description"],
              "inputSchema": s["function"]["parameters"]} for s in tool_specs()]
    results: list[dict] = []
    nref = 0
    retried = False

    def log(rec: dict) -> None:
        with out_path.open("a") as f:
            f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")

    for line in sys.stdin:
        if not line.strip():
            continue
        req = json.loads(line)
        mid, method = req.get("id"), req.get("method")
        if mid is None:          # a notification: nothing to answer
            continue
        if method == "initialize":
            _send({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": req["params"].get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "scorer", "version": "1"}}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": specs}})
        elif method == "tools/call":
            name, args = req["params"]["name"], req["params"].get("arguments") or {}
            if name == "final_answer":
                kind, text = args.get("kind", "answer"), args.get("text", "")
                missing = grounding.check(text, results, question) if kind == "answer" else []
                if missing and not retried:
                    retried = True
                    log({"type": "retry", "missing": missing})
                    body, err = (f"Check failed: these numbers in your answer are not in any tool result: {missing}. "
                                 "Get them with run_sql (compute rates in SQL) or remove them, then call final_answer again."), True
                else:
                    log({"type": "final", "kind": kind, "text": text, "ungrounded": missing})
                    body, err = "ok", False
            else:
                s0 = time.monotonic()
                try:
                    res = _call_tool(name, args)
                except Exception as e:   # a tool bug reaches the model as an error, as in agent.py
                    res = {"error": "tool_failed", "message": f"{type(e).__name__}: {e}"}
                nref += 1
                res = {"ref": f"r{nref}", **res}
                results.append(res)
                log({"type": "step", "tool": name, "args": args, "ref": res["ref"], "result": res,
                     "ms": int((time.monotonic() - s0) * 1000)})
                body, err = json.dumps(res, default=str)[:RESULT_CHARS], False
            _send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": body}], "isError": err}})
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": mid, "result": {}})
        else:
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"no method {method}"}})
    return 0


# ---------- caller side ----------

def ask(question: str, model: str = "claude/haiku"):
    """Same return type as agent.ask: a Trace."""
    from .agent import SYSTEM, Step, Trace

    alias = model.split("/", 1)[1]
    t0 = time.monotonic()
    tr = Trace(question, model)
    with tempfile.TemporaryDirectory(prefix="scorer-claude-") as tmp:
        tmpd = Path(tmp)
        trace_out = tmpd / "trace.jsonl"
        (tmpd / "system.md").write_text(SYSTEM + EXTRA)
        env = {"SCORER_TRACE_OUT": str(trace_out), "SCORER_QUESTION": question,
               **{k: os.environ[k] for k in ("SCORER_DATABASE_URL", "SCORER_READONLY_URL") if k in os.environ}}
        (tmpd / "mcp.json").write_text(json.dumps({"mcpServers": {"scorer": {
            "command": "uv", "args": ["run", "--project", str(ROOT), "python", "-m", "scorer.claude_bridge", "serve"],
            "env": env}}}))
        cmd = ["claude", "-p", question, "--model", alias, "--output-format", "json",
               "--system-prompt-file", str(tmpd / "system.md"), "--tools", "",
               "--mcp-config", str(tmpd / "mcp.json"), "--strict-mcp-config", "--allowedTools", "mcp__scorer",
               "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence",
               "--max-turns", str(MAX_TURNS)]
        try:
            p = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=DEADLINE_S)
            meta = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {"is_error": True, "result": p.stderr[-300:]}
        except subprocess.TimeoutExpired:
            meta = {"is_error": True, "subtype": "deadline"}
        recs = [json.loads(l) for l in trace_out.read_text().splitlines()] if trace_out.exists() else []

    for r in recs:
        if r["type"] == "step":
            tr.steps.append(Step(r["tool"], r["args"], r["ref"], r["result"], r["ms"]))
        elif r["type"] == "retry":
            tr.retries += 1
        elif r["type"] == "final":
            tr.kind, tr.text, tr.ungrounded = r["kind"], r["text"], r["ungrounded"]
            tr.grounded = not r["ungrounded"]
    u = meta.get("usage") or {}
    tr.usage.input_tokens = int(u.get("input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0))
    tr.usage.cached_tokens = int(u.get("cache_read_input_tokens", 0))
    tr.usage.output_tokens = int(u.get("output_tokens", 0))
    tr.usage.calls = int(meta.get("num_turns", 0))
    tr.usage.ms = int(meta.get("duration_api_ms", 0))
    tr.usage.list_usd = float(meta.get("total_cost_usd", 0.0))   # what the API would have charged; the subscription pays nothing per call
    if tr.kind == "error":
        tr.stop = meta.get("subtype") or ("cli_error" if meta.get("is_error") else "no_final_answer")
        tr.text = tr.text or "Sorry, I could not finish this one."
    else:
        tr.stop = "final_answer"
    tr.ms = int((time.monotonic() - t0) * 1000)
    return tr


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        sys.exit(serve())
    if sys.argv[1:2] == ["ask"]:
        t = ask(" ".join(sys.argv[3:]) or "How many runs did Virat Kohli score in IPL 2016?", "claude/" + sys.argv[2])
        for s in t.steps:
            print(f"  {s.ref} {s.tool} {json.dumps(s.args)[:160]}  ({s.ms} ms)")
        print(f"[{t.kind}] {t.text}\n grounded={t.grounded} retries={t.retries} stop={t.stop} turns={t.usage.calls} "
              f"tokens={t.usage.input_tokens}+{t.usage.output_tokens} api-equivalent USD {t.usage.list_usd:.4f} {t.ms} ms")
        sys.exit(0)
    print(__doc__)
    sys.exit(2)
