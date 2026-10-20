"""训练配置加载：严格白名单、类型校验、dry-run 实参。不训练、不碰 GPU。"""
import os

SCHEMAS = {
    "gen": {
        "base_model": str, "max_seq_length": int, "load_in_4bit": bool,
        "lora": dict, "training": dict, "output": dict,
        "auto_promote": bool, "seed": int,
    },
    "head": {
        "base_model": str, "data": str, "head": dict, "output": dict,
        "auto_promote": bool, "seed": int,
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
        if k in cfg and not isinstance(cfg[k], typ):
            raise SystemExit(f"{path}: {k} 类型应为 {typ.__name__}")
    if cfg.get("auto_promote") is not False:
        raise SystemExit(f"{path}: auto_promote 必须显式为 false")
    out = (cfg.get("output") or {}).get("dir", "")
    if out and (os.path.isabs(out) or ".." in out):
        raise SystemExit(f"{path}: output.dir 必须是仓库内相对路径，当前 {out!r}")
    return cfg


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
