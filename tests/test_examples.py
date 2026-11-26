import re

import pytest

from scorer.examples import find_examples, library


def test_every_example_sql_is_valid(db):
    """Each example must at least plan against the real schema (ids replaced by a dummy)."""
    for r in library()[0]:
        sql = re.sub(r"'<[^>]+>'", "'x'", r["sql"])
        db.execute("explain " + sql)
        db.rollback()


@pytest.mark.parametrize("q,expect", [
    ("How many wickets did Bumrah take in IPL 2020?", "wickets"),
    ("What was Rinku Singh's strike rate in the last overs in IPL 2023?", "death overs"),
    ("How many times did Narine get Kohli out?", "dismissed"),
    ("Who won the 2019 IPL final?", "final"),
])
def test_retrieval_finds_the_pattern(q, expect):
    top = [e["question"].lower() for e in find_examples(q, 3)["examples"]]
    assert any(expect in t for t in top), top
