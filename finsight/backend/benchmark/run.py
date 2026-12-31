"""Run the benchmark, saving after every question so an interrupted run can resume.

    python -m benchmark.run --smoke                     3 made-up questions, all systems
    python -m benchmark.run --freeze                    lock the scorer and questions
    python -m benchmark.run --system finsight --run 1   one system, one run
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from importlib.metadata import version

from benchmark.common import BACKEND_DIR, BENCHMARK_DIR, CONFIG, RAW_DIR, BenchmarkStore
from benchmark.llm import STATS, QuotaExhausted, create_llm
from benchmark.score import score
from benchmark.systems import SYSTEMS, Runner

FROZEN = BENCHMARK_DIR / "frozen.json"
FROZEN_FILES = ["score.py", "qa_v2.json", "systems.py", "llm.py", "config.json"]
PACKAGES = ["langchain-core", "langchain-mistralai", "langgraph", "chromadb", "sentence-transformers", "torch"]


def sha256(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_frozen():
    if not FROZEN.exists():
        raise SystemExit("Freeze the rules first: python -m benchmark.run --freeze")
    changed = [n for n, digest in json.loads(FROZEN.read_text()).items() if sha256(BENCHMARK_DIR / n) != digest]
    if changed:
        raise SystemExit(f"Changed since the freeze: {changed}. Results would not be comparable.")


def load(path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def large_k() -> int:
    """Average number of chunks FinSight's first run gave its analyst."""
    records = load(RAW_DIR / "finsight_run1.jsonl")
    with_chunks = [len(r["chunk_ids"]) for r in records if r["chunk_ids"]]
    if len(records) < 50 or not with_chunks:
        raise SystemExit("large_rag needs a complete finsight run 1 first.")
    return math.floor(sum(with_chunks) / len(with_chunks) + 0.5)


def git(*args) -> str:
    return subprocess.run(["git", *args], cwd=BACKEND_DIR, check=True, capture_output=True, text=True).stdout.strip()


def metadata(system: str, k: int | None) -> dict:
    return {
        "system": system,
        "git_commit": git("rev-parse", "HEAD"),
        "uncommitted_code": bool(git("status", "--porcelain", "--", "app", "benchmark/*.py", "benchmark/*.json")),
        "app_commit": CONFIG["original_commit"] if system == "finsight_original" else git("rev-parse", "HEAD"),
        "llm": CONFIG["llm"],
        "large_rag_k": k,
        "files_sha256": {n: sha256(BENCHMARK_DIR / n) for n in FROZEN_FILES},
        "filing_text_sha256": sha256(BENCHMARK_DIR / "filing.txt"),
        "packages": {p: version(p) for p in PACKAGES},
        "python": sys.version.split()[0],
        "started": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def answer_one(runner: Runner, system: str, question: dict) -> dict:
    STATS.reset()
    start = time.perf_counter()
    try:
        output = runner.answer(system, question["question"])
    except QuotaExhausted:
        raise
    except Exception as error:  # an error or timeout is recorded and counts as wrong
        output = {"answer": "", "chunks": [], "error": f"{type(error).__name__}: {error}"}
    if STATS.quota_exhausted:  # the original version swallows errors, so check here too
        raise QuotaExhausted("rate limit reached")
    elapsed = time.perf_counter() - start - STATS.wait_seconds

    chunks = output.pop("chunks")
    status, reason = score(question, output["answer"], output.get("error"))
    texts = [c.text for c in chunks]
    return {
        "id": question["id"],
        "system": system,
        "question": question["question"],
        "error": None,
        **output,
        "chunk_ids": [c.chunk_id for c in chunks],
        "retrieval_hit": all(any(quote in t for t in texts) for quote in question["evidence"]) if texts else None,
        "status": status,
        "reason": reason,
        "latency_seconds": round(elapsed, 2),
        "wait_seconds": round(STATS.wait_seconds, 2),
        "llm_calls": STATS.calls,
        "input_tokens": STATS.input_tokens,
        "output_tokens": STATS.output_tokens,
        "llm_errors": list(STATS.errors),
    }


def run_system(runner: Runner, system: str, questions: list[dict], name: str, meta: dict):
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    out, meta_path = RAW_DIR / f"{name}.jsonl", RAW_DIR / f"{name}.meta.json"
    if meta_path.exists():
        earlier = json.loads(meta_path.read_text())
        for key in ("files_sha256", "llm", "filing_text_sha256", "large_rag_k"):
            if earlier[key] != meta[key]:
                raise SystemExit(f"{name}: {key} differs from when this run started. Not resuming.")
        meta = earlier
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")

    done = {record["id"] for record in load(out)}
    for question in questions:
        if question["id"] in done:
            continue
        record = answer_one(runner, system, question)
        with out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        # no scores in the log: nothing should be tuned while a run is going
        print(f"{name} q{question['id']}: {record['llm_calls']} calls, {record['latency_seconds']}s", flush=True)


def run_original(args: list[str]):
    """Check out the original app into a temporary folder and run this command against it."""
    folder = tempfile.mkdtemp(prefix="finsight-original-")
    git("worktree", "add", "--detach", folder, CONFIG["original_commit"])
    try:
        env = {**os.environ, "APP_PATH": os.path.join(folder, "finsight", "backend")}
        code = subprocess.run([sys.executable, "-m", "benchmark.run", *args], cwd=BACKEND_DIR, env=env).returncode
    finally:
        git("worktree", "remove", "--force", folder)
        shutil.rmtree(folder, ignore_errors=True)
    if code:
        raise SystemExit(code)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--system", choices=SYSTEMS)
    parser.add_argument("--run", type=int, default=1)
    args = parser.parse_args()

    if args.freeze:
        FROZEN.write_text(json.dumps({n: sha256(BENCHMARK_DIR / n) for n in FROZEN_FILES}, indent=2) + "\n")
        print(f"Frozen: {', '.join(FROZEN_FILES)}")
        return

    original = bool(os.environ.get("APP_PATH"))
    if args.system == "finsight_original" and not original:
        return run_original(sys.argv[1:])

    if args.smoke:
        questions = json.loads((BENCHMARK_DIR / "smoke_questions.json").read_text(encoding="utf-8"))
        systems = [args.system] if args.system else [s for s in SYSTEMS if s != "finsight_original"]
    else:
        if not args.system:
            parser.error("--system is required without --smoke")
        check_frozen()
        questions = json.loads((BENCHMARK_DIR / "qa_v2.json").read_text(encoding="utf-8"))
        systems = [args.system]

    llm = create_llm()
    store = BenchmarkStore()
    for system in systems:
        k = None
        if system == "large_rag":
            k = 16 if args.smoke else large_k()  # smoke only checks that it runs
        name = f"smoke_{system}" if args.smoke else f"{system}_run{args.run}"
        try:
            run_system(Runner(llm, store, k), system, questions, name, metadata(system, k))
        except QuotaExhausted as error:
            raise SystemExit(f"Stopped: {error}. Run the same command later to resume.")

    if args.smoke and not args.system:
        run_original(["--smoke", "--system", "finsight_original"])


if __name__ == "__main__":
    main()
