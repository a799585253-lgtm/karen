"""The runtime: one authority, one decision context, one place that acts.

Every reply is derived from persistent state after the action, never from what
the code "meant" to do. If the executor fails, the failure is what gets reported.

Repair notes (P1 review):
  * observations are never replayed from an old receipt; a belief is built only
    from the bytes of the observation that produced it
  * a plan carries an executable step and a completion test, and it ends in
    done / failed / abandoned instead of looping
  * an unknown outcome is surfaced as the first candidate and must be reconciled
    before anything else may run
  * the demo fixture is opt-in at init; a normal instance starts empty
"""
from __future__ import annotations

import json
import os
import time

from . import core, dialogue, evaluator, netblock
from .core import Clock, KarenError, new_id
from .store import Store
from .life_ops import LifeOps
from .workspace import Workspace, seed_workspace

STATE_DB = "karen.db"
WORKSPACE = "workspace"
NOTES = "notes"
DEFAULT_BUDGET_U = 200


class Runtime:
    def __init__(self, state_dir: str, offline: bool = True, fixture: bool = False,
                 network_allow: set[tuple[str, int]] | None = None,
                 network_serve: bool = False):
        self.dir = os.path.abspath(state_dir)
        os.makedirs(self.dir, exist_ok=True)
        self.offline = offline
        # offline=True keeps the strict guard. offline=False with an allowlist
        # permits exactly those endpoints; offline=False with no allowlist still
        # installs the strict guard rather than silently opening the network.
        # network_serve lets the local UI bind and use loopback.
        netblock.install(None if offline else network_allow, serve=network_serve)
        self.clock = Clock()
        self.store = Store(os.path.join(self.dir, STATE_DB), self.clock)
        self.store.migrate()
        self.workspace = Workspace(os.path.join(self.dir, WORKSPACE), self.store, self.clock)
        self.period = time.strftime("%Y-%m-%d", time.gmtime())
        self.store.ensure_period(self.period, DEFAULT_BUDGET_U)

        # A small standing share for self-chosen activity, separate from any
        # negotiated increase. It is a grant, not a budget edit.
        if self.store.conn.execute("SELECT 1 FROM grants WHERE id='grant:auto'").fetchone() is None:
            self.store.conn.execute(
                "INSERT INTO grants(id,scope,units,expires_at,status) "
                "VALUES('grant:auto','workspace',50,NULL,'active')")
        self.life = LifeOps(self)
        self.recovery = self.store.reconcile_on_start()
        # Empty personal history is the default. The demo fixture exists so the
        # walkthrough is reproducible, but it is a switch, not a starting state.
        if fixture and not self._meta("fixture_seeded"):
            seed_workspace(self.workspace.root)
            self._set_meta("fixture_seeded", core.utc_stamp())
            self.store.append("notice", "kernel", "model_inference",
                              {"message": "demo fixture seeded", "path": NOTES})

        if not self._meta("instance_id"):
            self._set_meta("instance_id", new_id("inst"))
            self.store.append("instance_created", "kernel", "model_inference",
                              {"instance_id": self._meta("instance_id"),
                               "schema_version": core.SCHEMA_VERSION,
                               "offline": offline, "fixture": bool(fixture)})
        if not self._meta("seed_policy"):
            # The four parameters the operator approved on 2026-10-19. They are
            # testable initial values, not a personality: cooperation does not
            # force accepting work, and exploration_share is a floor on
            # self-chosen activity, not a ceiling on her own life.
            policy = {"curiosity": 0.5, "cooperation": 0.6, "competence": 0.5,
                      "exploration_share": 0.1,
                      "note": "4 项开发默认，经用户批准为可检验初始参数；非固定人格"}
            self._set_meta("seed_policy", core.canon(policy))
            self.store.append("seed_policy", "kernel", "human_testimony",
                              {"policy": policy, "approved_by": "user",
                               "approved_at": "2026-10-19",
                               "scope": "可检验初始值，不构成人格定义"})
        # Unconditional and idempotent: an instance created before a setting was
        # approved must still show it, rather than silently lacking the record.
        self._record_settings()

    def _record_settings(self) -> None:
        rows = [
            ("seed_policy", core.canon({"curiosity": 0.5, "cooperation": 0.6,
                                        "competence": 0.5, "exploration_share": 0.1}),
             "user-approved 2026-10-19",
             "4 项，无第 5 项；note 字段是说明不是旋钮。合作倾向不强制接单，"
             "探索份额是自选活动的下限而非上限。"),
            ("directory_scope", core.canon(["instance_workspace", "program_code",
                                            "instance_state"]),
             "user-approved 2026-10-19",
             "不扫描主目录、浏览器资料或其他应用配置；扩大范围需资源协商。"),
            ("model_budget", core.canon({"total_cny": 5, "max_attempts": 20,
                                         "max_in_tokens": 4000, "max_out_tokens": 1024}),
             "user-approved 2026-10-19",
             "不自动续期；失败与重试都计入 20 次；未知费用保持预留。"),
            ("model_payload", core.canon(["synthetic_test_env", "state_summary",
                                          "explicit_opt_in_input"]),
             "user-approved 2026-10-19",
             "私人空间、密钥、完整历史、原始数据库、未授权文件不外发。"),
        ]
        with self.store.tx() as c:
            for k, v, src, note in rows:
                c.execute("INSERT INTO settings(key,value,source,approved_at,note)"
                          " VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET"
                          " value=excluded.value, source=excluded.source,"
                          " approved_at=excluded.approved_at, note=excluded.note",
                          (k, v, src, self.clock.now(), note))

    # ---------------------------------------------------------------- meta
    def _meta(self, key: str) -> str | None:
        r = self.store.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None

    def _set_meta(self, key: str, value: str) -> None:
        with self.store.tx() as c:
            c.execute("INSERT INTO meta(key,value) VALUES(?,?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    @property
    def paused(self) -> bool:
        return self._meta("paused") == "1"

    def pause(self) -> None:
        self._set_meta("paused", "1")
        self.store.append("pause", "kernel", "model_inference", {})

    def resume(self) -> None:
        self._set_meta("paused", "0")
        self.store.append("resume", "kernel", "model_inference", {})

    @property
    def stopped(self) -> bool:
        return self._meta("stopped") == "1"

    # ---------------------------------------------------------------- public
    def say(self, text: str) -> str:
        intent = dialogue.parse(text)
        cmd = intent["cmd"]

        if cmd == "empty":
            return ""
        if cmd == "help":
            return dialogue.HELP
        if cmd == "exit":
            return "__EXIT__"
        if cmd == "pause":
            self._set_meta("paused", "1")
            self.store.append("pause", "kernel", "model_inference", {})
            return dialogue.PAUSED
        if cmd == "resume":
            self._set_meta("paused", "0")
            self.store.append("resume", "kernel", "model_inference", {})
            return "已恢复。"
        if cmd == "stop":
            self._set_meta("stopped", "1")
            self.store.append("stop", "kernel", "model_inference", {})
            return dialogue.STOPPED
        if cmd == "unparsed":
            self.store.append("user_message", "user", "human_testimony",
                              {"text": intent["text"], "understood": False})
            return dialogue.UNPARSED

        if self.stopped and cmd != "status":
            return "已停止，只接受「状态」与「退出」。"
        if self.paused and cmd not in ("status", "plans", "trace"):
            return "当前处于暂停状态。输入「恢复」后再继续。"

        # The message event id is the intent identity for anything this command
        # causes. Two identical commands are two intents; only a retry of the
        # same command reuses one.
        # Private content must not be copied into the shared event log, or the
        # export and every log reader would hold it regardless of the private flag.
        stored = "[private]" if cmd == "private_write" else text
        uid = self.store.append("user_message", "user", "human_testimony",
                                {"text": stored, "command": cmd})

        if cmd == "list":
            return self._list()
        if cmd == "inspect":
            return self._inspect(intent["target"])
        if cmd == "write":
            return self._write(intent["target"], intent["content"], intent_key=f"cmd:{uid}")
        if cmd == "continue":
            # One continuation, two kinds of work: an engineering item that is
            # already open (plan, stale review, unknown result) takes priority;
            # otherwise it is a step of her own life.
            if self._workspace_work_pending():
                return self._autonomy_step()
            return self.life.handle("act", {}) or "没有可做的事。"
        if cmd == "plans":
            return self._plans()
        if cmd == "status":
            return self._status()
        if cmd == "correct":
            return self._correct(intent.get("belief_id"), intent["reason"])
        if cmd == "trace":
            return self._trace(intent["decision_id"])
        if cmd == "reconcile":
            return self._reconcile_cli()
        extra = self.life.handle(cmd, intent)
        if extra is not None:
            return extra
        return dialogue.UNPARSED

    def _workspace_work_pending(self) -> bool:
        if self.store.pending_plans() or self.store.stale_plans():
            return True
        if self.store.conn.execute(
                "SELECT 1 FROM attempts WHERE status='unknown' LIMIT 1").fetchone():
            return True
        return False

    # ---------------------------------------------------------------- actions
    def _exec(self, action: str, target: str, params: dict | None = None,
              intent_key: str | None = None) -> dict:
        """Single funnel for every filesystem action."""
        if target in ("", ".") and action != "list":
            raise core.InvalidSchema("empty target")
        t = target if target else "."
        return self.workspace.execute(action, t, params or {}, intent_key=intent_key)

    def _entries(self) -> list[dict]:
        """Directory read through the executor, so the listing is an observation
        with a receipt rather than a side-channel peek."""
        try:
            r = self._exec("list", NOTES)
        except KarenError:
            return []
        return r.get("entries") or []

    def _scan_manifests(self) -> list[dict]:
        """Discovery only: which files look like manifests. This does not create
        observations or beliefs; it decides what to propose. Any claim is made
        later from a recorded read."""
        out = []
        base = os.path.join(self.workspace.root, NOTES)
        if not os.path.isdir(base):
            return out
        for name in sorted(os.listdir(base))[:12]:
            rel = f"{NOTES}/{name}"
            try:
                # Discovery reads file content, so it needs the same boundary as
                # execution. A symlink pointing outside the workspace is refused
                # here rather than followed and then "only used for planning".
                path = self.workspace._resolve(rel)
            except core.SandboxViolation:
                continue
            if os.path.islink(os.path.join(base, name)):
                continue
            if not os.path.isfile(path) or os.path.getsize(path) > 4096:
                continue
            try:
                text = open(path, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            hit = evaluator.find_manifest(text)
            if hit:
                out.append({"path": f"{NOTES}/{name}", "ref": hit[0], "claimed": hit[1]})
        return out

    def _list(self) -> str:
        r = self._exec("list", NOTES)
        entries = r.get("entries") or []
        lines = [f"工作区 {NOTES}/ 下 {len(entries)} 个条目（回执 {r['attempt_id'][:14]}…）"]
        for f in entries:
            size = f"{f['bytes']} 字节" if f["bytes"] is not None else "目录"
            lines.append(f"  {f['name']:<16} {size}")
        lines.append(f"  观测事件 #{r['observation_event']}")
        return "\n".join(lines)

    def _inspect(self, target: str) -> str:
        if not target.startswith(NOTES + "/"):
            target = f"{NOTES}/{target}"
        try:
            r = self._exec("read", target)
        except KarenError as e:
            return f"读取失败：{e.code} — {e.message}"
        # Every field below comes from the same observation. Re-opening the file
        # here would attach a line count from a different moment to this digest.
        bid = self.store.add_belief(
            target,
            f"读取到 {r['artifact']['bytes']} 字节、{r['line_count']} 行、"
            f"摘要 {r['artifact']['sha256'][:12]}",
            "external_observation", 0.95, [r["observation_event"]])
        return (f"已读取 {target}\n"
                f"  字节 {r['artifact']['bytes']}　行数 {r['line_count']}　"
                f"摘要 {r['artifact']['sha256'][:16]}…\n"
                f"  回执 {r['attempt_id']}　观测事件 #{r['observation_event']}　"
                f"观测时刻 {time.strftime('%H:%M:%S', time.gmtime(r['observed_at']))}Z\n"
                f"  记为信念 #{bid}（来源：外部观测，非推断）")

    def _write(self, target: str, content: str, intent_key: str | None = None) -> str:
        if not target.startswith(NOTES + "/"):
            target = f"{NOTES}/{target}"
        try:
            r = self._exec("write", target, {"content": content}, intent_key=intent_key)
        except KarenError as e:
            return f"写入失败：{e.code} — {e.message}"
        if r.get("duplicate"):
            # Never present a replay as a fresh execution. The disk may have
            # moved on since; the caller has to be told which moment this is.
            when = time.strftime("%H:%M:%S", time.gmtime(r.get("observed_at") or 0))
            return (f"回放：该写入在 {when}Z 已经执行过，本次没有重新写入。\n"
                    f"  当时的摘要 {r['artifact']['sha256'][:16]}…　"
                    f"观测事件 #{r['observation_event']}")
        return (f"已写入 {target}（{r['artifact']['bytes']} 字节）\n"
                f"  写入后回读摘要 {r['artifact']['sha256'][:16]}…（与写入值一致）\n"
                f"  回执 {r['attempt_id']}　观测事件 #{r['observation_event']}")

    # ---------------------------------------------------------------- manifest
    def _reconcile_manifest(self, manifest: dict) -> dict:
        """Read the manifest and the file it describes, both through the executor,
        and compare the claimed and measured line counts from those two
        observations only."""
        path, ref, claimed = manifest["path"], manifest["ref"], manifest["claimed"]
        idx = self._exec("read", path)
        target = f"{NOTES}/{ref}"
        try:
            obs = self._exec("read", target)
        except KarenError as e:
            return {"ok": False, "error": e.code, "message": e.message}
        actual = obs["line_count"]
        belief_id = self.store.add_belief(
            path,
            f"{path} 记录 {ref} 为 {claimed} 行（观测 #{idx['observation_event']}），"
            f"实际为 {actual} 行（观测 #{obs['observation_event']}）",
            "external_observation", 0.9, [idx["observation_event"], obs["observation_event"]])
        plan_id = f"plan:{new_id('p')[:8]}"
        self.store.add_plan(
            plan_id, f"把 {path} 中 {ref} 的行数改为 {actual}",
            depends_on=[belief_id],
            action="rewrite_manifest_entry",
            target=path,
            params={"ref": ref, "lines": actual, "target_file": target},
            completion_test=f"{path} 记录的 {ref} 行数等于 {actual}")
        return {"ok": True, "claimed": claimed, "actual": actual, "belief_id": belief_id,
                "plan_id": plan_id, "events": [idx["observation_event"],
                                               obs["observation_event"]],
                "attempt": idx["attempt_id"], "path": path, "ref": ref}

    # ---------------------------------------------------------------- plans
    def _run_plan(self, plan: dict) -> dict:
        """Execute the plan's own step, then verify its completion test against a
        fresh observation. Anything less is a plan that pretends."""
        tries = self.store.bump_plan_try(plan["id"])
        params = json.loads(plan["params"] or "{}")
        try:
            if plan["action"] == "rewrite_manifest_entry":
                rew = self._rewrite_manifest_entry(plan["target"], params)
            else:
                return self._fail_plan(plan, f"计划动作 {plan['action']!r} 未实现", tries)
        except KarenError as e:
            return self._fail_plan(plan, f"{e.code}: {e.message}", tries)

        ok, detail = self._completion(plan, params)
        if ok:
            with self.store.tx() as c:
                self.store.finish_plan_state(plan["id"], "done",
                                             result_event=rew["observation_event"], conn=c)
            return {"status": "done", "detail": detail, "event": rew["observation_event"],
                    "tries": tries}
        return self._fail_plan(plan, f"完成条件未满足：{detail}", tries)

    def _rewrite_manifest_entry(self, path: str, params: dict) -> dict:
        import re
        cur = self._exec("read", path)
        text = cur["text"]
        ref, n = params["ref"], params["lines"]
        pat = re.compile(rf"^(\s*{re.escape(ref)}\s*[:=]?\s*)(\d+)(\s*(?:行|lines?)\b.*)$",
                         re.I | re.M)
        new_text, cnt = pat.subn(lambda m: f"{m.group(1)}{n}{m.group(3)}", text, count=1)
        if cnt == 0:
            raise core.InvalidSchema("manifest line not found", detail={"ref": ref})
        return self._exec("write", path, {"content": new_text},
                          intent_key=f"rewrite:{path}:{ref}:{n}:{new_id('x')}")

    def _completion(self, plan: dict, params: dict) -> tuple[bool, str]:
        path, ref, n = plan["target"], params.get("ref"), params.get("lines")
        try:
            obs = self._exec("read", path)
        except KarenError as e:
            return False, f"读回失败 {e.code}"
        hit = evaluator.find_manifest(obs["text"])
        if not hit:
            return False, "重写后不再是可解析的清单"
        got_ref, got_n = hit
        if got_ref != ref:
            return False, f"清单首行指向 {got_ref}，不是 {ref}"
        return (got_n == n), f"清单记录 {got_ref} {got_n} 行，要求 {n}"

    def _fail_plan(self, plan: dict, reason: str, tries: int) -> dict:
        status = "abandoned" if tries >= 3 else "failed"
        with self.store.tx() as c:
            self.store.finish_plan_state(plan["id"], status, reason=reason, conn=c)
        return {"status": status, "detail": reason, "tries": tries}

    def _replan(self, plan: dict) -> dict:
        """A stale plan must reach a conclusion, not stay stale forever.

        Structural rule: if every belief the plan depended on has been
        superseded, the premise it was built from no longer holds, so the plan is
        abandoned with that reason. Nothing here claims to judge whether the
        correction was right.
        """
        deps = json.loads(plan["depends_on"] or "[]")
        rows = [self.store.conn.execute("SELECT status FROM beliefs WHERE id=?", (d,)).fetchone()
                for d in deps]
        live = [r for r in rows if r and r["status"] == "active"]
        if live:
            with self.store.tx() as c:
                self.store.finish_plan_state(plan["id"], "pending",
                                             reason="依据仍然有效，重新排入待办", conn=c)
            return {"status": "pending", "reason": "依据仍然有效"}
        with self.store.tx() as c:
            self.store.finish_plan_state(
                plan["id"], "abandoned",
                reason="计划所依赖的信念已被更正，前提不再成立，退出该计划", conn=c)
        return {"status": "abandoned", "reason": "依赖信念已被更正"}

    # ---------------------------------------------------------------- autonomy
    def _autonomy_step(self) -> str:
        state = self.store.snapshot()
        entries = self._entries()
        manifests = self._scan_manifests()
        unknown = [a for a in self.store.conn.execute(
            "SELECT id FROM attempts WHERE status='unknown'").fetchall()]
        cands = evaluator.candidates_from(state, entries, manifests)
        if unknown:
            cands.insert(0, {"id": f"reconcile:{unknown[0]['id']}", "kind": "reconcile_attempt",
                             "attempt_id": unknown[0]["id"], "subject": unknown[0]["id"],
                             "question": "上一次动作结果未知，先核对再决定。",
                             "action": "reconcile", "target": "", "params": {},
                             "predicted_cost": 0.01, "trigger": "unknown_attempt",
                             "completion_test": "得到 completed/no_effect/conflict 之一"})
        pending_by_id = {p["id"]: p for p in state["plans_pending"] + state["plans_stale"]}
        for c in cands:
            pid = c.get("plan_id")
            if pid and pid in pending_by_id:
                c["tries"] = pending_by_id[pid].get("tries", 0)
        result = evaluator.compare(state, cands)
        chosen = result["selected_detail"]

        ctx = {"state_version": state["state_version"],
               "beliefs": [{"id": b["id"], "claim": b["claim"], "status": b["status"]}
                           for b in state["beliefs"]],
               "candidates": [c["id"] for c in cands],
               "resource_view": self.store.budget_state(self.period),
               "evaluator_version": evaluator.VERSION}
        did = new_id("dec")
        eid = self.store.append("decision", "kernel", "model_inference",
                                {"decision_id": did, "chosen": result["selected"],
                                 "context": ctx, "scores": result["scored"]})
        self.store.conn.execute(
            "INSERT INTO decisions(id,created_at,context_json,chosen,scores_json,trace_json,event_id)"
            " VALUES(?,?,?,?,?,?,?)",
            (did, self.clock.now(), core.canon(ctx), result["selected"],
             core.canon(result["scored"]), core.canon(result), eid))

        note = ""
        try:
            kind = chosen["kind"]
            if kind == "rest":
                note = "本次没有值得消耗资源的候选，选择休息（不产生假经历）。"
            elif kind == "reconcile_attempt":
                r = self.workspace.reconcile(chosen["attempt_id"])
                note = (f"先核对未知结果：{r['verdict']}（attempt {r['attempt_id'][:14]}…）。"
                        f"\n  未自动重做，也未记为成功。")
            elif kind == "reconcile_manifest":
                v = self._reconcile_manifest(chosen["manifest"])
                if not v.get("ok"):
                    note = f"核对失败：{v['error']}"
                else:
                    note = (f"选择「核对清单」：{v['path']} 记 {v['ref']} 为 {v['claimed']} 行，"
                            f"实际 {v['actual']} 行。\n"
                            f"  信念 #{v['belief_id']}；计划 {v['plan_id']} 已建立可执行步骤与完成条件\n"
                            f"  观测事件 #{v['events'][0]}、#{v['events'][1]}")
            elif kind == "run_plan":
                plan = pending_by_id[chosen["plan_id"]]
                r = self._run_plan(plan)
                note = (f"执行计划 {plan['id']}：{r['status']}\n"
                        f"  {r['detail']}" + (f"\n  产物观测事件 #{r['event']}" if r.get("event") else ""))
            elif kind == "review_stale":
                plan = pending_by_id[chosen["plan_id"]]
                r = self._replan(plan)
                note = (f"重审计划 {plan['id']}：{r['status']}\n  {r['reason']}\n"
                        f"  该计划已离开 stale，不再占用候选。")
            elif kind == "inspect_file":
                r = self._exec("read", chosen["target"].split(":", 1)[1]
                               if chosen["target"].startswith("path:") else chosen["target"])
                note = (f"读取 {r['artifact']['target']}：{r['artifact']['bytes']} 字节、"
                        f"{r['line_count']} 行（观测 #{r['observation_event']}）")
            else:
                note = "选择了一个未实现的动作。"
        except KarenError as e:
            note = f"执行失败：{e.code} — {e.message}（失败已记录，未记为成功）"

        top = result["scored"][:3]
        why = "\n".join(f"    {s['id']:<26} {s['total']:+.4f}" for s in top)
        return (f"决策 {did}（评估器 {evaluator.VERSION}，状态版本 {state['state_version']}）\n"
                f"{note}\n  打分前三：\n{why}\n  输入「追踪 {did}」看完整上下文。")

    # ---------------------------------------------------------------- correction
    def _correct(self, belief_id: int | None, reason: str) -> str:
        active = self.store.active_beliefs()
        if belief_id is None:
            if len(active) != 1:
                ids = ", ".join(f"#{b['id']}" for b in active) or "无"
                return (f"当前有 {len(active)} 条有效信念（{ids}），"
                        "请用「更正 <ID> <说明>」指定。")
            belief_id = active[0]["id"]
        assert belief_id is not None
        try:
            r = self.store.supersede_belief(belief_id, reason=reason,
                                            new_claim=f"更正：{reason}")
        except KarenError as e:
            return f"更正失败：{e.code} — {e.message}"
        lines = [f"已更正信念 #{belief_id}（事件 #{r['event']}）。原记录保留，未被改写。"]
        if r["stale_plans"]:
            lines.append(f"  依赖它的 {len(r['stale_plans'])} 个计划被标为 stale："
                         f"{', '.join(r['stale_plans'])}")
            lines.append("  下一次「继续」会先重审它们，并给出保留/退出结论。")
        else:
            lines.append("  没有计划依赖该信念，无需重审。")
        return "\n".join(lines)

    def _reconcile_cli(self) -> str:
        rows = self.workspace.reconcile_all()
        if not rows:
            return "没有结果未知的动作。"
        return "\n".join(f"  {r['attempt_id'][:16]}… → {r['verdict']}" for r in rows)

    # ---------------------------------------------------------------- views
    def _plans(self) -> str:
        if not self.store.conn.execute(
                "SELECT COUNT(*) c FROM plans WHERE status IN "
                "('pending','stale','failed')").fetchone()["c"]:
            return "当前没有待办、陈旧或失败的计划。"
        out = []
        for st, label in (("pending", "待办"), ("stale", "陈旧（需重审）"),
                          ("failed", "失败"), ("abandoned", "已退出"), ("done", "已完成")):
            rows = self.store.conn.execute(
                "SELECT * FROM plans WHERE status=? ORDER BY created_at", (st,)).fetchall()
            if not rows:
                continue
            out.append(f"{label}：")
            for p in rows:
                extra = f" — {p['stale_reason']}" if p["stale_reason"] and st != "done" else ""
                test = f"（完成条件：{p['completion_test']}）" if p["completion_test"] else ""
                out.append(f"  {p['id']}  {p['title']}{test}{extra}")
        return "\n".join(out)

    def _status(self) -> str:
        st = self.store.snapshot()
        ok, bad, n = self.store.verify_chain()
        b = self.store.budget_state(self.period)
        counts = {r["status"]: r["c"] for r in self.store.conn.execute(
            "SELECT status, COUNT(*) c FROM plans GROUP BY status")}
        unknown = self.store.conn.execute(
            "SELECT COUNT(*) c FROM attempts WHERE status='unknown'").fetchone()["c"]
        lines = [
            f"实例 {self._meta('instance_id')}　模式 "
            f"{'offline（离线替身）' if self.offline else 'live'}",
            f"状态版本 {st['state_version']}　事件 {n}　账本链 "
            f"{'完好' if ok else f'断裂@{bad}'}",
            f"预算 {self.period}：上限 {b['limit']} 单位，已用 {b['used']}，"
            f"预留 {b['reserved']}，未知成本 {b['unknown_cost']}（内部配额，非货币）",
            f"有效信念 {len(st['beliefs'])} 条：",
        ]
        for x in st["beliefs"][-6:]:
            lines.append(f"  #{x['id']} [{x['origin_kind']}] {x['claim'][:64]}")
        lines.append(f"计划 待办 {counts.get('pending', 0)}　陈旧 {counts.get('stale', 0)}　"
                     f"失败 {counts.get('failed', 0)}　完成 {counts.get('done', 0)}　"
                     f"退出 {counts.get('abandoned', 0)}")
        if unknown:
            lines.append(f"结果未知的动作 {unknown} 个：输入「核对」处理，不要直接重做")
        for a in st["artifacts"][:5]:
            lines.append(f"工件 {a['path']}  {a['sha256'][:12]}…  {a['bytes']} 字节")
        lines.append(f"暂停={self.paused} 停止={self.stopped}")
        return "\n".join(lines)

    def _trace(self, decision_id: str) -> str:
        r = self.store.conn.execute("SELECT * FROM decisions WHERE id=?",
                                    (decision_id,)).fetchone()
        if r is None:
            return f"没有决策 {decision_id}。"
        ctx = json.loads(r["context_json"])
        scores = json.loads(r["scores_json"])
        lines = [f"决策 {r['id']}　选择 {r['chosen']}　评估器 {ctx['evaluator_version']}",
                 f"  状态版本 {ctx['state_version']}　候选 {len(ctx['candidates'])} 个"]
        for s in scores:
            c = s["components"]
            lines.append(f"  {s['id']:<26} 总分 {s['total']:+.4f}　"
                         f"结果 {c['outcome']:+.2f} 信息 {c['information']:+.2f} "
                         f"成本 -{c['cost']:.2f} 风险 -{c['risk']:.2f}"
                         + ("　[已有先验信念]" if s.get("already_known") else ""))
        return "\n".join(lines)

    # ---------------------------------------------------------------- lifecycle
    def close(self) -> None:
        self.store.close()
