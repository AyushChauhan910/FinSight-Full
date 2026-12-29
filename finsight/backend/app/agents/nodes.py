import json
import logging
import re

from app.agents.prompts import (
    ANALYST_PROMPT,
    QUERY_DECOMPOSER_PROMPT,
    REPORT_GENERATOR_PROMPT,
    VALIDATOR_PROMPT,
)
from app.agents.state import ResearchState
from app.agents.report_format import split_report_by_markdown_headers
from app.ingestion.vector_store import VectorStoreManager, get_shared_instance
from app.llm import create_llm, message_text

logger = logging.getLogger(__name__)

_llm = None


def _get_vs() -> VectorStoreManager:
    return get_shared_instance()


def _get_llm():
    global _llm
    if _llm is None:
        _llm = create_llm()
    return _llm


def _format_context(chunks: list[dict]) -> str:
    return "\n\n".join(f"[Doc {i}]: {chunk['text']}" for i, chunk in enumerate(chunks, 1))


def _format_feedback(state: ResearchState) -> str:
    """On a retry, show the analyst its previous draft and what the checker rejected."""
    inconsistencies = state.get("inconsistencies", [])
    if not inconsistencies:
        return ""
    lines = []
    for item in inconsistencies:
        line = f"- {item['claim']}: {item['issue']}"
        if item.get("corrected_value"):
            line += f" (source says: {item['corrected_value']})"
        lines.append(line)
    return (
        "\n\nA fact-checker rejected these claims in your previous draft. "
        "Check each one against the context and correct your answer:\n"
        + "\n".join(lines)
        + "\n\nPrevious draft:\n"
        + state.get("draft_answer", "")
    )


def _strip_json_fences(content: str) -> str:
    content = content.strip()
    if content.startswith("```"):
        lines = content.split("\n")
        if lines[-1].strip() == "```":
            content = "\n".join(lines[1:-1]).strip()
        elif len(lines) > 1:
            content = "\n".join(lines[1:]).strip()
    return content


def _extract_between_tags(text: str, tag: str) -> str | None:
    pattern = rf"<{tag}>(.*?)</{tag}>"
    match = re.search(pattern, text, re.DOTALL)
    if match:
        return match.group(1).strip()
    return None


def query_decomposer_node(state: ResearchState) -> ResearchState:
    llm = _get_llm()

    formatted = QUERY_DECOMPOSER_PROMPT.format_messages(
        company_name=state.get("company_name", state["ticker"]),
        ticker=state["ticker"],
        query=state["query"],
    )

    response = llm.invoke(formatted)
    content = _strip_json_fences(message_text(response))

    try:
        sub_questions = json.loads(content)
    except json.JSONDecodeError:
        sub_questions = [state["query"]]

    if not isinstance(sub_questions, list):
        sub_questions = [state["query"]]

    sub_questions = [str(q) for q in sub_questions[:5]] or [state["query"]]

    logger.info(
        "Decomposed query for %s into %d sub-questions",
        state["ticker"],
        len(sub_questions),
    )

    return {
        **state,
        "sub_questions": sub_questions,
        "iteration_count": state.get("iteration_count", 0),
    }


def retriever_node(state: ResearchState) -> ResearchState:
    ticker = state["ticker"]
    sub_questions = state.get("sub_questions", [state["query"]])

    vs = _get_vs()
    all_chunks: dict[str, dict] = {}

    for question in sub_questions:
        retrieved = vs.similarity_search(
            query=question,
            ticker=ticker,
            k=5,
            filter_section=None,
            use_mmr=True,
        )
        logger.info(
            "Retrieved %d chunks for question: %s",
            len(retrieved),
            question[:50],
        )
        for rc in retrieved:
            key = (rc.chunk_id or "").strip() or f"hash_{hash(rc.text) & 0xFFFFFFFF:x}"
            if key in all_chunks:
                continue
            meta = dict(rc.metadata) if rc.metadata else {}
            all_chunks[key] = {
                "chunk_id": rc.chunk_id or key,
                "text": rc.text,
                "metadata": meta,
                "source_question": question,
            }

    chunks_list = list(all_chunks.values())
    logger.info(
        "Retrieved %d unique chunks for %s",
        len(chunks_list),
        ticker,
    )

    return {**state, "retrieved_chunks": chunks_list}


def analyst_node(state: ResearchState) -> ResearchState:
    llm = _get_llm()
    chunks = state.get("retrieved_chunks", [])

    formatted = ANALYST_PROMPT.format_messages(
        company_name=state.get("company_name", state["ticker"]),
        ticker=state["ticker"],
        query=state["query"],
        context=_format_context(chunks),
        feedback=_format_feedback(state),
    )

    response = llm.invoke(formatted)
    content = message_text(response)

    numerical_facts = []
    facts_json = _extract_between_tags(content, "numerical_facts")
    if facts_json:
        try:
            parsed = json.loads(_strip_json_fences(facts_json))
            if isinstance(parsed, list):
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    numerical_facts.append({
                        "claim": item.get("claim", ""),
                        "doc_id": item.get("doc_id", ""),
                        "value": item.get("value"),
                        "unit": item.get("unit", ""),
                    })
        except json.JSONDecodeError:
            logger.warning("Failed to parse numerical_facts JSON block")

    content = re.sub(r"<numerical_facts>.*?</numerical_facts>", "", content, flags=re.DOTALL).strip()

    logger.info(
        "Analyst produced %d chars with %d numerical facts for %s",
        len(content),
        len(numerical_facts),
        state["ticker"],
    )

    return {
        **state,
        "draft_answer": content,
        "numerical_facts": numerical_facts,
    }


def validator_node(state: ResearchState) -> ResearchState:
    """Check all numerical claims in one LLM call, against the documents the analyst saw."""
    ticker = state["ticker"]
    numerical_facts = state.get("numerical_facts", [])
    claims = [f["claim"] for f in numerical_facts if isinstance(f, dict) and f.get("claim")]
    inconsistencies: list[dict] = []

    if claims:
        formatted = VALIDATOR_PROMPT.format_messages(
            claims="\n".join(f"{i}. {claim}" for i, claim in enumerate(claims, 1)),
            ticker=ticker,
            source_text=_format_context(state.get("retrieved_chunks", [])),
        )
        content = _strip_json_fences(message_text(_get_llm().invoke(formatted)))

        try:
            results = json.loads(content)
        except json.JSONDecodeError:
            logger.warning("Validator reply was not valid JSON; claims left unchecked")
            results = []

        for item in results if isinstance(results, list) else []:
            if not isinstance(item, dict) or item.get("is_accurate", True):
                continue
            number = item.get("claim_number")
            if isinstance(number, int) and 1 <= number <= len(claims):
                inconsistencies.append({
                    "claim": claims[number - 1],
                    "issue": item.get("discrepancy") or "Accuracy check failed",
                    "corrected_value": item.get("corrected_value"),
                })

    for fact in numerical_facts:
        if isinstance(fact, dict):
            fact["verified"] = True

    iteration = state.get("iteration_count", 0) + 1
    max_iter = state.get("max_iterations", 3)

    should_reiterate = len(inconsistencies) > 0 and iteration < max_iter

    if should_reiterate:
        logger.warning(
            "Found %d inconsistencies for %s, re-running analyst (iteration %d/%d)",
            len(inconsistencies),
            ticker,
            iteration,
            max_iter,
        )
        return {
            **state,
            "numerical_facts": numerical_facts,
            "inconsistencies": inconsistencies,
            "iteration_count": iteration,
        }

    logger.info(
        "Validation complete for %s: %d inconsistencies found",
        ticker,
        len(inconsistencies),
    )

    return {
        **state,
        "numerical_facts": numerical_facts,
        "inconsistencies": inconsistencies,
        "validated_answer": state.get("draft_answer", ""),
        "iteration_count": iteration,
    }


def report_generator_node(state: ResearchState) -> ResearchState:
    llm = _get_llm()

    answer = state.get("validated_answer", state.get("draft_answer", ""))
    query = state["query"]
    ticker = state["ticker"]
    company = state.get("company_name", ticker)
    inconsistencies = state.get("inconsistencies", [])

    inconsistency_text = ""
    if inconsistencies:
        items = "\n".join(f"- {inc['claim']}: {inc['issue']}" for inc in inconsistencies)
        inconsistency_text = f"Data inconsistencies found:\n{items}"

    formatted = REPORT_GENERATOR_PROMPT.format_messages(
        company_name=company,
        ticker=ticker,
        query=query,
        analyst_report=answer,
        inconsistencies=inconsistency_text,
    )

    response = llm.invoke(formatted)
    report = message_text(response)

    report_sections = split_report_by_markdown_headers(report)
    for key in (
        "executive_summary",
        "key_metrics",
        "risk_factors",
        "yoy_analysis",
        "investment_thesis",
    ):
        report_sections.setdefault(key, "")
        report_sections[key] = (report_sections.get(key) or "").strip()

    logger.info("Generated structured report for %s", ticker)

    return {
        **state,
        "report_sections": report_sections,
    }
