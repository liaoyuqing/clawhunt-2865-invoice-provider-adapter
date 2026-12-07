# -*- coding: utf-8 -*-
"""One command that runs every check in this repository.

Steps:
    1. pytest (unit + end to end)
    2. scripts/ac_evidence.py  -> docs/checks/ac-states.log
    3. scripts/demo.py         -> data/out/*.pdf, *.ofd
    4. structural check that referenced files exist

Exit code 0 and a final line of ALL CHECKS PASSED means everything ran green.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(name: str, argv: list) -> bool:
    print("\n=== %s ===" % name)
    print("$ " + " ".join(argv))
    started = time.time()
    completed = subprocess.run(argv, cwd=str(ROOT))
    elapsed = time.time() - started
    ok = completed.returncode == 0
    print("--> %s (%.1fs, exit=%d)" % ("OK" if ok else "FAIL", elapsed, completed.returncode))
    return ok


def check_docs() -> bool:
    """Every path promised by README must exist, and the AC log must be green."""
    print("\n=== docs structure ===")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    required = [
        "invoice_adapter/models.py",
        "invoice_adapter/protocol.py",
        "invoice_adapter/mock.py",
        "invoice_adapter/retry.py",
        "invoice_adapter/factory.py",
        "invoice_adapter/http_provider.py",
        "app/main.py",
        "docs/VENDOR-INTEGRATION.md",
        "docs/checks/ac-states.log",
    ]
    ok = True
    for relative in required:
        exists = (ROOT / relative).exists()
        print("%-40s %s" % (relative, "present" if exists else "MISSING"))
        if not exists:
            ok = False
    for name in required:
        if name.endswith(".md") and name not in readme:
            print("note: %s not mentioned in README" % name)
    log = ROOT / "docs" / "checks" / "ac-states.log"
    if log.exists():
        lines = [line for line in log.read_text(encoding="utf-8").splitlines() if line.startswith("SUMMARY")]
        print("ac-states.log summaries:", "; ".join(lines))
        if not lines or "FAIL" in "".join(lines):
            ok = False
    else:
        ok = False
    return ok


def main() -> int:
    python = sys.executable
    results = []
    results.append(("pytest", run("pytest", [python, "-m", "pytest", "-q"])))
    results.append(("ac_evidence", run("ac evidence", [python, "scripts/ac_evidence.py"])))
    results.append(("demo", run("demo", [python, "scripts/demo.py", "--out", "data/out"])))
    results.append(("docs", check_docs()))

    print("\n=== summary ===")
    for name, ok in results:
        print("%-14s %s" % (name, "PASS" if ok else "FAILED"))
    if all(ok for _, ok in results):
        print("ALL CHECKS PASSED")
        return 0
    for name, ok in results:
        if not ok:
            print("FAILED: %s" % name)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
