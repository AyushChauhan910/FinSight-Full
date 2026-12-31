"""Build the benchmark index from exactly one filing, and record what went into it.

    python -m benchmark.ingest

Reads benchmark/filing.txt (see extract.py). Running it again rebuilds the same
index: nothing is added twice.
"""
import hashlib
import json
import re
from collections import Counter

from benchmark.common import BENCHMARK_DIR, CONFIG, BenchmarkStore
from app.ingestion.document_processor import BOILERPLATE_PATTERNS, MAX_BOILERPLATE_CHARS, DocumentProcessor

FILING = CONFIG["filing"]


def main():
    text = (BENCHMARK_DIR / "filing.txt").read_text(encoding="utf-8")
    if not re.search(r"fiscal year ended\s+September\s+30,\s+2023", text):
        raise SystemExit("filing.txt is not the fiscal 2023 10-K.")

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
        "source": FILING["source"],
        "source_pdf_sha256": FILING["source_pdf_sha256"],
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
