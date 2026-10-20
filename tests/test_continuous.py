#!/usr/bin/env python3
"""连续相处闭环：五个验收场景，全部离线替身。

替身只验证软件路径（理解 → 意愿 → 执行 → 记忆 → 故障），不证明真实理解。
每个用例检查的是**实际发给模型的文本**和**数据库里真实写下的记录**，不是意图。
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from karen import metering, spend as ledger          # noqa: E402
from karen.continuous import Continuous              # noqa: E402
from karen.runtime import Runtime                    # noqa: E402
from karen.web import Hub                            # noqa: E402

R = []
CALLS = []
FAIL_MODE = {"on": False}
PRIVATE = "我的日记：门锁密码 889900。"
MATERIAL = ("三月中旬的现场测试显示，浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内"
            "从 5 片增加到 7 片。同期对照组的土壤湿度长期维持在饱和状态，出现两次根腐迹象。"
            "记录还提到，正午直射光下的植株叶片边缘发黄，移到东向窗台后恢复。")


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def nlu(text: str) -> dict:
    if "总结" in text or "帮我" in text:
        intent = "work"
    elif "别" in text or "不要" in text:
        intent = "correct"
    elif "恢复" in text or "可以了" in text:
        intent = "revoke"
    else:
        intent = "chat"
    target = ""
    for k, v in (("薄荷", "plant_mint"), ("书", "book_field"), ("拼图", "puzzle_ring")):
        if k in text:
            target = v
    if "notes/" in text:
        m = re.search(r"notes/[\w\.\-/]+", text)
        target = m.group(0) if m else target
    return {"intent": intent, "target": target, "action": "",
            "content": text[:60], "claim": "上次浇多了" if "上次" in text else "",
            "temporary": False, "understanding": "（替身）" + text[:30]}


def fake_urlopen(req, timeout=None):
    body = json.loads(req.data.decode())
    p = body["messages"][0]["content"]
    CALLS.append(p)
    if FAIL_MODE["on"]:
        raise urllib.error.HTTPError(req.full_url, 500, "boom", {}, io.BytesIO(b""))
    if p.startswith("把用户这句话拆成一个意图"):
        text = p.rsplit("用户刚才说：", 1)[-1]
        out = json.dumps(nlu(text), ensure_ascii=False)
    elif p.startswith("你在回答用户"):
        out = "（替身回复）我按记录说，不添没发生的事。"
    elif p.startswith("你在替另一个系统"):
        out = ("- 浇水从每天一次降到每三天一次后，叶片两周从 5 片增加到 7 片\n"
               "- 对照组土壤长期饱和，出现两次根腐迹象\n"
               "- 正午直射光使叶片发黄，移到东向窗台后恢复")
    elif p.startswith("检查下面这份总结"):
        out = '{"ok": true, "reason": "替身审查：与材料一致"}'
    else:
        out = "嗯。"
    return FakeResp(json.dumps({"choices": [{"message": {"content": out}}],
                                "usage": {"prompt_tokens": 100, "completion_tokens": 20}}).encode())


def install():
    import urllib.request
    urllib.request.urlopen = fake_urlopen


def cfg(tmpdir: str) -> dict:
    path = os.path.join(tmpdir, "model.json")
    json.dump({"base_url": "http://127.0.0.1:7863/v1",
               "model": "cn:deepseek-v4.1-flash",
               "api_key_env": "KAREN_MODEL_API_KEY",
               "thinking": "disabled",
               "pricing": {"in_cny_per_mtok": 20.0, "out_cny_per_mtok": 80.0,
                           "source": "替身上界"},
               "limits": {"enforce": True, "max_attempts": 200, "total_cny": 20.0,
                          "max_in_tokens": 4000, "max_out_tokens": 512}},
              open(path, "w"), ensure_ascii=False)
    return metering.load_config(path)


def fresh(attempts: int = 100, fen: int = 10000):
    d = tempfile.mkdtemp(prefix="karen-cont-")
    os.environ["KAREN_SPEND_DB"] = os.path.join(d, "spend.db")
    conn = ledger.connect()
    ledger.grant(conn, "continuous-test", attempts, fen)
    conn.close()
    cfgd = cfg(d)
    rt = Runtime(d, offline=False, network_allow={("127.0.0.1", 7863)},
                 fixture=False)
    os.environ["KAREN_MODEL_API_KEY"] = "sk-test-not-real"
    return d, rt, cfgd


def check(tid, name, fn):
    try:
        d = fn() or ""
        R.append((tid, True, str(d)))
        print(f"PASS  {tid}  {name}  {d}")
    except AssertionError as e:
        R.append((tid, False, str(e)))
        print(f"FAIL  {tid}  {name}  {e}")
    except Exception as e:                                   # noqa: BLE001
        R.append((tid, False, f"{type(e).__name__}: {e}"))
        print(f"FAIL  {tid}  {name}  {type(e).__name__}: {e}")


def reply_prompt() -> str:
    return [p for p in CALLS if p.startswith("你在回答用户")][-1]


# ---------------------------------------------------------------- C1
def activity_is_traceable() -> str:
    d, rt, c = fresh()
    try:
        install()
        CALLS.clear()
        rt.life.step()
        rt.life.step()
        rows = list(rt.store.conn.execute(
            "SELECT a.action, o.name, a.outcome FROM world_actions a"
            " LEFT JOIN world_objects o ON o.id=a.object_id ORDER BY a.id"))
        assert rows, "没有产生真实动作"
        cont = Continuous(rt, c, "sk-test-not-real")
        cont.say("刚才在干什么？")
        p = reply_prompt()
        for r in rows:
            nm = r["name"] or ""
            assert nm in p, f"回复请求里没有真实对象 {nm}"
        assert "activity_digest" in json.dumps(
            [b for b in cont.preview("x")["reply"]["blocks"]]), "没有活动摘要在场"

        # 没有任何动作时，请求里不能出现「做过什么」的暗示
        d2, rt2, c2 = fresh()
        try:
            rt2.store.conn.execute("DELETE FROM world_actions")
            CALLS.clear()
            Continuous(rt2, c2, "sk-test-not-real").say("刚才在干什么？")
            p2 = reply_prompt()
            assert "activity_digest" not in p2
            assert "还没有做过任何事" not in p2
        finally:
            rt2.close()
            shutil.rmtree(d2, ignore_errors=True)
        return f"两次真实动作都进了请求（{len(rows)} 条）；空记录时不带活动段"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C2
def multi_turn_reference() -> str:
    d, rt, c = fresh()
    try:
        install()
        CALLS.clear()
        cont = Continuous(rt, c, "sk-test-not-real")
        cont.say("看看薄荷")
        r2 = cont.say("它现在怎么样？")
        assert r2["target"] == "plant_mint", r2
        p = reply_prompt()
        assert "看看薄荷" in p, "第二轮没有带上一轮内容"
        n = len(re.findall("用户：", p))
        assert n <= 8, n
        return "第二轮把「它」解析为 plant_mint，且请求里有第一轮原话"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C3
def work_goes_through_will() -> str:
    d, rt, c = fresh()
    try:
        install()
        CALLS.clear()
        rt.workspace.execute("write", "notes/brief.md", {"content": MATERIAL})
        rt.store.conn.execute(
            "INSERT INTO interests(object_id,state,weight,visits,since,last_touch)"
            " VALUES('book_field','maintained',0.75,3,?,?)",
            (rt.clock.now(), rt.clock.now()))
        cont = Continuous(rt, c, "sk-test-not-real")

        busy = cont.say("帮我总结 notes/brief.md，三条要点")
        assert str(busy["decision"]).startswith("negotiate"), busy["decision"]
        assert busy["work"] is None, "意愿没答应却执行了"
        outs = os.listdir(os.path.join(d, "out")) if os.path.isdir(os.path.join(d, "out")) else []
        assert not outs, f"协商状态下仍然产出 {outs}"

        rt.store.conn.execute("UPDATE interests SET state='suspended'")
        ok = cont.say("帮我总结 notes/brief.md，三条要点")
        assert ok["work"] and ok["work"]["ok"] is True, ok
        assert str(ok["decision"]).startswith(("accept", "接受")), ok["decision"]
        p = reply_prompt()
        assert "验收" in p and "已产出" in p, "回复里没有验收结果"
        return f"忙时 negotiate 且不执行；闲时执行并验收通过（{ok['work']['path']}）"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C4
def correction_changes_behaviour_and_survives() -> str:
    d, rt, c = fresh()
    try:
        install()
        CALLS.clear()
        cont = Continuous(rt, c, "sk-test-not-real")
        cont.say("别再给薄荷浇水；上次浇多了")
        acts = [x["action"] for x in rt.life.candidates()
                if x.get("object") == "plant_mint"]
        assert acts == [], acts
        rows = list(rt.store.conn.execute(
            "SELECT verdict FROM claim_checks ORDER BY id DESC LIMIT 1"))
        assert rows, "没有记录对历史说法的核对"
        assert rows[0]["verdict"] != "supported", rows[0]["verdict"]
        rt.close()
        rt2 = Runtime(d, offline=False, network_allow={("127.0.0.1", 7863)})
        try:
            acts2 = [x["action"] for x in rt2.life.candidates()
                     if x.get("object") == "plant_mint"]
            assert acts2 == [], f"重启后浇水又回到候选：{acts2}"
        finally:
            rt2.close()
        return f"纠正后候选清空；重启仍生效；历史断言判为 {rows[0]['verdict']}"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C5
def faults_are_honest() -> str:
    d, rt, c = fresh(attempts=100)
    try:
        install()
        CALLS.clear()
        cont = Continuous(rt, c, "sk-test-not-real")
        n0 = len(CALLS)
        cont.say("你好")
        assert len(CALLS) > n0

        # 模型侧失败：不得写出「她回答了」的记录
        FAIL_MODE["on"] = True
        before = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='assistant_message'").fetchone()["c"]
        r = cont.say("还在吗")
        after = rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='assistant_message'").fetchone()["c"]
        assert r.get("fault"), r
        assert before == after, "失败时仍写了她的回复"
        FAIL_MODE["on"] = False

        # 额度耗尽：拒绝调用，不自动续额
        conn = ledger.connect()
        st = ledger.summary(conn)
        conn.execute("UPDATE grants SET attempt_cap=? WHERE id=?",
                     (st["attempts"], st["id"]))
        conn.commit()
        conn.close()
        calls_before = len(CALLS)
        r2 = cont.say("再说一句")
        assert r2.get("fault") in ("budget", "model"), r2
        assert len(CALLS) == calls_before, "额度用尽后仍在调用"
        conn = ledger.connect()
        assert ledger.summary(conn)["cap"] == st["attempts"], "额度被自动追加了"
        conn.close()
        return "模型失败不写假回复；额度耗尽不发请求、不续额"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C6
def restart_keeps_the_thread() -> str:
    d, rt, c = fresh()
    try:
        install()
        CALLS.clear()
        cont = Continuous(rt, c, "sk-test-not-real")
        cont.say("我在写一个关于潮汐的笔记")
        rt.close()
        rt2 = Runtime(d, offline=False, network_allow={("127.0.0.1", 7863)})
        try:
            CALLS.clear()
            cont2 = Continuous(rt2, c, "sk-test-not-real")
            r = cont2.say("接着说那个笔记")
            assert "潮汐" in reply_prompt(), "重启后丢了上一轮"
            assert r["reply"], r
        finally:
            rt2.close()
        return "重启后仍带着上一轮话题"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C7
def hub_refuses_without_approval() -> str:
    d, rt, c = fresh()
    rt.close()
    install()
    os.environ["KAREN_MODEL_API_KEY"] = "sk-test-not-real"
    cfgp = os.path.join(d, "model.json")
    CALLS.clear()
    h = Hub(d, model_config=cfgp, continuous=True, approved=False)
    try:
        assert h.live and h.continuous and not h.approved
        r = h.say("你好")
        assert len(CALLS) == 0, f"未授权却发了 {len(CALLS)} 次"
        assert r.get("preview") and r["preview"]["understand"]["chars"] > 0
        st = h.snapshot()
        assert st["mode"]["continuous"] and st["mode"]["approved"] is False
        return "未授权：零调用，返回预览清单"
    finally:
        try:
            h.rt.close()
        except Exception:                        # noqa: BLE001
            pass
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C8
def private_never_in_loop() -> str:
    d, rt, c = fresh()
    try:
        install()
        rt.store.append("user_message", "user", "human_testimony",
                        {"text": PRIVATE, "private": True})
        CALLS.clear()
        Continuous(rt, c, "sk-test-not-real").say("我们聊点别的")
        assert all(PRIVATE not in p for p in CALLS), "私人日记进了请求"
        return "私人条目在真实对话循环里也未外发"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


def main():
    check("C1", "刚才在干什么可追溯到真实动作", activity_is_traceable)
    check("C2", "多轮指代连贯", multi_turn_reference)
    check("C3", "工作经过意愿，执行与决定一致", work_goes_through_will)
    check("C4", "纠正改变行为且重启有效", correction_changes_behaviour_and_survives)
    check("C5", "故障如实说明、不假执行", faults_are_honest)
    check("C6", "重启延续同一段对话", restart_keeps_the_thread)
    check("C7", "未授权外发时零调用", hub_refuses_without_approval)
    check("C8", "私人内容不进对话循环", private_never_in_loop)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": de} for i, ok, de in R],
              open(os.path.join(HERE, "continuous_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
