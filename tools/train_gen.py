#!/usr/bin/env python3
"""生成模型的有界 SFT/QLoRA 入口（Unsloth）。

诚实边界：
- 这是**训练入口**，不是已完成的训练结果。依赖或基座权重缺失时直接失败并给出准确命令，
  不会假装跑过。
- 训练用的基座是 HF 的 safetensors 权重；本机现有的 GGUF 不能直接拿来训练。
- 训练完的候选写到 training/out/，`auto_promote: false`，不会替换在用模型。

  python tools/train_gen.py --check
  python tools/train_gen.py --base Qwen/Qwen2.5-0.5B-Instruct --steps 1 --smoke
  python tools/train_gen.py --base Qwen/Qwen2.5-7B-Instruct --steps 20
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "training", "data", "train.jsonl")
OUT = os.path.join(ROOT, "training", "out")
PY = os.path.expanduser("~/.local/share/karen/pyenv-train/bin/python")

INSTR = ("你是凯伦。根据她的状态、用户请求和内核给出的约束，"
         "只输出一行 JSON：{\"intent\":\"...\",\"verdict\":\"accept|negotiate|decline\","
         "\"reason\":\"不超过30字\"}")


def row_to_text(r: dict) -> str:
    return (f"状态：{json.dumps(r.get('state', {}), ensure_ascii=False)}\n"
            f"请求：{r.get('input', '')}\n"
            f"内核约束：{json.dumps(r.get('decision', {}), ensure_ascii=False)}")


def check() -> int:
    missing = []
    for mod in ("torch", "unsloth", "trl", "peft", "datasets", "transformers"):
        try:
            __import__(mod)
        except Exception:                      # noqa: BLE001
            missing.append(mod)
    try:
        import torch
        cuda = bool(torch.cuda.is_available())
        dev = torch.cuda.get_device_name(0) if cuda else "cpu"
        vram = round(torch.cuda.get_device_properties(0).total_memory / 2**30, 1) if cuda else 0
    except Exception:                          # noqa: BLE001
        cuda, dev, vram = False, "unknown", 0
    ok = not missing
    print(json.dumps({"ok": ok, "missing": missing, "cuda": cuda, "device": dev,
                      "vram_gb": vram, "python": sys.executable,
                      "data": os.path.exists(DATA)}, ensure_ascii=False))
    if not ok:
        print("安装命令：\n  python3 -m venv ~/.local/share/karen/pyenv-train\n"
              "  ~/.local/share/karen/pyenv-train/bin/pip install torch --index-url "
              "https://download.pytorch.org/whl/cu124\n"
              "  ~/.local/share/karen/pyenv-train/bin/pip install "
              "\"unsloth[cu124-torch250]\" trl peft bitsandbytes datasets")
    return 0 if ok else 3


def train(base: str, steps: int, smoke: bool) -> int:
    if check() != 0:
        return 3
    from datasets import load_dataset
    from trl import SFTTrainer, SFTConfig
    from unsloth import FastLanguageModel

    ds = load_dataset("json", data_files=DATA, split="train")
    ds = ds.map(lambda r: {"text": f"<|im_start|>system\n{INSTR}<|im_end|>\n"
                                    f"<|im_start|>user\n{row_to_text(r)}<|im_end|>\n"
                                    f"<|im_start|>assistant\n"
                                    f"{json.dumps(r.get('decision', {}), ensure_ascii=False)}"
                                    f"<|im_end|>"})
    model, tok = FastLanguageModel.from_pretrained(
        model_name=base, max_seq_length=1024, load_in_4bit=True, dtype=None)
    model = FastLanguageModel.get_peft_model(model, r=8, lora_alpha=16,
                                             lora_dropout=0.0, bias="none",
                                             target_modules=["q_proj", "k_proj", "v_proj", "o_proj"])
    os.makedirs(OUT, exist_ok=True)
    trainer = SFTTrainer(
        model=model, tokenizer=tok, train_dataset=ds,
        args=SFTConfig(output_dir=os.path.join(OUT, "gen-sft"), max_steps=steps,
                       per_device_train_batch_size=1, gradient_accumulation_steps=1,
                       learning_rate=2e-4, logging_steps=1, save_steps=max(steps, 1),
                       max_seq_length=1024, report_to=[]))
    res = trainer.train()
    out = {"ok": True, "base": base, "steps": steps, "smoke": smoke,
           "train_loss": res.training_loss, "auto_promote": False,
           "note": "候选权重未替换在用模型；smoke 只验证管线，不代表能力。"}
    print(json.dumps(out, ensure_ascii=False))
    json.dump(out, open(os.path.join(OUT, "gen-sft-result.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--base", default="Qwen/Qwen2.5-7B-Instruct")
    ap.add_argument("--steps", type=int, default=10)
    ap.add_argument("--smoke", action="store_true")
    a = ap.parse_args()
    if a.check:
        return check()
    if not os.path.exists(DATA):
        print("先跑 tools/eval_scenarios.py --build")
        return 2
    return train(a.base, a.steps, a.smoke)


if __name__ == "__main__":
    sys.exit(main())
