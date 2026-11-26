# Scorer

Ask a cricket question in English or Tamil and get an answer where every
number links to the SQL query and rows it came from. Built on
[Cricsheet](https://cricsheet.org)'s ball-by-ball data: 23,241 matches and
11.7 million deliveries.

```
 "How many runs did Virat Kohli score in IPL 2016?"
        |
        v
 resolve_entity  "Virat Kohli" -> person ba607b88 (IPL 2008-2026)   [r1]
 find_examples   a verified question -> SQL pair to copy            [r2]
 run_sql         sum(runs) from bat_innings ... read-only, 5 s cap  [r3]
        |
        v
 number check    is 973 in a tool result?  yes
        |
        v
 "Virat Kohli scored 973 runs in IPL 2016, in 16 innings [r3]."
```

The agent is the small part. Most of the work is in what keeps it honest:

- **The stat rules live in database views, not in the prompt.** Balls
  faced leave out wides, a bowler's wickets leave out run outs, and super
  overs are excluded. The views get these right once, and the tests check
  them against published scorecards.
- **Number check.** Before an answer leaves, every number in it must
  appear in a tool result. If one doesn't, the model gets one retry.
- **Refuse or clarify.** Questions the data can't answer (bowling style,
  dropped catches, auction prices) are refused. When a name fits two
  players ("Hussey", "Pandya"), it asks which one.
- **The database is the guard.** The agent's SQL runs as a read-only
  role, in a read-only transaction, with a 5-second timeout and a 200-row
  cap. It can't read other users' questions.
- **A test set that follows the data.** There are 259 questions, and their
  expected answers are recomputed from reference SQL on every run.

## Results

### The agent, across models

Same 259 questions, tools, prompt and grader for every model
(`evals/results/golden-*-m1.json`):

| Model | Where it runs | Right | Refused when it should | Cost per question | p50 | p95 |
|---|---|---|---|---|---|---|
| DeepSeek V4.1 Flash | DeepInfra | 100.0% | 100% | INR 0.157 | 4.9 s | 7.2 s |
| Claude Opus | Claude subscription (`claude -p`) | 100.0% | 100% | none per question | 15.4 s | 23.9 s |
| Claude Haiku | Claude subscription (`claude -p`) | 98.5% | 100% | none per question | 6.6 s | 9.2 s |
| inkling-2-mini | local | 96.1% | 75% | 0 | 33.5 s | 81.7 s |
| Qwen3.8 Flash | DeepInfra | 96.1% | 95% | INR 0.117 | 8.3 s | 15.6 s |
| Gemma 4 31B | DeepInfra | 95.8% | 100% | INR 0.147 | 11.0 s | 24.2 s |
| Qwen3.8-27B 4-bit | local, MLX on a Mac Studio | 93.1% | 95% | 0 | 3.3 s | 16.1 s |
| gpt-oss-120b | DeepInfra | 59.1% | 75% | INR 0.017 | 36.2 s | 79.6 s |
| Qwen3.5-9B | DeepInfra | 42.9% | 30% | INR 0.088 | 87.4 s | 146 s |
| Llama 3.3 70B | DeepInfra | 31.7% | 55% | INR 0.096 | 12.0 s | 24.3 s |

Notes on the table:
- **Claude times** include about 3 s of CLI start-up per question.
- **Low scores that aren't about quality.** gpt-oss-120b lost 97 questions
  to provider rate limits, and Qwen3.5-9B lost 117 to the 90 s limit per
  question. Llama 3.3's score is real: it refused 118 questions it could
  have answered.
- **Where the local Qwen went wrong:** SQL it couldn't repair (it summed a
  yes/no column), head-to-head counts, and two missed "which one?"
  questions. Once it gave a real number with the wrong meaning: "dropped
  catches" when the 9 was catches taken. The number check can't catch that
  kind of error, which is why a check of the claims themselves is next.

### How the test set moved the agent

All runs are DeepSeek V4.1 Flash, re-graded with the final grader:

| Run | Right | Refused when it should | Cost per question | What changed |
|---|---|---|---|---|
| v1 | 95.0% | 60% | INR 0.143 | first run |
| v2 | 99.2% | 100% | INR 0.192 | refusals asked for in a fixed format; a `dismissals` view; T20I as one format |
| v3 | 99.6% | 95% | INR 0.157 | every turn must be a tool call (no format retry); English replies to English questions |
| m1 | 100.0% | 100% | INR 0.157 | the last turn must answer; `over_number` from 1; win chance summarised by the tool |

The test set itself had a bug: one reference query counted a super-over
wicket. The agent had the right answer and the test set was wrong.

### The win-probability model

Scorer also has its own model of a chase: the state after every ball (runs
needed, balls left, wickets left, format), labelled with who won. It is
split by time, so the test matches come after everything it learned from:
train up to 2022, validate on 2023, test on 2024-2026 (684,671 balls from
5,366 matches). Results are in `evals/results/winprob.json`:

| Model | Log loss | Brier | AUC | Calibration error |
|---|---|---|---|---|
| Base rate per format | 0.692 | 0.250 | 0.520 | 0.003 |
| Logistic regression | 0.419 | 0.137 | 0.888 | 0.023 |
| LightGBM, monotone constraints | 0.381 | 0.124 | 0.907 | 0.012 |

It is weaker on 50-over chases (calibration error 0.044, against 0.014 for
T20) and early in a chase (AUC 0.85 in the first third, 0.96 in the last).
The agent uses it for "who was winning when" questions, through the
`win_probability` tool.

## Layout

```
spec/          the contract: tools.yaml (agent tools), api.yaml (HTTP), stats.md (counting rules)
src/scorer/
  ingest.py       Cricsheet JSON -> Postgres (COPY; idempotent by revision)
  schema.sql      tables;  views.sql, entities.sql  the stat rules and the name index
  tools.py        run_sql (read-only guard), coverage
  entities.py     resolve_entity: trigram + nickname match, ambiguity flag
  examples.py     32 verified question -> SQL pairs, TF-IDF retrieval
  grounding.py    the number check
  agent.py        the loop: tool calls only, turn cap, deadline, token budget, trace
  llm.py          OpenAI-compatible client with tokens, time and cost per call
  claude_bridge.py  the same tools served to Claude Code over MCP (claude -p)
  winprob.py      win-probability training, evaluation and the chase curve
  golden.py, evals.py  the test set and its grader
  server.py       FastAPI: /v1/ask, traces, feedback, stats
web/           Vue 3: answers with clickable refs, steps, feedback, a dashboard
evals/         golden.jsonl and results/
tests/         scorecard checks, SQL guard, grounding, win probability, MCP bridge
```

## Run it

You need Python 3.13 with [uv](https://docs.astral.sh/uv/), PostgreSQL 17
with `pg_trgm` and `unaccent`, and Node 20+.

```sh
# 1. Database: an owner role and a read-only role
psql postgres -c "create role scorer login; create role scorer_ro login; create database scorer owner scorer; create database scorer_test owner scorer;"
for db in scorer scorer_test; do psql $db -c "create extension if not exists pg_trgm; create extension if not exists unaccent;"; done

# 2. Data (about 2 GB once loaded; takes about 100 s)
mkdir -p data/raw data/json
curl -L -o data/raw/all_json.zip https://cricsheet.org/downloads/all_json.zip
curl -L -o data/raw/people.csv https://cricsheet.org/register/people.csv
curl -L -o data/raw/names.csv https://cricsheet.org/register/names.csv
unzip -q data/raw/all_json.zip -d data/json
uv run python -m scorer.ingest data/json --people data/raw/people.csv --names data/raw/names.csv

# 3. Ask
export DEEPINFRA_API_KEY=...          # or point at any OpenAI-compatible server
uv run python -m scorer.agent "Who took the most wickets in IPL 2021?"

# 4. Evaluate, train, serve
uv run python -m scorer.evals --model deepinfra/deepseek-ai/DeepSeek-V4.1-Flash --tag mine
uv run python -m scorer.evals --model claude/haiku --workers 4 --tag mine   # needs Claude Code signed in
uv run python -m scorer.winprob
uv run uvicorn scorer.server:app --port 4820 &
(cd web && npm install && npx vite)   # http://localhost:4821
uv run pytest -q                      # tests use a scorer_test database
```

Model names are `provider/model`: `deepinfra/...`, `local/...` (any
OpenAI-compatible server, set with `SCORER_LOCAL_URL`), or `claude/haiku`,
`claude/opus` (through `claude -p`).

## What it doesn't know

Bowling style, batting hand, ball speed, shot types, field positions,
dropped catches, ages and auction prices aren't in Cricsheet's data.
Scorer says so instead of guessing. Older matches are missing; the
`coverage` tool reports where each competition starts.

## Data and licence

The code is under the MIT licence (`LICENSE`). Match data comes from [Cricsheet](https://cricsheet.org), under the
[Open Data Commons Attribution License](https://opendatacommons.org/licenses/by/1-0/).
Cricsheet withholds matches involving the Afghanistan men's team.
