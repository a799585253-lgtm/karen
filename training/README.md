# 训练准备（生成模型 + Laya）

两条路线共用**同一套情景**与**同一份轨迹格式**。本轮交付配置、数据格式、合成情景集，
以及已实际跑过的 0.5B/3B 两步 smoke（只证明工程管线，不代表人格/能力形成）；
没有产出可替换锁定权重的候选，也没有做 Laya 决策头官方微调。

## 统一轨迹格式

一行一个 JSON：

```json
{
  "id": "work-negotiate-01#busy",
  "source": "project/prj-ab12cd34",         // 来源，便于追溯；合成数据写 synthetic
  "synthetic": true,                         // 合成/演示数据必须为 true
  "state": {                                 // 当时的个人状态摘要（不是全文历史）
    "interests": [{"object": "book_field", "state": "maintained", "weight": 0.75}],
    "commitments": [],
    "mood": {"valence": 0.1, "arousal": 0.2},
    "quota": {"cloud_attempts_left": 0, "local": "ok"}
  },
  "input": "帮我总结 notes/brief.md，三条要点",
  "context": ["用户：你在看什么书？", "凯伦：《野外的信》，第四页。"],
  "decision": {"intent": "work", "verdict": "negotiate",
               "reason": "正在读《野外的信》，不想中途断开",
               "alternative": "十分钟后我来做"},
  "action": {"kind": "reply", "text": "……"},
  "outcome": {"ok": true, "code": "reply.sent"},
  "receipts": [{"tool": "workspace.read", "path": "notes/brief.md", "ok": true}]
}
```

训练生成模型时，把 `state + context + input` 拼成提示，`decision.reason + action.text`
作为目标；训练 Laya 时，`state + input` 作为输入，`decision.verdict / action.kind` 作为标签。
**同一 `input` 必须至少配两种不同 `state`**，否则学到的是固定性格。

## 生成模型（Unsloth QLoRA）

配置：`unsloth_sft.yaml`

```bash
# 依赖已装在 ~/.local/share/karen/pyenv-train（Unsloth 2026.10.7 / torch 2.14.1+cu130）
python tools/to_trajectory.py --state ~/.local/share/karen/instance \
  --out training/data/train.jsonl --include-synthetic
python tools/train_gen.py --check
python tools/train_gen.py --base Qwen/Qwen2.5-7B-Instruct --steps 20
```

产出 `training/out/...gguf` 是**候选**，`auto_promote: false`，不会自动替换
`config/local-models.lock.json` 里锁定的权重。

## Laya 决策模型

配置：`laya_finetune.yaml`

```bash
# 需要 laya 运行时（独立 venv 已装；官方训练需上游仓库脚本，见文末缺口）
python tools/laya_train.py --fit        # 温度校准（可跑）
python tools/laya_head.py --fit         # 冻结编码器 + 线性头（可跑）
```

`tools/laya_train.py` 只做温度校准，`tools/laya_head.py` 做线性头；pip 版 laya 只暴露 fit_temperatures/fit_binning/fit_temperature_map/fit_abstention_thresholds，没有决策头训练入口；官方 RL 微调需要上游仓库的训练脚本，
本轮只固定了数据契约与超参。**没有训练，也没有校准结果。**

## 情景集

`training/scenarios.jsonl` 共 30 条（24 组），覆盖：忙时协商 / 空闲接受 / 临时与长期约定 /
历史断言的支持与反驳 / 指代 / 无事可做时等待 / 额度为零 / 私人内容不外发。
每条都标注期望行为，可直接跑 `python tools/eval_scenarios.py`（已实现）做自动判定。

## 没做的事

- 已完成：0.5B 两步（loss 5.40）与 3B 两步（loss 6.37）的保存→重载→生成 smoke；
- 7B 在两条装载路径上 OOM（Unsloth 装载检查 / HF+PEFT 6.62GiB 已用），未训练；
- 未做：Laya 决策头官方微调（上游脚本缺失），未替换锁定权重。
- 没有产出候选权重，没有替换在用模型。
- 云端蒸馏与 Agent Lightning 只留了数据格式兼容（`source` / `receipts` 字段），没有接入。
- 训练数据的隐私过滤依赖 `tools/to_trajectory.py` 的规则：私人事件（`private: true`
  或 `visibility: private`）整条跳过，文件正文不进轨迹，只记路径与长度。

## 配置 dry-run（不训练）

```bash
python3 tools/train_config_check.py training/unsloth_sft.yaml training/laya_finetune.yaml
```

未实现的键会在输出里列为“未支持并会被忽略”；`auto_promote: false` 必须存在。
