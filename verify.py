#!/usr/bin/env python3
"""Verification entry for the bandvault task.

Runs, in one process and with a non-zero exit code on any failure:

1. the bandvault protocol conformance suite (``tests/``);
2. the full prescribed Random(9173) scenario with strict outcome checks and
   the tracemalloc peak-increment <= 256 KiB gate.

Usage:  python3 -B verify.py
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def run_conformance() -> bool:
    print("=" * 72)
    print("PART 1/2  bandvault protocol conformance tests")
    print("=" * 72)
    loader = unittest.TestLoader()
    suite = loader.discover(
        start_dir=os.path.join(ROOT, "tests"),
        pattern="test_*.py",
        top_level_dir=ROOT,
    )
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return result.wasSuccessful()


def main() -> int:
    tests_ok = run_conformance()

    print()
    print("=" * 72)
    print("PART 2/2  prescribed scenario + memory gate")
    print("=" * 72)
    from scenario import run_scenario

    try:
        report = run_scenario(verbose=True)
    except Exception as exc:  # any failed check / assertion -> nonzero
        print(
            f"VERIFY RESULT: FAIL — scenario error: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1
    scenario_ok = bool(report["passed"])

    print()
    if tests_ok and scenario_ok:
        print("VERIFY RESULT: PASS (conformance + scenario + memory gate)")
        return 0
    print(
        f"VERIFY RESULT: FAIL (conformance={tests_ok}, scenario={scenario_ok})",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
