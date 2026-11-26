from scorer.grounding import check, numbers_in_text

R = [{"ref": "r1", "columns": ["runs", "balls", "sr"], "rows": [[973, 640, 152.03125]]}]


def test_numbers_from_results_pass():
    assert check("Kohli made 973 runs [r1] off 640 balls [r1].", R) == []


def test_rounded_rates_pass():
    assert check("Strike rate 152.0 [r1], or 152.03.", R) == []


def test_invented_numbers_fail():
    assert check("He hit 38 sixes [r1].", R) == [38.0]


def test_numbers_worked_out_by_the_model_fail():
    # 973 / 16 innings = 60.81: the model did this division itself.
    assert check("He averaged 60.81.", R) == [60.81]


def test_years_refs_lists_and_question_numbers_are_ignored():
    assert check("1. In IPL 2016 (season 2020/21) he made 973 [r1].", R, "IPL 2016") == []
    assert numbers_in_text("T20Is and ODIs, 1,234 runs") == [1234.0]


def test_day_numbers_in_written_dates_are_ignored():
    assert check("229 by Gujarat Titans (9 May 2026) and on April 25th [r1].", [{"rows": [[229]]}]) == []
