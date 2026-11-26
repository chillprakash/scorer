"""The views must match published scorecards (spec/stats.md)."""
import shutil

import orjson

from scorer.ingest import ingest

WC2011, WC2019, IPL2019 = 433606, 1144530, 1181768


def bat(db, match_id, name):
    return db.execute("select runs, balls, dismissed, fours, sixes from bat_innings where match_id = %s and player = %s",
                      (match_id, name)).fetchone()


def bowl(db, match_id, name):
    return db.execute("select legal_balls, runs_conceded, wickets from bowl_innings where match_id = %s and player = %s",
                      (match_id, name)).fetchone()


def test_load_counts(loaded_db):
    s = loaded_db["stats"]
    assert (s["inserted"], s["failed"]) == (3, 0)


def test_world_cup_2011_final(db):
    assert bat(db, WC2011, "G Gambhir")[:3] == (97, 122, True)
    assert bat(db, WC2011, "MS Dhoni")[:3] == (91, 79, False)
    assert bat(db, WC2011, "DPMD Jayawardene")[:3] == (103, 88, False)
    assert bowl(db, WC2011, "Z Khan") == (60, 60, 2)
    assert bowl(db, WC2011, "Yuvraj Singh") == (60, 49, 2)
    m = db.execute("select winner, won_by_wickets from match_summary where match_id = %s", (WC2011,)).fetchone()
    assert m == ("India", 6)


def test_world_cup_2019_final_leaves_out_the_super_over(db):
    assert bat(db, WC2019, "BA Stokes")[:3] == (84, 98, False)
    totals = db.execute("select i.batting_team, sum(d.runs_total) from deliveries d join innings i using (match_id, innings_no) "
                        "where match_id = %s and not i.is_super_over group by 1 order by 1", (WC2019,)).fetchall()
    assert totals == [("England", 241), ("New Zealand", 241)]
    assert db.execute("select count(*) filter (where is_super_over) from innings where match_id = %s", (WC2019,)).fetchone() == (2,)
    # Stokes batted in the super over too; those 8 runs must not reach his innings total.
    assert db.execute("select count(*) from bat_innings where match_id = %s and player = 'BA Stokes'", (WC2019,)).fetchone() == (1,)
    m = db.execute("select winner, result, eliminator from match_summary where match_id = %s", (WC2019,)).fetchone()
    assert m == (None, "tie", "England")


def test_ipl_2019_final(db):
    assert bat(db, IPL2019, "SR Watson")[:3] == (80, 59, True)
    assert bat(db, IPL2019, "KA Pollard")[:3] == (41, 25, False)
    assert bowl(db, IPL2019, "JJ Bumrah") == (24, 14, 2)
    m = db.execute("select winner, won_by_runs from match_summary where match_id = %s", (IPL2019,)).fetchone()
    assert m == ("Mumbai Indians", 1)


def test_run_out_is_not_a_bowler_wicket(db):
    # Dhoni ran out Watson off Malinga's bowling in the 2019 IPL final: Watson is out, Malinga not credited.
    how = db.execute("select how_out from bat_innings where match_id = %s and player = 'SR Watson'", (IPL2019,)).fetchone()
    assert how == ("run out",)
    credited = db.execute("select count(*) from wickets w join deliveries d using (match_id, innings_no, seq) "
                          "where w.match_id = %s and w.kind = 'run out' and w.bowler_credit", (IPL2019,)).fetchone()
    assert credited == (0,)


def test_ingest_is_idempotent_and_takes_new_revisions(loaded_db, tmp_path):
    from conftest import FIX
    again = ingest(FIX / "matches", url=loaded_db["url"], workers=1, log=lambda *_: None)
    assert (again["inserted"], again["updated"], again["unchanged"]) == (0, 0, 3)

    # A corrected file (higher revision) replaces the stored match.
    d = orjson.loads((FIX / "matches" / f"{WC2011}.json").read_bytes())
    d["meta"]["revision"] += 1
    d["innings"][1]["overs"][0]["deliveries"][0]["runs"]["batter"] += 1
    d["innings"][1]["overs"][0]["deliveries"][0]["runs"]["total"] += 1
    (tmp_path / f"{WC2011}.json").write_bytes(orjson.dumps(d))
    shutil.copy(FIX / "matches" / f"{WC2019}.json", tmp_path)
    upd = ingest(tmp_path, url=loaded_db["url"], workers=1, log=lambda *_: None)
    assert (upd["updated"], upd["unchanged"]) == (1, 1)
    import psycopg
    with psycopg.connect(loaded_db["url"]) as c:
        n = c.execute("select count(*) from deliveries where match_id = %s", (WC2011,)).fetchone()[0]
        assert n == sum(len(o["deliveries"]) for inn in d["innings"] for o in inn["overs"])
        # Put the real file back for any later test.
        c.execute("delete from matches where match_id = %s", (WC2011,))
        c.commit()
    ingest(FIX / "matches", url=loaded_db["url"], workers=1, log=lambda *_: None)


def test_prefixed_file_names_get_stable_negative_ids():
    from scorer.ingest import match_id_for
    assert (match_id_for("433606"), match_id_for("wi_201706")) == (433606, -201706)
