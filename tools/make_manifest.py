#!/usr/bin/env python3
"""Write docs/evidence/manifest.json: every file's size and SHA-256."""
from __future__ import annotations

import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    files = []
    for base, dirs, fs in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
        for f in sorted(fs):
            p = os.path.relpath(os.path.join(base, f), ROOT)
            if f.endswith(".pyc") or p == os.path.join("docs", "evidence", "manifest.json"):
                continue
            # Delivery reports quote the package hash, so they stay outside the
            # package; listing one here would describe a file the ZIP lacks.
            if p.startswith(os.path.join("docs", "evidence")) and "报告" in f:
                continue
            b = open(os.path.join(base, f), "rb").read()
            files.append({"path": p, "bytes": len(b),
                          "sha256": hashlib.sha256(b).hexdigest()})
    out = os.path.join(ROOT, "docs", "evidence", "manifest.json")
    json.dump({"files": files, "count": len(files)}, open(out, "w"),
              ensure_ascii=False, indent=1)
    print("manifest", len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
