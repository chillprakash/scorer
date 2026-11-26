"""Load Cricsheet JSON into Postgres.

Idempotent: a match whose id and revision are already stored is skipped; a
new revision replaces the stored match in one transaction. Files are parsed
in parallel; rows go in with COPY.

    uv run python -m scorer.ingest data/json --people data/raw/people.csv --names data/raw/names.csv
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import orjson
import psycopg

from .db import DATABASE_URL, connect, ensure_schema, rebuild_views

def match_id_for(stem: str) -> int:
    """Cricsheet ids are numbers, except a few prefixed ones (e.g. wi_201706): those get -digits."""
    if stem.isdigit():
        return int(stem)
    digits = "".join(c for c in stem if c.isdigit())
    if not digits:
        raise ValueError(f"no id in file name {stem!r}")
    return -int(digits)


BOWLER_CREDIT = {"bowled", "caught", "caught and bowled", "lbw", "stumped", "hit wicket"}


def parse_match(path: str) -> dict:
    """One Cricsheet file -> rows for each table. Pure; runs in a worker."""
    d = orjson.loads(Path(path).read_bytes())
    info = d["info"]
    match_id = match_id_for(Path(path).stem)
    reg = info.get("registry", {}).get("people", {})
    names: dict[str, str] = {}

    def pid(name: str) -> str:
        """Registry id for a name in this match; unregistered names keep a stable id."""
        i = reg.get(name) or f"name:{name}"
        names.setdefault(i, name)
        return i

    teams = info["teams"]
    out = info.get("outcome", {})
    by = out.get("by", {})
    ev = info.get("event", {}) or {}
    dates = info["dates"]
    match = (
        match_id, Path(path).stem, int(d.get("meta", {}).get("revision", 1)), str(d.get("meta", {}).get("data_version", "")),
        info["match_type"], info["gender"], info["team_type"], ev.get("name"),
        ev.get("match_number") if isinstance(ev.get("match_number"), int) else None, ev.get("stage"),
        str(info["season"]), dates[0], dates[-1], info.get("city"), info["venue"], teams[0], teams[1],
        info.get("toss", {}).get("winner"), info.get("toss", {}).get("decision"),
        out.get("winner"), out.get("result"), by.get("runs"), by.get("wickets"), "innings" in by,
        out.get("method"), out.get("eliminator"), info.get("player_of_match", []), info.get("overs"),
        info.get("balls_per_over", 6),
    )
    players = [(match_id, team, pid(n), n) for team, names in info.get("players", {}).items() for n in names]
    innings, deliveries, wickets = [], [], []
    for n, inn in enumerate(d.get("innings", []), start=1):
        bat = inn["team"]
        bowl = teams[1] if bat == teams[0] else teams[0]
        tgt = inn.get("target", {})
        innings.append((match_id, n, bat, bowl, bool(inn.get("super_over")), tgt.get("runs"), tgt.get("overs"),
                        bool(inn.get("declared")), bool(inn.get("forfeited"))))
        seq = 0
        for over in inn.get("overs", []):
            for dl in over["deliveries"]:
                seq += 1
                r, ex = dl["runs"], dl.get("extras", {})
                deliveries.append((match_id, n, seq, over["over"], dl.get("actual_delivery"),
                                   pid(dl["batter"]), pid(dl["bowler"]), pid(dl["non_striker"]),
                                   r["batter"], r["extras"], r["total"], bool(r.get("non_boundary")),
                                   ex.get("wides", 0), ex.get("noballs", 0), ex.get("byes", 0),
                                   ex.get("legbyes", 0), ex.get("penalty", 0)))
                for w in dl.get("wickets", []):
                    fielders = [pid(f["name"]) for f in w.get("fielders", []) if f.get("name")]
                    wickets.append((match_id, n, seq, pid(w["player_out"]), w["kind"], w["kind"] in BOWLER_CREDIT, fielders))
    for n in reg:
        pid(n)
    return {"match_id": match_id, "revision": match[2], "match": match, "players": players, "innings": innings,
            "deliveries": deliveries, "wickets": wickets, "names": names}


MATCH_COLS = ("match_id, source_key, revision, data_version, match_type, gender, team_type, event_name, match_number, event_stage, "
              "season, start_date, end_date, city, venue, team1, team2, toss_winner, toss_decision, winner, result, "
              "won_by_runs, won_by_wickets, won_by_innings, method, eliminator, player_of_match, overs_per_side, balls_per_over")


def load_people(conn: psycopg.Connection, people_csv: Path | None, names_csv: Path | None) -> int:
    n = 0
    with conn.cursor() as cur:
        if people_csv:
            rows = [(r["identifier"], r["name"], r["unique_name"], r.get("key_cricinfo") or None)
                    for r in csv.DictReader(people_csv.open())]
            cur.executemany("insert into people values (%s,%s,%s,%s) on conflict (person_id) do update set "
                            "name = excluded.name, unique_name = excluded.unique_name, cricinfo_id = excluded.cricinfo_id", rows)
            cur.executemany("insert into person_names values (%s,%s) on conflict do nothing",
                            [(r[0], r[1]) for r in rows] + [(r[0], r[2]) for r in rows])
            n = len(rows)
        if names_csv:
            cur.executemany("insert into person_names select %s, %s where exists (select 1 from people where person_id = %s) "
                            "on conflict do nothing", [(r["identifier"], r["name"], r["identifier"]) for r in csv.DictReader(names_csv.open())])
    conn.commit()
    return n


def write_batch(conn: psycopg.Connection, parsed: list[dict]) -> None:
    with conn.transaction(), conn.cursor() as cur:
        ids = [p["match_id"] for p in parsed]
        cur.execute("delete from matches where match_id = any(%s)", (ids,))  # cascades to every child table
        names = {k: v for p in parsed for k, v in p["names"].items()}
        cur.executemany("insert into people values (%s,%s,%s,null) on conflict do nothing", [(k, v, v) for k, v in names.items()])
        cur.executemany("insert into person_names values (%s,%s) on conflict do nothing", list(names.items()))
        for table, cols, key in (
            ("matches", MATCH_COLS, "match"),
            ("match_players", "match_id, team, person_id, name", "players"),
            ("innings", "match_id, innings_no, batting_team, bowling_team, is_super_over, target_runs, target_overs, declared, forfeited", "innings"),
            ("deliveries", "match_id, innings_no, seq, over_no, ball_label, batter_id, bowler_id, non_striker_id, runs_batter, "
                           "runs_extras, runs_total, non_boundary, wides, noballs, byes, legbyes, penalty", "deliveries"),
            ("wickets", "match_id, innings_no, seq, player_out_id, kind, bowler_credit, fielder_ids", "wickets"),
        ):
            with cur.copy(f"copy {table} ({cols}) from stdin") as cp:
                for p in parsed:
                    rows = [p[key]] if key == "match" else p[key]
                    if key == "players":  # a name can appear twice in a squad list; keep one row per person
                        seen: set[str] = set()
                        rows = [r for r in rows if not (r[2] in seen or seen.add(r[2]))]
                    for r in rows:
                        cp.write_row(r)


def ingest(json_dir: Path, people_csv: Path | None = None, names_csv: Path | None = None,
           url: str = DATABASE_URL, workers: int = 8, batch: int = 200, views: bool = True, log=print) -> dict:
    t0 = time.monotonic()
    conn = connect(url)
    ensure_schema(conn)
    conn.execute("insert into ingest_runs default values")
    run_id = conn.execute("select currval('ingest_runs_id_seq')").fetchone()[0]
    conn.commit()
    load_people(conn, people_csv, names_csv)
    stored = dict(conn.execute("select match_id, revision from matches").fetchall())
    files = sorted(json_dir.glob("*.json"))
    stats = {"files": len(files), "inserted": 0, "updated": 0, "unchanged": 0, "failed": 0}
    todo = [str(f) for f in files]
    pending: list[dict] = []

    def flush():
        if not pending:
            return
        write_batch(conn, pending)
        pending.clear()

    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, res in enumerate(pool.map(_safe_parse, todo, chunksize=32)):
            if isinstance(res, str):
                stats["failed"] += 1
                log(f"failed: {res}")
                continue
            old = stored.get(res["match_id"])
            if old is not None and old >= res["revision"]:
                stats["unchanged"] += 1
                continue
            stats["updated" if old is not None else "inserted"] += 1
            pending.append(res)
            if len(pending) >= batch:
                flush()
            if (i + 1) % 2000 == 0:
                log(f"  {i + 1:,}/{len(todo):,} files, {time.monotonic() - t0:.0f} s")
    flush()
    if views and (stats["inserted"] or stats["updated"]):
        rebuild_views(conn)
    elif views:
        exists = conn.execute("select to_regclass('bat_innings')").fetchone()[0]
        if not exists:
            rebuild_views(conn)
    ms = int((time.monotonic() - t0) * 1000)
    conn.execute("update ingest_runs set finished_at = now(), files = %s, inserted = %s, updated = %s, unchanged = %s, "
                 "failed = %s, ms = %s where id = %s", (stats["files"], stats["inserted"], stats["updated"],
                                                        stats["unchanged"], stats["failed"], ms, run_id))
    conn.commit()
    conn.close()
    stats["ms"] = ms
    return stats


def _safe_parse(path: str):
    try:
        return parse_match(path)
    except Exception as e:  # one bad file must not stop the load
        return f"{path}: {type(e).__name__}: {e}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("json_dir", type=Path)
    ap.add_argument("--people", type=Path)
    ap.add_argument("--names", type=Path)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args(argv)
    stats = ingest(a.json_dir, a.people, a.names, workers=a.workers)
    print(" ".join(f"{k} {v:,}" for k, v in stats.items()))
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
