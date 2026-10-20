"""训练配置加载：严格白名单、类型校验、dry-run 实参。不训练、不碰 GPU。"""
import os

SCHEMAS = {
    "gen": {
        "base_model": str, "max_seq_length": int,
        "lora": dict, "training": dict, "output": dict,
        "auto_promote": bool,
    },
    "head": {
        "base_model": str, "subfolder": str, "data": dict, "head": dict,
        "output": dict, "auto_promote": bool,
    },
}


def load(path: str, schema: str = "gen") -> dict:
    try:
        import yaml
    except ImportError as e:
        raise SystemExit("缺少 PyYAML：请用项目训练 venv 运行（不提供半吊子解析器）") from e
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if not isinstance(cfg, dict):
        raise SystemExit(f"{path}: 顶层必须是映射")
    allowed = SCHEMAS[schema]
    unknown = sorted(set(cfg) - set(allowed))
    if unknown:
        raise SystemExit(f"{path}: 未支持字段 {unknown}；请删掉或移到远期设计文件")
    for k, typ in allowed.items():
        if k in cfg:
            v = cfg[k]
            if typ is int:
                if not isinstance(v, int) or isinstance(v, bool):
                    raise SystemExit(f"{path}: {k} 必须是整数（bool 不算）")
            elif not isinstance(v, typ):
                raise SystemExit(f"{path}: {k} 类型应为 {typ.__name__}")
    nested = {"lora": {"r": int, "alpha": int, "dropout": float,
                       "target_modules": list},
              "training": {"steps": int},
              "output": {"dir": str, "file": str},
              "data": {"train_file": str}, "head": {}}
    for sec, spec in nested.items():
        val = cfg.get(sec)
        if val is None:
            continue
        if not isinstance(val, dict):
            raise SystemExit(f"{path}: {sec} 必须是映射")
        bad = sorted(set(val) - set(spec))
        if bad:
            raise SystemExit(f"{path}: {sec} 下未支持字段 {bad}")
        for k, typ in spec.items():
            if k in val:
                v = val[k]
                if typ is int and (not isinstance(v, int) or isinstance(v, bool)):
                    raise SystemExit(f"{path}: {sec}.{k} 必须是整数")
                if typ is not int and not isinstance(v, typ):
                    raise SystemExit(f"{path}: {sec}.{k} 类型应为 {typ.__name__}")
    if cfg.get("auto_promote") is not False:
        raise SystemExit(f"{path}: auto_promote 必须显式为 false")
    out = ((cfg.get("output") or {}).get("dir")
           or (cfg.get("output") or {}).get("file") or "")
    if out:
        root = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "training", "out"))
        target = os.path.realpath(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), out))
        if os.path.isabs(out) or os.path.commonpath([root, target]) != root:
            raise SystemExit(f"{path}: 输出必须落在 training/out 内，当前 {out!r}")
    return cfg


def effective_head(cfg: dict) -> dict:
    return {"base": cfg["base_model"], "subfolder": cfg.get("subfolder", ""),
            "train_file": (cfg.get("data") or {}).get("train_file", ""),
            "out_file": (cfg.get("output") or {}).get("file", "")}


def effective(cfg: dict, cli: dict) -> dict:
    """CLI 覆盖配置；只返回脚本真正会用的字段。"""
    lora = cfg.get("lora") or {}
    train = cfg.get("training") or {}
    eff = {
        "base": cli.get("base") or cfg["base_model"],
        "steps": cli.get("steps") if cli.get("steps") is not None else train.get("steps", 10),
        "seq": cfg.get("max_seq_length", 1024),
        "lora_r": lora.get("r", 8),
        "lora_alpha": lora.get("alpha", 16),
        "lora_dropout": lora.get("dropout", 0.0),
        "out": (cfg.get("output") or {}).get("dir", "out/gen-sft"),
    }
    return eff
