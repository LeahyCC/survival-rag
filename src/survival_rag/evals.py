"""Run the test set in evals/questions.toml and print a score.

Every run is saved to data/evals/, and the summary compares with the previous run,
so each change to chunking, models or search shows up as a number going up or down.
"""

import json
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime

from survival_rag import ask, config
from survival_rag.scoring import first_hit_rank, is_refusal, missing_facts
from survival_rag.store import Index

CASES_FILE = config.ROOT / "evals" / "questions.toml"
RESULTS_DIR = config.ROOT / "data" / "evals"


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    expect: list[str]
    must_contain: list[list[str]] = field(default_factory=list)
    refuse: bool = False
    level: str = "basic"  # "basic", "hard" or "library", scored separately in the summary


@dataclass
class Result:
    id: str
    rank: int | None  # where the first expected page came back, None = missed
    passed: bool | None = None  # None when answers were not run
    missing: list[str] = field(default_factory=list)
    answer: str = ""
    retrieved: list[str] = field(default_factory=list)


def load_cases() -> list[Case]:
    data = tomllib.loads(CASES_FILE.read_text(encoding="utf-8"))
    return [Case(**case) for case in data["case"]]


def run(search_only: bool, only: str | None) -> None:
    cases = [c for c in load_cases() if only is None or c.id == only]
    if not cases:
        raise SystemExit(f"No case with id {only!r}")
    index = Index()
    results: list[Result] = []
    started = time.monotonic()

    print(f"{'search':>7}  {'answer':>6}  case")
    for case in cases:
        hits = ask.retrieve(index, case.question)
        result = Result(
            id=case.id,
            rank=first_hit_rank(hits, case.expect) if case.expect else None,
            retrieved=[f"{h.chunk.source_file}:{h.chunk.page}" for h in hits],
        )
        if not search_only:
            result.answer = "".join(ask.answer(case.question, hits))
            if case.refuse:
                result.passed = is_refusal(result.answer)
                result.missing = [] if result.passed else ["says the sources don't cover it"]
            else:
                result.missing = missing_facts(result.answer, case.must_contain)
                result.passed = not result.missing
        results.append(result)
        _print_row(case, result)

    summary = _summary(cases, results, search_only)
    previous = _latest_saved()
    _save(summary, results, time.monotonic() - started)
    _print_summary(summary, previous)


def _print_row(case: Case, result: Result) -> None:
    search = "-" if not case.expect else ("miss" if result.rank is None else f"#{result.rank}")
    answer = "" if result.passed is None else ("pass" if result.passed else "FAIL")
    note = f"   missing: {', '.join(result.missing)}" if result.missing else ""
    print(f"{search:>7}  {answer:>6}  {case.id}{note}", flush=True)


def _summary(cases: list[Case], results: list[Result], search_only: bool) -> dict[str, object]:
    """Overall scores at the top level (so older runs still compare), plus one block per level."""
    summary = _scores(cases, results, search_only)
    levels = sorted({c.level for c in cases})
    if len(levels) > 1:
        summary["by_level"] = {
            level: _scores(
                [c for c in cases if c.level == level],
                [r for c, r in zip(cases, results) if c.level == level],
                search_only,
            )
            for level in levels
        }
    return summary


def _scores(cases: list[Case], results: list[Result], search_only: bool) -> dict[str, object]:
    searchable = [r for c, r in zip(cases, results) if c.expect]
    found = [r for r in searchable if r.rank is not None]
    summary: dict[str, object] = {
        "search_found": len(found),
        "search_total": len(searchable),
        # Mean reciprocal rank: 1.0 if the right page is always first, 0.5 if always second.
        "search_mrr": round(sum(1 / r.rank for r in found if r.rank) / max(len(searchable), 1), 3),
    }
    if not search_only:
        summary["answer_passed"] = sum(1 for r in results if r.passed)
        summary["answer_total"] = len(results)
    return summary


def _print_summary(summary: dict[str, object], previous: dict[str, object] | None) -> None:
    def was(key: str) -> str:
        return f"  (was {previous[key]})" if previous and key in previous else ""

    print()
    print(f"search  {summary['search_found']}/{summary['search_total']} found the right page{was('search_found')}")
    print(f"        MRR {summary['search_mrr']}{was('search_mrr')}")
    if "answer_passed" in summary:
        print(f"answer  {summary['answer_passed']}/{summary['answer_total']} correct{was('answer_passed')}")
    by_level = summary.get("by_level")
    if isinstance(by_level, dict):
        print()
        for level, scores in by_level.items():
            answers = f", answers {scores['answer_passed']}/{scores['answer_total']}" if "answer_passed" in scores else ""
            print(f"  {level:6} search {scores['search_found']}/{scores['search_total']}, MRR {scores['search_mrr']}{answers}")


def _latest_saved() -> dict[str, object] | None:
    runs = sorted(RESULTS_DIR.glob("*.json")) if RESULTS_DIR.exists() else []
    if not runs:
        return None
    summary: dict[str, object] = json.loads(runs[-1].read_text(encoding="utf-8"))["summary"]
    return summary


def _save(summary: dict[str, object], results: list[Result], seconds: float) -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    run_data = {
        "when": datetime.now().isoformat(timespec="seconds"),
        "seconds": round(seconds),
        # The settings that produced this score, so two runs can be compared fairly.
        "config": {
            "embed_model": config.EMBED_MODEL,
            "chat_model": config.CHAT_MODEL,
            "chunk_chars": config.CHUNK_CHARS,
            "chunk_overlap": config.CHUNK_OVERLAP,
            "top_k": config.TOP_K,
            "search_mode": config.SEARCH_MODE,
            "rerank_model": config.RERANK_MODEL if config.RERANK else None,
            "rerank_candidates": config.RERANK_CANDIDATES if config.RERANK else None,
        },
        "summary": summary,
        "results": [r.__dict__ for r in results],
    }
    path = RESULTS_DIR / f"{datetime.now():%Y-%m-%d_%H%M%S}.json"
    path.write_text(json.dumps(run_data, indent=2, ensure_ascii=False), encoding="utf-8")
