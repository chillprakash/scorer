"""resolve_entity: any spelling of a player, team, venue or competition to ids.

Scoring: trigram similarity of the text to each alias (whole-word similarity
for players, so "Kohli" finds "V Kohli"), weighted a little towards people
who played more, so "Sharma" lists Rohit before an Associate player. The
model gets the candidates with their context and must ask when two fit.
"""
from __future__ import annotations

import math

from .tools import pool

ABBREV = {"ipl": "Indian Premier League", "bbl": "Big Bash League", "psl": "Pakistan Super League",
          "cpl": "Caribbean Premier League", "wpl": "Women's Premier League", "sa20": "SA20",
          "csk": "Chennai Super Kings", "mi": "Mumbai Indians", "rcb": "Royal Challengers Bengaluru",
          "kkr": "Kolkata Knight Riders", "srh": "Sunrisers Hyderabad", "rr": "Rajasthan Royals",
          "dc": "Delhi Capitals", "pbks": "Punjab Kings", "lsg": "Lucknow Super Giants", "gt": "Gujarat Titans",
          "chepauk": "MA Chidambaram Stadium", "msd": "MS Dhoni", "thala": "MS Dhoni", "abd": "AB de Villiers",
          "sky": "Suryakumar Yadav", "jaddu": "Ravindra Jadeja", "hitman": "Rohit Sharma", "king kohli": "Virat Kohli",
          "gabbar": "Shikhar Dhawan", "dk": "Dinesh Karthik", "ash": "Ravichandran Ashwin", "boom boom": "Shahid Afridi"}


def resolve_entity(text: str, kind: str, limit: int = 5, event: str | None = None, year: int | None = None) -> dict:
    q = ABBREV.get(text.strip().lower(), text.strip())
    ctx, args = "", {}
    if kind == "player" and (event or year):
        ev = ABBREV.get(event.strip().lower(), event) if event else None
        ctx = ("and id in (select mp.person_id from match_players mp join matches m using (match_id) where true"
               + (" and m.event_name ilike %(event)s" if ev else "")
               + (" and extract(year from m.start_date) = %(year)s" if year else "") + ")")
        args = {"event": f"%{ev}%" if ev else None, "year": year}
    sim = "word_similarity(lower(%(q)s), lower(alias))" if kind == "player" else "similarity(lower(%(q)s), lower(alias))"
    sql = f"""
      select id, display, detail, max({sim}) as s, max(matches) as matches
      from entity_index
      where kind = %(kind)s and (lower(alias) %% lower(%(q)s) or lower(%(q)s) <%% lower(alias) or lower(alias) = lower(%(q)s))
      {ctx}
      group by id, display, detail
      order by s desc, matches desc
      limit 40"""
    with pool().connection() as conn:
        conn.execute("select set_limit(0.3)")
        rows = conn.execute(sql, {"q": q, "kind": kind, **args}).fetchall()
    scored = []
    for id_, display, detail, s, matches in rows:
        # 300+ matches gets the full weight; a 10-match player keeps about 90% of the text similarity.
        weight = 0.85 + 0.15 * min(1.0, math.log10(1 + (matches or 0)) / 2.5)
        scored.append({"id": id_, "name": display, "detail": detail, "score": round(float(s) * weight, 3)})
    scored.sort(key=lambda c: -c["score"])
    out = scored[:limit]
    ambiguous = len(out) >= 2 and out[1]["score"] >= out[0]["score"] - 0.03
    return {"candidates": out, "ambiguous": ambiguous}
