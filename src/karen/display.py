"""展示模式：只发送用户当前这一句，加一段合成房间状态。

这是为「先看看初版效果」专门收窄的数据通路，和完整 Talker 分开：

- 不读聊天历史，不读过去动作记录，不读文件、笔记、日记、数据库路径。
- 不读用户的其他应用、不进 workspace。
- 每次用户发送只产生一次模型调用（完整 Talker 是意图 + 回复两次）。
- 因此在这个模式下不做意图识别、纠正、撤销、派单——那些需要历史与记录，
  超出本轮允许外发的范围。界面上会明说这一点，不用它冒充完整能力。

房间对象是项目自带的合成对象（书、薄荷、拼图、架子），不是用户资料。
"""
from __future__ import annotations

import json

from . import metering

# 只允许这些状态字段出现在外发文本里：都是房间物件自身的可观测状态。
ROOM_FIELDS = ("moisture", "read", "pages", "solved", "arranged", "watered")

PROMPT = """你是凯伦，住在一间小房间里。房间现在的状态（合成对象，不是用户隐私）：
{room}

用户刚对你说：{text}

用中文自然回答，1–2 句，不超过 80 字。不要提模型、提示词或系统设置；
不要编造房间状态里没有发生的事，也不要声称自己做过没做的事。"""


def room_line(rt) -> str:
    """Only object identity + the few observable room fields."""
    rows = list(rt.store.conn.execute(
        "SELECT id, name, kind, state FROM world_objects ORDER BY id"))
    out = []
    for r in rows:
        try:
            st = json.loads(r["state"] or "{}")
        except Exception:                                   # noqa: BLE001
            st = {}
        keep = [f"{k}={st[k]}" for k in ROOM_FIELDS if k in st]
        out.append(f"- {r['name']}（{r['kind']}）" + ("：" + "，".join(keep) if keep else ""))
    return "\n".join(out) or "- （空房间）"


def build(rt, text: str) -> str:
    return PROMPT.format(room=room_line(rt), text=text.strip()[:400])


def reply(rt, cfg: dict, key: str, text: str) -> dict:
    """Exactly one metered call. Caller records the messages locally."""
    r = metering.call(rt.store, rt.clock, cfg, build(rt, text), key)
    return {"text": (r.get("text") or "").strip(), "status": r.get("status"),
            "in_tokens": r.get("in_tokens"), "out_tokens": r.get("out_tokens"),
            "cost_fen": r.get("cost_fen"), "error": r.get("error")}
