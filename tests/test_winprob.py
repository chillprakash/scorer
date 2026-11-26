"""The trained model's tool on known matches (fixtures), and its sanity."""
import pytest

from scorer import winprob

pytestmark = pytest.mark.skipif(not winprob.MODEL.exists(), reason="train first: python -m scorer.winprob")


def test_ipl_2019_final_curve(db):
    r = winprob.chase_curve(db, 1181768)
    assert (r["chasing_team"], r["target"], r["won"]) == ("Chennai Super Kings", 150, False)
    assert len(r["overs"]) == 20 and r["overs"][-1]["win_pct"] == 0.0
    assert all(0 <= o["win_pct"] <= 100 for o in r["overs"])


def test_tie_is_not_a_chase(db):
    assert winprob.chase_curve(db, 1144530)["error"] == "not_a_chase"


def test_more_runs_needed_never_helps():
    base = {"balls_left": 30, "wickets_left": 6, "target": 180, "cur_rate": 8.0, "is_t20": 1, "female": 0, "international": 0, "year": 2025}
    ps = [winprob.predict(base | {"runs_needed": n, "req_rate": n * 6 / 30}) for n in (20, 40, 60, 80)]
    assert ps == sorted(ps, reverse=True)
