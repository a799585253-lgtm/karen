"""训练配置 dry-run：只解析、校验键，不加载模型、不训练。

用法：python3 tools/train_config_check.py training/unsloth_sft.yaml \
          training/laya_finetune.yaml
"""
import sys

KNOWN = {
    "unsloth_sft.yaml": {"base_model", "max_seq_length", "load_in_4bit", "lora",
                         "training", "output", "auto_promote", "seed"},
    "laya_finetune.yaml": {"base_model", "data", "head", "calibration",
                           "output", "auto_promote", "seed"},
}


def load(path: str) -> dict:
    try:
        import yaml
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except ImportError:
        out, stack = {}, []
        for line in open(path, encoding="utf-8"):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            indent = len(line) - len(line.lstrip())
            key, _, val = line.strip().partition(":")
            while stack and indent <= stack[-1][0]:
                stack.pop()
            if not val.strip():
                node = {}
                if stack:
                    stack[-1][1][key] = node
                else:
                    out[key] = node
                stack.append((indent, node))
            else:
                target = stack[-1][1] if stack else out
                target[key] = val.strip()
        return out


def main(paths):
    bad = 0
    for p in paths:
        name = p.rsplit("/", 1)[-1]
        try:
            cfg = load(p)
        except Exception as e:                        # noqa: BLE001
            print(f"FAIL {p}: {type(e).__name__}: {e}")
            bad = 1
            continue
        keys = set(cfg)
        unknown = keys - KNOWN.get(name, keys)
        print(f"OK {p}: {len(keys)} 个顶层键"
              + (f"；未支持并会被忽略：{sorted(unknown)}" if unknown else "；全部为脚本已知键"))
        if name == "unsloth_sft.yaml" and "auto_promote" not in keys:
            print("WARN 缺 auto_promote:false（候选不得自动替换锁定权重）")
            bad = 1
    return bad


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["training/unsloth_sft.yaml",
                                    "training/laya_finetune.yaml"]))
