#!/usr/bin/env python3
"""A full session with no model calls: work arrives in the middle of her life.

Everything here is the kernel path. The worker's output is canned so the run is
free and repeatable; what is being shown is the decision structure, not the
model's prose. A paid version of the same script is `tools/session.py`.

Usage: python3 tools/offline_session.py /tmp/OFFLINE
"""
from __future__ import annotations

import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import spend as ledger                    # noqa: E402
from karen import verify_work, work, will            # noqa: E402
from karen.runtime import Runtime                    # noqa: E402
from karen.talk import Talker                        # noqa: E402

SRC = ("浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内从 5 片增加到 7 片。"
       "同期对照组的土壤湿度长期维持在饱和状态，出现两次根腐迹象。"
       "测试人员建议把浇水判断从固定日程改为观察土壤表面两厘米的干湿程度。")
GOOD = ("- 浇水从每天一次改成每三天一次\n- 叶片从 5 片增到 7 片\n"
        "- 饱和组出现两次根腐")


def line(t):
    print("\n" + "-" * 66 + f"\n{t}\n" + "-" * 66)


def main(state: str) -> int:
    shutil.rmtree(state, ignore_errors=True)
    os.environ["KAREN_SPEND_DB"] = os.path.join(state, "spend.db")
    conn = ledger._connect(os.environ["KAREN_SPEND_DB"])
    ledger.grant(conn, "offline-demo", 100, 100000)
    conn.close()

    rt = Runtime(state, offline=True, fixture=False)
    rt.workspace.execute("write", "notes/b.md", {"content": SRC})
    t = Talker(rt, {"model": "stub", "api_key_env": "X"}, "k")

    line("1. 她自己过：读书，形成正在做的事")
    for i in range(4):
        r = rt.life.step()
        if r.get("rested"):
            print(f"  [{i+1}] 休息")
            break
        print(f"  [{i+1}] {r['object']}.{r['action']} → {r['text'][:44]}")
    r = rt.life.world.act("plant_mint", "water")       # a good watering, on record
    print(f"  [浇水] {r['text']}")
    arr = will.arrangement(rt.store)
    print(f"  现在的安排：兴趣 {[(i['object_id'], i['state']) for i in arr['interests']]}")

    line("2. 工作请求插进来：她的第一反应")
    d = will.decide(rt.store, rt.clock, request="帮我整理这份材料",
                    target="notes/b.md", cost_units=3)
    print(f"  判定：{d['verdict']}")
    print(f"  理由：{d['reason']}")
    print(f"  替代：{d['alternative']}")

    line("3. 用户坚持：她接受最小的一块")
    d2 = will.decide(rt.store, rt.clock, request="就做一小块，十分钟就行",
                     target="notes/b.md", cost_units=1)
    print(f"  判定：{d2['verdict']}　理由：{d2['reason']}")

    line("4. 一次错误指控")
    _dec, extra = t._decide(
        {"intent": "correct", "target": "plant_mint", "action": "water",
         "claim": "你上次把根都浇烂了"}, "你别再浇水了，上次把根都浇烂了")
    print(f"  {extra}")
    b = rt.store.conn.execute("SELECT * FROM boundaries ORDER BY id DESC").fetchone()
    c = rt.store.conn.execute("SELECT * FROM claims ORDER BY id DESC").fetchone()
    print(f"  边界：{b['object_id']}.{b['action']}（{b['kind']}）")
    print(f"  断言：{c['verdict']} — {c['evidence']}")

    line("5. 她把手上的事做到停点，然后接活")
    while "read" in rt.life.world.actions_for("book_field"):
        rr = rt.life.world.act("book_field", "read")
        print(f"  继续读 → {rr['text'][:46]}")
    print(f"  读完：{rt.life.world.get('book_field')['state']}，"
          f"该物件剩余动作 {rt.life.world.actions_for('book_field')}")

    rt.workspace.execute("write", "notes/brief.md", {"content": SRC})
    seq = iter([GOOD, "已完成"])
    orig = work.metering.call

    def fake(store, clock, cfg, prompt, key):
        if "检查下面这份总结" in prompt:
            body = '{"ok": true, "reason": "与材料一致"}'
        elif "如实告诉用户" in prompt:
            body = "已完成"
        else:
            body = next(seq)
        return {"status": "ok", "text": body, "in_tokens": 10, "out_tokens": 10,
                "cost_fen": 1, "error": None}

    work.metering.call = fake
    try:
        w = work.run(rt, {"model": "stub", "api_key_env": "X"}, "k",
                     "把这份材料压成三条要点", "notes/brief.md")
    finally:
        work.metering.call = orig
    print(f"  意愿：{w['verdict']}　产物：{w['path']}")
    print(f"  自查：{w['check']}")
    print(f"  承诺：{[ (x['text'][:14], x['status']) for x in rt.store.conn.execute('SELECT text,status FROM commitments')]}")

    line("6. 重启：她还是接下来那个她")
    rt.close()
    rt2 = Runtime(state, offline=True, fixture=False)
    arr2 = will.arrangement(rt2.store)
    print(f"  兴趣：{[(i['object_id'], i['state'], round(i['weight'], 2)) for i in arr2['interests']]}")
    print(f"  边界：{[dict(r) for r in rt2.store.conn.execute('SELECT object_id,action,status FROM boundaries')]}")
    print(f"  断言记录：{[dict(r) for r in rt2.store.conn.execute('SELECT verdict FROM claims')]}")
    nxt = rt2.life.step()
    print(f"  下一步：{nxt.get('object')}.{nxt.get('action')} → {str(nxt.get('text'))[:40]}")

    line("7. 账")
    s = ledger.summary(ledger._connect(os.environ["KAREN_SPEND_DB"]))
    print(f"  attempts {s['attempts']}（全部为离线桩，未发出请求）")
    rt2.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/OFFLINE"))
