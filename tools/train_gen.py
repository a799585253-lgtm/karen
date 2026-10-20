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
    """输入只放模型能独立看到的东西：状态、可用约束、请求。

    标签（verdict/reason）只在 assistant 段出现；这里绝不能带 decision，
    否则等于把答案抄进题干。
    """
    st = r.get("state") or {}
    state_txt = st.get("text") or json.dumps(
        {k: v for k, v in st.items() if k != "text"}, ensure_ascii=False)
    constraints = {k: st[k] for k in ("busy", "quota", "tools", "permissions") if k in st}
    return (f"状态：{state_txt}\n"
            f"可用约束：{json.dumps(constraints, ensure_ascii=False)}\n"
            f"请求：{r.get('input', '')}")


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


def train(base: str, steps: int, smoke: bool, offload: str = "",
          seq: int | None = None, lora_r: int = 8, lora_alpha: int = 16,
          lora_dropout: float = 0.0, out_dir: str | None = None,
          target_modules: list[str] | None = None,
          data_file: str | None = None) -> int:
    if check() != 0:
        return 3
    data_file = data_file or DATA
    from datasets import load_dataset
    from trl import SFTTrainer
    try:
        from trl import SFTConfig
    except ImportError:                      # 旧版 trl
        SFTConfig = None
    from unsloth import FastLanguageModel

    ds = load_dataset("json", data_files=data_file, split="train")
    ds = ds.map(lambda r: {"text": f"<|im_start|>system\n{INSTR}<|im_end|>\n"
                                    f"<|im_start|>user\n{row_to_text(r)}<|im_end|>\n"
                                    f"<|im_start|>assistant\n"
                                    f"{json.dumps(r.get('decision', {}), ensure_ascii=False)}"
                                    f"<|im_end|>"})
    out_dir = out_dir or os.path.join(OUT, "gen-sft-smoke" if smoke else "gen-sft")
    if not os.path.isabs(out_dir):
        out_dir = os.path.join(ROOT, out_dir)
    seq = int(seq or os.environ.get("KAREN_TRAIN_SEQ", "1024"))
    kw_load = dict(model_name=base, max_seq_length=seq, load_in_4bit=True, dtype=None)
    if offload:
        kw_load["offload_layers"] = offload          # "auto"：显存放不下的层留在内存里流式加载
    model, tok = FastLanguageModel.from_pretrained(**kw_load)
    model = FastLanguageModel.get_peft_model(model, r=lora_r, lora_alpha=lora_alpha,
                                             lora_dropout=lora_dropout, bias="none",
                                             use_gradient_checkpointing="unsloth",
                                             target_modules=target_modules or ["q_proj", "k_proj", "v_proj", "o_proj"])
    os.makedirs(out_dir, exist_ok=True)
    kw = dict(output_dir=out_dir, max_steps=steps, per_device_train_batch_size=1,
              gradient_accumulation_steps=1, learning_rate=2e-4, logging_steps=1,
              save_steps=max(steps, 1), report_to=[])
    try:
        args = SFTConfig(max_seq_length=seq, **kw)
    except TypeError:
        args = SFTConfig(max_length=seq, **kw)
    try:
        trainer = SFTTrainer(model=model, processing_class=tok, train_dataset=ds, args=args)
    except TypeError:
        trainer = SFTTrainer(model=model, tokenizer=tok, train_dataset=ds, args=args)
    res = trainer.train()
    model.save_pretrained(out_dir)
    tok.save_pretrained(out_dir)

    # 重新加载候选并生成一条：证明保存的东西能装回去
    model2, tok2 = FastLanguageModel.from_pretrained(
        model_name=out_dir, max_seq_length=seq, load_in_4bit=True, dtype=None)
    FastLanguageModel.for_inference(model2)
    probe = row_to_text(json.loads(open(data_file, encoding="utf-8").readline()))
    msgs = [{"role": "system", "content": INSTR}, {"role": "user", "content": probe}]
    ids = tok2.apply_chat_template(msgs, add_generation_prompt=True, return_tensors="pt").to("cuda")
    gen = model2.generate(input_ids=ids, max_new_tokens=64, temperature=0.0, do_sample=False)
    text = tok2.decode(gen[0][ids.shape[1]:], skip_special_tokens=True).strip()

    out = {"ok": True, "base": base, "steps": steps, "smoke": smoke,
           "train_loss": float(res.training_loss), "out_dir": out_dir,
           "reload_ok": True, "reload_sample": text[:120],
           "auto_promote": False,
           "note": "候选只写到 training/out/，不替换在用模型；smoke 只验证管线。"}
    print(json.dumps(out, ensure_ascii=False))
    json.dump(out, open(os.path.join(OUT, "gen-sft-result.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--config", default="", help="training/unsloth_sft.yaml")
    ap.add_argument("--dry-run", action="store_true", help="只校验配置与数据，不加载模型")
    ap.add_argument("--base", default=None)
    ap.add_argument("--steps", type=int, default=None)
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--offload", default="", help='显存不足时用 "auto"（层放内存中流式加载）')
    a = ap.parse_args()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from train_config import GEN_DATA, effective, inspect_gen, load, norm_out

    if a.dry_run:
        if a.config:
            eff = effective(load(a.config, "gen"), {"base": a.base, "steps": a.steps})
        else:
            eff = {"base": a.base or "Qwen/Qwen2.5-7B-Instruct",
                   "steps": a.steps if a.steps is not None else 10,
                   "seq": 1024, "lora_r": 8, "lora_alpha": 16, "lora_dropout": 0.0,
                   "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj"],
                   "data": GEN_DATA, "out": norm_out("training/out/gen-sft", "output.dir")}
            if not 1 <= eff["steps"] <= 100000:
                raise SystemExit("steps 超出 1..100000")
        stats = inspect_gen(eff["data"])
        print("生效参数：" + json.dumps(eff, ensure_ascii=False))
        print("数据：" + json.dumps(stats, ensure_ascii=False))
        return 0
    if a.check:
        return check()
    if not os.path.exists(DATA):
        print("先跑 tools/eval_scenarios.py --build")
        return 2
    if not a.config:
        return train(a.base or "Qwen/Qwen2.5-7B-Instruct", a.steps or 10, a.smoke, a.offload)
    cfg = load(a.config, "gen")
    eff = effective(cfg, {"base": a.base, "steps": a.steps})
    inspect_gen(eff["data"])
    print("生效参数：" + json.dumps(eff, ensure_ascii=False))
    return train(eff["base"], eff["steps"], a.smoke, a.offload,
                 seq=eff["seq"], lora_r=eff["lora_r"], lora_alpha=eff["lora_alpha"],
                 lora_dropout=eff["lora_dropout"], out_dir=eff["out"],
                 target_modules=eff["target_modules"], data_file=eff["data"])


if __name__ == "__main__":
    sys.exit(main())
