#!/usr/bin/env python3
"""连续相处闭环：验收场景 + 审计反例，全部离线替身。

替身只验证软件路径（理解 → 意愿 → 执行 → 记忆 → 故障），不证明真实理解。
每个用例检查的是**实际发给模型的文本**和**数据库里真实写下的记录**。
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
from karen.continuous import Continuous, MAX_CALLS_PER_TURN   # noqa: E402
from karen.runtime import Runtime                    # noqa: E402
from karen.web import Hub                            # noqa: E402

R = []
CALLS = []
FAIL = {"at": None}          # 1-based call index that should fail
INDEX = {"n": 0}
KEY = "local-test-key"
PRIVATE = "我的日记：门锁密码 889900。"
MATERIAL = ("三月中旬的现场测试显示，浇水频率从每天一次降到每三天一次后，薄荷的叶片数在两周内"
            "从 5 片增加到 7 片。同期对照组的土壤湿度长期维持在饱和状态，出现两次根腐迹象。"
            "记录还提到，正午直射光下的植株叶片边缘发黄，移到东向窗台后恢复。")


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def reset() -> None:
    CALLS.clear()
    INDEX["n"] = 0
    FAIL["at"] = None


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
    INDEX["n"] += 1
    if FAIL["at"] == INDEX["n"]:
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
    os.environ["KAREN_MODEL_API_KEY"] = KEY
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


def assistant_count(store) -> int:
    return store.conn.execute(
        "SELECT COUNT(*) c FROM events WHERE kind='assistant_message'").fetchone()["c"]


# ---------------------------------------------------------------- C1
def activity_is_traceable() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.life.step()
        rt.life.step()
        rows = list(rt.store.conn.execute(
            "SELECT a.action, o.name, a.outcome FROM world_actions a"
            " LEFT JOIN world_objects o ON o.id=a.object_id ORDER BY a.id"))
        assert rows, "没有产生真实动作"
        cont = Continuous(rt, c, KEY)
        cont.say("刚才在干什么？")
        p = reply_prompt()
        for r in rows:
            assert (r["name"] or "") in p, f"回复请求里没有真实对象 {r['name']}"

        d2, rt2, c2 = fresh()
        try:
            rt2.store.conn.execute("DELETE FROM world_actions")
            reset()
            Continuous(rt2, c2, KEY).say("刚才在干什么？")
            assert "activity_digest" not in reply_prompt()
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
        install(); reset()
        cont = Continuous(rt, c, KEY)
        cont.say("看看薄荷")
        r2 = cont.say("它现在怎么样？")
        assert r2["target"] == "plant_mint", r2
        p = reply_prompt()
        assert "看看薄荷" in p, "第二轮没有带上一轮内容"
        assert len(re.findall("用户：", p)) <= 8
        return "第二轮把「它」解析为 plant_mint，且请求里有第一轮原话"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C3
def work_goes_through_will() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.workspace.execute("write", "notes/brief.md", {"content": MATERIAL})
        rt.store.conn.execute(
            "INSERT INTO interests(object_id,state,weight,visits,since,last_touch)"
            " VALUES('book_field','maintained',0.75,3,?,?)",
            (rt.clock.now(), rt.clock.now()))
        cont = Continuous(rt, c, KEY)

        busy = cont.say("帮我总结 notes/brief.md，三条要点")
        assert str(busy["decision"]).startswith("negotiate"), busy["decision"]
        assert busy["work"] is None, "意愿没答应却执行了"
        outs = os.listdir(os.path.join(d, "out")) if os.path.isdir(os.path.join(d, "out")) else []
        assert not outs, f"协商状态下仍然产出 {outs}"

        rt.store.conn.execute("UPDATE interests SET state='suspended'")
        # 文件正文要单独授权；这里显式打开，验证「授权后可执行」这一半。
        cont2 = Continuous(rt, c, KEY, policy={"allow_file_text": True})
        ok = cont2.say("帮我总结 notes/brief.md，三条要点")
        assert ok["work"] and ok["work"]["ok"] is True, ok
        assert str(ok["decision"]).startswith(("accept", "接受")), ok["decision"]
        p = reply_prompt()
        assert "验收" in p and "已产出" in p, "回复里没有验收结果"
        return (f"忙时 negotiate 且不执行；授权后执行并验收通过（{ok['work']['path']}），"
                f"本轮 {ok['calls']} 次调用")
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C4
def correction_changes_behaviour_and_survives() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        cont = Continuous(rt, c, KEY)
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
    d, rt, c = fresh()
    try:
        install(); reset()
        cont = Continuous(rt, c, KEY)
        cont.say("你好")
        assert INDEX["n"] == 2

        FAIL["at"] = INDEX["n"] + 1
        before = assistant_count(rt.store)
        r = cont.say("还在吗")
        assert r.get("fault") == "model", r
        assert assistant_count(rt.store) == before, "失败时仍写了她的回复"
        assert "已到达服务端" in r["notice"], r["notice"]
        FAIL["at"] = None

        conn = ledger.connect()
        st = ledger.summary(conn)
        conn.execute("UPDATE grants SET attempt_cap=? WHERE id=?",
                     (st["attempts"], st["id"]))
        conn.commit(); conn.close()
        before_calls = INDEX["n"]
        r2 = cont.say("再说一句")
        assert r2.get("fault") == "budget", r2
        assert INDEX["n"] == before_calls, "额度用尽后仍在调用"
        conn = ledger.connect()
        assert ledger.summary(conn)["cap"] == st["attempts"], "额度被自动追加了"
        conn.close()
        return "模型失败不写假回复、措辞区分已送达；额度耗尽不发请求、不续额"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C6
def restart_keeps_the_thread() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        cont = Continuous(rt, c, KEY)
        cont.say("我在写一个关于潮汐的笔记")
        rt.close()
        rt2 = Runtime(d, offline=False, network_allow={("127.0.0.1", 7863)})
        try:
            CALLS.clear()
            cont2 = Continuous(rt2, c, KEY)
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
    install(); reset()
    os.environ["KAREN_MODEL_API_KEY"] = KEY
    cfgp = os.path.join(d, "model.json")
    h = Hub(d, model_config=cfgp, continuous=True, approved=False)
    try:
        assert h.live and h.continuous and not h.approved
        r = h.say("你好")
        assert INDEX["n"] == 0, f"未授权却发了 {INDEX['n']} 次"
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
        install(); reset()
        rt.store.append("user_message", "user", "human_testimony",
                        {"text": PRIVATE, "private": True})
        CALLS.clear()
        Continuous(rt, c, KEY).say("我们聊点别的")
        assert all(PRIVATE not in p for p in CALLS), "私人日记进了请求"
        return "私人条目在真实对话循环里也未外发"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C9
def file_text_blocked_by_default() -> str:
    """审计反例：批准「对话」不等于批准「文件正文」。"""
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.workspace.execute("write", "notes/brief.md", {"content": MATERIAL})
        cont = Continuous(rt, c, KEY)                 # 默认 allow_file_text=False
        r = cont.say("帮我总结 notes/brief.md，三条要点")
        assert r["work"] and r["work"].get("blocked") == "file_text", r
        assert INDEX["n"] == 2, f"阻塞时仍发了 {INDEX['n']} 次（应只有理解+回复）"
        assert not any(p.startswith("你在替另一个系统") for p in CALLS), "worker 被调用了"
        assert all("根腐迹象" not in p for p in CALLS), "文件正文外发了"
        assert not os.path.isdir(os.path.join(d, "out")), "阻塞时仍产出文件"
        return "默认不读文件：2 次调用（理解+回复），无 worker、无文件正文"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C10
def call_cap_is_real() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.workspace.execute("write", "notes/brief.md", {"content": MATERIAL})
        cont = Continuous(rt, c, KEY, policy={"allow_file_text": True})
        r = cont.say("帮我总结 notes/brief.md，三条要点")
        assert INDEX["n"] <= MAX_CALLS_PER_TURN, f"用了 {INDEX['n']} 次 > {MAX_CALLS_PER_TURN}"
        assert r["calls"] <= MAX_CALLS_PER_TURN
        assert r["work"] and r["work"]["ok"], r
        return f"工作链实际 {INDEX['n']} 次调用，上限 {MAX_CALLS_PER_TURN}"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C11
def second_call_failure_leaves_no_fake_reply() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        cont = Continuous(rt, c, KEY)
        before = assistant_count(rt.store)
        FAIL["at"] = 2                       # 理解成功，回复失败
        r = cont.say("你好")
        assert r.get("fault") == "model", r
        assert assistant_count(rt.store) == before, "回复失败却写了一条她的消息"
        assert "没有写成她的回复" in r["notice"], r["notice"]
        rows = list(rt.store.conn.execute(
            "SELECT payload FROM events WHERE kind='notice' ORDER BY id DESC LIMIT 3"))
        assert not any("……" in (json.loads(x["payload"]).get("text") or "")
                       for x in rows), "失败时写了省略号"
        return "第二次调用失败：无 assistant_message，说明区分「已理解、回复未生成」"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C12
def partial_work_receipt_survives() -> str:
    """工作已完成、回复失败：产物与验收要如实回执。"""
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.workspace.execute("write", "notes/brief.md", {"content": MATERIAL})
        cont = Continuous(rt, c, KEY, policy={"allow_file_text": True})
        # 理解(1) worker(2) reviewer(3) explain(4) 回复(5)：让第 5 次失败
        FAIL["at"] = 5
        r = cont.say("帮我总结 notes/brief.md，三条要点")
        assert r.get("fault") == "model", r
        assert r["work"] and r["work"]["ok"], r
        back = rt.workspace.execute("read", r["work"]["path"])
        assert "浇水" in (back.get("text") or ""), "产物读不回来"
        return "工作已完成但回复失败：返回 work 回执（路径+验收），不写假回复"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C13
def preview_matches_actual_first_call() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.store.append("user_message", "user", "human_testimony", {"text": "在吗"})
        rt.store.append("assistant_message", "karen", "self_report", {"text": "在。"})
        cont = Continuous(rt, c, KEY)
        pv = cont.preview("刚才在干什么？")
        assert INDEX["n"] == 0, "预览调用了模型"
        cont.say("刚才在干什么？")
        assert CALLS[0] == pv["understand_prompt"], "预览与实际理解请求不一致"
        import hashlib
        assert hashlib.sha256(CALLS[0].encode()).hexdigest() == pv["understand"]["sha256"]
        assert set(["decision", "evidence", "understanding"]).issubset(
            set(pv["reply"]["unknown"])), pv["reply"]
        # 发送前记录了清单：阶段、类别、字数、sha，且 sha 与实际请求一致
        rows = list(rt.store.conn.execute(
            "SELECT payload FROM events WHERE kind='notice' ORDER BY id"))
        egress = [json.loads(x["payload"]) for x in rows]
        egress = [e for e in egress if e.get("kind") == "egress"]
        assert len(egress) == 2, f"egress 记录 {len(egress)} 条"
        assert egress[0]["stage"] == "understand" and egress[0]["sha256"] == \
            pv["understand"]["sha256"], egress[0]
        assert any(b["class"] == "current_user" for b in egress[0]["blocks"])
        assert "text" not in egress[0], "egress 记录不应含原文"
        return "理解请求逐字一致（sha 相同）；回复阶段未知字段标明；发送前有 egress 清单"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C14
def preview_does_not_duplicate_current_line() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        rt.store.append("user_message", "user", "human_testimony", {"text": "第一句"})
        rt.store.append("assistant_message", "karen", "self_report", {"text": "第一答"})
        cont = Continuous(rt, c, KEY)
        pv = cont.preview("新的一句")
        turns = next(b for b in pv["understand"]["blocks"] if b["class"] == "recent_turns")
        assert turns["chars"] < 200, turns
        cont.say("新的一句")
        prompt = CALLS[0]
        assert prompt.count("新的一句") == 1, f"当前句出现 {prompt.count('新的一句')} 次"
        return "预览与实发都不重复当前句（历史里只有前两轮）"
    finally:
        rt.close()
        shutil.rmtree(d, ignore_errors=True)


# ---------------------------------------------------------------- C15
def oversized_turn_fails_without_calling() -> str:
    d, rt, c = fresh()
    try:
        install(); reset()
        cont = Continuous(rt, c, KEY, policy={"max_chars": 50})
        r = cont.say("长" * 400)
        assert r.get("fault") == "payload", r
        assert INDEX["n"] == 0, f"放不下却仍然调用了 {INDEX['n']} 次"
        assert rt.store.conn.execute(
            "SELECT COUNT(*) c FROM events WHERE kind='user_message'").fetchone()["c"] >= 1
        return "超出预算：明确失败、零调用，用户这句话仍留在记录里"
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
    check("C9", "文件正文默认禁发", file_text_blocked_by_default)
    check("C10", "单条消息调用上限成立", call_cap_is_real)
    check("C11", "第二次失败不留假回复", second_call_failure_leaves_no_fake_reply)
    check("C12", "部分工作完成仍给回执", partial_work_receipt_survives)
    check("C13", "预览等于实际第一次请求", preview_matches_actual_first_call)
    check("C14", "预览不重复当前句", preview_does_not_duplicate_current_line)
    check("C15", "超预算时不调用", oversized_turn_fails_without_calling)
    n = sum(1 for _, ok, _ in R if ok)
    print(f"\n{n}/{len(R)} passed")
    json.dump([{"id": i, "ok": ok, "detail": de} for i, ok, de in R],
              open(os.path.join(HERE, "continuous_results.json"), "w"),
              ensure_ascii=False, indent=1)
    return 0 if n == len(R) else 1


if __name__ == "__main__":
    sys.exit(main())
