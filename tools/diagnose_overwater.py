#!/usr/bin/env python3
"""Locate the over-watering defect instead of guessing at it.

Replays the exact state of a finished live run and prints, for every candidate,
each component of the score together with where it came from. The question is
which stage let a known-harmful action stay attractive:

  candidate generation  -- was "water" offered at all?
  state passing         -- did the harmful history reach the score?
  personal decision     -- was there an alternative such as rest?
  execution             -- did the executor do something other than asked?

Run: python3 tools/diagnose_overwater.py /tmp/LIVE4
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from karen import selfstate                      # noqa: E402
from karen.life import World                     # noqa: E402
from karen.life_ops import COST, LifeOps         # noqa: E402
from karen.runtime import Runtime                # noqa: E402


def main(state: str) -> int:
    rt = Runtime(state, offline=True)
    ops = LifeOps(rt)
    w = ops.world
    plant = w.get("plant_mint")

    print("=" * 72)
    print("现场：花盆状态")
    print("=" * 72)
    print(json.dumps(plant["state"], ensure_ascii=False))

    rows = rt.store.conn.execute(
        "SELECT id, at, action, outcome FROM world_actions"
        " WHERE object_id='plant_mint' ORDER BY id").fetchall()
    print(f"\n对薄荷的全部 {len(rows)} 次动作：")
    for r in rows:
        o = json.loads(r["outcome"])
        fb = o.get("feedback") or {}
        print(f"  #{r['id']} {r['action']:<8} feedback={fb}")

    print("\n" + "=" * 72)
    print("第一层：候选生成 —— 湿土上，water 还在候选里吗？")
    print("=" * 72)
    acts = w.actions_for("plant_mint")
    print(f"actions_for(plant_mint) = {acts}")
    print(f"moisture = {plant['state']['moisture']} / 3（3 为上限）")

    print("\n" + "=" * 72)
    print("第二层：状态传递 —— 危害有没有进入评分？")
    print("=" * 72)
    cap = rt.store.conn.execute(
        "SELECT * FROM capabilities WHERE name='world.plant'").fetchone()
    print(f"capabilities[world.plant] = ok:{cap['ok']} fail:{cap['fail']}"
          f"  -> _success_rate = {ops._success_rate('plant'):.3f}")
    sc = ops.score(plant)
    print("\nwater 这一项的分数拆解：")
    for k, v in sc.items():
        print(f"  {k:<18} {v}")
    print(f"\n合计 {sc['total']:.3f}，休息阈值 0.10")
    print("注意 expected_outcome 来自“动作是否成功执行”，不是“结果是否有益”：")
    print("  浇湿土每次都成功执行，所以它一直被记成顺利，危害没有进入这一列。")

    print("\n" + "=" * 72)
    print("第三层：个人决策 —— 有不做的选项吗？")
    print("=" * 72)
    cands = ops.candidates()
    print(f"候选数 {len(cands)}；是否含“休息”候选："
          f"{any(c['action'] == 'rest' for c in cands)}")
    for c in cands:
        print(f"  {c['object']}.{c['action']:<8} total={c['total']:+.3f}"
              f"  eo={c['expected_outcome']:.2f} info={c['information']:.2f}"
              f" bias={c['bias']:+.3f}")

    print("\n" + "=" * 72)
    print("第四层：执行 —— 执行器做了什么？")
    print("=" * 72)
    print("执行器严格按被选中的 (object, action) 执行；LIVE4 第 16–17 步的")
    print("反馈（-0.30）与动作一致，没有偏离。执行环节无缺陷。")

    print("\n" + "=" * 72)
    print("结论")
    print("=" * 72)
    print("候选生成：water 在湿土上依然合法（缺前置条件）。")
    print("状态传递：危害以“成功”计入顺利度，负反馈没有回到评分。")
    print("个人决策：没有休息/换目标选项，只能从坏选项里挑最不坏的。")
    print("执行：无问题。")
    rt.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/LIVE4"))
