"""Validate a generated API/UI case file before handing it to an executor."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from qa.ai_eval.generated_case import load_cases, validate_cases


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate AI-generated API/UI cases")
    parser.add_argument("case_file", type=Path)
    args = parser.parse_args()
    issues = validate_cases(load_cases(args.case_file))
    if issues:
        for issue in issues:
            print(f"FAIL: {issue}")
        return 1
    print(f"PASS: {args.case_file} contains valid API/UI cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
