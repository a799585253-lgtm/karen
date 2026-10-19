"""A small living environment.

She is not a task router. This module gives her a room with objects whose state
actually changes: a book that has not been read yet, a plant that gets dry, a
puzzle that accumulates progress, a notebook she can write into. Every action
goes through the executor, produces an observation, and returns a consequence
vector that later feeds evaluation.

Nothing here decides what she likes. Objects start at zero evaluation.
"""
from __future__ import annotations

import json
import os

from .core import Clock, KarenError, new_id, canon
from .store import Store
from .workspace import Workspace

DIMS = ("curiosity", "competence", "care", "order")

# Actual text, so reading returns something rather than a page counter. The
# question on a page is what turns a reading into a live thread she can return
# to; it is content, not a scheduled task.
PAGES = {
    "book_field": [
        ("潮汐不是水的运动，是地球被月亮拉着变形。一天两次，是因为地球自转把"
         "同一个鼓包带过你头顶两次。", None),
        ("大潮出现在朔与望。太阳和月亮排成一线，两股力叠加；上弦下弦时互相抵消，"
         "所以潮差最小。", "为什么近海的大潮总比理论值晚一两天？"),
        ("潮汐摩擦让地球自转每世纪慢约 1.8 毫秒，角动量被转移给月球，月球每年"
         "远离约 3.8 厘米。", None),
        ("河口的地形会把潮波放大。芬迪湾潮差能到 16 米，因为湾口窄、湾顶浅，"
         "水被挤上去。", None),
        ("月相周期是 29.53 天，不是 27.3 天——后者是恒星月，前者要追上地球绕日"
         "公转多走的角。", "这两个周期差出来的两天，是怎么被古代历法吸收的？"),
        ("如果把潮汐能全部取出，地球自转会更快，但海岸生态会先崩。工程与生态在"
         "这里不是同一个时间尺度上的问题。", None),
    ],
    "book_letters": [
        ("第一封写于三月，说院子里的杏树今年开花早了十天，问对方那边是否也这样。"
         "没有寄出，信封上没贴邮票。", None),
        ("第二封只有半页。写到一半停住，最后一句是“我不知道该不该告诉你”，"
         "后面被划掉了。", "她划掉的那句原本要说什么？"),
        ("第三封夹了一片压干的叶子，叶脉清晰。信里说这是从两人一起走过的那条路上"
         "捡的，但没有写是哪条路。", None),
        ("最后一封有日期，没有称呼，也没有署名。只有一行：东西我都留着，你不用回来取。",
         "这些信为什么一封都没寄出？"),
    ],
}

# name -> (kind, room, initial state, natural dimension)
OBJECTS = {
    "book_field": ("book", "study",
                   {"pages": 6, "read": 0, "excerpt": "关于潮汐与月相的一本旧书。"}, "curiosity"),
    "book_letters": ("book", "study",
                     {"pages": 4, "read": 0, "excerpt": "一叠没有寄出的信，字迹很密。"}, "curiosity"),
    "plant_mint": ("plant", "window", {"moisture": 0, "leaves": 5}, "care"),
    "puzzle_ring": ("puzzle", "desk", {"progress": 0, "solved": 0}, "competence"),
    "notebook": ("notebook", "desk", {"entries": 0}, "order"),
    "shelf": ("shelf", "study", {"arranged": 0, "items": 7}, "order"),
}


# (kind, action) -> predicate on state. Declarative on purpose: a new object
# type adds a row, it does not add another `if` inside the executor.
PRECONDITIONS = {
    ("book", "read"): lambda s: s["read"] < s["pages"],
    ("puzzle", "attempt"): lambda s: not s.get("solved"),
    ("shelf", "arrange"): lambda s: not s.get("arranged"),
    # Saturated soil is physically unable to take water. This is a property of
    # pots, not a rule about mint: erroring here is what makes over-watering a
    # mistake with a consequence instead of an infinite negative loop.
    ("plant", "water"): lambda s: s["moisture"] < 3,
}


# What actually happened, stated as a category rather than a score. Facts are
# checkable against these; a score is not a fact.
def outcome_code(kind: str, action: str, before: dict, after: dict) -> str:
    if action == "water":
        return "water.excess" if before.get("moisture", 0) > 0 else "water.helpful"
    if action == "read":
        return "read.new_page" if after.get("read", 0) > before.get("read", 0) else "read.repeat"
    if action == "attempt":
        if after.get("solved") and not before.get("solved"):
            return "puzzle.solved"
        return "puzzle.progress" if after.get("progress", 0) > before.get("progress", 0) else "puzzle.repeat"
    if action == "arrange":
        return "shelf.arranged" if not before.get("arranged") else "shelf.repeat"
    if action == "write":
        return "notebook.write"
    return "inspect.state"


class World:
    def __init__(self, root: str, store: Store, clock: Clock | None = None):
        self.root = root
        self.store = store
        self.clock = clock or store.clock
        self.ws = Workspace(root, store, self.clock)

    # ---------------------------------------------------------------- setup
    def seed(self) -> int:
        n = 0
        for name, (kind, room, state, dim) in OBJECTS.items():
            cur = self.store.conn.execute(
                "SELECT id FROM world_objects WHERE id=?", (name,)).fetchone()
            if cur is None:
                self.store.conn.execute(
                    "INSERT INTO world_objects(id,room,name,kind,state,created_at)"
                    " VALUES(?,?,?,?,?,?)",
                    (name, room, name, kind, canon(state), self.clock.now()))
                n += 1
        for book, pages in PAGES.items():
            for i, (text, q) in enumerate(pages, 1):
                self.store.conn.execute(
                    "INSERT OR IGNORE INTO book_pages(object_id,page,text,question)"
                    " VALUES(?,?,?,?)", (book, i, text, q))
        return n

    def objects(self) -> list[dict]:
        out = []
        for r in self.store.conn.execute(
                "SELECT * FROM world_objects ORDER BY room, id"):
            d = dict(r)
            d["state"] = json.loads(d["state"])
            out.append(d)
        return out

    def get(self, name: str) -> dict | None:
        r = self.store.conn.execute("SELECT * FROM world_objects WHERE id=?", (name,)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["state"] = json.loads(d["state"])
        return d

    def _set_state(self, name: str, state: dict) -> None:
        self.store.conn.execute("UPDATE world_objects SET state=? WHERE id=?",
                                (canon(state), name))

    # ---------------------------------------------------------------- actions
    def actions_for(self, name: str) -> list[str]:
        """Only actions the object can still actually take.

        A finished book stays in the world, but "read" is no longer one of its
        actions: offering it lets a chooser pick a move that cannot change
        anything, which then reads as a failure the object did not cause.
        """
        obj = self.get(name)
        if obj is None:
            return []
        s = obj["state"]
        table = {"book": ["read"], "plant": ["water", "inspect"],
                 "puzzle": ["attempt", "inspect"], "notebook": ["write", "inspect"],
                 "shelf": ["arrange", "inspect"]}
        acts = list(table.get(obj["kind"], ["inspect"]))
        return [a for a in acts
                if PRECONDITIONS.get((obj["kind"], a), lambda _s: True)(s)]

    def act(self, name: str, action: str, params: dict | None = None) -> dict:
        """Perform one world action. Returns an outcome with a feedback vector.

        The feedback is computed from the state transition, not asserted by the
        caller: reading an already-read book yields less, and solving the puzzle
        is a different kind of event from nudging progress.
        """
        params = params or {}
        obj = self.get(name)
        if obj is None:
            raise KarenError("no such object", detail={"object": name})
        if action not in self.actions_for(name):
            raise KarenError("action not available", detail={"object": name, "action": action})
        before = dict(obj["state"])
        stamp = self.clock.now()
        finding = None
        question = None

        if obj["kind"] == "book" and action == "read":
            state = dict(before)
            page = min(state["read"] + 1, state["pages"])
            fresh = page > state["read"]
            state["read"] = page
            done = page >= state["pages"]
            row = self.store.conn.execute(
                "SELECT text, question FROM book_pages WHERE object_id=? AND page=?",
                (name, page)).fetchone()
            page_text = row["text"] if row else ""
            outcome_text = (f"第 {page}/{state['pages']} 页：{page_text}"
                            if fresh else f"第 {page} 页已经读过了")
            finding = page_text if fresh else None
            question = row["question"] if (row and fresh) else None
            fb = {"curiosity": 0.8 if fresh else -0.2, "competence": 0.0,
                  "care": 0.0, "order": 0.0}
            completed = done
        elif obj["kind"] == "plant" and action == "water":
            state = dict(before)
            state["moisture"] = min(state["moisture"] + 1, 3)
            state["leaves"] = min(state["leaves"] + (1 if before["moisture"] == 0 else 0), 8)
            outcome_text = (f"土变湿了，叶子 {state['leaves']} 片"
                            if before["moisture"] == 0 else "土还是湿的，浇多了")
            fb = {"care": 0.8 if before["moisture"] == 0 else -0.3,
                  "curiosity": 0.0, "competence": 0.0, "order": 0.0}
            completed = False
        elif obj["kind"] == "puzzle" and action == "attempt":
            state = dict(before)
            if state["solved"]:
                outcome_text = "已经解开了，再摆一遍也是同样的形状"
                fb = {d: 0.0 for d in DIMS}
                fb["competence"] = -0.2
            else:
                state["progress"] = min(state["progress"] + 1, 3)
                if state["progress"] >= 3:
                    state["solved"] = 1
                    outcome_text = "第三圈对上了，环扣住了"
                    fb = {"competence": 0.9, "curiosity": 0.3, "care": 0.0, "order": 0.0}
                    completed = True
                else:
                    outcome_text = f"差一点，进度 {state['progress']}/3"
                    fb = {"competence": 0.2, "curiosity": 0.1, "care": 0.0, "order": 0.0}
                    completed = False
            if state.get("solved"):
                completed = True
        elif obj["kind"] == "notebook" and action == "write":
            text = params.get("text") or ""
            if not text:
                raise KarenError("write needs text")
            state = dict(before)
            state["entries"] += 1
            path = f"notebook/entry-{state['entries']:03d}.md"
            self.ws.execute("write", path, {"content": text},
                            intent_key=f"notebook:{name}:{state['entries']}:{new_id('x')}")
            outcome_text = f"写下第 {state['entries']} 条，共 {len(text)} 字"
            fb = {"order": 0.7, "curiosity": 0.1, "competence": 0.0, "care": 0.0}
            completed = False
        elif obj["kind"] == "shelf" and action == "arrange":
            state = dict(before)
            state["arranged"] += 1
            outcome_text = f"按高度重排了一次（第 {state['arranged']} 次）"
            fb = {"order": 0.6 if before["arranged"] == 0 else -0.1,
                  "curiosity": 0.0, "competence": 0.0, "care": 0.0}
            completed = False
        else:  # inspect
            state = dict(before)
            outcome_text = f"看到 {obj['name']}：{canon(before)[:60]}"
            fb = {"curiosity": 0.3, "competence": 0.0, "care": 0.0, "order": 0.0}
            completed = False

        code = outcome_code(obj["kind"], action, before, state)
        self._set_state(name, state)
        eid = self.store.append("observation", "world", "simulator_observation",
                                {"object": name, "action": action,
                                 "before": before, "after": state,
                                 "code": code, "text": outcome_text},
                                episode="life")
        self.store.conn.execute(
            "INSERT INTO world_actions(object_id,action,outcome,event_id,at,outcome_code)"
            " VALUES(?,?,?,?,?,?)",
            (name, action, canon({"text": outcome_text, "feedback": fb, "code": code}),
             eid, stamp, code))

        # The conduit from consequence to next choice. Mean feedback, not
        # success/failure: an action that runs cleanly and does harm must end up
        # unattractive, and "it executed successfully" cannot carry that.
        # The outcome that matters for this object is its natural dimension, not
        # the average across four unrelated axes. Reading with curiosity 0.8 is
        # not "0.2 useful" because care and order did not move.
        mean_fb = fb[OBJECTS[name][3]]
        # Recency-weighted, so one clearly bad outcome changes the next choice.
        # A flat running average would let a long harmless history outvote the
        # thing that just went wrong.
        self.store.conn.execute(
            "INSERT INTO action_outcomes(object_id,action,n,mean,last_at)"
            " VALUES(?,?,1,?,?) ON CONFLICT(object_id,action) DO UPDATE SET"
            " mean=mean + 0.75*(excluded.mean - mean), n=n+1, last_at=excluded.last_at",
            (name, action, mean_fb, stamp))

        if finding:
            self.store.conn.execute(
                "INSERT INTO findings(at,object_id,page,text,event) VALUES(?,?,?,?,?)",
                (stamp, name, state.get("read"), finding, eid))
        if question:
            self.store.conn.execute(
                "INSERT INTO questions(at,text,status,source) VALUES(?,?,'open',?)",
                (stamp, question, name))

        return {"object": name, "action": action, "code": code, "text": outcome_text,
                "feedback": fb, "completed": completed, "event": eid,
                "before": before, "after": state, "dim": OBJECTS[name][3],
                "finding": finding, "question": question}


def feedback_scalar(fb: dict, dim: str) -> float:
    """The value V1 consumes for one object's dimension.

    It reads that dimension only. Averaging across dimensions would let a good
    reading session raise how much she cares about the plant, which is exactly
    the kind of bleed the contract forbids.
    """
    return max(-1.0, min(1.0, float(fb.get(dim, 0.0))))
