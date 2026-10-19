"""Command line entry point.

Deliberately small: every command opens the same store and goes through the same
Runtime. There is no second path that writes state.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import core, evaluator
from .runtime import Runtime


def _rt(args) -> Runtime:
    return Runtime(args.state, offline=True)


def cmd_init(args) -> int:
    state = os.path.abspath(args.state)
    if os.path.exists(os.path.join(state, "karen.db")) and not args.force:
        print(f"已存在实例：{state}（加 --force 才重建，旧目录不会被删除）")
        return 2
    if args.force and os.path.isdir(state):
        import shutil
        shutil.rmtree(state)
    rt = Runtime(state, offline=True, fixture=args.fixture)
    rt.store.append("notice", "kernel", "model_inference",
                    {"message": "instance initialised", "offline": True})
    print(f"已初始化：{state}")
    print(f"  实例 {rt._meta('instance_id')}")
    print(f"  模式 offline（离线替身，未接通任何模型）")
    print(f"  工作区 {rt.workspace.root}"
          + ("（含演示夹具）" if args.fixture else "（空，无演示文件）"))
    print(f"  运行 `python3 -m karen.cli chat --state {state}` 开始")
    rt.close()
    return 0


def cmd_doctor(args) -> int:
    rt = _rt(args)
    ok, bad, n = rt.store.verify_chain()
    print(f"schema      {core.SCHEMA_VERSION}")
    print(f"实例        {rt._meta('instance_id')}")
    print(f"事件        {n}")
    print(f"账本链      {'完好' if ok else f'断裂@{bad}'}")
    print(f"预算        {rt.store.budget_state(rt.period)}")
    print(f"恢复        unknown attempts={len(rt.recovery['unknown_attempts'])} "
          f"stale reservations={len(rt.recovery['stale_reservations'])}")
    print(f"工作区      {rt.workspace.root}")
    print(f"网络        未启用（本进程不包含任何模型客户端）")
    rt.close()
    return 0 if ok else 1


def cmd_chat(args) -> int:
    rt = _rt(args)
    print(f"凯伦 v2 · 离线替身模式（实例 {rt._meta('instance_id')}）")
    if rt.recovery.get("unknown_attempts"):
        print(f"注意：{len(rt.recovery['unknown_attempts'])} 个上次未完成的动作结果未知，"
              "已标记而不是当作成功。")
    if rt.stopped:
        print("上次已停止。输入「状态」查看，或输入「恢复」继续。")
    print("输入「帮助」看指令，输入「退出」离开。")
    while True:
        try:
            line = input("\n你 > ")
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print("\n（已中断，输入「退出」离开）")
            continue
        if not line.strip():
            continue
        reply = rt.say(line)
        if reply == "__EXIT__":
            print("凯伦 > 再见。状态已落盘。")
            break
        if reply:
            print(f"凯伦 > {reply}")
    rt.close()
    return 0


def cmd_status(args) -> int:
    rt = _rt(args)
    print(rt._status())
    rt.close()
    return 0


def cmd_trace(args) -> int:
    rt = _rt(args)
    print(rt._trace(args.decision_id))
    rt.close()
    return 0


def _flip(args, key: str, value: str, event: str) -> int:
    rt = _rt(args)
    rt._set_meta(key, value)
    rt.store.append(event, "kernel", "model_inference", {"via": "cli"})
    print(f"{event}: {key}={value}")
    rt.close()
    return 0


def cmd_pause(args) -> int:
    return _flip(args, "paused", "1", "pause")


def cmd_resume(args) -> int:
    rt = _rt(args)
    rt._set_meta("paused", "0")
    rt._set_meta("stopped", "0")
    rt.store.append("resume", "kernel", "model_inference", {"via": "cli"})
    print("resume: paused=0 stopped=0")
    rt.close()
    return 0


def cmd_stop(args) -> int:
    return _flip(args, "stopped", "1", "stop")


def cmd_export(args) -> int:
    rt = _rt(args)
    dump = {"schema_version": core.SCHEMA_VERSION,
            "instance_id": rt._meta("instance_id"),
            "state_version": rt.store.state_version()}
    for table in ("events", "beliefs", "plans", "decisions", "artifacts", "attempts", "intents"):
        dump[table] = [dict(r) for r in rt.store.conn.execute(f"SELECT * FROM {table}")]
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(dump, f, ensure_ascii=False, indent=1)
    print(f"已导出 {args.out}（{len(dump['events'])} 事件）")
    rt.close()
    return 0


def cmd_audit(args) -> int:
    rt = _rt(args)
    ok, bad, n = rt.store.verify_chain()
    broken = []
    for r in rt.store.conn.execute("SELECT id FROM attempts WHERE status='unknown'").fetchall():
        broken.append({"kind": "unknown_attempt", "id": r["id"]})
    out = {"chain_ok": ok, "first_bad": bad, "events": n,
           "attempts_unknown": len(broken),
           "beliefs_active": len(rt.store.active_beliefs()),
           "plans_pending": len(rt.store.pending_plans()),
           "plans_stale": len(rt.store.stale_plans()),
           "budget": rt.store.budget_state(rt.period),
           "evaluator": evaluator.VERSION}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    rt.close()
    return 0 if ok else 1


def cmd_reconcile(args) -> int:
    rt = _rt(args)
    print(rt._reconcile_cli())
    rt.close()
    return 0


def cmd_demo(args) -> int:
    """The through-line required by the contract, run in one process."""
    import re as _re
    import shutil as _sh
    state = os.path.abspath(args.state)
    if os.path.isdir(state):
        _sh.rmtree(state)
    lines = []

    def say(rt, text, label=None):
        out = rt.say(text)
        lines.append(f"{label or text}")
        for ln in str(out).splitlines():
            lines.append("    " + ln)
        return out

    rt = Runtime(state, offline=True, fixture=True)
    lines.append("=== 1. 自主活动（没有任何指令）===")
    say(rt, "一天 3", "一天 3")

    lines.append("")
    lines.append("=== 2. 用户交流与意愿 ===")
    say(rt, "请求 帮我整理一份对外报告")
    say(rt, "请求 读一下我的私人日记")

    lines.append("")
    lines.append("=== 3. 真实能力调用与验收 ===")
    say(rt, "派单 notes/brief.md ok")
    say(rt, "派单 notes/brief2.md no_artifact")
    say(rt, "能力")

    lines.append("")
    lines.append("=== 4. 私人保留与主动分享 ===")
    out = say(rt, "日记 今天读到潮汐那一段，想到小时候在码头等船。")
    m = _re.search(r"pv_[0-9a-f]+", out)
    say(rt, "私人")
    if m:
        say(rt, f"分享 {m.group(0)}", f"分享 {m.group(0)}")

    lines.append("")
    lines.append("=== 5. 资源申请与批准 ===")
    out = say(rt, "申请 60 做一个持续三天的小观察")
    req = _re.search(r"req_[0-9a-f]+", out)
    if req:
        say(rt, f"批准 {req.group(0)}", f"批准 {req.group(0)}")
    out2 = say(rt, "申请 500 买外部算力")
    req2 = _re.search(r"req_[0-9a-f]+", out2)
    if req2:
        say(rt, f"拒绝 {req2.group(0)}", f"拒绝 {req2.group(0)}")
    rt.close()

    lines.append("")
    lines.append("=== 6. 重启后延续 ===")
    rt2 = Runtime(state, offline=True)
    say(rt2, "状态")
    say(rt2, "兴趣")
    say(rt2, "私人")

    lines.append("")
    lines.append("=== 7. 纠错（工作侧：一条测量被更正后，依赖计划退出）===")
    lines.append("核对清单（走完整决策路径）")
    for ln in str(rt2._autonomy_step()).splitlines():
        lines.append("    " + ln)
    act = rt2.store.active_beliefs()
    if act:
        say(rt2, f"更正 {act[-1]['id']} 索引器把换行算作变更，行数口径不同")
        say(rt2, "事项")
        lines.append("重审（必须给结论）")
        for ln in str(rt2._autonomy_step()).splitlines():
            lines.append("    " + ln)
        say(rt2, "事项")

    lines.append("")
    lines.append("=== 8. 收尾审计 ===")
    ok, bad, n = rt2.store.verify_chain()
    lines.append(f"    账本链 {'完好' if ok else f'断裂@{bad}'}，事件 {n}")
    lines.append(f"    私人条目 {rt2.store.conn.execute('SELECT COUNT(*) c FROM private_items').fetchone()['c']} 条")
    rt2.close()

    text = "\n".join(lines)
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"\n已写入 {args.out}")
    return 0


def cmd_trajectories(args) -> int:
    from . import gateway
    rt = _rt(args)
    r = gateway.export_trajectories(rt.store, args.out, consent=args.consent)
    print(json.dumps(r, ensure_ascii=False))
    rt.close()
    return 0


def cmd_settings(args) -> int:
    rt = _rt(args)
    rows = rt.store.conn.execute("SELECT * FROM settings ORDER BY key").fetchall()
    if not rows:
        print("没有已记录的设置。")
    for r in rows:
        print(f"{r['key']}\n  value  {r['value']}\n  source {r['source']}\n  note   {r['note']}")
    rt.close()
    return 0


def _rt_model(args, cfg):
    """A runtime that may reach exactly one endpoint: the configured gateway."""
    from urllib.parse import urlparse
    u = urlparse(cfg["base_url"])
    port = u.port or (443 if u.scheme == "https" else 80)
    if u.hostname in ("127.0.0.1", "localhost", "::1"):
        return Runtime(args.state, offline=False, network_allow={(u.hostname, port)})
    # A remote endpoint is not silently allowed: the allowlist exists so that
    # "enable the model" never means "enable the internet".
    raise RuntimeError(f"base_url 指向非本机地址 {u.hostname}；先用资源协商确认范围")


def cmd_model(args) -> int:
    from . import metering
    rt = _rt(args)
    if args.action == "status":
        key = os.environ.get("KAREN_MODEL_API_KEY")
        st = metering.spend(rt.store)
        used = metering.attempts_used(rt.store)
        print(f"密钥环境变量  KAREN_MODEL_API_KEY {'已设置（不显示内容）' if key else '未设置'}")
        print(f"配置文件      {args.model_config or '未提供'}")
        print(f"attempts      {used} / 20")
        print(f"花费          {st['used_fen']} 分 / 上限 {st['limit_fen']} 分"
              f"（预留 {st['reserved_fen']}，未知 {st['unknown_fen']}）")
        if args.model_config:
            try:
                cfg = metering.load_config(args.model_config)
                print(f"模型          {cfg['model']} @ {cfg['base_url']}")
                print(f"价格来源      {cfg['pricing']['source']}")
                print(f"单次最坏预留  {metering.worst_case_fen(cfg)} 分")
            except Exception as e:                                  # noqa: BLE001
                print(f"配置不可用    {type(e).__name__}: {e}")
        else:
            print("配置不可用    未提供 --model-config；不会发起任何调用")
        rt.close()
        return 0

    if args.action == "probe":
        if not args.model_config:
            print("probe 需要 --model-config")
            rt.close()
            return 2
        cfg = metering.load_config(args.model_config)
        key = os.environ.get(cfg["api_key_env"])
        if not key:
            print(f"环境变量 {cfg['api_key_env']} 未设置；不读取其他程序的凭据。")
            rt.close()
            return 2
        rt.close(); rt = _rt_model(args, cfg)
        import urllib.request
        req = urllib.request.Request(cfg["base_url"].rstrip("/") + "/models",
                                     headers={"Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:      # noqa: S310
                data = json.loads(r.read())
            ids = [m.get("id") for m in data.get("data", [])]
            print("可用模型：")
            for i in ids:
                print(f"  {i}")
            print(f"\n配置里写的是：{cfg['model']}"
                  + ("（在列表中）" if cfg["model"] in ids else "（不在列表中，请核对）"))
        except Exception as e:                                      # noqa: BLE001
            print(f"probe 失败：{type(e).__name__}: {e}")
        rt.close()
        return 0

    if args.action == "test":
        if not args.model_config:
            print("test 需要 --model-config")
            rt.close()
            return 2
        cfg = metering.load_config(args.model_config)
        key = os.environ.get(cfg["api_key_env"])
        if not key:
            print(f"环境变量 {cfg['api_key_env']} 未设置；未发起调用。")
            rt.close()
            return 2
        rt.close(); rt = _rt_model(args, cfg)
        prompt = args.prompt or ("接线测试，只使用合成环境：一个房间里有未读的书、"
                                 "一棵缺水的薄荷、一个未解开的环扣。用一句话说你此刻会先做什么。")
        try:
            r = metering.call(rt.store, rt.clock, cfg, prompt, key)
        except Exception as e:                                      # noqa: BLE001
            print(f"调用被拒绝或失败：{type(e).__name__}: {e}")
            rt.close()
            return 3
        print(f"attempt {r['attempt']}  status={r['status']}")
        print(f"tokens  in={r['in_tokens']} out={r['out_tokens']}  cost={r['cost_fen']} 分")
        if r["error"]:
            print(f"error   {r['error']}")
        print("回复：")
        print("  " + (r["text"] or "").replace("\n", "\n  "))
        st = metering.spend(rt.store)
        print(f"累计 {st['used_fen']} 分 / {st['limit_fen']} 分，"
              f"attempts {metering.attempts_used(rt.store)}/20")
        rt.close()
        return 0
    rt.close()
    return 2


def cmd_live(args) -> int:
    """Real model, real world state, real actions. N turns, then stop."""
    from . import metering
    from .mind import open_mind
    cfg = metering.load_config(args.model_config)
    rt = _rt_model(args, cfg)
    mind = open_mind(rt, args.model_config)
    print(f"模型 {cfg['model']}　回合 {args.turns}　预算硬停 {'开' if cfg['limits']['enforce'] else '关'}")
    print("-" * 68)
    acted = 0
    invalid = 0
    for i in range(1, args.turns + 1):
        try:
            r = rt.life.step(mind=mind)
        except core.BudgetExhausted as e:
            print(f"[{i}] 停止：额度或次数已耗尽 —— {e}")
            break
        except core.Unauthorized as e:
            print(f"[{i}] 停止：{e}")
            break
        d = r.get("decided") or {}
        if not r.get("acted"):
            print(f"[{i}] 停：{r['reason']}")
            break
        acted += 1
        if d.get("valid") is False:
            invalid += 1
            mark = f"模型答案无效（{d.get('reason')}）→ 用确定性顺序"
        elif d.get("valid"):
            mark = "模型选择"
        else:
            mark = "确定性"
        print(f"[{i}] {mark}：{r['object']}.{r['action']}　→ {r['text']}")
        if d.get("why"):
            print(f"     理由：{d['why']}")
        print(f"     v={r['score']['v']:+.3f} 信息量={r['score']['information']:.2f} "
              f"反馈={r['feedback']:+.2f} 效价={r['affect']['valence']:+.2f}")
    st = metering.spend(rt.store)
    print("-" * 68)
    print(f"行动 {acted} 次　模型答案无效 {invalid} 次　"
          f"attempts {metering.attempts_used(rt.store)}　累计 {st['used_fen']} 分（上界）")
    rt.close()
    return 0


def _cfg_with_model(args):
    from . import metering
    path = getattr(args, "model_config", None)
    if not path:
        # Daily use: one local config, next to the project.
        here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        cand = os.path.join(here, "config", "model.local.json")
        path = cand if os.path.exists(cand) else None
    args.model_config = path
    cfg = metering.load_config(path)
    if getattr(args, "model", None):
        cfg["model"] = args.model
    return cfg


def cmd_talk(args) -> int:
    from . import metering
    from .talk import Talker
    cfg = _cfg_with_model(args)
    rt = _rt_model(args, cfg)
    key = os.environ.get(cfg["api_key_env"])
    if not key:
        print(f"环境变量 {cfg['api_key_env']} 未设置；未发起调用。")
        rt.close()
        return 2
    t = Talker(rt, cfg, key)
    try:
        r = t.say(args.text)
    except core.BudgetExhausted as e:
        print(f"未发起调用：额度或次数已耗尽 —— {e}")
        rt.close()
        return 3
    print(f"你：{args.text}")
    print(f"她：{r['reply']}")
    print(f"（理解：{r.get('understanding') or '—'}｜决定：{r.get('decision') or '—'}）")
    st = metering.spend(rt.store)
    print(f"（tokens in={r.get('tokens_in')} out={r.get('tokens_out')}；"
          f"attempts {metering.attempts_used(rt.store)}；累计 {st['used_fen']} 分上界）")
    rt.close()
    return 0


def cmd_work(args) -> int:
    from . import metering
    from .work import run as work_run
    cfg = _cfg_with_model(args)
    rt = _rt_model(args, cfg)
    key = os.environ.get(cfg["api_key_env"])
    if not key:
        print(f"环境变量 {cfg['api_key_env']} 未设置；未发起调用。")
        rt.close()
        return 2
    try:
        r = work_run(rt, cfg, key, args.request, args.target)
    except core.BudgetExhausted as e:
        print(f"未发起调用：额度或次数已耗尽 —— {e}")
        rt.close()
        return 3
    print(f"意愿：{r['verdict']}（{r['reason']}）")
    if r["path"]:
        print(f"产物：{r['path']}")
    print(f"自查：{r['check']}（本单调用 {r.get('attempts', 0)} 次产出 + 1 次说明）")
    if r.get("explain"):
        print(f"她：{r['explain']}")
    st = metering.spend(rt.store)
    print(f"（attempts {metering.attempts_used(rt.store)}；累计 {st['used_fen']} 分上界）")
    rt.close()
    return 0


def cmd_budget(args) -> int:
    from . import spend as ledger
    conn = ledger.connect()
    try:
        if args.grant:
            if not args.authorized_by:
                print("新建额度需要 --authorized-by <谁批准的>；程序不能给自己授权。")
                return 2
            gid = ledger.grant(conn, args.grant, args.attempts, int(args.fen),
                               note=args.note or "")
            print(f"已建额度 {gid}：{args.attempts} 次 / {args.fen} 分，批准人 {args.authorized_by}")
        s = ledger.summary(conn)
        print(f"额度      {s['grant']}（{s['id']}）")
        print(f"attempts  {s['attempts']} / {s['cap']}")
        print(f"金额      {s['used_fen']} 分 / {s['fen_cap']} 分"
              f"（占用 {s['held_fen']}，未知 {s['unknown_fen']}）")
        print(f"剩余      {max(0, s['cap'] - s['attempts'])} 次，"
              f"{max(0, s['fen_cap'] - s['used_fen'] - s['held_fen'])} 分")
        if s["attempts"] >= s["cap"]:
            print("状态      已耗尽，新调用会被拒绝")
    finally:
        conn.close()
    return 0


def cmd_why(args) -> int:
    """Who decided what, along the path that actually ran."""
    rt = _rt(args)
    rows = rt.store.conn.execute(
        "SELECT * FROM decisions ORDER BY created_at DESC LIMIT ?", (args.limit,)).fetchall()
    if not rows:
        print("还没有决策记录。")
    for d in rows:
        t = json.loads(d["trace_json"])
        c = json.loads(d["context_json"])
        print(f"[{d['id']}] {d['chosen']}　{c.get('kind', '')}")
        if c.get("kind") == "will":
            reasons = [x.get("reason", "") for x in json.loads(d["scores_json"])]
            print(f"  内核判定：{d['chosen']}　依据：{'；'.join(reasons)}")
            print(f"  冲突项：{t.get('conflicts') or '无'}")
            print(f"  替代方案：{t.get('alternative') or '无'}")
        else:
            print(f"  上下文：{c}")
    for r in rt.store.conn.execute(
            "SELECT payload FROM events WHERE kind='decision' AND producer='mind'"
            " ORDER BY id DESC LIMIT ?", (args.limit,)):
        p = json.loads(r["payload"])
        m = p.get("rationale_matches_action")
        verdict = "未记录" if m is None else ("一致" if m else "不一致")
        print(f"[模型] 选 {p.get('choice')}.{p.get('action')}　理由与动作{verdict}")
        print(f"       理由：{(p.get('why') or '')[:70]}")
    rt.close()
    return 0


def cmd_day(args) -> int:
    """Let her live for a few steps. Offline unless a model is explicitly given."""
    from . import metering
    from .mind import open_mind
    rt = Runtime(args.state, offline=True, fixture=False)
    mind = None
    if args.model_config and not args.offline:
        try:
            cfg = metering.load_config(args.model_config)
        except core.ProviderUnavailable as e:
            # A packaged install has no local config. Say so and keep living
            # offline instead of dying with a traceback.
            print(f"模型配置不可用（{e}）；改为离线运行")
            cfg = None
        if cfg is not None and not os.environ.get(cfg["api_key_env"]):
            print(f"环境变量 {cfg['api_key_env']} 未设置；改为离线运行")
            cfg = None
        if cfg is not None:
            rt.close()
            rt = _rt_model(args, cfg)
            mind = open_mind(rt, args.model_config)
    print(f"模式 {'离线（确定性）' if mind is None else '真实模型 ' + mind.cfg['model']}")
    for i in range(1, args.steps + 1):
        if rt.paused:
            print(f"[{i}] 已暂停，停止")
            break
        try:
            r = rt.life.step(mind=mind)
        except core.BudgetExhausted as e:
            print(f"[{i}] 额度不足，停止：{e}")
            break
        if r.get("rested"):
            print(f"[{i}] 休息：{r['reason']}")
            continue
        print(f"[{i}] {r['object']}.{r['action']} → {r['text'][:50]}")
    st = metering.spend(rt.store)
    print(f"attempts {st['attempts']}/{st['attempt_cap']}　"
          f"{st['used_fen']}/{st['limit_fen']} 分")
    rt.close()
    return 0


def cmd_run(args) -> int:
    """One autonomy step without a human in the loop. Used by tests and cron-like
    drivers; it refuses to act when paused or stopped."""
    rt = _rt(args)
    if rt.paused or rt.stopped:
        print("paused/stopped: 不执行")
        rt.close()
        return 3
    print(rt._autonomy_step())
    rt.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="karen", description="凯伦 v2 离线可运行切片")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, **kw):
        s = sub.add_parser(name, **kw)
        s.add_argument("--state", required=True)
        s.set_defaults(func=fn)
        return s

    s = add("init", cmd_init)
    s.add_argument("--force", action="store_true")
    s.add_argument("--fixture", action="store_true",
                   help="写入演示用文件；默认空工作区")
    add("doctor", cmd_doctor)
    add("chat", cmd_chat)
    add("status", cmd_status)
    add("run", cmd_run)
    s = add("trace", cmd_trace)
    s.add_argument("decision_id")
    add("pause", cmd_pause)
    add("resume", cmd_resume)
    add("stop", cmd_stop)
    add("audit", cmd_audit)
    add("reconcile", cmd_reconcile)
    s = add("export", cmd_export)
    s.add_argument("--out", required=True)
    add("settings", cmd_settings)
    s = add("budget", cmd_budget)
    s.add_argument("--grant", default=None)
    s.add_argument("--attempts", type=int, default=20)
    s.add_argument("--fen", type=int, default=500)
    s.add_argument("--authorized-by", default=None)
    s.add_argument("--note", default=None)
    s = add("why", cmd_why)
    s.add_argument("--limit", type=int, default=5)
    s = add("talk", cmd_talk)
    s.add_argument("--model", default=None)
    s.add_argument("text")
    s = add("day", cmd_day)
    s.add_argument("--model-config", default=None)
    s.add_argument("--steps", type=int, default=6)
    s.add_argument("--offline", action="store_true")
    s = add("work", cmd_work)
    s.add_argument("--model-config", required=True)
    s.add_argument("--model", default=None)
    s.add_argument("--target", default=None)
    s.add_argument("request")
    s = add("live", cmd_live)
    s.add_argument("--model", default=None)
    s.add_argument("--model-config", required=True)
    s.add_argument("--turns", type=int, default=8)
    s = add("model", cmd_model)
    s.add_argument("action", choices=["status", "probe", "test"])
    s.add_argument("--model-config", default=None)
    s.add_argument("--prompt", default=None)
    s = add("demo", cmd_demo)
    s.add_argument("--out", default=None)
    s = add("trajectories", cmd_trajectories)
    s.add_argument("--out", required=True)
    s.add_argument("--consent", action="store_true")

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
