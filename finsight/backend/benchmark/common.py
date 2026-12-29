"""Settings and the benchmark's own index, kept apart from the app's collections."""
import json
import os
from pathlib import Path

BENCHMARK_DIR = Path(__file__).parent
BACKEND_DIR = BENCHMARK_DIR.parent

# plain HTTP download for the embedding model, and no usage pings
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")

from app.ingestion.vector_store import VectorStoreManager  # noqa: E402

CONFIG = json.loads((BENCHMARK_DIR / "config.json").read_text())


class BenchmarkStore(VectorStoreManager):
    def __init__(self):
        super().__init__(persist_dir=BACKEND_DIR / CONFIG["index_dir"])

    def _collection_name(self, ticker: str) -> str:
        return CONFIG["collection"]
