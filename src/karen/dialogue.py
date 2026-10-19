"""Offline dialogue stand-in.

This is NOT a language model. It is a command interpreter with Chinese surface
forms, and when it does not recognise an utterance it says so instead of
improvising an answer. The whole point of labelling it is that a reviewer must
never mistake template output for conversation.

Free-text understanding is a real-model capability and is listed as a gap.
"""
from __future__ import annotations

import re

HELP = """离线替身支持的指令（不是自然语言理解）：
  清点                 列出工作区文件（真实读目录）
  检查 <路径>          读取文件并记录观测与回执
  写 <路径> :: <内容>   在沙箱内创建文件，写入后回读校验
  继续                 自主走一步：生成候选→比较→执行或休息
  事项                 查看待办与陈旧计划
  状态                 查看信念、工件、预算、账本
  更正 [ID] <说明>     更正一条信念，并重审依赖它的计划
  核对                 对结果未知的动作做协调（不自动重做）
  活动                 在世界里做一件事（自选，不需要指令）
  一天 [N]             连续走 N 步（默认 6）
  兴趣 / 评价 / 情绪    查看关切状态机、对象评价、当前调节量
  请求 <说明>          走意愿流程：接受 / 拒绝 / 协商
  申请 <单位> <用途>    提出资源申请；用「批准/拒绝 <ID>」答复
  日记 <内容>          写进私人空间（默认不导出不共享）
  私人 / 分享 <ID>      查看私人条目 / 标记可分享
  能力 / 派单 <目标>    能力档案 / 派单并做验收
  追踪 <决策ID>        查看某次选择的上下文与打分
  暂停 / 恢复 / 停止    运行控制
  退出"""


def parse(text: str) -> dict:
    t = text.strip()
    if not t:
        return {"cmd": "empty"}
    low = t.lower()
    if low in ("help", "？", "?") or t in ("帮助", "指令"):
        return {"cmd": "help"}
    if t in ("清点", "盘点", "看看", "列目录") or low in ("ls", "dir"):
        return {"cmd": "list"}
    if t in ("继续", "接着", "下一步") or low == "continue":
        return {"cmd": "continue"}
    if t in ("事项", "计划", "待办") or low in ("plans", "todo"):
        return {"cmd": "plans"}
    if t in ("核对", "对账", "协调") or low == "reconcile":
        return {"cmd": "reconcile"}
    if t in ("状态", "情况") or low == "status":
        return {"cmd": "status"}
    if t in ("暂停",):
        return {"cmd": "pause"}
    if t in ("恢复",):
        return {"cmd": "resume"}
    if t in ("停止", "关闭"):
        return {"cmd": "stop"}
    if t in ("退出", "exit", "quit"):
        return {"cmd": "exit"}

    m = re.match(r"^(?:检查|读|读取|核对)\s+(.+)$", t)
    if m:
        return {"cmd": "inspect", "target": m.group(1).strip()}

    m = re.match(r"^(?:写|创建|新建)\s+(\S+)\s*(?:::|\s)\s*(.+)$", t, re.S)
    if m:
        return {"cmd": "write", "target": m.group(1).strip(), "content": m.group(2)}

    m = re.match(r"^(?:更正|纠正|改一下)\s*[：:]?\s*(?:#?(\d+)\s*)?(.+)$", t, re.S)
    if m:
        return {"cmd": "correct", "belief_id": int(m.group(1)) if m.group(1) else None,
                "reason": m.group(2).strip()}

    if t in ("活动", "散步", "自由活动", "走走"):
        return {"cmd": "act"}
    m = re.match(r"^(?:一天|模拟日|过日子)\s*(\d+)?$", t)
    if m:
        return {"cmd": "day", "n": int(m.group(1)) if m.group(1) else 6}
    if t in ("情绪", "感受", "状态如何"):
        return {"cmd": "affect"}
    if t in ("兴趣", "关切"):
        return {"cmd": "interests"}
    if t in ("评价", "看法"):
        return {"cmd": "evaluations"}
    if t in ("能力", "能力档案"):
        return {"cmd": "capabilities"}
    if t in ("私人", "私人空间"):
        return {"cmd": "private_list"}
    m = re.match(r"^(?:日记|私人记录)\s*[：:]?\s*(.+)$", t, re.S)
    if m:
        return {"cmd": "private_write", "title": "随手记", "text": m.group(1)}
    m = re.match(r"^分享\s+(\S+)$", t)
    if m:
        return {"cmd": "share", "id": m.group(1)}
    m = re.match(r"^申请\s+(\d+)\s*(?:单位)?\s*(.+)$", t)
    if m:
        return {"cmd": "resource_request", "units": int(m.group(1)),
                "purpose": m.group(2).strip()}
    m = re.match(r"^(批准|拒绝)\s+(\S+)$", t)
    if m:
        return {"cmd": "decide_resource", "id": m.group(2),
                "approve": m.group(1) == "批准"}
    m = re.match(r"^(?:请求|想做)\s*(.+)$", t, re.S)
    if m:
        return {"cmd": "request", "text": m.group(1).strip(), "target": None, "cost": 2}
    m = re.match(r"^派单\s+(\S+)(?:\s+(ok|wrong_digest|no_artifact))?$", t)
    if m:
        return {"cmd": "delegate", "target": m.group(1), "mode": m.group(2) or "ok"}
    m = re.match(r"^(?:追踪|trace)\s+(\S+)$", t)
    if m:
        return {"cmd": "trace", "decision_id": m.group(1)}

    return {"cmd": "unparsed", "text": t}


UNPARSED = ("离线替身：这句话我没有对应的处理规则，因此不编造回答。"
            "输入「帮助」看可用指令；真正的自由对话需要接通已授权的模型，"
            "该接线当前未启用。")

PAUSED = "已暂停。没有新指令前不会执行任何动作。输入「恢复」继续。"
STOPPED = "已停止。状态已落盘，重启后可继续同一事项。"
