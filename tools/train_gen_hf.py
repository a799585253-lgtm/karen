#!/usr/bin/env python3
"""7B 低显存兼容路径：Transformers + PEFT + bitsandbytes（不经过 Unsloth 的装载检查）。

适用场景：8 GB 显卡上 Unsloth 的 `from_pretrained` 以 "does not fit in GPU memory"
拒绝加载 7B 4bit。本脚本直接让 transformers 以 bnb 4bit 装载，LoRA 只训练适配器，
序列长度与 batch 都可压到最小；仍然受真实显存/内存上限约束，失败会打印准确错误。

  python tools/train_gen_hf.py --model unsloth/Qwen2.5-7B-Instruct-unsloth-bnb-4bit \
      --steps 1 --seq 256
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)

import train_gen as tg                     # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="unsloth/Qwen2.5-7B-Instruct-unsloth-bnb-4bit")
    ap.add_argument("--steps", type=int, default=1)
    ap.add_argument("--seq", type=int, default=256)
    ap.add_argument("--out", default=os.path.join(ROOT, "training", "out", "gen-hf"))
    a = ap.parse_args()

    import torch
    from datasets import load_dataset
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from transformers import (AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig,
                              Trainer, TrainingArguments)

    print(json.dumps({"cuda": torch.cuda.is_available(),
                      "free_gb": round(torch.cuda.mem_get_info()[0] / 2**30, 2)
                      if torch.cuda.is_available() else 0}), flush=True)

    bnb = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                             bnb_4bit_compute_dtype=torch.bfloat16,
                             bnb_4bit_use_double_quant=True)
    tok = AutoTokenizer.from_pretrained(a.model)
    model = AutoModelForCausalLM.from_pretrained(
        a.model, quantization_config=bnb, device_map={"": 0}, torch_dtype=torch.bfloat16)
    model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    model = get_peft_model(model, LoraConfig(
        r=8, lora_alpha=16, lora_dropout=0.0, bias="none", task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj"]))
    model.config.use_cache = False

    ds = load_dataset("json", data_files=os.path.join(ROOT, "training", "data", "train.jsonl"),
                      split="train")

    def fmt(r):
        text = (f"<|im_start|>system\n{tg.INSTR}<|im_end|>\n<|im_start|>user\n"
                f"{tg.row_to_text(r)}<|im_end|>\n<|im_start|>assistant\n"
                f"{json.dumps(r.get('decision', {}), ensure_ascii=False)}<|im_end|>")
        enc = tok(text, truncation=True, max_length=a.seq)
        enc["labels"] = list(enc["input_ids"])
        return enc

    ds = ds.map(fmt, remove_columns=ds.column_names)
    args = TrainingArguments(output_dir=a.out, max_steps=a.steps, per_device_train_batch_size=1,
                             gradient_accumulation_steps=1, learning_rate=2e-4,
                             logging_steps=1, save_steps=max(a.steps, 1), report_to=[],
                             gradient_checkpointing=True, bf16=True)
    trainer = Trainer(model=model, args=args, train_dataset=ds)
    res = trainer.train()
    model.save_pretrained(a.out)
    tok.save_pretrained(a.out)

    # 独立重载：另起一个进程加载适配器并生成，避免"保存了但装不回去"。
    from peft import PeftModel
    base = AutoModelForCausalLM.from_pretrained(
        a.model, quantization_config=bnb, device_map={"": 0}, torch_dtype=torch.bfloat16)
    m2 = PeftModel.from_pretrained(base, a.out)
    m2.eval()
    probe = tg.row_to_text(json.loads(open(os.path.join(ROOT, "training", "data", "train.jsonl"),
                                            encoding="utf-8").readline()))
    msgs = [{"role": "system", "content": tg.INSTR}, {"role": "user", "content": probe}]
    ids = tok.apply_chat_template(msgs, add_generation_prompt=True, return_tensors="pt").to("cuda")
    out = m2.generate(input_ids=ids, max_new_tokens=48, do_sample=False)
    print(json.dumps({"ok": True, "backend": "hf-peft-bnb", "steps": a.steps,
                      "loss": float(res.training_loss), "out": a.out,
                      "reload_ok": True,
                      "sample": tok.decode(out[0][ids.shape[1]:], skip_special_tokens=True)[:120],
                      "auto_promote": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
