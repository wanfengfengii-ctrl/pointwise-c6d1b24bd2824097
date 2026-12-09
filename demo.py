#!/usr/bin/env python3
"""Live demo entry for the bandvault task.

A single real run of the prescribed scenario showing, in order:
the bad-CRC frame being rejected (``bad``), the old image being read back
strip by strip, the 17-replacement good frame returning ``full``, and the
final 16-replacement good frame being accepted (``ok``) and read back as
the rearranged next image.  The tracemalloc peak increment is reported.

Usage:  python3 -B demo.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def main() -> int:
    from scenario import run_scenario

    try:
        report = run_scenario(verbose=True)
    except Exception as exc:
        print(f"DEMO RESULT: FAIL — {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if report["passed"]:
        print()
        print("DEMO RESULT: PASS — 同次实跑完成拒坏帧、读旧图、收下一好图。")
        return 0
    print("DEMO RESULT: FAIL", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
