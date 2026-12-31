"""The audited questions agree with the filing text and with the scorer."""
import json
from pathlib import Path

from benchmark.score import score

BENCHMARK = Path(__file__).parent.parent / "benchmark"
QUESTIONS = json.loads((BENCHMARK / "qa_v2.json").read_text(encoding="utf-8"))
ORIGINAL = json.loads((BENCHMARK.parent / "scripts" / "qa_dataset.json").read_text(encoding="utf-8-sig"))


def test_there_are_fifty_questions():
    assert [q["id"] for q in QUESTIONS] == list(range(1, 51))


def test_every_quote_is_in_the_filing():
    filing = (BENCHMARK / "filing.txt").read_text(encoding="utf-8")
    missing = [(q["id"], quote) for q in QUESTIONS for quote in q["evidence"] if quote not in filing]
    assert missing == []


def test_every_reference_answer_scores_as_correct():
    failures = {}
    for q in QUESTIONS:
        result = score(q, f"FINAL ANSWER: {q['reference_answer'].replace(' (replacement question)', '')}")
        if result[0] != "correct":
            failures[q["id"]] = result
    assert failures == {}


def test_old_wrong_answers_do_not_score_as_correct():
    # Q22 and Q25 are left out: their old answers are off in the last digit only,
    # which is inside the 0.5% tolerance.
    passed = [
        i for i in (23, 41, 47, 48, 49, 50)
        if score(QUESTIONS[i - 1], f"FINAL ANSWER: {ORIGINAL[i - 1]['answer']}")[0] == "correct"
    ]
    assert passed == []
