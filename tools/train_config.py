"""训练配置：严格加载、数据检查、dry-run 实参。不训练、不碰 GPU。

只接受下面两个 schema 真正消费的字段；未实现方向留在 README，不放配置里。
输出路径统一归一化为 training/out 下的绝对路径，校验与执行用同一个值。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT_ROOT = os.path.realpath(os.path.join(ROOT, "training", "out"))
DATA_ROOT = os.path.join(ROOT, "training", "data")
GEN_DATA = os.path.join(DATA_ROOT, "train.jsonl")
HEAD_TRAIN = os.path.join(DATA_ROOT, "train.jsonl")
HEAD_EVAL = os.path.join(DATA_ROOT, "eval.jsonl")
HEAD_BASE = "convaiinnovations/laya"
HEAD_SUB = "multilingual"
LABELS = ("accept", "negotiate", "decline")

SCHEMAS = {
    "gen": {
        "base_model": str, "max_seq_length": int,
        "lora": dict, "training": dict, "data": dict, "output": dict,
        "auto_promote": bool,
    },
    "head": {
        "base_model": str, "subfolder": str, "data": dict, "head": dict,
        "output": dict, "auto_promote": bool,
    },
}
REQUIRED = {
    "gen": ("base_model", "max_seq_length", "lora", "training", "data", "output", "auto_promote"),
    "head": ("base_model", "subfolder", "data", "head", "output", "auto_promote"),
}
NESTED = {
    "gen": {"lora": {"r": int, "alpha": int, "dropout": float,
                     "target_modules": list},
            "training": {"steps": int},
            "data": {"train_file": str},
            "output": {"dir": str}},
    "head": {"data": {"train_file": str, "eval_file": str},
             "head": {}, "output": {"file": str}},
}


def _fail(path: str, msg: str):
    raise SystemExit(f"{path}: {msg}")


def _int(v, where: str, lo: int, hi: int):
    if not isinstance(v, int) or isinstance(v, bool):
        raise SystemExit(f"{where} 必须是整数（bool 不算）")
    if not lo <= v <= hi:
        raise SystemExit(f"{where} 超出范围 {lo}..{hi}：{v}")
    return v


def norm_out(rel: str, where: str) -> str:
    """配置里的输出统一按仓库根解析，realpath 必须仍在 training/out 内。"""
    if not isinstance(rel, str) or not rel.strip():
        raise SystemExit(f"{where} 不能为空")
    target = os.path.realpath(os.path.join(ROOT, rel))
    if os.path.isabs(rel) or os.path.commonpath([OUT_ROOT, target]) != OUT_ROOT:
        raise SystemExit(f"{where} 必须落在 training/out 内，当前 {rel!r}")
    return target


def load(path: str, schema: str = "gen") -> dict:
    try:
        import yaml
    except ImportError as e:
        raise SystemExit("缺少 PyYAML：请用项目训练 venv 运行（不提供半吊子解析器）") from e
    if schema not in SCHEMAS:
        raise SystemExit(f"未知配置类型 {schema}")
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if not isinstance(cfg, dict):
        _fail(path, "顶层必须是映射")
    allowed = SCHEMAS[schema]
    unknown = sorted(set(cfg) - set(allowed))
    if unknown:
        _fail(path, f"未支持字段 {unknown}；请删掉或移到远期设计文件")
    for key in REQUIRED[schema]:
        if key not in cfg or cfg[key] is None or cfg[key] == "":
            _fail(path, f"缺少必需字段 {key}")

    for k, typ in allowed.items():
        v = cfg[k]
        if typ is int:
            _int(v, f"{path}: {k}", 1, 10 ** 6)
        elif not isinstance(v, typ):
            _fail(path, f"{k} 类型应为 {typ.__name__}")
    for sec, spec in NESTED[schema].items():
        val = cfg.get(sec)
        if not isinstance(val, dict):
            _fail(path, f"{sec} 必须是映射")
        bad = sorted(set(val) - set(spec))
        if bad:
            _fail(path, f"{sec} 下未支持字段 {bad}")
        if sec == "head" and val:
            _fail(path, "head 固定为线性头（无超参），当前不为空；不要在配置里放假旋钮")
        for k, typ in spec.items():
            if k not in val:
                _fail(path, f"{sec} 缺少必需字段 {k}")
            if typ is int:
                _int(val[k], f"{path}: {sec}.{k}", 1, 10 ** 6)
            elif not isinstance(val[k], typ):
                _fail(path, f"{sec}.{k} 类型应为 {typ.__name__}")

    if schema == "gen":
        _int(cfg["max_seq_length"], f"{path}: max_seq_length", 64, 32768)
    if schema == "gen":
        lora = cfg["lora"]
        _int(lora["r"], f"{path}: lora.r", 1, 256)
        _int(lora["alpha"], f"{path}: lora.alpha", 1, 512)
        if not isinstance(lora["dropout"], (int, float)) or isinstance(lora["dropout"], bool):
            _fail(path, "lora.dropout 必须是数字")
        if not 0 <= float(lora["dropout"]) <= 1:
            _fail(path, "lora.dropout 必须在 0..1")
        mods = lora["target_modules"]
        if not mods or not all(isinstance(m, str) and m.strip() for m in mods):
            _fail(path, "lora.target_modules 必须是非空字符串列表")
        _int(cfg["training"]["steps"], f"{path}: training.steps", 1, 100000)
    if cfg.get("auto_promote") is not False:
        _fail(path, "auto_promote 必须显式为 false")

    if schema == "head":
        if cfg["base_model"] != HEAD_BASE or cfg["subfolder"] != HEAD_SUB:
            _fail(path, f"编码器固定为 {HEAD_BASE}/{HEAD_SUB}，与锁定清单不符")
        if not cfg["output"].get("file"):
            _fail(path, "output.file 不能为空")
        norm_out(cfg["output"]["file"], f"{path}: output.file")
    else:
        if not cfg["output"].get("dir"):
            _fail(path, "output.dir 不能为空")
        norm_out(cfg["output"]["dir"], f"{path}: output.dir")
        if not cfg["data"].get("train_file"):
            _fail(path, "data.train_file 不能为空")
    return cfg


def _abs_data(rel: str, where: str) -> str:
    if os.path.isabs(rel):
        raise SystemExit(f"{where} 必须是仓库内相对路径")
    p = os.path.realpath(os.path.join(ROOT, rel))
    if os.path.commonpath([os.path.realpath(DATA_ROOT), p]) != os.path.realpath(DATA_ROOT):
        raise SystemExit(f"{where} 必须落在 training/data 内")
    return p


def effective(cfg: dict, cli: dict) -> dict:
    lora = cfg["lora"]
    eff = {
        "base": cli.get("base") or cfg["base_model"],
        "steps": cli.get("steps") if cli.get("steps") is not None else cfg["training"]["steps"],
        "seq": cfg["max_seq_length"],
        "lora_r": lora["r"], "lora_alpha": lora["alpha"],
        "lora_dropout": float(lora["dropout"]),
        "target_modules": lora["target_modules"],
        "data": _abs_data(cfg["data"]["train_file"], "data.train_file"),
        "out": norm_out(cfg["output"]["dir"], "output.dir"),
    }
    if not isinstance(eff["base"], str) or not eff["base"].strip():
        raise SystemExit("base 不能为空")
    _int(eff["steps"], "steps", 1, 100000)
    _int(eff["seq"], "max_seq_length", 64, 32768)
    _int(eff["lora_r"], "lora.r", 1, 256)
    _int(eff["lora_alpha"], "lora.alpha", 1, 512)
    if not 0 <= eff["lora_dropout"] <= 1:
        raise SystemExit("lora.dropout 必须在 0..1")
    return eff


def effective_head(cfg: dict) -> dict:
    return {
        "base": cfg["base_model"], "subfolder": cfg["subfolder"],
        "data": _abs_data(cfg["data"]["train_file"], "data.train_file"),
        "eval": _abs_data(cfg["data"]["eval_file"], "data.eval_file"),
        "out": norm_out(cfg["output"]["file"], "output.file"),
    }


def _rows(path: str) -> list[dict]:
    if not os.path.exists(path):
        raise SystemExit(f"数据文件不存在：{path}（先跑 tools/eval_scenarios.py --build）")
    out = []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise SystemExit(f"{path}:{i} 不是合法 JSON：{e}") from e
    if not out:
        raise SystemExit(f"{path} 没有样本")
    return out


def inspect_gen(path: str) -> dict:
    rows = _rows(path)
    named = 0
    for r in rows:
        if not isinstance(r.get("state"), dict) or not str(r.get("input", "")).strip():
            raise SystemExit(f"{path}: 样本缺 state/input：{r.get('id')}")
        d = r.get("decision")
        if not isinstance(d, dict) or not d.get("intent"):
            raise SystemExit(f"{path}: 样本缺 decision.intent：{r.get('id')}")
        v = d.get("verdict")
        if v is not None:
            if v not in LABELS:
                raise SystemExit(f"{path}: 非法 verdict {v!r}：{r.get('id')}")
            named += 1
    if not named:
        raise SystemExit(f"{path}: 没有任何带 verdict 的样本，无法做定向 SFT")
    groups = {r.get("group") for r in rows if r.get("group")}
    return {"rows": len(rows), "labeled": named, "groups": len(groups), "path": path}


def inspect_head(train: str, eval_: str) -> dict:
    tr, ev = _rows(train), _rows(eval_)

    def labels(rows):
        got = []
        for r in rows:
            d = r.get("decision") or {}
            v = d.get("verdict") or (r.get("expected") or {}).get("verdict")
            if v in LABELS:
                got.append((r.get("group") or r.get("id"), v))
        return got

    lt, le = labels(tr), labels(ev)
    if not lt:
        raise SystemExit(f"{train}: 没有可用标签（decision.verdict 为空）")
    if not le:
        raise SystemExit(f"{eval_}: 没有可用标签，不能评估")
    gtr = {g for g, _ in lt}
    gev = {g for g, _ in le}
    if gtr & gev:
        raise SystemExit(f"训练/评估分组泄漏：{sorted(gtr & gev)[:3]}")
    dist = {v: sum(1 for _, x in lt + le if x == v) for v in LABELS}
    return {"train_rows": len(tr), "eval_rows": len(ev),
            "train_labeled": len(lt), "eval_labeled": len(le),
            "groups": len(gtr | gev), "labels": dist,
            "train": train, "eval": eval_}
