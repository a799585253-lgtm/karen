#!/usr/bin/env python3
"""One reproducible session: live, talk, work, swap the model, keep living.

Everything here goes through the real endpoint and the same instance. The point
is to show that talking, working, and acting all land in one persistent life,
and that changing the model does not change who she has been.

Usage:
    KAREN_MODEL_API_KEY=... python3 tools/session.py /tmp/SESSION config/model.local.json
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import metering                       # noqa: E402
from karen.mind import open_mind                 # noqa: E402
from karen.runtime import Runtime                # noqa: E402
from karen.talk import Talker                    # noqa: E402
from karen.work import run as work_run           # noqa: E402

BRIEF = (
    "三月中旬的现场测试显示，浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内"
    "从 5 片增加到 7 片。同期对照组的土壤湿度长期维持在饱和状态，出现两次根腐迹象。"
    "记录还提到，正午直射光下的植株叶片边缘发黄，移到东向窗台后恢复。"
    "测试人员建议把浇水判断从固定日程改为观察土壤表面两厘米的干湿程度。")


def line(t):
    print("\n" + "=" * 70 + f"\n{t}\n" + "=" * 70)


def show_life(rt, n=3):
    for c in rt.life.candidates()[:n]:
        print(f"   候选 {c['object']}.{c['action']:<8} total={c['total']:+.3f}"
              f" 结果记忆={c['expected_outcome']:+.2f} 信息={c['information']:.2f}")


def main(state: str, cfg_path: str) -> int:
    key = os.environ.get("KAREN_MODEL_API_KEY")
    if not key:
        print("KAREN_MODEL_API_KEY 未设置")
        return 2
    cfg = metering.load_config(cfg_path)
    rt = Runtime(state, offline=False, network_allow={("127.0.0.1", 7863)})
    rt.workspace.execute("write", "notes/brief.md", {"content": BRIEF})

    line("1. 先让她自己过一段（模型 A）")
    print(f"模型：{cfg['model']}")
    mind = open_mind(rt, cfg_path)
    for i in range(6):
        r = rt.life.step(mind=mind)
        if r.get("rested"):
            print(f"  [{i+1}] 休息：{r['reason']}")
            break
        d = r.get("decided") or {}
        print(f"  [{i+1}] {r['object']}.{r['action']} → {r['text'][:46]}")
        if d.get("why"):
            print(f"       理由：{d['why'][:52]}")

    line("2. 她留下的东西")
    print("读到的发现：")
    for f in rt.store.conn.execute("SELECT text FROM findings ORDER BY id DESC LIMIT 3"):
        print(f"  · {f['text'][:60]}")
    qs = list(rt.store.conn.execute("SELECT id,text,status FROM questions"))
    print(f"未答的疑问：{len(qs)} 条")
    for q in qs[:3]:
        print(f"  ? {q['text'][:50]}")

    line("3. 和她说话")
    t = Talker(rt, cfg, key)
    for text in ("你今天都做了什么？", "别再给薄荷浇水了，上次浇多了"):
        r = t.say(text)
        print(f"  你：{text}")
        print(f"  她：{r['reply'][:90]}")
        print(f"     （{r['decision']}）")

    line("4. 她接一件活")
    w = work_run(rt, cfg, key, "把这份材料压成三条要点，我下午要用", "notes/brief.md")
    print(f"  意愿：{w['verdict']}")
    print(f"  产物：{w['path']}")
    print(f"  自查：{w['check']}")
    print(f"  她说：{w.get('explain','')[:100]}")

    line("5. 换模型，还是同一个她（模型 B）")
    cfg_b = dict(cfg)
    cfg_b["model"] = os.environ.get("KAREN_MODEL_B", "cn:glm-5.3-flash")
    print(f"模型：{cfg_b['model']}")
    mind_b = open_mind(rt, cfg_path)
    mind_b.cfg = cfg_b
    for i in range(3):
        r = rt.life.step(mind=mind_b)
        if r.get("rested"):
            print(f"  [{i+1}] 休息：{r['reason']}")
            break
        print(f"  [{i+1}] {r['object']}.{r['action']} → {r['text'][:46]}")

    line("6. 换模型之后，她原来的东西还在吗")
    vals = rt.store.conn.execute(
        "SELECT object_id, dim, value FROM evaluations ORDER BY value DESC LIMIT 4").fetchall()
    print("评价（前 4）：", [(v["object_id"], v["dim"], round(v["value"], 3)) for v in vals])
    print("兴趣：", [(i["object_id"], i["state"], round(i["weight"], 2))
                   for i in rt.store.conn.execute(
                       "SELECT * FROM interests ORDER BY weight DESC LIMIT 4")])
    print("边界：", [(b["object_id"], b["action"]) for b in rt.store.conn.execute(
        "SELECT * FROM boundaries")])
    print("承诺：", [(c["text"][:20], c["status"]) for c in rt.store.conn.execute(
        "SELECT * FROM commitments")])
    print("候选（换模型后）：")
    show_life(rt)

    line("7. 账")
    st = metering.spend(rt.store)
    print(f"attempts {metering.attempts_used(rt.store)}　"
          f"已用 {st['used_fen']} 分（上界）　上限 {st['limit_fen']} 分　"
          f"未知 {st['unknown_fen']}")
    row = rt.store.conn.execute(
        "SELECT SUM(in_tokens) i, SUM(out_tokens) o FROM model_calls WHERE status='ok'").fetchone()
    print(f"token 输入 {row['i']} / 输出 {row['o']}")
    rt.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/SESSION",
                  sys.argv[2] if len(sys.argv) > 2 else "config/model.local.json"))
