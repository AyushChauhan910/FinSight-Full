"""Settings and the benchmark's own index, kept apart from the app's collections."""
import json
import os
import sys
from pathlib import Path

BENCHMARK_DIR = Path(__file__).parent
BACKEND_DIR = BENCHMARK_DIR.parent
RAW_DIR = BENCHMARK_DIR / "results" / "raw"
CONFIG = json.loads((BENCHMARK_DIR / "config.json").read_text())

# APP_PATH points at another copy of the app (the original version) to benchmark it
if os.environ.get("APP_PATH"):
    sys.path.insert(0, os.environ["APP_PATH"])

# the app reads this when imported, so the benchmark never opens the app's own index
os.environ["CHROMA_PERSIST_DIR"] = str(BACKEND_DIR / CONFIG["index_dir"])
# plain HTTP download for the embedding model, and no usage pings
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")

from app.ingestion.vector_store import VectorStoreManager  # noqa: E402


class BenchmarkStore(VectorStoreManager):
    """The benchmark collection. It remembers what each search returned."""

    def __init__(self):
        super().__init__()
        self.searches: list[tuple[bool, list]] = []  # (used MMR, chunks)

    def _collection_name(self, ticker: str) -> str:
        return CONFIG["collection"]

    def similarity_search(self, query, ticker, k=8, filter_section=None, use_mmr=False):
        chunks = super().similarity_search(query, ticker, k, filter_section, use_mmr)
        self.searches.append((use_mmr, chunks))
        return chunks
