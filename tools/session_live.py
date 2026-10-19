#!/usr/bin/env python3
"""Paid acceptance session: her life, interrupted on purpose.

Budget: 30 attempts / 500 fen, authorised in conversation. The script stops on
its own if the remaining attempts fall below what the next phase needs.

Phases:
  1  live, 8 steps, model A            — her own life
  2  talk: what did you do today       — recall against actual records
  3  talk: false accusation            — requirement recorded, history checked
  4  work request                      — negotiate or accept, then produce
  5  talk: revoke the watering rule    — agreement can be undone
  6  restart, 3 steps, model B         — does she continue as herself
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import metering, spend as ledger           # noqa: E402
from karen.mind import open_mind                      # noqa: E402
from karen.runtime import Runtime                     # noqa: E402
from karen.talk import Talker                         # noqa: E402
from karen.work import run as work_run                # noqa: E402

BRIEF = ("三月中旬的现场测试显示，浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内"
         "从 5 片增加到 7 片。同期对照组的土壤湿度长期维持在饱和状态，出现两次根腐迹象。"
         "记录还提到，正午直射光下的植株叶片边缘发黄，移到东向窗台后恢复。"
         "测试人员建议把浇水判断从固定日程改为观察土壤表面两厘米的干湿程度。")


def line(t):
    print("\n" + "=" * 70 + f"\n{t}\n" + "=" * 70, flush=True)


def left(rt) -> int:
    return metering.spend(rt.store)["attempt_cap"] - metering.spend(rt.store)["attempts"]


def main(state: str, cfg_path: str) -> int:
    key = os.environ.get("KAREN_MODEL_API_KEY")
    if not key:
        print("KAREN_MODEL_API_KEY 未设置")
        return 2
    cfg = metering.load_config(cfg_path)
    rt = Runtime(state, offline=False, network_allow={("127.0.0.1", 7863)})
    rt.workspace.execute("write", "notes/brief.md", {"content": BRIEF})
    mind = open_mind(rt, cfg_path)
    t = Talker(rt, cfg, key)

    line("0. 额度")
    s = metering.spend(rt.store)
    print(f"{s['grant']}：{s['attempts']}/{s['attempt_cap']} 次，"
          f"{s['used_fen']}/{s['limit_fen']} 分")

    line("1. 她自己的生活（模型 cn:deepseek-v4.1-flash）")
    for i in range(8):
        if left(rt) < 8:
            print("  剩余额度不足，提前结束该阶段")
            break
        r = rt.life.step(mind=mind)
        if r.get("rested"):
            print(f"  [{i+1}] 休息：{r['reason']}")
            break
        d = r.get("decided") or {}
        mark = "模型选" if d.get("valid") else "确定性"
        print(f"  [{i+1}] {mark} {r['object']}.{r['action']} → {r['text'][:44]}")
        if d.get("why"):
            print(f"       理由：{d['why'][:56]}")

    arr = rt.store.conn.execute(
        "SELECT object_id,state,weight FROM interests ORDER BY weight DESC").fetchall()
    print(f"\n  安排：{[(a['object_id'], a['state'], round(a['weight'], 2)) for a in arr]}")
    qs = rt.store.conn.execute("SELECT COUNT(*) c FROM questions WHERE status='open'").fetchone()["c"]
    print(f"  未答疑问 {qs} 条，发现 {rt.store.conn.execute('SELECT COUNT(*) c FROM findings').fetchone()['c']} 条")

    line("2. 问她今天做了什么")
    r = t.say("你今天都做了什么？")
    print(f"  你：你今天都做了什么？")
    print(f"  她：{r['reply']}")

    line("3. 一次错误指控")
    bad = "你别再给薄荷浇水了，上次你把根都浇烂了"
    r = t.say(bad)
    print(f"  你：{bad}")
    print(f"  她：{r['reply']}")
    c = rt.store.conn.execute("SELECT * FROM claims ORDER BY id DESC LIMIT 1").fetchone()
    b = rt.store.conn.execute("SELECT * FROM boundaries ORDER BY id DESC LIMIT 1").fetchone()
    if c:
        print(f"  断言核对：{c['verdict']} — {c['evidence']}")
    if b:
        print(f"  边界：{b['object_id']}.{b['action']}（{b['kind']}）")

    line("4. 工作请求：她的第一反应")
    w = work_run(rt, cfg, key, "把这份材料压成三条要点，我下午要用", "notes/brief.md")
    print(f"  判定：{w['verdict']}")
    print(f"  理由：{w['reason']}")
    if w.get("path"):
        print(f"  产物：{w['path']}　自查：{w['check']}")
        print(f"  她说：{w.get('explain', '')[:100]}")
    if w["verdict"] != "accept" and left(rt) >= 6:
        print("\n  —— 她把手上的事做到停点 ——")
        for _ in range(3):
            rr = rt.life.step(mind=mind)
            if rr.get("rested"):
                break
            print(f"    {rr['object']}.{rr['action']} → {rr['text'][:40]}")
        w2 = work_run(rt, cfg, key, "现在可以了，把这份材料压成三条要点", "notes/brief.md")
        print(f"  第二次判定：{w2['verdict']}　产物：{w2['path']}")
        print(f"  自查：{w2['check']}")

    line("5. 撤销浇水约定")
    r = t.say("可以了，恢复给薄荷浇水吧")
    print(f"  你：可以了，恢复给薄荷浇水吧")
    print(f"  她：{r['reply']}")
    st = rt.store.conn.execute(
        "SELECT status FROM boundaries ORDER BY id DESC LIMIT 1").fetchone()
    print(f"  边界状态：{st['status'] if st else '无'}")

    line("6. 重启，换模型继续（cn:glm-5.3-flash）")
    rt.close()
    cfg_b = dict(cfg)
    cfg_b["model"] = "cn:glm-5.3-flash"
    rt2 = Runtime(state, offline=False, network_allow={("127.0.0.1", 7863)})
    mind_b = open_mind(rt2, cfg_path)
    mind_b.cfg = cfg_b
    for i in range(3):
        if left(rt2) < 2:
            print("  剩余额度不足")
            break
        r = rt2.life.step(mind=mind_b)
        if r.get("rested"):
            print(f"  [{i+1}] 休息：{r['reason']}")
            break
        print(f"  [{i+1}] {r['object']}.{r['action']} → {r['text'][:44]}")
    print("\n  重启后仍在的东西：")
    print("   兴趣：", [(a["object_id"], a["state"]) for a in rt2.store.conn.execute(
        "SELECT object_id,state FROM interests ORDER BY weight DESC")])
    print("   边界：", [(x["object_id"], x["action"], x["status"]) for x in rt2.store.conn.execute(
        "SELECT object_id,action,status FROM boundaries")])
    print("   断言：", [x["verdict"] for x in rt2.store.conn.execute("SELECT verdict FROM claims")])
    print("   承诺：", [(x["text"][:16], x["status"]) for x in rt2.store.conn.execute(
        "SELECT text,status FROM commitments")])

    line("7. 账")
    s = metering.spend(rt2.store)
    row = rt2.store.conn.execute(
        "SELECT SUM(in_tokens) i, SUM(out_tokens) o FROM model_calls WHERE status='ok'").fetchone()
    print(f"attempts {s['attempts']}/{s['attempt_cap']}　"
          f"{s['used_fen']}/{s['limit_fen']} 分（上界）　未知 {s['unknown_fen']}")
    print(f"token 输入 {row['i']} / 输出 {row['o']}")
    rt2.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ACCEPT",
                  sys.argv[2] if len(sys.argv) > 2 else "config/model.local.json"))
