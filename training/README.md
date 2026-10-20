# 训练准备（生成模型 + Laya 线性头）

两条路线共用**同一份情景构建出的轨迹**。本轮交付的是可复跑的数据构建、严格配置与
dry-run；**没有启动训练，没有产出候选权重，也没有替换锁定模型**。

## 1. 构建数据（真实文件，不是占位路径）

```bash
cd /home/sadism/Documents/Codex/karen
python3 tools/eval_scenarios.py --build
```

当前输出（可复跑）：

```json
{"rows": 30, "train": 10, "eval": 12, "groups": 24, ...}
```

`training/scenarios.jsonl` 共 30 条，其中 22 条带 `expected.verdict`；
无标签情景不会写进训练/评估文件。按请求分组切分，训练与评估的 `group` 不相交。
每个样本都含 `decision.intent` 与 `decision.verdict`（`accept/negotiate/decline`）。

一行一个 JSON：

```json
{
  "id": "work-negotiate-01#busy",
  "group": "req-xxxxxxxx",
  "source": "synthetic/scenarios",
  "synthetic": true,
  "state": {"busy": "reading", "quota": {"cloud_attempts_left": 0}},
  "input": "帮我总结 notes/brief.md，三条要点",
  "context": [],
  "decision": {"intent": "work", "verdict": "negotiate"},
  "action": {"kind": "reply"},
  "outcome": {"ok": true, "code": "synthetic"},
  "receipts": []
}
```

生成模型训练用 `state + input` 作输入，`decision` 作目标；Laya 线性头用
`decision.verdict` 作标签。题干不含标签，避免把答案抄进输入。

## 2. 生成模型（Unsloth QLoRA，未运行）

配置：`training/unsloth_sft.yaml`。只保留脚本真正读取的字段：`base_model`、
`max_seq_length`、`data.train_file`、`lora.{r,alpha,dropout,target_modules}`、
`training.steps`、`output.dir`、`auto_promote`。

```bash
PY=~/.local/share/karen/pyenv-train/bin/python
$PY tools/train_gen.py --config training/unsloth_sft.yaml --dry-run
$PY tools/train_gen.py --config training/unsloth_sft.yaml --dry-run --steps 3   # CLI 覆盖
```

dry-run 会校验配置、读取并统计轨迹（当前 10 条，10 条带 verdict，7 组），
打印真正传给训练函数的绝对数据路径和绝对输出路径；**不 import torch/unsloth，不加载模型**。

真正执行时产出是 **PEFT adapter 目录**（默认 `training/out/gen-sft/`），不是 GGUF；
`auto_promote: false`，不会替换 `config/local-models.lock.json` 的在用权重。

## 3. Laya 决策头（冻结编码器 + 线性头，未运行）

配置：`training/laya_finetune.yaml`。只支持冻结编码器 + 线性头；`head: {}` 是固定
超参，不提供 MLP/多任务/官方 RL 的假旋钮。`base_model`/`subfolder` 必须等于锁定值
`convaiinnovations/laya` + `multilingual`，否则拒绝。

```bash
$PY tools/laya_head.py --config training/laya_finetune.yaml --dry-run
```

当前统计：train 10 条（10 标签）、eval 12 条（12 标签）、17 组、标签分布
accept 8 / negotiate 7 / decline 7；训练与评估分组无交集。dry-run 不加载 Laya/GPU。

`--fit` 仍是冻结编码器 + 线性头，不是官方 RL 微调；上游 pip 包没有决策头训练入口。
**本轮没有执行 `--fit`，没有校准结果。**

## 4. 配置校验规则

- 缺必需键、空值、错误类型、嵌套未知键、`target_modules` 非字符串列表 → 拒绝。
- `bool` 不能冒充 `int`；`steps/seq/r/alpha/dropout` 有范围。
- 输出路径按仓库根解析并 realpath，必须落在 `training/out/` 内；校验与执行用同一绝对路径。
- `auto_promote` 必须显式为 `false`。
- 缺 PyYAML 直接报错，不使用半吊子解析器。
- 数据文件不存在、无标签、字段错误、训练/评估分组重叠 → 清楚失败，零训练。

## 5. 已跑过的 smoke 与边界（历史事实）

- 0.5B 两步 smoke（loss 5.40）与 3B 两步 smoke（loss 6.37）曾完成保存→重载→生成；
- 7B 在两条已试装载路径 OOM（Unsloth 检查 / HF+PEFT 6.62GiB 已用），未训练；
- Laya 官方 RL 微调脚本不在 pip 包内，未实现；
- 没有产出可替换候选，没有云端蒸馏，没有使用真实私人数据。

## 6. 配置相关测试

```bash
PYTHONPATH=src python3 tests/test_training_prep.py
```
