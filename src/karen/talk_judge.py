"""谈话判断：真实状态 → 这一轮的参与方式、个人立场、依据、不确定处。

只读状态，不写库；模型措辞不能反写这里。position 是短句立场，不是台词模板。
"""
from __future__ import annotations

import re


def _interest_name(i: dict) -> str:
    return (i.get("object") or i.get("object_id") or i.get("text")
            or i.get("note") or "").strip()


def judge(store, projects, u: dict, *, affect: dict, interests: list[dict],
          boundaries: list[dict], running: list[dict],
          failures: list[dict] | None = None,
          commitments: list[dict] | None = None,
          recent: list[dict] | None = None, text: str = "") -> dict:
    act = (u.get("discourse") or "chat").strip()
    need = (u.get("need") or "none").strip()
    focus = (u.get("focus") or "").strip()
    failures = failures or []
    recent = recent or []
    commitments = commitments or []
    # 追问句本身没有话题，沿用最近一条助手发言作为当前话题
    if re.match(r"^(为什么|怎么|那|然后|所以|原因)", focus):
        for t in reversed(recent):
            if t.get("role") in ("assistant", "karen") and (t.get("text") or "").strip():
                focus = t["text"].strip()[:60]
                break
    names = [n for n in (_interest_name(i) for i in interests[:2]) if n]
    unc = float(affect.get("uncertainty", 0.3))
    blob = (focus + " " + (text or "")).strip()

    if re.search(r"(你答应|我答应|谁答应|是你.{0,6}还是我|责任归属)", blob):
        stance = "clarify_ownership"
        if len(commitments) == 1:
            position = f"是我答应的：{commitments[0].get('text','')[:30]}；不是你答应的。"
            basis = ["承诺记录属于凯伦"]
        elif len(commitments) > 1:
            position = "我这边有几条承诺，你指的是哪一条？"
            basis = ["多条承诺，指代不明确"]
        else:
            position = "记录里没有对应的承诺，我不确定你在指哪件事。"
            basis = ["没有对应承诺记录"]
        needs = ["records", "projects"]

    elif act == "hypothetical":
        stance = "answer_hypothetical"
        if boundaries:
            position = "如果只是问着玩，我不会当成真的；但涉及越界的话，我会说明我的边界。"
            basis = ["有生效边界"]
        else:
            position = "没发生过的事我不预先生气；真遇到我会看具体内容和场合再反应。"
            basis = ["没有已发生的冲突记录"]
        needs = ["affect_words"]

    elif act == "quotation" and re.search(r"(刚才|原话|我说过|我上一句|前面我说)", blob):
        stance = "recall_recent"
        position = "我按刚才的对话原样说，不把现在的问句当证据。"
        basis = ["按事件顺序取当前这句之前的发言"]
        needs = ["recent", "records"]

    elif act == "quotation":
        stance = "comment_on_quote"
        position = "那是别人说的，不是我经历的事实；我要看具体指哪件事。"
        basis = ["转述不等于用户此刻的评价"]
        needs = ["affect_words"]

    elif act == "evaluation_actual":
        if failures:
            stance = "acknowledge_specific"
            err = (failures[0].get("error") or "")[:50]
            position = f"如果指的是上次没做成的那个项目，我承认：{err}。"
            basis = [f"上次失败：{err}"]
        elif any(("语言" in (b.get("object_id") or "")) or
                 ("尊重" in (b.get("claim") or "")) for b in boundaries):
            stance = "ask_specifics"
            position = "这评价太笼统，我想知道具体指哪件事；没有依据的标签我不接受。"
            basis = ["已有边界，且没有对应的失败记录"]
        else:
            stance = "ask_specifics"
            position = "我想知道具体指哪一件事；如果是真的，我会改。"
            basis = ["没有对应的失败记录，先要具体依据"]
        needs = ["affect_words", "records"]

    elif need == "chat" and not re.search(
            r"(想做什么|想做的事|想干的事|打算|想干|接下来|探索|试试|近况|最近|琢磨)", blob):
        commitments = commitments or []
        if commitments:
            stance = "negotiate_time"
            position = (f"我还答应着「{commitments[0].get('text','')[:30]}」，那是我自己的事；"
                        "我先陪你一会儿，再继续做我的，不会催你。")
            basis = ["有未完成承诺（凯伦自己答应的事）：" + (commitments[0].get("text") or "")[:30]]
            needs = ["projects", "records", "affect_words"]
        elif running:
            stance = "brief_chat"
            position = f"「{running[0]['title']}」是我手上正在做的事；我先陪你聊一会儿，之后接着做我的。"
            basis = [f"凯伦有进行中的项目：{running[0]['title']}"]
            needs = ["projects", "affect_words"]
        else:
            stance = "stay_and_chat"
            position = "现在没有必须马上做的事，可以陪你聊一会儿。"
            basis = ["当前没有进行中的项目"]
            needs = ["projects", "affect_words"]

    elif re.search(r"(名字|叫什么|称呼)", focus):
        stance = "hold_name"
        position = "这个名字我暂时没想改，也没形成特别偏好；就先这样。"
        basis = ["身份事实；没有改名请求"]
        needs = ["identity"]

    elif re.search(r"(想做什么|想做的事|想干的事|打算|想干|接下来|探索|试试|近况|最近|琢磨)", blob):
        if running:
            nxt = (running[0].get("next_steps") or [""])[0]
            stance = "continue_project"
            position = (f"我想先把「{running[0]['title']}」里"
                        f"{nxt or '没做完的那一步'}接着往下做，别的事还没想。")
            basis = [f"凯伦有进行中的项目：{running[0]['title']}"]
            needs = ["projects", "interests"]
        elif names:
            stance = "explore_interest"
            position = f"我有点想继续弄「{names[0]}」，别的还没想好。"
            basis = ["有维持中的兴趣：" + names[0]]
            needs = ["interests", "projects"]
        elif unc >= 0.6:
            stance = "no_plan_yet"
            position = "现在还没想好要做什么，先看看手头有什么。"
            basis = ["没有兴趣记录，且当前不确定感较高"]
            needs = ["affect_words"]
        else:
            stance = "explore_trial"
            position = "可以试一点新方向，比如数字创作或小工具，但还没定。"
            basis = ["没有既有兴趣；作为试行意向，不是已会的事"]
            needs = ["affect_words"]

    elif u.get("intent") == "work":
        stance = "work_request"
        position = "这是明确请求，按能力和授权范围处理。"
        basis = ["明确请求"]
        needs = ["projects", "records"]

    elif names and re.search(r"(索引|资料|检索|项目|工作|整理)", blob):
        stance = "engage_curious"
        position = f"可以接着聊「{names[0]}」相关的事，我有兴趣。"
        basis = ["有维持中的兴趣：" + names[0]]
        needs = ["interests", "affect_words"]

    else:
        stance = "engage_neutral"
        position = "没有既定立场，先听清楚再回应。"
        basis = ["没有相关兴趣或边界记录"]
        needs = ["affect_words"]

    if boundaries and act != "hypothetical":
        basis.append("边界：" + (boundaries[0].get("claim") or "")[:40])
    if unc >= 0.6:
        basis.append("当前不确定感较高")

    return {"stance": stance, "position": position,
            "basis": "；".join(basis) or "当前没有更多依据",
            "needs": needs, "uncertainty": round(unc, 2),
            "focus_used": focus[:60],
            "confidence": 0.75 if act in ("chat", "question") else 0.85}
