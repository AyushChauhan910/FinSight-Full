"""Build the benchmark index from exactly one filing, and record what went into it.

    python -m benchmark.ingest

Uses the local copy of the filing if present. Otherwise downloads it, which needs
SEC_USER_AGENT set to a name and contact address, as SEC requires.
Running it again rebuilds the same index: nothing is added twice.
"""
import hashlib
import json
import os
import re
from collections import Counter

import httpx

from benchmark.common import BACKEND_DIR, BENCHMARK_DIR, CONFIG, BenchmarkStore
from app.ingestion.document_processor import BOILERPLATE_PATTERNS, MAX_BOILERPLATE_CHARS, DocumentProcessor
from app.ingestion.sec_fetcher import html_to_text

FILING = CONFIG["filing"]


def load_filing() -> bytes:
    path = BACKEND_DIR / FILING["local_path"]
    if not path.exists():
        agent = os.environ.get("SEC_USER_AGENT")
        if not agent:
            raise SystemExit(f"{path} is missing. Set SEC_USER_AGENT to download it.")
        response = httpx.get(FILING["url"], headers={"User-Agent": agent}, timeout=120)
        response.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(response.content)
    return path.read_bytes()


def main():
    raw = load_filing()
    text = html_to_text(raw.decode("utf-8"))
    if not re.search(r"fiscal year ended\s+September\s+30,\s+2023", text):
        raise SystemExit("This is not the fiscal 2023 10-K (an SEC error page?). Delete the file and retry.")

    path = BACKEND_DIR / FILING["local_path"]
    path.with_suffix(".txt").write_text(text, encoding="utf-8")

    processor = DocumentProcessor(CONFIG["chunk_size"], CONFIG["chunk_overlap"])
    chunks = processor.chunk_document(text, FILING["ticker"], FILING["form_type"], FILING["filing_date"])

    store = BenchmarkStore()
    store.delete_filing(FILING["ticker"], FILING["form_type"], FILING["filing_date"])
    store.upsert_chunks(chunks)
    stored = store.get_collection_stats(FILING["ticker"])["document_count"]
    if stored != len(chunks):
        raise SystemExit(f"Index holds {stored} chunks but {len(chunks)} were made.")

    tables = [block for block in text.split("\n\n") if " | " in block]
    dropped = [
        line for line in text.split("\n")
        if len(line) <= MAX_BOILERPLATE_CHARS and any(p.search(line) for p in BOILERPLATE_PATTERNS)
    ]
    manifest = {
        "accession_number": FILING["accession_number"],
        "source_url": FILING["url"],
        "html_sha256": hashlib.sha256(raw).hexdigest(),
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "chunk_count": len(chunks),
        "chunk_ids_sha256": hashlib.sha256("".join(c.chunk_id for c in chunks).encode()).hexdigest(),
        "chunks_per_section": dict(Counter(c.metadata.section for c in chunks)),
        "embedding_model": CONFIG["embedding_model"],
        "chunk_size": CONFIG["chunk_size"],
        "chunk_overlap": CONFIG["chunk_overlap"],
        "table_blocks": len(tables),
        "table_blocks_longer_than_a_chunk": sum(len(t) > CONFIG["chunk_size"] for t in tables),
        "boilerplate_lines_dropped": dict(Counter(dropped)),
    }
    (BENCHMARK_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
