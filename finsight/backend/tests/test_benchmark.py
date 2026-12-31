"""Runner, rate-limit handling and summary, with no network and no API key."""
import json

import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_mistralai import ChatMistralAI

from app.agents.prompts import ANSWER_FORMAT
from app.ingestion.document_processor import DocumentProcessor
from benchmark import llm as bench_llm
from benchmark import run as bench_run
from benchmark import systems
from benchmark.common import BENCHMARK_DIR, CONFIG
from benchmark.score import score
from benchmark.summarize import mcnemar_exact, summarise, wilson

QUESTIONS = json.loads((BENCHMARK_DIR / "qa_v2.json").read_text(encoding="utf-8"))
SMOKE = json.loads((BENCHMARK_DIR / "smoke_questions.json").read_text(encoding="utf-8"))


def test_answer_format_matches_the_app():
    assert systems.ANSWER_FORMAT == ANSWER_FORMAT


def test_every_evidence_quote_fits_inside_a_chunk():
    text = (BENCHMARK_DIR / "filing.txt").read_text(encoding="utf-8")
    chunks = DocumentProcessor(CONFIG["chunk_size"], CONFIG["chunk_overlap"]).chunk_document(text, "AAPL", "10-K", "x")
    missing = [(q["id"], e) for q in QUESTIONS + SMOKE for e in q["evidence"] if not any(e in c.text for c in chunks)]
    assert missing == []


def test_smoke_questions_are_new_and_their_answers_score_correct():
    assert not {q["question"] for q in SMOKE} & {q["question"] for q in QUESTIONS}
    for q in SMOKE:
        assert score(q, f"FINAL ANSWER: {q['reference_answer']}")[0] == "correct", q["id"]


def rate_limit_error(status):
    request = httpx.Request("POST", "https://example.test")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(status, request=request))


def fake_client(monkeypatch, outcomes):
    def generate(self, *args, **kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        usage = {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=outcome, usage_metadata=usage))])

    monkeypatch.setenv("MISTRAL_API_KEY", "dummy")
    monkeypatch.setattr(ChatMistralAI, "_generate", generate)
    monkeypatch.setattr(bench_llm.time, "sleep", lambda seconds: None)
    bench_llm.STATS.reset()
    return bench_llm.create_llm()


def test_rate_limits_are_retried_and_usage_counted(monkeypatch):
    client = fake_client(monkeypatch, [rate_limit_error(429), rate_limit_error(503), "ok"])
    assert client.invoke("hi").content == "ok"
    stats = bench_llm.STATS
    assert (stats.calls, stats.input_tokens, stats.output_tokens) == (1, 7, 3)
    assert stats.wait_seconds > 0 and not stats.quota_exhausted


def test_endless_rate_limit_stops_the_run(monkeypatch):
    client = fake_client(monkeypatch, [rate_limit_error(429)] * bench_llm.MAX_ATTEMPTS)
    with pytest.raises(bench_llm.QuotaExhausted):
        client.invoke("hi")
    assert bench_llm.STATS.quota_exhausted


def test_other_http_errors_are_not_retried(monkeypatch):
    client = fake_client(monkeypatch, [rate_limit_error(400), "never reached"])
    with pytest.raises(httpx.HTTPStatusError):
        client.invoke("hi")


class FakeRunner:
    def __init__(self):
        self.asked = []

    def answer(self, system, question):
        self.asked.append(question)
        if "deferred" in question:
            raise TimeoutError("too slow")
        return {"answer": "FINAL ANSWER: $6.16", "chunks": []}


def test_runs_save_each_question_record_errors_and_resume(monkeypatch, tmp_path):
    monkeypatch.setattr(bench_run, "RAW_DIR", tmp_path)
    meta = {"files_sha256": {}, "llm": {}, "filing_text_sha256": "a", "large_rag_k": None}
    first = FakeRunner()
    bench_run.run_system(first, "closed_book", SMOKE[:1], "x", meta)
    second = FakeRunner()
    bench_run.run_system(second, "closed_book", SMOKE, "x", meta)

    records = bench_run.load(tmp_path / "x.jsonl")
    assert [r["id"] for r in records] == [901, 902, 903]
    assert len(second.asked) == 2  # question 901 was not asked again
    assert records[0]["status"] == "correct"
    assert records[2]["status"] == "wrong" and records[2]["error"].startswith("TimeoutError")
    with pytest.raises(SystemExit):
        bench_run.run_system(second, "closed_book", SMOKE, "x", {**meta, "filing_text_sha256": "b"})


def test_wilson_and_mcnemar_known_values():
    low, high = wilson(35, 50)
    assert (round(low, 3), round(high, 3)) == (0.562, 0.809)
    assert mcnemar_exact(6, 0) == pytest.approx(0.03125)
    assert mcnemar_exact(5, 0) == pytest.approx(0.0625)
    assert mcnemar_exact(0, 0) == 1.0


def test_summary_uses_majority_of_runs_and_blind_review():
    questions = [
        {"id": 1, "type": "numerical", "question": "q1", "reference_answer": "$5 million", "value": {"kind": "money", "value": 5e6}},
        {"id": 2, "type": "numerical", "question": "q2", "reference_answer": "$7 million", "value": {"kind": "money", "value": 7e6}},
    ]

    def records(*answers):
        return [
            {"id": i, "answer": f"FINAL ANSWER: {a}", "error": None, "input_tokens": 1, "output_tokens": 1,
             "retrieval_hit": None, "latency_seconds": 1.0, "llm_calls": 1}
            for i, a in enumerate(answers, 1)
        ]

    runs = {
        "finsight": {1: records("$5 million", "7"), 2: records("$5 million", "7"), 3: records("$9 million", "7")},
        "naive_rag": {1: records("$9 million", "$7 million")},
    }
    summary, pending = summarise(questions, runs, review={})
    assert summary["systems"]["finsight"]["correct"] == 1  # q1 right in 2 of 3, q2 unreviewed
    assert summary["pending_review"] == 1  # the same "7" three times is judged once

    summary, pending = summarise(questions, runs, review={key: "correct" for key in pending})
    assert summary["systems"]["finsight"]["correct"] == 2
    assert summary["finsight_vs"]["naive_rag"] == {"finsight_wins": 1, "finsight_losses": 0, "ties": 1, "mcnemar_p": 1.0}
