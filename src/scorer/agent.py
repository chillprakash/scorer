"""The agent loop: tools from spec/tools.yaml, a turn cap, a token budget, the
grounding check before an answer leaves, and a trace of every step.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yaml

from . import entities, examples, grounding, tools
from .llm import LLM, Usage

SPEC = Path(__file__).resolve().parents[2] / "spec" / "tools.yaml"
MAX_TURNS = 10
TOOL_CHOICE = os.environ.get("SCORER_TOOL_CHOICE", "required")   # "required": every turn is a tool call, so the reply
                                                                 # always comes through final_answer with its kind
MAX_INPUT_TOKENS = 120_000       # per question, all turns together
DEADLINE_S = float(os.environ.get("SCORER_DEADLINE_S", "90"))   # per question, wall clock
RESULT_CHARS = 6000              # a tool result is cut to this before the model sees it

SYSTEM = """You are Scorer. You answer cricket questions from Cricsheet's ball-by-ball data and nothing else.

Database (PostgreSQL). Prefer these views; they already apply the scoring rules:
- bat_innings(match_id, innings_no, person_id, player, team, opposition, runs, balls, fours, sixes, dismissed, how_out,
  start_date, year, season, format, match_type, gender, team_type, event_name, venue)
  balls = balls faced (wides excluded). Strike rate = 100*sum(runs)/sum(balls). Average = sum(runs)/count(*) filter (where dismissed).
- bowl_innings(match_id, innings_no, person_id, player, team, opposition, legal_balls, runs_conceded, wickets, dots, wides,
  noballs, start_date, year, season, format, match_type, gender, team_type, event_name, venue)
  wickets = bowler's wickets only (no run outs). Economy = sum(runs_conceded)*6.0/sum(legal_balls).
- dismissals(match_id, bowler_id, bowler, batter_id, batter, kind, fielder_ids, over_no, start_date, year, season, format, match_type,
  gender, team_type, event_name, venue)  only wickets credited to the bowler: use it for "how many times has X dismissed Y".
- match_summary(match_id, start_date, year, season, format, match_type, gender, team_type, event_name, event_stage, match_number,
  venue, city, team1, team2, toss_winner, toss_decision, winner, result, won_by_runs, won_by_wickets, won_by_innings,
  method, eliminator, player_of_match)
- balls(match_id, innings_no, seq, over_number, ball_label, batting_team, bowling_team, batter_id, batter, bowler_id, bowler,
  runs_batter, runs_extras, runs_total, legal, faced, bowler_runs, out_id, out_player, out_kind, bowler_credit)
  one row per delivery, super overs excluded. over_number is what fans say: the 20th over is over_number 20; death overs
  16-20 = over_number >= 16, powerplay = over_number <= 6. Use it for a match's story, phases and "which over".
Raw tables (only if the views cannot answer):
- deliveries(match_id, innings_no, seq, over_no, ball_label, batter_id, bowler_id, non_striker_id, runs_batter, runs_extras,
  runs_total, non_boundary, wides, noballs, byes, legbyes, penalty)  over_no is 0-BASED (over_no 19 is the 20th over);
  prefer balls.over_number. Balls faced = count(*) filter (where wides = 0). Bowler's runs = runs_total - byes - legbyes - penalty.
- innings(match_id, innings_no, batting_team, bowling_team, is_super_over, target_runs, ...)  Always exclude is_super_over.
- wickets(match_id, innings_no, seq, player_out_id, kind, bowler_credit, fielder_ids)  join to deliveries on (match_id, innings_no, seq).
- match_players(match_id, team, person_id, name), people(person_id, name).
For "who was winning when", "how close was it", or turning points of a chase, find the match_id, then call
win_probability (Scorer's own trained model; say the percentages are model estimates).

Facts about the data:
- "IPL 2020" means event_name = 'Indian Premier League' and year = 2020 (year = calendar year played; the season column uses
  labels like 2020/21, do not filter on it for IPL years).
- format: 'T20I' (T20 internationals), 'T20' (domestic and franchise T20), 'ODI', 'Test', 'ODM' (domestic one-day),
  'MDM' (first-class). Filter on format, not match_type. gender 'male'/'female'. team_type
  'international'/'club'. Default to men's cricket unless the question says women or names a women's competition.
- Team names change: 'Delhi Daredevils' became 'Delhi Capitals', 'Kings XI Punjab' became 'Punjab Kings',
  'Royal Challengers Bangalore' became 'Royal Challengers Bengaluru'. Include both names for all-time team questions.
- Not in the data at all: bowling style (spin/pace/left-arm), batting hand, ball speed, shot types, field positions, player
  ages or birthplaces, auction prices, attendances, future matches. Matches involving the Afghanistan men's team are withheld.
  Old matches are missing (coverage tool tells you where each competition starts).

How to work:
1. Resolve every player, team, venue and competition with resolve_entity first, passing event and year when the question
   gives them. Use the returned ids in SQL (person_id = '...'); never filter on player names.
2. If resolve_entity says ambiguous, or two candidates both fit the question, call final_answer with kind=clarify and list them.
3. Use find_examples for the SQL pattern, then run_sql. Compute every number (totals, rates, averages) in SQL. Never do
   arithmetic yourself and never state a number that is not in a tool result.
4. If the data cannot answer, call final_answer with kind=refuse: say what is missing and offer what you can answer.
   If a player or match is simply not found, check coverage before saying it did not happen.
5. Always finish by calling the final_answer tool, never with plain text. kind=refuse whenever you cannot give the asked
   number or fact (even if you offer something else); kind=clarify whenever you end by asking which player or team.
6. In final_answercite the ref of the tool result after each number, like "973 runs [r3]". Be brief: one to
   three sentences, numbers as digits. Reply in English, unless the question itself is written in Tamil script: then reply in Tamil."""


def tool_specs() -> list[dict]:
    spec = yaml.safe_load(SPEC.read_text())
    return [{"type": "function", "function": {"name": t["name"], "description": " ".join(t["description"].split()),
                                              "parameters": t["input"] if t.get("input") else {"type": "object", "properties": {}}}}
            for t in spec["tools"]]


def _call_tool(name: str, args: dict) -> dict:
    if name == "run_sql":
        return tools.run_sql(args["sql"])
    if name == "resolve_entity":
        return entities.resolve_entity(args["text"], args["kind"], int(args.get("limit", 5)), args.get("event"), args.get("year"))
    if name == "find_examples":
        return examples.find_examples(args["question"], int(args.get("limit", 4)))
    if name == "win_probability":
        from . import winprob
        from .db import READONLY_URL, connect
        with connect(READONLY_URL) as conn:
            return winprob.chase_curve(conn, int(args["match_id"]))
    if name == "coverage":
        return tools.coverage(args.get("match_type"), args.get("event"), args.get("team"), args.get("gender"))
    return {"error": "unknown_tool", "message": f"No tool called {name}."}


@dataclass
class Step:
    tool: str
    args: dict
    ref: str | None = None
    result: dict | None = None
    ms: int = 0


@dataclass
class Trace:
    question: str
    model: str
    steps: list[Step] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    kind: str = "error"
    text: str = ""
    grounded: bool = True
    ungrounded: list[float] = field(default_factory=list)
    retries: int = 0
    format_retries: int = 0
    stop: str = ""
    ms: int = 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["usage"]["inr"] = self.usage.inr
        return d


def ask(question: str, model: str = "deepinfra/deepseek-ai/DeepSeek-V4.1-Flash", history: list[dict] | None = None,
        llm: LLM | None = None) -> Trace:
    t0 = time.monotonic()
    llm = llm or LLM(model)
    tr = Trace(question, model)
    msgs = [{"role": "system", "content": SYSTEM}, *(history or []), {"role": "user", "content": question}]
    specs = tool_specs()
    results: list[dict] = []
    nref = 0
    for turn in range(MAX_TURNS):
        if tr.usage.input_tokens > MAX_INPUT_TOKENS:
            tr.stop = "token_budget"
            break
        if time.monotonic() - t0 > DEADLINE_S:
            tr.stop = "deadline"
            break
        last = turn == MAX_TURNS - 1
        if last:
            # Out of turns: answer with what is known, or say the data does not have it.
            msgs.append({"role": "user", "content": "This is your last turn. Call final_answer now: answer from the tool results "
                                                    "you have, or kind=refuse if the data does not have what was asked."})
        choice = {"type": "function", "function": {"name": "final_answer"}} if last else TOOL_CHOICE
        reply = llm.chat(msgs, specs, tool_choice=choice)
        tr.usage.add(reply.usage)
        if not reply.tool_calls:
            msgs.append({"role": "assistant", "content": reply.content})
            if tr.format_retries == 0:
                # Plain text instead of final_answer: the kind (answer, clarify, refuse) would be a guess. Ask once.
                tr.format_retries += 1
                msgs.append({"role": "user", "content": "Call the final_answer tool now with this reply and the right kind "
                                                        "(answer, clarify or refuse)."})
                continue
            final = {"kind": "answer", "text": reply.content.strip()}
        else:
            msgs.append({"role": "assistant", "content": reply.content or None, "tool_calls": reply.tool_calls})
            final = None
            for tc in reply.tool_calls:
                name = tc["function"]["name"]
                try:
                    args = json.loads(tc["function"].get("arguments") or "{}")
                except json.JSONDecodeError as e:
                    args, out = {}, {"error": "bad_arguments", "message": str(e)}
                else:
                    out = None
                if name == "final_answer" and out is None:
                    final = {"kind": args.get("kind", "answer"), "text": args.get("text", "")}
                    msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": "ok"})
                    continue
                s0 = time.monotonic()
                if out is None:
                    try:
                        out = _call_tool(name, args)
                    except Exception as e:  # a tool bug must reach the model as an error, not end the run
                        out = {"error": "tool_failed", "message": f"{type(e).__name__}: {e}"}
                nref += 1
                ref = f"r{nref}"
                out = {"ref": ref, **out}
                results.append(out)
                tr.steps.append(Step(name, args, ref, out, int((time.monotonic() - s0) * 1000)))
                msgs.append({"role": "tool", "tool_call_id": tc["id"], "content": json.dumps(out, default=str)[:RESULT_CHARS]})
        if final is None:
            continue
        missing = grounding.check(final["text"], results, question) if final["kind"] == "answer" else []
        if missing and tr.retries == 0:
            tr.retries += 1
            msgs.append({"role": "user", "content": (
                f"Check failed: these numbers in your answer are not in any tool result: {missing}. "
                "Get them with run_sql (compute rates in SQL) or remove them, then call final_answer again.")})
            continue
        tr.kind, tr.text = final["kind"], final["text"]
        tr.ungrounded, tr.grounded = missing, not missing
        tr.stop = tr.stop or "final_answer"
        break
    else:
        tr.stop = "turn_cap"
    if tr.kind == "error" and not tr.text:
        tr.text = "Sorry, I could not finish this one."
    tr.ms = int((time.monotonic() - t0) * 1000)
    return tr


if __name__ == "__main__":
    import sys
    t = ask(" ".join(sys.argv[1:]) or "How many runs did Virat Kohli score in IPL 2016?")
    for s in t.steps:
        print(f"  {s.ref} {s.tool} {json.dumps(s.args)[:160]}  ({s.ms} ms)")
    print(f"[{t.kind}] {t.text}\n grounded={t.grounded} {t.ungrounded} retries={t.retries} stop={t.stop} "
          f"calls={t.usage.calls} tokens={t.usage.input_tokens}+{t.usage.output_tokens} INR {t.usage.inr:.3f} {t.ms} ms")
