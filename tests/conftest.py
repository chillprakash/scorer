import os
from pathlib import Path

import psycopg
import pytest

TEST_URL = os.environ.get("SCORER_TEST_DATABASE_URL", "postgres://scorer@127.0.0.1:5432/scorer_test?sslmode=disable")
FIX = Path(__file__).parent / "fixtures"


def reset(url: str = TEST_URL) -> None:
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("drop schema if exists public cascade; create schema public; grant usage on schema public to scorer_ro")


@pytest.fixture(scope="session")
def loaded_db():
    """scorer_test with the three fixture matches loaded and views built."""
    from scorer.ingest import ingest
    reset()
    stats = ingest(FIX / "matches", FIX / "people.csv", None, url=TEST_URL, workers=2, log=lambda *_: None)
    return {"url": TEST_URL, "stats": stats}


@pytest.fixture()
def db(loaded_db):
    with psycopg.connect(loaded_db["url"]) as c:
        yield c
