"""Command line interface for the bounded QA Agent."""

from __future__ import annotations

import argparse
import json

from .evidence import summarize
from .runner import run_suite


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run bounded QAToolBox QA checks")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run_parser = subparsers.add_parser("run")
    run_parser.add_argument("--environment", choices=("local", "test", "production"), required=True)
    run_parser.add_argument("--suite", choices=("api", "ui", "e2e", "smoke"), required=True)
    run_parser.add_argument("--base-url")
    report_parser = subparsers.add_parser("report")
    report_parser.add_argument("artifact_dir")
    args = parser.parse_args(arguments)

    if args.command == "run":
        result = run_suite(args.environment, args.suite, args.base_url)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result["exit_code"])

    print(json.dumps(summarize(args.artifact_dir), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
