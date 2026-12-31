"""The systems being compared. Every one uses the same model, index and answer format."""
import asyncio

from langchain_core.messages import HumanMessage, SystemMessage

# Same wording as app.agents.prompts.ANSWER_FORMAT (a test checks this). It is repeated
# here because the original version of the app does not have it.
ANSWER_FORMAT = (
    "Include one line that starts with 'FINAL ANSWER:' and directly answers the question "
    "in one sentence. State every number with its unit (for example $12.4 billion, "
    "$12,400 million, 7.5%, $1.20 per share). For a change, state the direction "
    "(increased or decreased) and the size."
)

CLOSED_BOOK_PROMPT = (
    "You are a careful financial analyst. Answer the question about Apple Inc. from your own "
    "knowledge of its Form 10-K. Questions refer to fiscal year 2023 unless they say "
    "otherwise. Give exact figures where you know them.\n\n" + ANSWER_FORMAT
)

RAG_PROMPT = (
    "You are a careful financial analyst. Answer the question about Apple Inc. using only the "
    "SEC filing excerpts provided. Use exact figures from the excerpts, check which year and "
    "which segment each figure belongs to, and calculate differences or percentages when "
    "asked. If the excerpts do not contain the answer, say so.\n\n" + ANSWER_FORMAT
)

SYSTEMS = ["finsight", "closed_book", "naive_rag", "large_rag", "finsight_original"]
NAIVE_K = 5


def _context(chunks) -> str:
    return "\n\n".join(f"[Doc {i}]: {chunk.text}" for i, chunk in enumerate(chunks, 1))


class Runner:
    def __init__(self, llm, store, large_k: int | None = None):
        from app.agents import nodes
        from app.ingestion import vector_store

        nodes._llm = llm
        vector_store._shared_instance = store
        self.llm, self.store, self.large_k = llm, store, large_k

    def answer(self, system: str, question: str) -> dict:
        """Return the answer, the chunks the answering model saw, and any extra trace."""
        self.store.searches.clear()
        if system == "closed_book":
            return {"answer": self._ask(CLOSED_BOOK_PROMPT, question), "chunks": []}
        if system in ("naive_rag", "large_rag"):
            k = NAIVE_K if system == "naive_rag" else self.large_k
            chunks = self.store.similarity_search(question, "AAPL", k=k, use_mmr=False)
            human = f"Excerpts:\n{_context(chunks)}\n\nQuestion: {question}"
            return {"answer": self._ask(RAG_PROMPT, human), "chunks": chunks}
        if system == "finsight":
            return self._finsight(question, include_report=False)
        if system == "finsight_original":
            return self._finsight(f"{question}\n\n{ANSWER_FORMAT}")
        raise ValueError(f"unknown system {system!r}")

    def _ask(self, system_prompt: str, human: str) -> str:
        reply = self.llm.invoke([SystemMessage(content=system_prompt), HumanMessage(content=human)])
        content = reply.content
        if isinstance(content, str):
            return content
        return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")

    def _finsight(self, query: str, **options) -> dict:
        from app.agents.graph import FinSightAgent

        result = asyncio.run(FinSightAgent().run("AAPL", query, **options))
        # the retriever node is the only caller that uses MMR
        chunks = {c.chunk_id: c for used_mmr, found in self.store.searches if used_mmr for c in found}
        output = {"answer": result.answer, "chunks": list(chunks.values()), "iterations": result.iterations_used}
        if hasattr(result, "inconsistencies"):
            output["inconsistencies"] = result.inconsistencies
        # the original version returns its errors as the answer
        if result.iterations_used == 0 and "during analysis:" in result.answer[:200]:
            output["error"] = result.answer.split("\n")[0]
        return output
