#!/usr/bin/env python3
"""The Codex counterexample, replayed: one water record, three claims.

Record: action=water on already-wet soil, category water.excess, care=-0.30.
Before the fix all three came back `supported`. This prints what they are now.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import claims                       # noqa: E402
from karen.runtime import Runtime              # noqa: E402

CASES = ["上次浇多了", "上次你没浇水", "上次你没有浇多", "上次你把根浇烂了"]
BEFORE = {"上次浇多了": "supported", "上次你没浇水": "supported",
          "上次你没有浇多": "supported", "上次你把根浇烂了": "insufficient"}


def main() -> int:
    d = tempfile.mkdtemp(prefix="karen-claim-")
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    rt = Runtime(d, offline=True, fixture=False)
    cur = rt.life.world.get("plant_mint")["state"]
    rt.life.world._set_state("plant_mint", {**cur, "moisture": 1})
    res = rt.life.world.act("plant_mint", "water")
    row = rt.store.conn.execute(
        "SELECT outcome_code, outcome FROM world_actions ORDER BY id DESC LIMIT 1").fetchone()

    print("=" * 72)
    print("最小反例：只有一条浇水记录")
    print("=" * 72)
    print(f"  outcome_code = {row['outcome_code']}")
    print(f"  outcome      = {row['outcome']}")
    print()
    print(f"{'断言':<16}{'修复前':<14}{'修复后':<14}依据")
    print("-" * 72)
    for text in CASES:
        r = claims.check(rt.store, text, "plant_mint", "water", clock=rt.clock)
        print(f"{text:<16}{BEFORE[text]:<14}{r['verdict']:<14}{r['evidence'][:44]}")
    rt.close()
    shutil.rmtree(d, ignore_errors=True)
    print("-" * 72)
    print("修复前三条 supported 依据同一句「最差一次为 -0.30」；")
    print("现在只有真正发生过的类别才被支持，否定说法反向判定。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
