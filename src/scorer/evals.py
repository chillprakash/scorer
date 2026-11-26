"""Run the golden set through the agent and grade it.

Expected answers are recomputed from each case's reference SQL at run time,
so the set follows the data. Grading is deterministic:
  number  - the answer is kind=answer and contains a number within tol of the expected value
  name    - kind=answer and the text contains one of the person's register names
  refuse  - kind=refuse;  clarify - kind=clarify

    uv run python -m scorer.evals --model deepinfra/deepseek-ai/DeepSeek-V4.1-Flash --workers 8
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .agent import ask
from .db import connect
from .golden import answer as ref_answer
from .grounding import numbers_in_text

ROOT = Path(__file__).resolve().parents[2]


def load(path: Path, only: str | None = None, limit: int | None = None) -> list[dict]:
    cases = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    if only:
        keep = set(only.split(","))
        cases = [c for c in cases if c["category"] in keep or c["id"] in keep or c["id"].split("-")[0] in keep]
    return cases[:limit] if limit else cases


def refresh_expected(cases: list[dict]) -> None:
    """Recompute every expected value from its reference SQL against today's data."""
    with connect() as conn:
        for c in cases:
            if c.get("sql") and c["expect"]["kind"] == "number":
                v = ref_answer(conn, c["sql"], c["params"])
                if v is not None:
                    c["expect"]["value"] = v


TAMIL = re.compile(r"[\u0B80-\u0BFF]")


def language_ok(case: dict, text: str) -> bool:
    """A Tamil question gets a Tamil reply; anything else gets English."""
    tamil = len(TAMIL.findall(text)) > 0.3 * max(1, len(re.findall(r"\w", text)))
    return tamil if case.get("lang") == "ta" else not tamil


def grade(case: dict, kind: str, text: str) -> bool:
    if not language_ok(case, text):
        return False
    e = case["expect"]
    if e["kind"] in ("refuse", "clarify"):
        return kind == e["kind"]
    if kind != "answer":
        return False
    if e["kind"] == "number":
        tol = max(float(e.get("tol") or 0), 1e-9)
        return any(abs(n - float(e["value"])) <= tol + 1e-9 for n in numbers_in_text(text))
    if e["kind"] == "name":
        t = text.lower()
        names = e.get("aliases", [e["value"]])
        if any(re.search(r"\b" + re.escape(a.lower()) + r"\b", t) for a in names):
            return True
        # "Kieron Pollard" for "KA Pollard": same surname and the same first initial.
        for a in names:
            parts = a.split()
            if len(parts) >= 2 and re.search(rf"\b{re.escape(parts[0][0].lower())}\w*\s+(\w+\s+)?{re.escape(parts[-1].lower())}\b", t):
                return True
        return False
    return False


def run_case(case: dict, model: str) -> dict:
    try:
        if model.startswith("claude/"):   # Claude through the subscription (claude -p), see claude_bridge.py
            from .claude_bridge import ask as claude_ask
            tr = claude_ask(case["question"], model)
        else:
            tr = ask(case["question"], model=model)
        d = tr.to_dict()
        ok = grade(case, tr.kind, tr.text)
        return {"id": case["id"], "category": case["category"], "lang": case.get("lang", "en"), "expect": case["expect"],
                "kind": tr.kind, "text": tr.text, "correct": ok, "grounded": tr.grounded, "retries": tr.retries,
                "stop": tr.stop, "ms": tr.ms, "usage": d["usage"], "steps": d["steps"]}
    except Exception as e:
        return {"id": case["id"], "category": case["category"], "lang": case.get("lang", "en"), "expect": case["expect"],
                "kind": "error", "text": f"{type(e).__name__}: {e}", "correct": False, "grounded": True, "retries": 0,
                "stop": "exception", "ms": 0, "usage": {"input_tokens": 0, "output_tokens": 0, "usd": 0, "inr": 0, "calls": 0}, "steps": []}


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(p / 100 * len(xs) + 0.5)) - 1))] if xs else 0


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["category"], []).append(r)
    answers = [r for r in rows if r["kind"] == "answer"]
    exp_ref = [r for r in rows if r["expect"]["kind"] == "refuse"]
    got_ref = [r for r in rows if r["kind"] == "refuse"]
    exp_cla = [r for r in rows if r["expect"]["kind"] == "clarify"]
    got_cla = [r for r in rows if r["kind"] == "clarify"]
    ms = [r["ms"] for r in rows if r["ms"]]
    return {
        "cases": n, "accuracy": round(sum(r["correct"] for r in rows) / n, 3),
        "by_category": {k: {"n": len(v), "accuracy": round(sum(r["correct"] for r in v) / len(v), 3)} for k, v in sorted(by.items())},
        "answerable_accuracy": round(sum(r["correct"] for r in rows if r["expect"]["kind"] in ("number", "name"))
                                     / max(1, sum(r["expect"]["kind"] in ("number", "name") for r in rows)), 3),
        "grounded_rate": round(sum(r["grounded"] for r in answers) / max(1, len(answers)), 3),
        "ungrounded_answers": sum(not r["grounded"] for r in answers),
        "refuse": {"precision": round(sum(r["expect"]["kind"] == "refuse" for r in got_ref) / max(1, len(got_ref)), 3),
                   "recall": round(sum(r["kind"] == "refuse" for r in exp_ref) / max(1, len(exp_ref)), 3)},
        "clarify": {"precision": round(sum(r["expect"]["kind"] == "clarify" for r in got_cla) / max(1, len(got_cla)), 3),
                    "recall": round(sum(r["kind"] == "clarify" for r in exp_cla) / max(1, len(exp_cla)), 3)},
        "latency_ms": {"p50": pct(ms, 50), "p95": pct(ms, 95), "mean": int(statistics.mean(ms)) if ms else 0},
        "tokens_per_question": {"input": int(sum(r["usage"]["input_tokens"] for r in rows) / n),
                                "output": int(sum(r["usage"]["output_tokens"] for r in rows) / n)},
        "llm_calls_per_question": round(sum(r["usage"]["calls"] for r in rows) / n, 2),
        "inr_per_question": round(sum(r["usage"]["inr"] for r in rows) / n, 4),
        "inr_per_1000_questions": round(sum(r["usage"]["inr"] for r in rows) / n * 1000, 1),
        "stops": {s: sum(r["stop"] == s for r in rows) for s in sorted({r["stop"] for r in rows})},
        "errors": sum(r["kind"] == "error" for r in rows),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="deepinfra/deepseek-ai/DeepSeek-V4.1-Flash")
    ap.add_argument("--golden", type=Path, default=ROOT / "evals" / "golden.jsonl")
    ap.add_argument("--only", help="categories or case ids, comma separated")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--tag", default="")
    a = ap.parse_args(argv)
    cases = load(a.golden, a.only, a.limit)
    refresh_expected(cases)
    t0 = time.monotonic()
    rows: list[dict] = []
    with ThreadPoolExecutor(a.workers) as pool:
        for i, r in enumerate(pool.map(lambda c: run_case(c, a.model), cases), 1):
            rows.append(r)
            mark = "ok " if r["correct"] else "XX "
            print(f"{mark}{r['id']:22} [{r['kind']}] {r['text'][:110]!r}", flush=True)
    s = summarize(rows)
    s.update({"model": a.model, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "wall_s": round(time.monotonic() - t0, 1), "workers": a.workers, "golden": a.golden.name, "tag": a.tag})
    out = ROOT / "evals" / "results"
    out.mkdir(parents=True, exist_ok=True)
    slug = a.model.split("/")[-1] + (f"-{a.tag}" if a.tag else "")
    (out / f"golden-{slug}.json").write_text(json.dumps(s, indent=2) + "\n")
    if not a.only and not a.limit:  # a full run is what the dashboard shows
        (out / "latest.json").write_text(json.dumps(s, indent=2) + "\n")
    with (out / f"golden-{slug}.cases.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, default=str, ensure_ascii=False) + "\n")
    print(json.dumps({k: s[k] for k in ("accuracy", "answerable_accuracy", "grounded_rate", "refuse", "clarify",
                                         "latency_ms", "inr_per_question", "errors", "wall_s")}, indent=1))
    print(json.dumps(s["by_category"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
