"""Agent behaviour with a fake LLM and a fake index: no network, no API key."""
import asyncio

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.agents import nodes
from app.agents.graph import FinSightAgent
from app.ingestion import vector_store
from app.ingestion.vector_store import RetrievedChunk


class FakeLLM(BaseChatModel):
    replies: list
    prompts: list = []

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.prompts.append("\n".join(m.content for m in messages))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        message = AIMessage(
            content=reply,
            usage_metadata={"input_tokens": 7, "output_tokens": 3, "total_tokens": 10},
            response_metadata={"model_name": "fake"},
        )
        return ChatResult(generations=[ChatGeneration(message=message)])


class FakeIndex:
    def similarity_search(self, **kwargs):
        return [RetrievedChunk(chunk_id="c1", text="Widgets | $1,200", metadata={}, relevance_score=0)]


@pytest.fixture(autouse=True)
def fake_index(monkeypatch):
    monkeypatch.setattr(vector_store, "_shared_instance", FakeIndex())


def use_llm(monkeypatch, replies):
    llm = FakeLLM(replies=replies, prompts=[])
    monkeypatch.setattr(nodes, "_llm", llm)
    return llm


def ask():
    return asyncio.run(FinSightAgent().run("TEST", "What were widget sales?", include_report=False))


DRAFT = """FINAL ANSWER: Widget sales were $1,300 million.
<numerical_facts>[{"claim": "Widget sales were $1,300 million", "value": 1300}]</numerical_facts>"""
FIXED = """FINAL ANSWER: Widget sales were $1,200 million.
<numerical_facts>[{"claim": "Widget sales were $1,200 million", "value": 1200}]</numerical_facts>"""


def test_retry_gives_the_analyst_the_validator_findings(monkeypatch):
    rejected = '[{"claim_number": 1, "is_accurate": false, "discrepancy": "source says 1,200", "corrected_value": "$1,200"}]'
    accepted = '[{"claim_number": 1, "is_accurate": true}]'
    llm = use_llm(monkeypatch, ['["widget sales?"]', DRAFT, rejected, FIXED, accepted])

    result = ask()

    assert result.answer == "FINAL ANSWER: Widget sales were $1,200 million."
    assert result.iterations_used == 2
    second_analyst_prompt = llm.prompts[3]
    assert "fact-checker rejected" in second_analyst_prompt
    assert "source says 1,200" in second_analyst_prompt
    assert "Widget sales were $1,300 million." in second_analyst_prompt
    assert result.inconsistencies == []
    assert result.retrieved_chunk_ids == ["c1"]
    assert result.tokens_used == 50  # five calls of 10 tokens


def test_llm_errors_are_raised_not_returned_as_answers(monkeypatch):
    use_llm(monkeypatch, [RuntimeError("429 rate limit")])
    with pytest.raises(RuntimeError, match="429"):
        ask()


def test_validator_errors_are_raised(monkeypatch):
    use_llm(monkeypatch, ['["widget sales?"]', DRAFT, RuntimeError("timeout")])
    with pytest.raises(RuntimeError, match="timeout"):
        ask()


def test_retrieval_errors_are_raised(monkeypatch):
    def broken(self, **kwargs):
        raise RuntimeError("index missing")

    monkeypatch.setattr(FakeIndex, "similarity_search", broken)
    use_llm(monkeypatch, ['["widget sales?"]'])
    with pytest.raises(RuntimeError, match="index missing"):
        ask()
