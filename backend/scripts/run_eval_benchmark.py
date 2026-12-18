"""Run the answer-evaluation benchmark and print agreement with the labelled cases.

Usage:
    python scripts/run_eval_benchmark.py            # replay recorded responses (no network)
    python scripts/run_eval_benchmark.py --live     # call the configured LLM provider(s)
    python scripts/run_eval_benchmark.py --live --only tech-05,sd-07

Live mode needs GEMINI_API_KEY and/or GROQ_API_KEY. It sends the benchmark answers (synthetic,
no personal data) to the provider and records token usage in llm_usage like any other call.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.evaluation.benchmark import DEFAULT_CASES, load_cases, run_case  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--live", action="store_true", help="use the configured LLM provider")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--only", default="", help="comma-separated case ids")
    args = parser.parse_args()

    cases = load_cases(args.cases)
    if args.only:
        wanted = {c.strip() for c in args.only.split(",") if c.strip()}
        cases = [c for c in cases if c["id"] in wanted]

    router = None
    if args.live:
        from app.llm.router import get_llm_router

        router = get_llm_router()
        if not router.is_configured:
            print("No LLM provider is configured; set GEMINI_API_KEY or GROQ_API_KEY.")
            return 2

    by_label: dict[str, list[bool]] = defaultdict(list)
    failed = 0
    for case in cases:
        try:
            outcome = run_case(case, router)
        except Exception as exc:  # provider errors are reported, not hidden
            print(f"ERROR {case['id']}: {type(exc).__name__}: {exc}")
            by_label[case["label"]].append(False)
            failed += 1
            continue
        ok = not outcome.failures
        by_label[case["label"]].append(ok)
        score = outcome.result.get("overall_score")
        print(f"{'ok  ' if ok else 'FAIL'} {case['id']:<8} {case['label']:<18} score={score}")
        for reason in outcome.failures:
            print(f"       - {reason}")
        failed += 0 if ok else 1

    print()
    print(f"{'label':<18} agree/total")
    for label, results in sorted(by_label.items()):
        print(f"{label:<18} {sum(results)}/{len(results)}")
    total = sum(len(r) for r in by_label.values())
    print(f"{'all':<18} {total - failed}/{total}  ({'live' if args.live else 'replay'} mode)")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
