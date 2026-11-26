"""The MCP server that gives Claude (via claude -p) Scorer's tools: protocol and the grounding retry."""
import json
import os
import subprocess
import sys


def _run(tmp_path, requests, question="q"):
    out = tmp_path / "trace.jsonl"
    env = {**os.environ, "SCORER_TRACE_OUT": str(out), "SCORER_QUESTION": question}
    p = subprocess.run([sys.executable, "-m", "scorer.claude_bridge", "serve"], input="\n".join(json.dumps(r) for r in requests) + "\n",
                       capture_output=True, text=True, env=env, timeout=60)
    replies = [json.loads(l) for l in p.stdout.splitlines() if l.strip()]
    recs = [json.loads(l) for l in out.read_text().splitlines()] if out.exists() else []
    return replies, recs


def _call(i, name, args):
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}


def test_lists_the_spec_tools(tmp_path):
    replies, _ = _run(tmp_path, [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}])
    assert [r["id"] for r in replies] == [1, 2]
    names = {t["name"] for t in replies[1]["result"]["tools"]}
    assert {"resolve_entity", "run_sql", "find_examples", "coverage", "win_probability", "final_answer"} <= names


def test_ungrounded_answer_gets_one_retry_then_stands(tmp_path):
    replies, recs = _run(tmp_path, [_call(1, "final_answer", {"kind": "answer", "text": "He scored 973 runs."}),
                                    _call(2, "final_answer", {"kind": "answer", "text": "He scored 973 runs."})])
    assert replies[0]["result"]["isError"] is True and "Check failed" in replies[0]["result"]["content"][0]["text"]
    assert replies[1]["result"]["content"][0]["text"] == "ok"
    assert [r["type"] for r in recs] == ["retry", "final"] and recs[1]["ungrounded"] == [973.0]


def test_refusal_is_not_number_checked(tmp_path):
    replies, recs = _run(tmp_path, [_call(1, "final_answer", {"kind": "refuse", "text": "No data on 12 dropped catches."})])
    assert replies[0]["result"]["content"][0]["text"] == "ok" and recs == [{"type": "final", "kind": "refuse", "text": "No data on 12 dropped catches.", "ungrounded": []}]
