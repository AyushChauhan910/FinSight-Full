"""The one LLM client every system uses. It counts calls and tokens and waits out rate limits."""
import time

import httpx
from langchain_mistralai import ChatMistralAI

from benchmark.common import CONFIG

RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 8


class QuotaExhausted(Exception):
    """Still rate limited after every retry. The run stops and can be resumed later."""


class Stats:
    def __init__(self):
        self.last_call = 0.0
        self.reset()

    def reset(self):
        self.calls = self.input_tokens = self.output_tokens = 0
        self.wait_seconds = 0.0
        self.quota_exhausted = False
        self.errors: list[str] = []


STATS = Stats()


def _wait(seconds: float):
    if seconds > 0:
        time.sleep(seconds)
        STATS.wait_seconds += seconds


class MeteredMistral(ChatMistralAI):
    def _generate(self, *args, **kwargs):
        for attempt in range(1, MAX_ATTEMPTS + 1):
            gap = CONFIG["llm"]["min_seconds_between_calls"]
            _wait(STATS.last_call + gap - time.monotonic())
            STATS.last_call = time.monotonic()
            try:
                result = super()._generate(*args, **kwargs)
                break
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                if status not in RETRY_STATUS or attempt == MAX_ATTEMPTS:
                    STATS.quota_exhausted = STATS.quota_exhausted or status == 429
                    STATS.errors.append(f"HTTP {status}")
                    if status == 429:
                        raise QuotaExhausted("still rate limited after retries") from error
                    raise
                _wait(min(60, 2**attempt))
            except Exception as error:
                STATS.errors.append(f"{type(error).__name__}: {error}")
                raise
        usage = result.generations[0].message.usage_metadata or {}
        STATS.calls += 1
        STATS.input_tokens += usage.get("input_tokens", 0)
        STATS.output_tokens += usage.get("output_tokens", 0)
        return result


def create_llm() -> MeteredMistral:
    settings = CONFIG["llm"]
    if settings["provider"] != "mistral":
        raise ValueError("The benchmark only supports the mistral provider.")
    return MeteredMistral(
        model=settings["model"],
        temperature=settings["temperature"],
        max_tokens=settings["max_tokens"],
        timeout=settings["timeout_seconds"],
        max_retries=3,  # connection errors; HTTP errors are retried above
    )
