"""Win probability for a limited-overs chase, trained from ball-by-ball data.

The state after every ball of a second innings (runs needed, balls left,
wickets left, target, format, gender, men's/women's international or club)
labelled with whether the chasing side won. Split by time so the test set is
matches the model has never seen and that come after everything it learned
from: train up to 2022, validate (early stopping) on 2023, test on 2024-2026.

Three models, compared on the same test balls:
  base rate        - the share of chases won, per format (what you know with no model)
  logistic         - logistic regression on required rate, wickets and balls left
  gradient boosted - LightGBM, with monotone constraints (more runs needed never helps)

    uv run python -m scorer.winprob            # train, evaluate, save model + card + metrics
"""
from __future__ import annotations

import json
import sys
import time
import warnings
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .db import connect

warnings.filterwarnings("ignore", message="pandas only supports SQLAlchemy")
ROOT = Path(__file__).resolve().parents[2]
MODEL = ROOT / "models" / "winprob.lgb.txt"

STATES = """
with chase as (
  select i.match_id, i.batting_team, i.target_runs as target, m.overs_per_side as overs, m.start_date,
         m.gender, m.team_type, case when m.match_type in ('T20', 'IT20') then 'T20' else '50' end as fmt,
         (m.winner = i.batting_team)::int as won
  from innings i join matches m using (match_id)
  where i.innings_no = 2 and not i.is_super_over and m.method is null and m.winner is not null
    and m.match_type in ('T20', 'IT20', 'ODI', 'ODM') and i.target_runs is not null
    and i.target_overs = m.overs_per_side and m.overs_per_side in (20, 50)
), outs as (
  select match_id, seq, count(*) as n from wickets
  where innings_no = 2 and kind not in ('retired hurt', 'retired not out') group by 1, 2
)
select c.match_id, c.start_date, c.gender, c.team_type, c.fmt, c.target, c.overs, c.won,
       d.seq, d.over_no,
       sum(d.runs_total) over w as runs,
       sum(case when d.wides = 0 and d.noballs = 0 then 1 else 0 end) over w as legal,
       sum(coalesce(o.n, 0)) over w as wkts
from chase c
join deliveries d on d.match_id = c.match_id and d.innings_no = 2
left join outs o on o.match_id = d.match_id and o.seq = d.seq
window w as (partition by d.match_id order by d.seq)
"""

FEATURES = ["runs_needed", "balls_left", "wickets_left", "target", "req_rate", "cur_rate", "is_t20", "female", "international", "year"]
MONOTONE = [-1, 1, 1, 0, -1, 0, 0, 0, 0, 0]
LOGISTIC_FEATURES = ["req_rate", "wickets_left", "balls_left", "runs_needed", "is_t20"]


def load_states(conn) -> pd.DataFrame:
    df = pd.read_sql(STATES, conn)
    df["runs_needed"] = df["target"] - df["runs"]
    df["balls_left"] = df["overs"] * 6 - df["legal"]
    df["wickets_left"] = 10 - df["wkts"]
    df = df[(df["runs_needed"] > 0) & (df["balls_left"] > 0) & (df["wickets_left"] > 0)].copy()
    df["req_rate"] = df["runs_needed"] * 6 / df["balls_left"]
    df["cur_rate"] = np.where(df["legal"] > 0, df["runs"] * 6 / df["legal"].clip(lower=1), 0.0)
    df["is_t20"] = (df["fmt"] == "T20").astype(int)
    df["female"] = (df["gender"] == "female").astype(int)
    df["international"] = (df["team_type"] == "international").astype(int)
    df["year"] = pd.to_datetime(df["start_date"]).dt.year
    return df


def ece(y, p, bins=10) -> tuple[float, list[dict]]:
    """Expected calibration error and the reliability table."""
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges) - 1, 0, bins - 1)
    rows, err = [], 0.0
    for b in range(bins):
        m = idx == b
        if m.sum() == 0:
            continue
        rows.append({"bin": f"{edges[b]:.1f}-{edges[b + 1]:.1f}", "n": int(m.sum()),
                     "predicted": round(float(p[m].mean()), 3), "actual": round(float(y[m].mean()), 3)})
        err += m.mean() * abs(p[m].mean() - y[m].mean())
    return round(float(err), 4), rows


def scores(y, p) -> dict:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    e, table = ece(y, p)
    return {"log_loss": round(float(log_loss(y, p)), 4), "brier": round(float(brier_score_loss(y, p)), 4),
            "auc": round(float(roc_auc_score(y, p)), 4), "ece": e, "calibration": table}


def main() -> int:
    t0 = time.monotonic()
    with connect() as conn:
        df = load_states(conn)
    load_s = time.monotonic() - t0
    train, val, test = df[df.year <= 2022], df[df.year == 2023], df[df.year >= 2024]
    info = {"rows": {"train": len(train), "val": len(val), "test": len(test)},
            "matches": {"train": train.match_id.nunique(), "val": val.match_id.nunique(), "test": test.match_id.nunique()}}

    results = {}
    # 1. Base rate per format, from training data only.
    rate = train.groupby("is_t20")["won"].mean()
    results["base_rate"] = scores(test.won.values, test.is_t20.map(rate).values)

    # 2. Logistic regression.
    lr = make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000))
    lr.fit(train[LOGISTIC_FEATURES], train.won)
    results["logistic"] = scores(test.won.values, lr.predict_proba(test[LOGISTIC_FEATURES])[:, 1])

    # 3. Gradient boosting with monotone constraints, early-stopped on 2023.
    params = {"objective": "binary", "learning_rate": 0.05, "num_leaves": 63, "min_data_in_leaf": 200,
              "feature_fraction": 0.9, "bagging_fraction": 0.8, "bagging_freq": 1, "monotone_constraints": MONOTONE,
              "verbose": -1, "seed": 7}
    dtrain = lgb.Dataset(train[FEATURES], train.won)
    dval = lgb.Dataset(val[FEATURES], val.won, reference=dtrain)
    gbm = lgb.train(params, dtrain, num_boost_round=2000, valid_sets=[dval], callbacks=[lgb.early_stopping(50, verbose=False)])
    p_gbm = gbm.predict(test[FEATURES], num_iteration=gbm.best_iteration)
    results["gradient_boosted"] = scores(test.won.values, p_gbm)

    # Where it is strong and weak: by format and by phase of the chase.
    by = {}
    for name, m in {"T20": test.is_t20 == 1, "50-over": test.is_t20 == 0,
                    "first third": test.balls_left > test.overs * 4, "last third": test.balls_left <= test.overs * 2,
                    "women": test.female == 1, "men": test.female == 0}.items():
        if m.sum() and test.won[m].nunique() > 1:
            s = scores(test.won[m].values, p_gbm[m.values])
            by[name] = {k: s[k] for k in ("log_loss", "brier", "auc", "ece")} | {"rows": int(m.sum())}
    imp = dict(sorted(zip(FEATURES, gbm.feature_importance("gain").round(0).tolist()), key=lambda x: -x[1]))

    MODEL.parent.mkdir(exist_ok=True)
    gbm.save_model(str(MODEL), num_iteration=gbm.best_iteration)
    out = {"trained_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "data": info, "split": "train <=2022, validate 2023, test 2024-2026",
           "results": results, "gradient_boosted_by_slice": by, "feature_gain": imp, "best_iteration": gbm.best_iteration,
           "seconds": {"load": round(load_s, 1), "total": round(time.monotonic() - t0, 1)}}
    (ROOT / "evals" / "results" / "winprob.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(info))
    print(f"{'model':18} {'log loss':>9} {'brier':>7} {'AUC':>7} {'ECE':>7}")
    for k, s in results.items():
        print(f"{k:18} {s['log_loss']:9.4f} {s['brier']:7.4f} {s['auc']:7.4f} {s['ece']:7.4f}")
    print("by slice:", json.dumps(by))
    print("gain:", imp)
    print(f"{out['seconds']}")
    return 0


_booster: lgb.Booster | None = None


def chase_curve(conn, match_id: int) -> dict:
    """The model's win chance for the chasing side at the end of every over of one match."""
    df = pd.read_sql(STATES.replace("where i.innings_no = 2", "where i.match_id = %(m)s and i.innings_no = 2"), conn, params={"m": match_id})
    if df.empty:
        return {"error": "not_a_chase", "message": "No full-length chase with a result in this match (rain-reduced, tie or no result?)."}
    df["runs_needed"] = df["target"] - df["runs"]
    df["balls_left"] = df["overs"] * 6 - df["legal"]
    df["wickets_left"] = 10 - df["wkts"]
    end = df.groupby("over_no").tail(1).copy()           # state after the last ball of each over
    end["req_rate"] = end["runs_needed"].clip(lower=0) * 6 / end["balls_left"].clip(lower=1)
    end["cur_rate"] = np.where(end["legal"] > 0, end["runs"] * 6 / end["legal"].clip(lower=1), 0.0)
    end["is_t20"] = (end["fmt"] == "T20").astype(int)
    end["female"] = (end["gender"] == "female").astype(int)
    end["international"] = (end["team_type"] == "international").astype(int)
    end["year"] = pd.to_datetime(end["start_date"]).dt.year
    global _booster
    if _booster is None:
        _booster = lgb.Booster(model_file=str(MODEL))
    p = _booster.predict(end[FEATURES])
    # A finished chase is certain either way; the model only sees live states.
    p = np.where(end["runs_needed"] <= 0, 1.0, np.where((end["wickets_left"] <= 0) | (end["balls_left"] <= 0), 0.0, p))
    pct = [round(float(x) * 100, 1) for x in p]
    overs = [int(o) + 1 for o in end["over_no"]]
    live = [i for i in range(len(pct)) if 0 < pct[i] < 100] or list(range(len(pct)))
    hi = max(live, key=lambda i: pct[i]); lo = min(live, key=lambda i: pct[i])
    swings = [(abs(pct[i] - (pct[i - 1] if i else pct[0])), i) for i in range(1, len(pct))]
    big = max(swings)[1] if swings else 0
    summary = {"peak": {"over": overs[hi], "win_pct": pct[hi]}, "low": {"over": overs[lo], "win_pct": pct[lo]},
               "biggest_swing": {"over": overs[big], "from_pct": pct[big - 1] if big else pct[0], "to_pct": pct[big]}}
    first = df.iloc[0]
    team = conn.execute("select batting_team from innings where match_id = %s and innings_no = 2", (match_id,)).fetchone()[0]
    return {"chasing_team": team, "target": int(first["target"]), "won": bool(first["won"]), "model": model_label(),
            "summary": summary, "note": "over = the over just completed, counted from 1 (over 20 is the last of a T20)",
            "overs": [{"over": int(r.over_no) + 1, "runs": int(r.runs), "wickets": int(r.wkts), "runs_needed": int(max(r.runs_needed, 0)),
                       "balls_left": int(max(r.balls_left, 0)), "win_pct": round(float(pi) * 100, 1)}
                      for r, pi in zip(end.itertuples(), p)]}


def model_label() -> str:
    f = ROOT / "evals" / "results" / "winprob.json"
    if f.exists():
        d = json.loads(f.read_text())
        return f"winprob-lgb {d['trained_at'][:10]}, test log loss {d['results']['gradient_boosted']['log_loss']}"
    return "winprob-lgb"


def predict(state: dict) -> float:
    """Probability for one ball state (used by the win_probability tool)."""
    global _booster
    if _booster is None:
        _booster = lgb.Booster(model_file=str(MODEL))
    row = pd.DataFrame([state])[FEATURES]
    return float(_booster.predict(row)[0])


if __name__ == "__main__":
    sys.exit(main())
