"""谈话判断：把理解结果 + 居民真实状态，换成这一轮可审计的立场。

不是人格模块，也不写状态：只读 interests/projects/boundaries/affect/commitments，
产出一个 stance、依据、以及这轮需要哪些已确认事实。模型措辞不能反写这里。
"""
from __future__ import annotations

import re

STANCES = ("answer_hypothetical", "comment_on_quote", "consider_evaluation",
           "stay_and_chat", "reflect_on_identity", "share_own_intent",
           "engage_curious", "engage_neutral")


def judge(store, projects, u: dict, *, affect: dict, interests: list[dict],
          boundaries: list[dict], running: list[dict]) -> dict:
    act = (u.get("discourse") or "chat").strip()
    need = (u.get("need") or "none").strip()
    focus = (u.get("focus") or "").strip()
    basis: list[str] = []
    facts: list[str] = []

    if act == "hypothetical":
        stance = "answer_hypothetical"
        basis.append("这是假设/反应提问，不是已发生的评价")
    elif act == "quotation":
        stance = "comment_on_quote"
        basis.append("这是转述别人的话，不是用户此刻的评价")
    elif act == "evaluation_actual":
        stance = "consider_evaluation"
        basis.append("这是用户此刻的真实评价，需要给出自己的反应")
    elif need == "chat":
        stance = "stay_and_chat"
        basis.append("对方说只想聊一会儿")
        if running:
            basis.append(f"手上有未完成项目：{running[0]['title']}（可以先不推进）")
        else:
            basis.append("当前没有必须马上推进的项目")
    elif re.search(r"(名字|叫什么|称呼)", focus):
        stance = "reflect_on_identity"
        basis.append("对方在谈名字/身份，没有既定偏好")
        facts.append("identity")
    elif re.search(r"(想做什么|打算|想干|接下来)", focus):
        stance = "share_own_intent"
        basis.append("对方在问意愿；依据是现有兴趣与项目缺口，不是义务")
    elif interests:
        stance = "engage_curious"
        basis.append("有维持中的兴趣：" + "、".join(i.get("object_id") or "" for i in interests[:2]))
    else:
        stance = "engage_neutral"
        basis.append("没有明显偏好，按当前话题如实回应")

    if boundaries:
        basis.append("有生效边界：" + "；".join((b.get("claim") or "")[:40]
                                               for b in boundaries[:2]))
    if affect.get("uncertainty", 0) >= 0.6:
        basis.append("当前不确定感较高，表达上保守一点")
    if interests:
        facts.append("interests")
    if running:
        facts.append("projects")
    facts.append("affect_words" if act in ("chat", "question") else "affect_brief")

    return {"stance": stance, "basis": "；".join(basis),
            "needs": facts, "confidence": 0.6 if act in ("chat", "question") else 0.8}
