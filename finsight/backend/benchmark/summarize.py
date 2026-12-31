"""Rebuild summary.json, results.md and the review sheet from the raw files. No LLM calls.

    python -m benchmark.summarize

Answers the rules cannot judge are listed in results/review_queue.md without the
system's name. Add your verdicts to results/review.json as {"key": "correct"} or
{"key": "wrong"} and run this again.
"""
import hashlib
import json
import math
import statistics
from collections import defaultdict

from benchmark.common import BENCHMARK_DIR, CONFIG, RAW_DIR
from benchmark.score import final_answer, score
from benchmark.systems import SYSTEMS

RESULTS_DIR = BENCHMARK_DIR / "results"


def wilson(correct: int, total: int, z: float = 1.959964) -> tuple[float, float]:
    """95% Wilson score interval for a proportion."""
    p = correct / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return centre - half, centre + half


def mcnemar_exact(wins: int, losses: int) -> float:
    """Two-sided exact McNemar p-value from the discordant pairs."""
    n = wins + losses
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(wins, losses) + 1)) / 2**n
    return min(1.0, 2 * tail)


def review_key(record: dict) -> str:
    """Identical answers to a question share a key, so each is judged once and blind."""
    shown = final_answer(record["answer"]) or record["answer"]
    return hashlib.sha256(f"{record['id']}|{' '.join(shown.split())}".encode()).hexdigest()[:10]


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def summarise(questions: list[dict], runs: dict[str, dict[int, list[dict]]], review: dict[str, str]):
    """runs is {system: {run number: records}}. Returns (summary, pending review items)."""
    by_id = {q["id"]: q for q in questions}
    pending: dict[str, dict] = {}
    correct: dict[str, dict[int, dict[int, bool]]] = defaultdict(dict)  # system, run, id
    for system, numbered in runs.items():
        for number, records in numbered.items():
            verdicts = {}
            for record in records:
                status, _ = score(by_id[record["id"]], record["answer"], record["error"])
                if status == "needs_review":
                    status = review.get(review_key(record), "needs_review")
                    if status == "needs_review":
                        pending[review_key(record)] = record
                verdicts[record["id"]] = status == "correct"
            correct[system][number] = verdicts

    summary = {"questions": len(questions), "pending_review": len(pending), "systems": {}}
    majority: dict[str, dict[int, bool]] = {}
    for system, numbered in runs.items():
        complete = [n for n, records in numbered.items() if len(records) == len(questions)]
        records = [r for n in complete for r in numbered[n]]
        entry = {"complete_runs": len(complete), "runs": {str(n): sum(correct[system][n].values()) for n in sorted(complete)}}
        if complete:
            # a question counts if it was right in most runs (2 of 3)
            majority[system] = {i: sum(correct[system][n][i] for n in complete) * 2 > len(complete) for i in by_id}
            total = sum(majority[system].values())
            low, high = wilson(total, len(questions))
            price = CONFIG["llm"]["list_price_usd_per_million"]
            tokens_in = sum(r["input_tokens"] for r in records)
            tokens_out = sum(r["output_tokens"] for r in records)
            hits = [r["retrieval_hit"] for r in records if r["retrieval_hit"] is not None]
            entry.update(
                correct=total,
                wilson_95=[round(low, 3), round(high, 3)],
                by_type={
                    kind: f"{sum(majority[system][q['id']] for q in questions if q['type'] == kind)}/"
                    f"{sum(q['type'] == kind for q in questions)}"
                    for kind in sorted({q["type"] for q in questions})
                },
                errors=sum(bool(r["error"]) for r in records),
                retrieval_hit_rate=round(sum(hits) / len(hits), 3) if hits else None,
                latency_median_s=round(statistics.median(r["latency_seconds"] for r in records), 2),
                latency_p95_s=round(percentile([r["latency_seconds"] for r in records], 0.95), 2),
                llm_calls=sum(r["llm_calls"] for r in records),
                input_tokens=tokens_in,
                output_tokens=tokens_out,
                list_price_usd=round((tokens_in * price["input"] + tokens_out * price["output"]) / 1e6, 3),
            )
        summary["systems"][system] = entry

    comparisons = {}
    for other in [s for s in majority if s != "finsight" and "finsight" in majority]:
        ours, theirs = majority["finsight"], majority[other]
        if other == "finsight_original":  # one run, so compare it with our first run only
            if 1 not in correct["finsight"]:
                continue
            ours = correct["finsight"][1]
        wins = sum(ours[i] and not theirs[i] for i in by_id)
        losses = sum(theirs[i] and not ours[i] for i in by_id)
        comparisons[other] = {
            "finsight_wins": wins,
            "finsight_losses": losses,
            "ties": len(by_id) - wins - losses,
            "mcnemar_p": round(mcnemar_exact(wins, losses), 4),
        }
    summary["finsight_vs"] = comparisons
    return summary, pending


def markdown(summary: dict) -> str:
    n = summary["questions"]
    lines = ["# Benchmark results", ""]
    if summary["pending_review"]:
        lines += [f"**Provisional:** {summary['pending_review']} answers await human review and are counted as not correct.", ""]
    lines += [
        f"Model: `{CONFIG['llm']['model']}`. {n} questions on Apple's fiscal 2023 10-K.",
        "A question counts as correct if most of a system's runs got it right.",
        "",
        "| System | Correct | 95% Wilson | Every run | Errors | Retrieval hit | Median / p95 s | LLM calls | Tokens in / out | List price |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, e in summary["systems"].items():
        if "correct" not in e:
            lines.append(f"| {name} | not run | | | | | | | | |")
            continue
        hit = "-" if e["retrieval_hit_rate"] is None else f"{e['retrieval_hit_rate']:.0%}"
        lines.append(
            f"| {name} | {e['correct']}/{n} | {e['wilson_95'][0]:.0%} to {e['wilson_95'][1]:.0%} | "
            f"{', '.join(str(v) for v in e['runs'].values())} | {e['errors']} | {hit} | "
            f"{e['latency_median_s']} / {e['latency_p95_s']} | {e['llm_calls']} | "
            f"{e['input_tokens']:,} / {e['output_tokens']:,} | ${e['list_price_usd']} |"
        )
    lines += ["", "## FinSight against each other system", "",
              "| Other system | Wins | Losses | Ties | Exact McNemar p |", "|---|---|---|---|---|"]
    for name, c in summary["finsight_vs"].items():
        lines.append(f"| {name} | {c['finsight_wins']} | {c['finsight_losses']} | {c['ties']} | {c['mcnemar_p']} |")
    lines += ["", "## By question type", "", "| System | Type | Correct |", "|---|---|---|"]
    for name, e in summary["systems"].items():
        lines += [f"| {name} | {kind} | {value} |" for kind, value in e.get("by_type", {}).items()]
    lines += [
        "", "## Method and limits", "",
        "- Scored by fixed rules on the `FINAL ANSWER:` line; no model judges. See `score.py`.",
        "- One company, one filing, 50 questions written by the project's author, and corrected after an audit.",
        "- The model may already know Apple's published figures; compare with `closed_book`.",
        "- The index was built from a browser-printed PDF of the filing, not the original HTML.",
        "- FinSight was fixed after reading the code and the 50 questions, before any scored run.",
        "- List price is what the tokens would cost on a paid plan; the runs used a free plan.",
    ]
    return "\n".join(lines) + "\n"


def review_sheet(questions: list[dict], pending: dict[str, dict]) -> str:
    by_id = {q["id"]: q for q in questions}
    lines = ["# Answers for human review", "",
             "System names are hidden. Add each verdict to `review.json` as \"correct\" or \"wrong\".", ""]
    for key in sorted(pending):
        record = pending[key]
        question = by_id[record["id"]]
        shown = final_answer(record["answer"]) or record["answer"]
        lines += [f"## {key}", f"Question {question['id']}: {question['question']}", "",
                  f"Reference answer: {question['reference_answer']}", "", "Answer:", "",
                  "> " + shown.strip().replace("\n", "\n> "), ""]
    return "\n".join(lines) + "\n"


def main():
    questions = json.loads((BENCHMARK_DIR / "qa_v2.json").read_text(encoding="utf-8"))
    runs: dict[str, dict[int, list[dict]]] = {}
    for system in SYSTEMS:
        for path in sorted(RAW_DIR.glob(f"{system}_run*.jsonl")):
            number = int(path.stem.rsplit("run", 1)[1])
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
            runs.setdefault(system, {})[number] = records
    if not runs:
        raise SystemExit("No raw results yet.")
    review_path = RESULTS_DIR / "review.json"
    review = json.loads(review_path.read_text()) if review_path.exists() else {}

    summary, pending = summarise(questions, runs, review)
    (RESULTS_DIR / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (RESULTS_DIR / "results.md").write_text(markdown(summary), encoding="utf-8")
    (RESULTS_DIR / "review_queue.md").write_text(review_sheet(questions, pending), encoding="utf-8")
    print(markdown(summary))


if __name__ == "__main__":
    main()
