# v0.1 demo 说明

版本：`0.1.0-demo`（`VERSION`）。这份文档只回答两件事：**这一版能对外展示什么**，
以及**哪些说法不能对外说**。

## 三种模式的数据通路

| | 离线 `--offline` | 展示 `--display` | 完整（默认） |
|---|---|---|---|
| 模型调用 | 无 | 每句 1 次 | 意图 1 次 + 回复 1 次；工作请求再加 |
| 发给模型 | — | 当前这一句 + 合成房间状态 | 最近 6 条动作、情绪状态、核对结论、理解与决定 |
| 自主活动 | 关 | 强制关 | 默认关，页面可开（45 秒一步） |
| 工作派单 | 否 | 否 | 是（读 workspace 材料，三层验收） |
| 适合 | 看历史、看活动 | 首次展示、试用 | 完整内核演示 |

展示模式的提示词模板固定在 `src/karen/display.py`：房间对象只暴露
`moisture / read / pages / solved / arranged` 这几个可观测字段。

## 完整内核算什么

| 机制 | 代码 | 测试 |
|---|---|---|
| 意愿判断（兴趣、承诺、代价参与接受/拒绝/协商） | `will.py` | `test_will.py` Q1–Q12（17 项） |
| 纠正=边界、断言=claims，分开存、按结果类别核对 | `talk.py` `claims.py` | `test_will.py`、`tools/claims_demo.py` |
| 工作验收三层：格式 → 依据 → 覆盖，冲突判 uncertain | `work.py` | `test_verify.py`（16 项） |
| 负面经历改变后续选择（−0.3 记录使浇水候选转负） | `life_ops.py` `life.py` | `test_mind.py` N9 |
| 模型只从真实候选里选，越界回退确定性顺序 | `mind.py` | `test_mind.py` N1–N12 |
| 预算：全机账本、先预留后结算、未知费用保持占用 | `metering.py` `spend.py` | `test_metering.py` M1–M11 |
| 单写者：Runtime 只活在一个线程，HTTP 只读或排队 | `web.py` | `test_web.py` W1–W12 |
| 页面按事件 id 渲染，不重复、不吞重复输入 | `web.py` | `test_ui_render.py` B1–B2 |
| 展示模式外发范围 | `display.py` | `test_display.py` D1–D4 |

## 不能说的话

- 不能说「凯伦数字生命已完成」。这一版是垂直切片，跨情境迁移的因果检验（C 层）没做。
- 不能说「完整对话已验证」。展示模式只做单轮；完整模式有离线测试，但没在这一版做真实长会话。
- 不能说「自主生活已启用」。默认关闭，展示模式强制关闭。
- 不能把替身测试说成真实模型结果。所有 `tests/` 里的模型调用都是打桩。

## 复现

```bash
for t in test_suite test_regressions test_life test_metering test_mind \
         test_will test_verify test_launcher test_web test_ui_render test_display; do
  PYTHONPATH=src python3 tests/$t.py
done
```

预期：121 项通过。`test_ui_render` 需要本机有无头 Chromium。

## 证据文件

- `docs/evidence/ui.png` — 离线模式页面（隔离实例，合成消息）
- `docs/evidence/ui-after-fix.png` — 消息去重修复后的页面（隔离实例）
- `docs/evidence/tests.log` — 121 项测试输出
- `docs/STATUS.md` — 更细的工程状态与未验证项清单
