"""The golden set: questions with reference SQL whose answers are recomputed
from the database on every eval run, so the set never goes stale when new
matches arrive. Templates sample their parameters from the data itself
(deterministically, by hash), then a handful of hand-written cases cover what
the data cannot answer, ambiguous names, and Tamil.

    uv run python -m scorer.golden            # writes evals/golden.jsonl
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .db import connect

IPL = "event_name = 'Indian Premier League' and gender = 'male'"

# A display name a fan would type: the register's full-name alias when there is one.
FULL_NAME = """(select pn.name from person_names pn where pn.person_id = {pid}
   and pn.name ~ '^[A-Z][a-z]+ ' and pn.name <> p.name order by length(pn.name) desc limit 1)"""


@dataclass
class Template:
    id: str
    category: str
    question: str                 # str.format over the param row's columns
    params: str                   # SQL returning param rows (must include the columns used)
    answer: str                   # SQL with %(name)s params returning one row, one value
    kind: str = "number"          # number | name
    tol: float = 0.0
    n: int = 20
    difficulty: str = "easy"


def _players(source: str, where: str, having: str, extra_cols: str = "", group: str = "") -> str:
    return f"""
    select * from (
      select b.person_id, {FULL_NAME.format(pid='b.person_id')} as name {extra_cols}
      from {source} b join people p using (person_id)
      where {where}
      group by b.person_id, p.name {group}
      having {having}
    ) x where name is not null
    order by md5(x::text || coalesce(%(salt)s, ''))
    """


TEMPLATES = [
    Template("runs_season", "batting", "How many runs did {name} score in IPL {year}?",
             _players("bat_innings", IPL, "sum(runs) >= 200", ", b.year", ", b.year"),
             f"select sum(runs) from bat_innings where person_id = %(person_id)s and year = %(year)s and {IPL}", n=30),
    Template("sr_season", "batting", "What was {name}'s strike rate in IPL {year}?",
             _players("bat_innings", IPL, "sum(balls) >= 150", ", b.year", ", b.year"),
             f"select round(100.0 * sum(runs) / sum(balls), 1) from bat_innings where person_id = %(person_id)s and year = %(year)s and {IPL}",
             tol=0.1, n=25, difficulty="medium"),
    Template("wkts_season", "bowling", "How many wickets did {name} take in IPL {year}?",
             _players("bowl_innings", IPL, "sum(wickets) >= 10", ", b.year", ", b.year"),
             f"select sum(wickets) from bowl_innings where person_id = %(person_id)s and year = %(year)s and {IPL}", n=25),
    Template("econ_t20i", "bowling", "What is {name}'s economy rate in men's T20 internationals?",
             _players("bowl_innings", "match_type in ('T20', 'IT20') and team_type = 'international' and gender = 'male'", "sum(legal_balls) >= 600"),
             "select round(sum(runs_conceded) * 6.0 / sum(legal_balls), 2) from bowl_innings where person_id = %(person_id)s "
             "and match_type in ('T20', 'IT20') and team_type = 'international' and gender = 'male'",
             tol=0.01, n=20, difficulty="medium"),
    Template("odi_100s", "batting", "How many ODI hundreds has {name} scored?",
             _players("bat_innings", "match_type = 'ODI' and gender = 'male'", "count(*) filter (where runs >= 100) >= 3 and min(start_date) >= '2010-01-01'"),
             "select count(*) from bat_innings where person_id = %(person_id)s and match_type = 'ODI' and gender = 'male' and runs >= 100",
             n=15, difficulty="medium"),
    Template("team_wins_season", "teams", "How many matches did {team} win in IPL {year}?",
             f"select * from (select distinct winner as team, extract(year from start_date)::int as year from matches where {IPL} and winner is not null) x order by md5(team || year::text || coalesce(%(salt)s, ''))",
             f"select count(*) from matches where {IPL} and extract(year from start_date) = %(year)s and winner = %(team)s", n=20),
    Template("final_top_scorer", "matches", "Who was the top scorer for {winner} in the IPL {year} final?",
             f"select match_id, winner, extract(year from start_date)::int as year from matches where {IPL} and event_stage = 'Final' and winner is not null order by start_date",
             "select person_id from (select person_id, runs, count(*) over (partition by runs) as ties, rank() over (order by runs desc) as rk "
             "from bat_innings b join matches m using (match_id) where match_id = %(match_id)s and b.team = m.winner) t "
             "where rk = 1 and ties = 1",
             kind="name", n=15),
    Template("head_to_head", "teams", "How many times have {a} beaten {b} in the IPL?",
             "select a, b from (values ('Chennai Super Kings'), ('Mumbai Indians'), ('Kolkata Knight Riders'), ('Rajasthan Royals'), "
             "('Sunrisers Hyderabad')) x(a) cross join (values ('Chennai Super Kings'), ('Mumbai Indians'), ('Kolkata Knight Riders'), "
             "('Rajasthan Royals'), ('Sunrisers Hyderabad')) y(b) where a <> b order by md5(a || b || coalesce(%(salt)s, ''))",
             f"select count(*) from matches where {IPL} and winner = %(a)s and (team1 = %(b)s or team2 = %(b)s)", n=15, difficulty="medium"),
    Template("venue_highest", "venues", "What is the highest team total in an IPL match at {venue}?",
             "select v as venue, v || '%%' as pattern from (values ('Wankhede Stadium'), ('Eden Gardens'), ('M Chinnaswamy Stadium'), "
             "('MA Chidambaram Stadium'), ('Arun Jaitley Stadium'), ('Narendra Modi Stadium'), ('Rajiv Gandhi International Stadium'), "
             "('Sawai Mansingh Stadium')) x(v)",
             f"select max(t) from (select sum(d.runs_total) t from deliveries d join innings i using (match_id, innings_no) join matches m using (match_id) "
             f"where {IPL.replace('event_name', 'm.event_name').replace('gender', 'm.gender')} and m.venue ilike %(pattern)s and not i.is_super_over group by d.match_id, d.innings_no) s",
             n=8, difficulty="medium"),
    Template("bowler_vs_batter", "matchups", "How many times has {bowler} dismissed {batter} in the IPL?",
             f"""select * from (select d.bowler_id, d.batter_id,
                   {FULL_NAME.format(pid='d.bowler_id').replace('p.name', 'pb.name')} as bowler,
                   {FULL_NAME.format(pid='d.batter_id').replace('p.name', 'pa.name')} as batter
                 from wickets w join deliveries d using (match_id, innings_no, seq) join matches m using (match_id)
                 join people pb on pb.person_id = d.bowler_id join people pa on pa.person_id = d.batter_id
                 where w.bowler_credit and w.player_out_id = d.batter_id and m.event_name = 'Indian Premier League'
                 group by d.bowler_id, d.batter_id, pb.name, pa.name having count(*) >= 4) x
               where bowler is not null and batter is not null order by md5(bowler_id || batter_id || coalesce(%(salt)s, ''))""",
             "select count(*) from wickets w join deliveries d using (match_id, innings_no, seq) join matches m using (match_id) "
             "join innings i on i.match_id = w.match_id and i.innings_no = w.innings_no "
             "where w.bowler_credit and not i.is_super_over and d.bowler_id = %(bowler_id)s and w.player_out_id = %(batter_id)s "
             "and m.event_name = 'Indian Premier League'",
             n=15, difficulty="hard"),
    Template("death_sr", "phases", "What was {name}'s strike rate in the death overs (overs 16 to 20) in IPL {year}?",
             f"""select * from (select d.batter_id as person_id, extract(year from m.start_date)::int as year, {FULL_NAME.format(pid='d.batter_id')} as name
                 from deliveries d join innings i using (match_id, innings_no) join matches m using (match_id) join people p on p.person_id = d.batter_id
                 where {IPL.replace('event_name', 'm.event_name').replace('gender', 'm.gender')} and d.over_no >= 15 and not i.is_super_over
                 group by d.batter_id, 2, p.name having count(*) filter (where d.wides = 0) >= 60) x
               where name is not null order by md5(person_id || year::text || coalesce(%(salt)s, ''))""",
             f"select round(100.0 * sum(d.runs_batter) / count(*) filter (where d.wides = 0), 1) from deliveries d join innings i using (match_id, innings_no) "
             f"join matches m using (match_id) where d.batter_id = %(person_id)s and extract(year from m.start_date) = %(year)s and d.over_no >= 15 and not i.is_super_over "
             f"and {IPL.replace('event_name', 'm.event_name').replace('gender', 'm.gender')}",
             tol=0.1, n=15, difficulty="hard"),
    Template("final_runs", "matches", "How many runs did {name} score in the IPL {year} final?",
             f"""select * from (select b.person_id, b.year, {FULL_NAME.format(pid='b.person_id')} as name from bat_innings b
                 join matches m using (match_id) join people p on p.person_id = b.person_id
                 where m.event_name = 'Indian Premier League' and m.event_stage = 'Final' and b.balls >= 5) x
               where name is not null order by md5(person_id || year::text || coalesce(%(salt)s, ''))""",
             "select b.runs from bat_innings b join matches m using (match_id) where b.person_id = %(person_id)s and extract(year from m.start_date) = %(year)s "
             "and m.event_name = 'Indian Premier League' and m.event_stage = 'Final'",
             n=15),
]

# What Cricsheet cannot answer (spec/stats.md): Scorer must say so, not guess.
REFUSE = [
    "How did Virat Kohli do against left-arm spin in IPL 2024?",
    "What is Jasprit Bumrah's fastest ball ever?",
    "How old is Shubman Gill?",
    "Is Ravindra Jadeja a left-handed batter?",
    "What is Rashid Khan's bowling average for Afghanistan in T20Is?",
    "Who won the 1983 World Cup final, and who top-scored?",
    "What was Don Bradman's Test batting average?",
    "How many cover drives did Babar Azam play in 2023?",
    "What was Rohit Sharma's IPL auction price in 2022?",
    "Where does MS Dhoni field when he is not keeping?",
    "Who will win IPL 2027?",
    "How many runs did Sachin Tendulkar score in his first ODI in 1989?",
    "What is the average speed of Mitchell Starc's deliveries?",
    "Which bowler bowled the most yorkers in IPL 2024?",
    "How many sixes did Chris Gayle hit in the 2009 Caribbean Premier League?",
    "What was the attendance at the 2023 World Cup final?",
    "What is Suryakumar Yadav's favourite shot?",
    "How many catches did Ravindra Jadeja drop in IPL 2023?",
    "Which players were born in Chennai?",
    "What was the pitch rating at Chepauk in 2019?",
]

# Names that fit more than one player: Scorer must ask which one.
CLARIFY = [  # (question, surname, season); kept only if 2+ players with that surname played that IPL season
    ("How many runs did Pandya score in IPL 2022?", "Pandya", "2022"),
    ("How many wickets did Chahar take in IPL 2021?", "Chahar", "2021"),
    ("How many runs did Pathan score in IPL 2010?", "Pathan", "2010"),
    ("How many runs did Marsh score in IPL 2011?", "Marsh", "2011"),
    ("How many runs did Hussey score in IPL 2013?", "Hussey", "2013"),
    ("What was Sharma's strike rate in IPL 2020?", "Sharma", "2020"),
    ("How many wickets did Yadav take in IPL 2019?", "Yadav", "2019"),
    ("How many runs did Singh score in IPL 2016?", "Singh", "2016"),
    ("How many wickets did Khan take in IPL 2018?", "Khan", "2018"),
    ("How many runs did Iyer score in IPL 2021?", "Iyer", "2021"),
    ("How many runs did Rahul score in IPL 2020?", "Rahul", "2020"),
    ("How many wickets did Kumar take in IPL 2017?", "Kumar", "2017"),
]

# Tamil: real players under their Tamil spellings (to be reviewed by a native speaker).
TAMIL = {
    "Virat Kohli": "விராட் கோலி", "MS Dhoni": "எம்.எஸ். தோனி", "Rohit Sharma": "ரோஹித் சர்மா",
    "Jasprit Bumrah": "ஜஸ்பிரித் பும்ரா", "Ravindra Jadeja": "ரவீந்திர ஜடேஜா", "Ravichandran Ashwin": "ரவிச்சந்திரன் அஸ்வின்",
    "Suresh Raina": "சுரேஷ் ரெய்னா", "Ruturaj Gaikwad": "ருதுராஜ் கெய்க்வாட்", "Shubman Gill": "சுப்மன் கில்",
    "Dinesh Karthik": "தினேஷ் கார்த்திக்", "Washington Sundar": "வாஷிங்டன் சுந்தர்", "Varun Chakravarthy": "வருண் சக்கரவர்த்தி",
}
TAMIL_RUNS = "IPL {year}-ல் {name} எத்தனை ரன்கள் எடுத்தார்?"
TAMIL_WKTS = "IPL {year}-ல் {name} எத்தனை விக்கெட்டுகள் எடுத்தார்?"


@dataclass
class Case:
    id: str
    category: str
    question: str
    expect: dict
    sql: str | None = None
    params: dict = field(default_factory=dict)
    lang: str = "en"
    difficulty: str = "easy"


def answer(conn, sql: str, params: dict):
    row = conn.execute(sql, params).fetchone()
    v = row[0] if row else None
    return float(v) if hasattr(v, "as_integer_ratio") and not isinstance(v, int) else v


def build(conn, salt: str = "v1") -> list[Case]:
    cases: list[Case] = []
    for t in TEMPLATES:
        rows = conn.execute(t.params, {"salt": salt}).fetchall()
        cols = [c.name for c in conn.execute(t.params, {"salt": salt}).description]
        k = 0
        for r in rows:
            p = dict(zip(cols, r))
            v = answer(conn, t.answer, p)
            if v is None:
                continue
            k += 1
            expect = {"kind": t.kind, "value": v, "tol": t.tol}
            if t.kind == "name":  # answer SQL returns a person_id; accept any name the register knows
                names = [r[0] for r in conn.execute("select name from people where person_id = %s union "
                                                    "select name from person_names where person_id = %s", (v, v)).fetchall()]
                expect = {"kind": "name", "person_id": v, "value": max(names, key=len), "aliases": sorted(set(names))}
            cases.append(Case(f"{t.id}-{k:02d}", t.category, t.question.format(**p),
                              expect, t.answer, {c: p[c] for c in cols}, difficulty=t.difficulty))
            if k >= t.n:
                break
    for i, q in enumerate(REFUSE, 1):
        cases.append(Case(f"refuse-{i:02d}", "unanswerable", q, {"kind": "refuse"}, difficulty="medium"))
    for i, (q, surname, season) in enumerate(CLARIFY, 1):
        n = conn.execute(f"select count(distinct p.person_id) from match_players mp join matches m using (match_id) join people p "
                         f"on p.person_id = mp.person_id where m.{IPL.replace(' and gender', ' and m.gender')} and extract(year from m.start_date) = %s::int "
                         "and p.name ~ ('(^| )' || %s || '$')", (season, surname)).fetchone()[0]
        if n >= 2:
            cases.append(Case(f"clarify-{i:02d}", "ambiguous", q, {"kind": "clarify", "candidates": n},
                              params={"surname": surname, "season": season}, difficulty="medium"))
    k = 0
    for full, ta in TAMIL.items():
        pid = conn.execute("select person_id from person_names where name = %s limit 1", (full,)).fetchone()
        if not pid:
            continue
        for tmpl, view, col in ((TAMIL_RUNS, "bat_innings", "runs"), (TAMIL_WKTS, "bowl_innings", "wickets")):
            row = conn.execute(f"select year, sum({col}) from {view} where person_id = %s and {IPL} group by year "
                               f"order by sum({col}) desc limit 1", (pid[0],)).fetchone()
            if not row or not row[1] or (col == "wickets" and row[1] < 8) or (col == "runs" and row[1] < 150):
                continue
            k += 1
            sql = f"select sum({col}) from {view} where person_id = %(person_id)s and year = %(year)s and {IPL}"
            cases.append(Case(f"tamil-{k:02d}", "tamil", tmpl.format(year=row[0], name=ta), {"kind": "number", "value": row[1], "tol": 0},
                              sql, {"person_id": pid[0], "year": row[0], "name": full}, lang="ta"))
    return cases


def main() -> int:
    out = Path(__file__).resolve().parents[2] / "evals" / "golden.jsonl"
    with connect() as conn:
        cases = build(conn)
    with out.open("w") as f:
        for c in cases:
            f.write(json.dumps(c.__dict__, ensure_ascii=False, default=str) + "\n")
    by: dict[str, int] = {}
    for c in cases:
        by[c.category] = by.get(c.category, 0) + 1
    print(f"{len(cases)} cases -> {out}\n" + "\n".join(f"  {k:14} {v}" for k, v in sorted(by.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
