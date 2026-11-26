"""The agent's tools (spec/tools.yaml). Each returns plain JSON-able dicts.

run_sql's safety comes from the database, not from parsing: scorer_ro has
SELECT and nothing else, every transaction is read-only, and the statement
timeout is 5 s. The checks here only give the model a clearer error sooner.
"""
from __future__ import annotations

import atexit
import datetime as dt
import re
import time
from decimal import Decimal

import psycopg
from psycopg_pool import ConnectionPool

from .db import READONLY_URL

MAX_ROWS = 200
TIMEOUT_MS = 5000
_pool: ConnectionPool | None = None


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(READONLY_URL, min_size=1, max_size=8, open=True,
                               kwargs={"options": f"-c statement_timeout={TIMEOUT_MS} -c default_transaction_read_only=on"})
        atexit.register(_pool.close)
    return _pool


def _json(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [_json(x) for x in v]
    return v


_STARTS = re.compile(r"^\s*(\(\s*)*(select|with)\b", re.I)


def run_sql(sql: str) -> dict:
    """One read-only SELECT. At most MAX_ROWS rows come back; `truncated` says there were more."""
    body = sql.strip().rstrip(";").strip()
    if not _STARTS.match(body):
        return {"error": "not_read_only", "message": "Only a single SELECT (or WITH ... SELECT) is allowed."}
    if ";" in re.sub(r"'(?:[^']|'')*'", "''", body):
        return {"error": "not_read_only", "message": "One statement only; remove the ';'."}
    t0 = time.monotonic()
    try:
        with pool().connection() as conn, conn.transaction(), conn.cursor(name="q") as cur:
            # Set per transaction: an earlier query may have called set_config() on this pooled session.
            conn.execute(f"set local statement_timeout = {TIMEOUT_MS}; set local transaction_read_only = on")
            cur.execute(body)
            rows = cur.fetchmany(MAX_ROWS + 1)
            cols = [d.name for d in cur.description] if cur.description else []
    except psycopg.errors.QueryCanceled:
        return {"error": "timeout", "message": f"Query ran past {TIMEOUT_MS // 1000} s; narrow it (filter by event, season or player id)."}
    except psycopg.Error as e:
        msg = (e.diag.message_primary or str(e)).strip()
        hint = e.diag.message_hint
        return {"error": "sql_error", "message": msg + (f" Hint: {hint}" if hint else "")}
    truncated = len(rows) > MAX_ROWS
    rows = rows[:MAX_ROWS]
    return {"columns": cols, "rows": [[_json(v) for v in r] for r in rows],
            "row_count": None if truncated else len(rows), "truncated": truncated,
            "ms": int((time.monotonic() - t0) * 1000)}


def coverage(match_type: str | None = None, event: str | None = None, team: str | None = None,
             gender: str | None = None) -> dict:
    """First and last match, and match count, for whatever the filters select."""
    where, args = [], []
    if match_type:
        where.append("match_type = %s"); args.append(match_type)
    if event:
        where.append("event_name ilike %s"); args.append(f"%{event}%")
    if team:
        where.append("(team1 ilike %s or team2 ilike %s)"); args += [f"%{team}%", f"%{team}%"]
    if gender:
        where.append("gender = %s"); args.append(gender)
    q = ("select match_type, gender, coalesce(event_name, '(none)'), count(*), min(start_date), max(start_date) "
         f"from matches {'where ' + ' and '.join(where) if where else ''} group by 1, 2, 3 order by 4 desc limit 40")
    with pool().connection() as conn:
        rows = conn.execute(q, args).fetchall()
    return {"rows": [{"match_type": r[0], "gender": r[1], "event": r[2], "matches": r[3],
                      "first": r[4].isoformat(), "last": r[5].isoformat()} for r in rows],
            "note": "Cricsheet withholds matches involving the Afghanistan men's team."}
