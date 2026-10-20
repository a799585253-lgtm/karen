"""A real executor over a restricted directory.

Three rules this module exists to enforce, each of which was violated in the
first cut and is now covered by a regression test:

1. An observation is not an effect. Re-reading a file must produce a new
   observation even when the arguments are identical. Merging them returns a
   receipt from a different moment, and a belief then mixes old bytes with new
   content. Only effectful actions are content-addressed and replayable.

2. Success is not a status you set before the evidence exists. The observation
   event, the execution receipt, the source receipt, the artifact row and the
   `succeeded` marker commit in one transaction. A crash loses all of them or
   none.

3. An unknown outcome is not a licence to redo the action. `reconcile()` looks
   at the world and at the declared intent and classifies the result as
   completed / no_effect / conflict before anything is retried.

Path handling: the target is resolved with realpath and must stay under the
sandbox root, so a symlink pointing outside is caught rather than followed.
"""
from __future__ import annotations

import json
import os
import time

from .core import (Clock, ConflictingDuplicate, InvalidSchema, OutcomeUnknown,
                   SandboxViolation, Unauthorized, atomic_write, canon, new_id,
                   sha256_bytes, sha256_text)
from .store import Store

DEFAULT_GRANT = {"ops": ["list", "read", "write", "hash"], "max_bytes": 256 * 1024,
                 "max_entries": 500}

OBSERVATIONS = {"read", "hash", "list"}
EFFECTS = {"write"}


class Workspace:
    def __init__(self, root: str, store: Store, clock: Clock | None = None):
        self.root = os.path.realpath(root)
        os.makedirs(self.root, exist_ok=True)
        self.store = store
        self.clock = clock or store.clock

    # ---------------------------------------------------------------- safety
    def _resolve(self, target: str) -> str:
        if not target:
            raise SandboxViolation("empty target")
        if os.path.isabs(target):
            raise SandboxViolation("absolute path refused", detail={"target": target})
        if "\x00" in target:
            raise SandboxViolation("NUL byte in path")
        joined = os.path.realpath(os.path.join(self.root, target))
        if joined != self.root and not joined.startswith(self.root + os.sep):
            raise SandboxViolation("path escapes sandbox",
                                   detail={"target": target, "resolved": joined})
        return joined

    # ---------------------------------------------------------------- enumerate
    PRIVATE_SEGMENTS = {"private", ".private"}

    def _is_private_rel(self, rel: str) -> bool:
        return any(seg in self.PRIVATE_SEGMENTS for seg in rel.split(os.sep))

    def public_walk(self, target: str = ".", *, want_text: bool = False,
                    max_files: int = 200, max_bytes: int = 2 * 1024 * 1024) -> dict:
        """枚举可公开处理的文件：拒绝符号链接逃逸、默认排除 private 子树、限量。

        所有路径都走 realpath 校验；顶层符号链接目录直接不进入。
        返回 truncated 标记，调用方必须如实说明"只处理了一部分"。
        """
        base = self._resolve(target)
        rows: list[dict] = []
        skipped: list[str] = []
        total = 0
        truncated = False
        for dirpath, dirs, files in os.walk(base, followlinks=False):
            keep = []
            for d in sorted(dirs):
                full = os.path.join(dirpath, d)
                rel = os.path.relpath(full, self.root)
                if d in self.PRIVATE_SEGMENTS or os.path.islink(full):
                    skipped.append(rel)
                    continue
                keep.append(d)
            dirs[:] = keep
            for name in sorted(files):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, self.root)
                if self._is_private_rel(rel) or os.path.islink(full):
                    skipped.append(rel)
                    continue
                real = os.path.realpath(full)
                if not real.startswith(self.root + os.sep):
                    skipped.append(rel)
                    continue
                try:
                    size = os.path.getsize(full)
                except OSError:
                    skipped.append(rel)
                    continue
                if len(rows) >= max_files or total + size > max_bytes:
                    truncated = True
                    break
                total += size
                row = {"path": rel, "bytes": size, "lines": None}
                if want_text:
                    try:
                        body = open(real, encoding="utf-8", errors="ignore").read()
                    except OSError:
                        skipped.append(rel)
                        continue
                    row["text"] = body
                    row["lines"] = body.count("\n") + 1
                rows.append(row)
            if truncated:
                break
        return {"files": rows, "skipped": skipped, "truncated": truncated,
                "bytes": total}

    def public_text(self, target: str, *, max_bytes: int = 512 * 1024) -> str:
        """读一个可公开文件（拒绝 private 与符号链接逃逸）。"""
        full = self._resolve(target)
        rel = os.path.relpath(full, self.root)
        if self._is_private_rel(rel) or os.path.islink(full):
            raise SandboxViolation("private or symlinked path refused",
                                   detail={"target": target})
        with open(full, encoding="utf-8", errors="ignore") as f:
            return f.read(max_bytes)

    def _check_grant(self, grant: dict, op: str) -> None:
        if op not in grant.get("ops", []):
            raise Unauthorized(f"operation {op!r} not granted",
                               detail={"op": op, "granted": grant.get("ops", [])})

    # ---------------------------------------------------------------- execute
    def execute(self, action: str, target: str, params: dict | None = None, *,
                grant: dict | None = None, intent_key: str | None = None,
                episode: str | None = None) -> dict:
        params = params or {}
        grant = grant or DEFAULT_GRANT
        self._check_grant(grant, action)

        if action in OBSERVATIONS:
            # A fresh intent every time. An observation has no side effect, so
            # there is nothing to be idempotent about; the only correct answer
            # to "read it again" is a new reading of the current bytes.
            intent_id = self._new_intent(action, target, params,
                                         intent_key or f"obs:{new_id('i')}", episode)
            return self._run(intent_id, action, target, params, episode)

        if action not in EFFECTS:
            raise InvalidSchema("unknown action", detail={"action": action})

        key = intent_key or sha256_text(f"{action}|{target}|{_canon_params(params)}")
        prior = self.store.conn.execute("SELECT * FROM intents WHERE intent_key=?", (key,)).fetchone()
        if prior is None:
            intent_id = self._new_intent(action, target, params, key, episode)
            return self._run(intent_id, action, target, params, episode)

        if (prior["action"] != action or prior["target"] != target
                or prior["params"] != _canon_params(params)):
            raise ConflictingDuplicate("same intent key, different parameters",
                                       detail={"key": key, "prior": prior["action"],
                                               "now": action})
        last = self.store.conn.execute(
            "SELECT * FROM attempts WHERE intent_id=? ORDER BY attempt_no DESC LIMIT 1",
            (prior["id"],)).fetchone()
        if last is None:
            return self._run(prior["id"], action, target, params, episode)
        if last["status"] == "succeeded":
            return self._replay(prior, last)
        if last["status"] == "unknown":
            # Retrying would silently overwrite whatever the interrupted attempt
            # may have done, including edits made since then.
            raise OutcomeUnknown("previous attempt has an unknown outcome; reconcile first",
                                 detail={"intent_id": prior["id"], "attempt_id": last["id"]})
        return self._run(prior["id"], action, target, params, episode)

    def _new_intent(self, action: str, target: str, params: dict, key: str,
                    episode: str | None) -> str:
        intent_id = new_id("intent")
        with self.store.tx() as c:
            eid = self.store.append("intent", "executor", "model_inference",
                                    {"action": action, "target": target, "params": params,
                                     "intent_key": key}, conn=c)
            c.execute("INSERT INTO intents(id,intent_key,action,target,params,declared_at,event_id)"
                      " VALUES(?,?,?,?,?,?,?)",
                      (intent_id, key, action, target, _canon_params(params),
                       self.clock.now(), eid))
        return intent_id

    def _replay(self, prior, last) -> dict:
        r = self.store.conn.execute("SELECT * FROM execution_receipts WHERE attempt_id=?",
                                    (last["id"],)).fetchone()
        return {"duplicate": True, "intent_id": prior["id"], "attempt_id": last["id"],
                "exit_code": 0,
                "observation_event": r["observation_event"] if r else None,
                "artifact": {"target": prior["target"],
                             "sha256": r["post_read_sha"] if r else None,
                             "bytes": r["bytes"] if r else None},
                "observed_at": last["ended_at"],
                "summary": "replayed from receipt",
                "receipt": dict(r) if r else None}

    # ---------------------------------------------------------------- run
    def _run(self, intent_id: str, action: str, target: str, params: dict,
             episode: str | None) -> dict:
        n = self.store.conn.execute(
            "SELECT COALESCE(MAX(attempt_no),0) n FROM attempts WHERE intent_id=?",
            (intent_id,)).fetchone()["n"] + 1
        attempt_id = new_id("attempt")
        self.store.append("attempt_started", "executor", "model_inference",
                          {"attempt_id": attempt_id, "intent_id": intent_id,
                           "action": action, "target": target, "attempt_no": n},
                          episode=episode)
        self.store.conn.execute(
            "INSERT INTO attempts(id,intent_id,attempt_no,started_at,status)"
            " VALUES(?,?,?,?,'running')", (attempt_id, intent_id, n, self.clock.now()))

        try:
            result = self._dispatch(action, target, params)
        except Exception as e:                                   # noqa: BLE001
            code = getattr(e, "code", "INTERNAL")
            with self.store.tx() as c:
                c.execute("UPDATE attempts SET status='failed', ended_at=?, error_code=?,"
                          " detail=? WHERE id=?",
                          (self.clock.now(), code, canon({"error": str(e)[:400]}), attempt_id))
                self.store.append("attempt_finished", "executor", "external_observation",
                                  {"attempt_id": attempt_id, "status": "failed",
                                   "error_code": code, "message": str(e)[:400]},
                                  episode=episode, conn=c)
            raise

        post = self._post_read(action, target, result)
        if post.get("mismatch"):
            with self.store.tx() as c:
                c.execute("UPDATE attempts SET status='unknown', ended_at=?,"
                          " error_code='OUTCOME_UNKNOWN' WHERE id=?",
                          (self.clock.now(), attempt_id))
                self.store.append("attempt_finished", "executor", "external_observation",
                                  {"attempt_id": attempt_id, "status": "unknown",
                                   "reason": "post-read digest mismatch",
                                   "expected": result.get("sha256"),
                                   "observed": post.get("sha256")},
                                  episode=episode, conn=c)
            raise OutcomeUnknown("post-read digest mismatch", detail={"attempt_id": attempt_id})

        self._fault_point("after_io")

        # One timestamp for the commit and for the value returned to the caller,
        # so a replay of this call reports the same moment it first did.
        ended = self.clock.now()
        # One transaction: evidence first, status last, same commit. A crash here
        # leaves the attempt `running`, which recovery turns into `unknown` --
        # never into a `succeeded` row with no receipt behind it.
        with self.store.tx() as c:
            eid = self.store.append(
                "observation", "executor", "external_observation",
                {"attempt_id": attempt_id, "action": action, "target": target,
                 "sha256": post.get("sha256"), "bytes": result.get("bytes"),
                 "line_count": result.get("line_count"),
                 "summary": (result.get("summary") or "")[:400]},
                episode=episode, conn=c)
            c.execute("INSERT INTO execution_receipts(attempt_id,exit_code,sandbox_root,"
                      "artifact_sha,bytes,post_read_sha,observation_event,detail)"
                      " VALUES(?,?,?,?,?,?,?,?)",
                      (attempt_id, 0, self.root, result.get("sha256"), result.get("bytes"),
                       post.get("sha256"), eid,
                       canon({"action": action, "target": target, "method": "filesystem"})))
            c.execute("INSERT INTO source_receipts(event_id,method,environment,target,exit_code,"
                      "content_sha256,observed_bytes,verifier,verified_at,detail)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (eid, "post_read_digest", "filesystem_workspace", target, 0,
                       post.get("sha256"), result.get("bytes"), "executor",
                       self.clock.now(), canon({"root": self.root})))
            if post.get("sha256"):
                c.execute("INSERT INTO artifacts(event_id,path,sha256,bytes,media_type,created_at)"
                          " VALUES(?,?,?,?,?,?)",
                          (eid, target, post["sha256"], result.get("bytes") or 0,
                           "text/plain; charset=utf-8", self.clock.now()))
            c.execute("UPDATE attempts SET status='succeeded', ended_at=? WHERE id=?",
                      (ended, attempt_id))
            self.store.append("attempt_finished", "executor", "external_observation",
                              {"attempt_id": attempt_id, "status": "succeeded",
                               "observation_event": eid}, episode=episode, conn=c)

        return {"duplicate": False, "intent_id": intent_id, "attempt_id": attempt_id,
                "exit_code": 0, "observation_event": eid,
                "artifact": {"target": target, "sha256": post.get("sha256"),
                             "bytes": result.get("bytes")},
                "line_count": result.get("line_count"),
                "text": result.get("text"),
                "entries": result.get("entries"),
                "observed_at": ended,
                "summary": result.get("summary")}

    def _fault_point(self, name: str) -> None:
        """Crash-injection seam for tests. Inert unless KAREN_FAULT names this
        exact point, so production behaviour is unchanged."""
        if os.environ.get("KAREN_FAULT") != name:
            return
        marker = os.environ.get("KAREN_FAULT_MARKER")
        if marker:
            with open(marker, "w") as f:
                f.write(name)
        time.sleep(float(os.environ.get("KAREN_FAULT_SLEEP", "30")))

    # ---------------------------------------------------------------- ops
    def _dispatch(self, action: str, target: str, params: dict) -> dict:
        path = self._resolve(target)
        if action == "list":
            if not os.path.isdir(path):
                raise InvalidSchema("list target is not a directory", detail={"target": target})
            entries = []
            for name in sorted(os.listdir(path))[:DEFAULT_GRANT["max_entries"]]:
                p = os.path.join(path, name)
                entries.append({"name": name, "dir": os.path.isdir(p),
                                "bytes": os.path.getsize(p) if os.path.isfile(p) else None})
            return {"bytes": None, "sha256": None, "line_count": None,
                    "entries": entries,
                    "summary": f"{len(entries)} entries: "
                               + ", ".join(e["name"] for e in entries[:8])}
        if action in ("read", "hash"):
            if not os.path.isfile(path):
                raise InvalidSchema(f"{action} target is not a file", detail={"target": target})
            data = open(path, "rb").read()
            text = data.decode("utf-8", "replace")
            lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
            return {"bytes": len(data), "sha256": sha256_bytes(data),
                    "line_count": lines, "text": text, "summary": text[:400]}
        if action == "write":
            content = params.get("content")
            if not isinstance(content, str):
                raise InvalidSchema("write requires string content")
            data = content.encode("utf-8")
            if len(data) > DEFAULT_GRANT["max_bytes"]:
                raise InvalidSchema("content exceeds max_bytes",
                                    detail={"bytes": len(data),
                                            "max": DEFAULT_GRANT["max_bytes"]})
            os.makedirs(os.path.dirname(path) or self.root, exist_ok=True)
            atomic_write(path, data)
            return {"bytes": len(data), "sha256": sha256_bytes(data), "line_count": None,
                    "text": content, "summary": f"wrote {len(data)} bytes"}
        raise InvalidSchema("unknown action", detail={"action": action})

    def _post_read(self, action: str, target: str, result: dict) -> dict:
        if action in ("read", "hash"):
            return {"sha256": result.get("sha256"), "mismatch": False}
        if action == "list":
            return {"sha256": None, "mismatch": False}
        path = self._resolve(target)
        try:
            data = open(path, "rb").read()
        except OSError as e:
            return {"sha256": None, "mismatch": True, "error": str(e)}
        got = sha256_bytes(data)
        return {"sha256": got, "mismatch": got != result.get("sha256")}

    # ---------------------------------------------------------------- reconcile
    def reconcile(self, attempt_id: str) -> dict:
        """Decide what an interrupted attempt actually did, from the world.

        For a write the intent carries the content, so the expected digest is
        recomputable without any receipt. That is what makes completed vs
        conflict decidable rather than a guess.

        A reconciliation does NOT back-date a receipt that was lost. It records a
        new observation, taken now, which says what was observed at recovery
        time -- "the target currently holds the intended bytes". That is weaker
        than "this attempt completed the write", and the payload says so. The
        receipt it creates is marked recovered so a replay cannot present it as
        the original execution record.
        """
        a = self.store.conn.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if a is None:
            raise InvalidSchema("unknown attempt", detail={"attempt_id": attempt_id})

        # Idempotent: reconciling an already-reconciled attempt must not create a
        # second success or a second receipt.
        if a["status"] == "succeeded":
            r = self.store.conn.execute(
                "SELECT * FROM execution_receipts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if r is not None:
                return {"attempt_id": attempt_id, "verdict": "already_succeeded",
                        "observation_event": r["observation_event"],
                        "sha256": r["post_read_sha"], "bytes": r["bytes"],
                        "recovered": bool(json.loads(r["detail"] or "{}").get("recovered"))}

        intent = self.store.conn.execute("SELECT * FROM intents WHERE id=?",
                                         (a["intent_id"],)).fetchone()
        params = json.loads(intent["params"]) if intent else {}
        target = intent["target"] if intent else ""
        path = self._resolve(target) if target else None

        if intent and intent["action"] == "write":
            expected = sha256_bytes(str(params.get("content", "")).encode("utf-8"))
            if path is None or not os.path.exists(path):
                verdict, detail = "no_effect", {"expected_sha": expected, "found": None}
                found_bytes, found_lines = None, None
            else:
                data = open(path, "rb").read()
                actual = sha256_bytes(data)
                found_bytes = len(data)
                text = data.decode("utf-8", "replace")
                found_lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
                if actual == expected:
                    verdict, detail = "completed", {"expected_sha": expected, "found": actual}
                else:
                    verdict, detail = "conflict", {"expected_sha": expected, "found": actual}
        else:
            verdict, detail = "unknown", {"reason": "no reconcilable effect for this action"}
            found_bytes, found_lines = None, None

        now = self.clock.now()
        with self.store.tx() as c:
            eid = None
            if verdict == "completed":
                eid = self.store.append(
                    "observation", "executor", "external_observation",
                    {"attempt_id": attempt_id, "action": intent["action"], "target": target,
                     "sha256": detail["found"], "bytes": found_bytes,
                     "line_count": found_lines,
                     "summary": "恢复时读取目标，内容与意图一致",
                     "reconciliation": True,
                     "note": "这是恢复时刻的观测，不证明原动作何时由谁完成"},
                    conn=c)
                c.execute("INSERT INTO execution_receipts(attempt_id,exit_code,sandbox_root,"
                          "artifact_sha,bytes,post_read_sha,observation_event,detail)"
                          " VALUES(?,?,?,?,?,?,?,?)",
                          (attempt_id, 0, self.root, detail["found"], found_bytes,
                           detail["found"], eid,
                           canon({"action": intent["action"], "target": target,
                                  "method": "reconciliation", "recovered": True})))
                c.execute("INSERT INTO source_receipts(event_id,method,environment,target,"
                          "exit_code,content_sha256,observed_bytes,verifier,verified_at,detail)"
                          " VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (eid, "reconciliation_read", "filesystem_workspace", target, 0,
                           detail["found"], found_bytes, "executor", now,
                           canon({"reconciled_attempt": attempt_id})))
                if found_bytes is not None:
                    c.execute("INSERT INTO artifacts(event_id,path,sha256,bytes,media_type,"
                              "created_at) VALUES(?,?,?,?,?,?)",
                              (eid, target, detail["found"], found_bytes,
                               "text/plain; charset=utf-8", now))
            new_status = {"completed": "succeeded", "no_effect": "failed",
                          "conflict": "unknown", "unknown": "unknown"}[verdict]
            c.execute("UPDATE attempts SET status=?, ended_at=COALESCE(ended_at,?), detail=?"
                      " WHERE id=?",
                      (new_status, now, canon({"reconciled": verdict, **detail}), attempt_id))
            self.store.append("recovery", "kernel", "external_observation",
                              {"attempt_id": attempt_id, "verdict": verdict,
                               "observation_event": eid, **detail}, conn=c)
        return {"attempt_id": attempt_id, "verdict": verdict, "observation_event": eid,
                "sha256": detail.get("found") if verdict == "completed" else None,
                "bytes": found_bytes, "recovered": verdict == "completed", **detail}

    def reconcile_all(self) -> list[dict]:
        return [self.reconcile(a["id"]) for a in self.store.conn.execute(
            "SELECT id FROM attempts WHERE status='unknown'").fetchall()]


def _canon_params(p: dict) -> str:
    return canon(p)


def seed_workspace(root: str) -> list[str]:
    """Explicit demo fixture. Only called by `karen init --fixture`.

    It is a fixture, not a starting condition: a normal instance begins with an
    empty workspace so nothing about the demo's file names is baked into what
    the system can notice.
    """
    os.makedirs(root, exist_ok=True)
    files = {
        "notes/alpha.md": "# 阿尔法计划\n\n记录一：索引器把换行符算作内容变更。\n记录二：因此每次重排段落都会产生一条假变更。\n",
        "notes/beta.md": "# 贝塔计划\n\n事项一：需要核对条目数与摘要是否一致。\n事项二：核对应在发布前完成。\n",
        "notes/index.txt": "alpha.md 3 行 摘要 5f2c\nbeta.md 4 行 摘要 91ab\n",
    }
    for rel, body in files.items():
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
    return sorted(files)
