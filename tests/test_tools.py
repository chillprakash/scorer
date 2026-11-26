"""run_sql must only ever read, must stop slow queries, and must cap rows."""
import pytest

from scorer import tools


@pytest.fixture(autouse=True)
def ro_pool(loaded_db, monkeypatch):
    from psycopg_pool import ConnectionPool
    url = loaded_db["url"].replace("://scorer@", "://scorer_ro@")
    p = ConnectionPool(url, min_size=1, max_size=2, open=True)
    monkeypatch.setattr(tools, "_pool", p)
    yield
    p.close()


def test_select_works():
    r = tools.run_sql("select player, runs from bat_innings where match_id = 433606 order by runs desc limit 1")
    assert r["rows"] == [["DPMD Jayawardene", 103]] and r["truncated"] is False


@pytest.mark.parametrize("sql", [
    "delete from matches",
    "update matches set winner = 'x'",
    "drop table matches",
    "select 1; delete from matches",
    "set statement_timeout = 0",
])
def test_writes_and_second_statements_are_refused_before_the_database(sql):
    assert tools.run_sql(sql)["error"] == "not_read_only"


def test_the_role_itself_cannot_write():
    # A data-modifying CTE gets past the text check; the database must refuse it.
    r = tools.run_sql("with x as (delete from matches returning 1) select * from x")
    assert r["error"] == "sql_error"
    assert tools.run_sql("select count(*) from matches")["rows"] == [[3]]


def test_timeout_survives_set_config():
    tools.run_sql("select set_config('statement_timeout', '0', false)")
    r = tools.run_sql("select pg_sleep(7)")
    assert r["error"] == "timeout"


def test_rows_are_capped():
    r = tools.run_sql("select * from deliveries")
    assert r["truncated"] is True and len(r["rows"]) == tools.MAX_ROWS and r["row_count"] is None


def test_sql_errors_come_back_as_messages():
    r = tools.run_sql("select nope from matches")
    assert r["error"] == "sql_error" and "nope" in r["message"]


def test_semicolon_inside_a_string_is_fine():
    assert tools.run_sql("select 'a;b' as s")["rows"] == [["a;b"]]


def test_coverage():
    rows = tools.coverage(event="Premier League")["rows"]
    assert rows == [{"match_type": "T20", "gender": "male", "event": "Indian Premier League", "matches": 1,
                     "first": "2019-05-12", "last": "2019-05-12"}]
