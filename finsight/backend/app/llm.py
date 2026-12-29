"""One place that picks the LLM provider and model.

Set LLM_PROVIDER ("mistral" or "groq") and optionally LLM_MODEL in the environment.
The API key is read by the client library from MISTRAL_API_KEY or GROQ_API_KEY.
"""
import os

from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODELS = {
    "mistral": "mistral-small-2603",
    "groq": "openai/gpt-oss-120b",
}

PROVIDER = os.getenv("LLM_PROVIDER", "mistral").lower()
if PROVIDER not in DEFAULT_MODELS:
    raise ValueError(f"LLM_PROVIDER must be one of {sorted(DEFAULT_MODELS)}, got {PROVIDER!r}")

MODEL = os.getenv("LLM_MODEL") or DEFAULT_MODELS[PROVIDER]
TEMPERATURE = 0
MAX_TOKENS = 4096


def create_llm(**kwargs):
    settings = {
        "model": MODEL,
        "temperature": TEMPERATURE,
        "max_tokens": MAX_TOKENS,
        "max_retries": 3,
        "timeout": 120,
        **kwargs,
    }
    if PROVIDER == "mistral":
        from langchain_mistralai import ChatMistralAI

        return ChatMistralAI(**settings)

    from langchain_groq import ChatGroq

    return ChatGroq(**settings)


def message_text(message) -> str:
    """Return the reply text. Reasoning models may return a list of content blocks."""
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(
        block.get("text", "") if isinstance(block, dict) else str(block)
        for block in content
        if not isinstance(block, dict) or block.get("type") == "text"
    )
