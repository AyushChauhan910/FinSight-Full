"""Scoring rules, on made-up figures (none of these are benchmark questions)."""
import pytest

from benchmark.score import final_answer, quantities, score


def money(value):
    return {"type": "numerical", "value": {"kind": "money", "value": value}}


def number(kind, value):
    return {"type": "numerical", "value": {"kind": kind, "value": value}}


def status(question, line, **kwargs):
    return score(question, f"Some analysis.\nFINAL ANSWER: {line}", **kwargs)[0]


SALES = money(12_345_000_000)


@pytest.mark.parametrize("line", [
    "Sales were $12.3 billion.",
    "Sales were $12,345 million.",
    "Sales were 12,345 million dollars in fiscal 2023.",
    "Sales were $12,345 million ($12.3 billion) for the year ended September 30, 2023 [Doc 4].",
])
def test_commas_and_scales_are_understood(line):
    assert status(SALES, line) == "correct"


def test_comma_number_is_one_number():
    assert [q.value for q in quantities("$12,345 million")] == [12_345_000_000]


@pytest.mark.parametrize("line", ["$12.3 million", "$12,345 billion", "-$12.3 billion", "$13.0 billion"])
def test_wrong_unit_sign_or_value_is_wrong(line):
    assert status(SALES, line) == "wrong"


@pytest.mark.parametrize("line", ["12,345", "$12,345"])
def test_missing_unit_needs_review(line):
    assert status(SALES, line) == "needs_review"


def test_two_different_values_need_review():
    assert status(SALES, "$12.3 billion or $14 billion") == "needs_review"


@pytest.mark.parametrize("line", ["The documents do not contain this figure.", "Sales rose."])
def test_answer_without_the_number_is_wrong(line):
    assert status(SALES, line) == "wrong"


def test_number_outside_the_final_line_does_not_count():
    assert score(SALES, "Sales were $12.3 billion.\nFINAL ANSWER: $14 billion.")[0] == "wrong"


def test_error_is_wrong_even_if_the_text_looks_right():
    assert status(SALES, "$12.3 billion", error="429 rate limit") == "wrong"
    assert score(SALES, "Error during analysis: 12.3 billion", error="boom") == ("wrong", "error")


def test_missing_final_line_needs_review():
    assert score(SALES, "Sales were $12.3 billion.")[0] == "needs_review"


def test_final_line_may_be_bold_and_the_last_one_wins():
    assert final_answer("FINAL ANSWER: 1\n**FINAL ANSWER:** $2 billion**") == "$2 billion"


@pytest.mark.parametrize("line,expected", [
    ("37.4%", "correct"), ("37.5 percent", "correct"), ("37%", "correct"),
    ("38%", "wrong"), ("37.8%", "wrong"), ("-37.4%", "wrong"),
])
def test_percentages(line, expected):
    assert status(number("percent", 37.4), line) == expected


def test_per_share_is_exact_to_the_cent():
    question = number("per_share", 2.47)
    assert status(question, "$2.47") == "correct"
    assert status(question, "$2.47 per diluted share") == "correct"
    assert status(question, "247 cents") == "correct"
    assert status(question, "$2.48") == "wrong"


def test_counts():
    question = number("count", 8_500_000_000)
    assert status(question, "About 8.5 billion shares") == "correct"
    assert status(question, "8,500,000 thousand shares") == "correct"
    assert status(question, "8.5 million shares") == "wrong"


CHANGE = {
    "type": "comparative",
    "direction": "decrease",
    "values": [
        [{"kind": "money", "value": 700_000_000, "is_change": True}],
        [{"kind": "percent", "value": 6.5, "is_change": True}],
        [{"kind": "money", "value": 10_800_000_000}, {"kind": "money", "value": 10_100_000_000}],
    ],
}


@pytest.mark.parametrize("line,expected", [
    ("Decreased by $700 million, or 6.5%.", "correct"),
    ("Fell from $10.8 billion to $10.1 billion.", "correct"),
    ("Changed -6.5%.", "correct"),
    ("Increased by $700 million.", "wrong"),
    ("Decreased.", "wrong"),
    ("Decreased by $900 million.", "wrong"),
    ("Decreased by $700 million, or 9%.", "needs_review"),
    ("It did not decrease; it was $700 million.", "needs_review"),
    ("Decreased by $700 million (6.5%).", "correct"),
    ("Changed (6.5)% from the prior year.", "correct"),
    ("Fell from $10,800 to $10,100 million.", "correct"),
])
def test_changes_need_direction_and_size(line, expected):
    assert status(CHANGE, line) == expected


def test_facts_and_contradictions():
    question = {"type": "factual", "facts": [["north"], ["south"]], "forbidden": ["one region"]}
    assert status(question, "North and South.") == "correct"
    assert status(question, "North only.") == "needs_review"
    assert status(question, "North and South form one region.") == "wrong"
    assert status(question, "I cannot determine this.") == "wrong"


def test_brackets_around_a_percentage_are_not_a_minus_sign():
    rise = {"type": "comparative", "direction": "increase", "values": [[{"kind": "percent", "value": 6.5, "is_change": True}]]}
    assert status(rise, "Increased by $700 million (6.5%).") == "needs_review"
    rise["also_ok"] = [{"kind": "money", "value": 700_000_000, "is_change": True}]
    assert status(rise, "Increased by $700 million (6.5%).") == "correct"
