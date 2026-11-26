"""HTTP API (spec/api.yaml).

    uv run uvicorn scorer.server:app --port 4820
"""
from __future__ import annotations

import json
import os
import secrets
import statistics

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from .agent import Trace, ask
from .db import DATABASE_URL

DEFAULT_MODEL = os.environ.get("SCORER_MODEL", "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash")
HISTORY_TURNS = 3

app = FastAPI(title="Scorer", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=os.environ.get("SCORER_CORS", "http://127.0.0.1:4821,http://localhost:4821,http://max:4821").split(","),
                   allow_methods=["GET", "POST"], allow_headers=["content-type"])
_db: ConnectionPool | None = None


def db() -> ConnectionPool:
    global _db
    if _db is None:
        _db = ConnectionPool(DATABASE_URL, min_size=1, max_size=8, open=True)
    return _db


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(9)}"


@app.exception_handler(HTTPException)
async def problem(_: Request, e: HTTPException):
    return JSONResponse({"title": e.detail, "status": e.status_code}, status_code=e.status_code, media_type="application/problem+json")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    conversation_id: str | None = None
    model: str | None = None


def evidence(t: Trace) -> list[dict]:
    out = []
    for s in t.steps:
        r = s.result or {}
        e = {"ref": s.ref, "tool": s.tool}
        if s.tool == "run_sql":
            e.update({"sql": s.args.get("sql"), "columns": r.get("columns"), "rows": r.get("rows"), "error": r.get("message")})
        elif s.tool == "resolve_entity":
            e.update({"columns": ["id", "name", "detail"], "rows": [[c["id"], c["name"], c["detail"]] for c in r.get("candidates", [])]})
        elif s.tool == "coverage":
            e.update({"columns": ["match_type", "gender", "event", "matches", "first", "last"],
                      "rows": [list(x.values()) for x in r.get("rows", [])]})
        out.append(e)
    return out


def to_response(trace_id: str, conv: str, t: Trace) -> dict:
    return {"trace_id": trace_id, "conversation_id": conv, "question": t.question, "kind": t.kind, "text": t.text,
            "grounded": t.grounded, "evidence": evidence(t), "model": t.model,
            "usage": {"input_tokens": t.usage.input_tokens, "output_tokens": t.usage.output_tokens,
                      "llm_calls": t.usage.calls, "inr": round(t.usage.inr, 4), "ms": t.ms}}


@app.post("/v1/ask")
def post_ask(req: AskRequest):
    conv = req.conversation_id
    history: list[dict] = []
    with db().connection() as c:
        if conv:
            if not c.execute("select 1 from conversations where id = %s", (conv,)).fetchone():
                raise HTTPException(404, "conversation not found")
            for q, a in reversed(c.execute("select question, text from traces where conversation_id = %s order by created_at desc limit %s",
                                           (conv, HISTORY_TURNS)).fetchall()):
                history += [{"role": "user", "content": q}, {"role": "assistant", "content": a}]
        else:
            conv = new_id("c")
            c.execute("insert into conversations (id) values (%s)", (conv,))
    t = ask(req.question, model=req.model or DEFAULT_MODEL, history=history)
    tid = new_id("t")
    d = t.to_dict()
    with db().connection() as c:
        c.execute("insert into traces (id, conversation_id, question, model, kind, text, grounded, retries, stop, steps, "
                  "input_tokens, output_tokens, llm_calls, inr, ms) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (tid, conv, t.question, t.model, t.kind, t.text, t.grounded, t.retries, t.stop,
                   Jsonb(json.loads(json.dumps(d["steps"], default=str))), t.usage.input_tokens, t.usage.output_tokens,
                   t.usage.calls, t.usage.inr, t.ms))
    return to_response(tid, conv, t)


@app.get("/v1/traces/{trace_id}")
def get_trace(trace_id: str):
    with db().connection() as c:
        r = c.execute("select id, question, model, kind, text, grounded, retries, stop, steps, input_tokens, output_tokens, "
                      "llm_calls, inr, ms from traces where id = %s", (trace_id,)).fetchone()
    if not r:
        raise HTTPException(404, "trace not found")
    return {"trace_id": r[0], "question": r[1], "model": r[2], "kind": r[3], "text": r[4], "grounded": r[5], "retries": r[6],
            "stop": r[7], "steps": r[8], "usage": {"input_tokens": r[9], "output_tokens": r[10], "llm_calls": r[11],
                                                   "inr": float(r[12]), "ms": r[13]}}


@app.get("/v1/conversations/{conversation_id}")
def get_conversation(conversation_id: str):
    with db().connection() as c:
        if not c.execute("select 1 from conversations where id = %s", (conversation_id,)).fetchone():
            raise HTTPException(404, "conversation not found")
        ids = [r[0] for r in c.execute("select id from traces where conversation_id = %s order by created_at", (conversation_id,))]
    return {"id": conversation_id, "turns": [get_trace(i) | {"trace_id": i} for i in ids]}


class Feedback(BaseModel):
    trace_id: str
    rating: str = Field(pattern="^(up|down)$")
    note: str | None = Field(default=None, max_length=1000)


@app.post("/v1/feedback", status_code=204)
def post_feedback(f: Feedback):
    with db().connection() as c:
        if not c.execute("select 1 from traces where id = %s", (f.trace_id,)).fetchone():
            raise HTTPException(404, "trace not found")
        c.execute("insert into feedback (trace_id, rating, note) values (%s, %s, %s)", (f.trace_id, f.rating, f.note))
    return Response(status_code=204)


@app.get("/v1/stats")
def stats(hours: int = 24):
    hours = max(1, min(hours, 720))
    with db().connection() as c:
        rows = c.execute("select model, kind, grounded, inr, ms, (select count(*) filter (where rating = 'down') from feedback f "
                         "where f.trace_id = t.id) from traces t where created_at > now() - make_interval(hours => %s)", (hours,)).fetchall()
        fb = c.execute("select count(*), count(*) filter (where rating = 'down') from feedback f join traces t on t.id = f.trace_id "
                       "where t.created_at > now() - make_interval(hours => %s)", (hours,)).fetchone()
    n = len(rows)
    ms = sorted(r[4] for r in rows)
    by_model: dict[str, dict] = {}
    for r in rows:
        m = by_model.setdefault(r[0], {"questions": 0, "inr": 0.0})
        m["questions"] += 1
        m["inr"] = round(m["inr"] + float(r[3]), 4)
    answers = [r for r in rows if r[1] == "answer"]
    return {"window_hours": hours, "questions": n,
            "by_kind": {k: sum(r[1] == k for r in rows) for k in ("answer", "clarify", "refuse", "error")},
            "grounded_rate": round(sum(r[2] for r in answers) / len(answers), 3) if answers else None,
            "thumbs_down_rate": round(fb[1] / fb[0], 3) if fb[0] else None,
            "inr_total": round(sum(float(r[3]) for r in rows), 3),
            "inr_per_question": round(sum(float(r[3]) for r in rows) / n, 4) if n else None,
            "latency_ms": {"p50": ms[n // 2] if n else None, "p95": ms[min(n - 1, int(n * 0.95))] if n else None,
                           "mean": int(statistics.mean(ms)) if n else None},
            "by_model": by_model}


@app.get("/healthz")
def health():
    with db().connection() as c:
        c.execute("select 1")
    return {"ok": True}
