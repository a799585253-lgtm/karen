# 凯伦 v0.1001

一个「持久数字个体」的垂直切片：同一个实例、同一段历史、一套会因经历而改变的取舍，
而不是每次从提示词重新开始的聊天机器人。

> **0.1001 的范围**：固定本地 Qwen2.5-7B + Laya，支持持续活动、真实资料项目、
> 跨进程续做、对话纠正与私有边界；本地活动不消耗云端额度。
> 模型表达仍有波动，长期人格稳定性尚未验证。见 [发布说明](docs/releases/0.1001.md)
> 和 [独立验收](docs/evidence/release-0.1001-audit.md)。

## 0.1001 已部署本机的入口

```bash
bin/karen-resident start        # http://127.0.0.1:8890/
bin/karen-resident status
bin/karen-resident restart
```

以上用于已经配置好固定本地权重与运行时的机器。模型权重不随仓库分发；换机器部署时，
需要按 `config/local-models.lock.json` 配置本机模型、运行时与路径。
本地部署和训练准备见 [当前状态](docs/evidence/0.1001-STATUS.md)、
[训练说明](training/README.md)。下方保留旧版本的无模型离线与云端展示入口。

![0.1001 实际生成的离线检索工件](docs/evidence/release-0.1001-search.jpg)

## 现在真的能做什么

| 能力 | 状态 |
|---|---|
| 本机网页界面（聊天、活动、暂停/恢复、额度） | 可用，只绑 `127.0.0.1` |
| 固定本地 7B + Laya | 可用；不发送对话到云端，不消耗云端额度 |
| 接入 OpenAI 兼容的 DeepSeek 路由，单轮对话 | 兼容保留，需自行配置与授权 |
| 离线模式（看历史、看活动，不假装会聊天） | 可用，零调用 |
| 全机统一预算账本（attempt、金额、占用、未知费用） | 可用 |
| 工作请求 → 资料索引、去重与离线检索页 → 回执 | 本地入口可用；项目可跨进程续做 |
| 意愿判断（接受/拒绝/协商，依据正在做的事与承诺） | 本地入口已接通；权限仍由内核控制 |
| 纠正（边界）与历史断言（claims）分开存储，按动作结果类别核对 | 已实现，离线测试通过 |
| 自主活动（事件驱动、可暂停、无候选时等待） | 本地常驻入口可用；不靠重复模型心跳维持 |

## 兼容入口：无模型离线

需要 **Python ≥ 3.11**，**只用标准库**，没有 `pip install`。

```bash
cd karen
bin/karen start                 # 建实例（默认 ~/.local/share/karen/instance）
bin/karen open --offline        # 本机页面 http://127.0.0.1:8765/
```

离线模式下点发送不会得到假回复：页面会明确说明没有接通模型，并把这条说明写进历史。

```bash
bin/karen talk "你好"           # 命令行入口
bin/karen day                   # 离线走几步（确定性，不调用模型）
bin/karen balance               # 查看全机账本
```

## 接通你自己的模型

1. 复制配置模板，填入你自己的端点与模型名：

   ```bash
   cp config/model.example.json config/model.local.json
   ```

   ```jsonc
   {
     "base_url": "https://your-endpoint.example/v1",
     "model": "your-model-name",
     "api_key_env": "KAREN_MODEL_API_KEY",
     "thinking": "disabled",
     "pricing": {
       "in_cny_per_mtok": 20.0,
       "out_cny_per_mtok": 80.0,
       "source": "你自己的价格来源；缺了就不发请求"
     },
     "limits": { "enforce": true, "max_attempts": 20, "total_cny": 5.0,
                 "max_in_tokens": 4000, "max_out_tokens": 1024 }
   }
   ```

2. 密钥只放环境变量（不要写进仓库、命令行参数或日志）：

   ```bash
   export KAREN_MODEL_API_KEY=...
   bin/karen open --display
   ```

   已有 `.env` 形式凭据时，可以让启动器只读其中一个键：

   ```bash
   KAREN_KEY_FILE=~/.config/karen/keys.env KAREN_KEY_NAME=MY_KEY \
     bin/karen-live open --display
   ```

3. 建额度。程序不能给自己授权，必须写明谁批准的：

   ```bash
   bin/karen budget --grant "试用" --attempts 30 --fen 500 --authorized-by "我"
   ```

   账本在 `~/.local/state/karen/spend.db`，是**全机**的：换实例目录、换模型、换入口
   都不会重置额度。没有价格（`pricing` 缺失或 `pricing.source` 为空）时不会发请求。

## 三种模式

| 模式 | 启动 | 每次发送外发什么 | 花费 |
|---|---|---|---|
| 离线 | `bin/karen open --offline` | 不外发 | 0 |
| 展示（v0.1 单轮） | `bin/karen open --display` | 当前这一句 + 合成房间状态（书、薄荷等对象） | 每句 1 次调用 |
| 连续（v0.2 多轮） | `bin/karen open --continuous` | 当前句 + 最近 8 条对话 + 4 条真实活动（默认**只预览不外发**） | 获准后每句 1–2 次 |
| 完整 | `bin/karen open` | 意图识别 + 最近动作 + 状态 + 核对结论 | 每句约 2 次调用，工作请求更多 |
| 本地（0.1001） | `python3 -m karen.web --state DIR --local --port 8881` | **不外发**：本地 7B + Laya，全部在本机 | 0（不耗云端额度） |

本地模式启动时先按 `config/local-models.lock.json` 核对生成权重、Laya 权重与
`llama-server` 版本（sha256 + size，带 mtime 缓存）；不一致就拒绝启动。
页面徽章写「本地模式」，`/api/project` 才会用本地模型提项目。

连续模式新增外传，默认关闭：界面显示「未授权外发」，发送只生成本地预览清单；
要真正外发必须显式设 `KAREN_CONTINUOUS_APPROVED=1`。
预览不调用模型、不写事件，可以直接在页面上或 `bin/karen preview "…"` 查看。

展示模式**不发送**聊天历史、文件、笔记、路径、账本或其他应用数据，也**不启用**自主活动
与工作派单。页面徽章写「展示模式」，输入框上方写明外发范围。

## 停止

```bash
# 前台启动：Ctrl-C
pkill -f 'karen.web'      # 或按启动时打印的 PID
```

没有开机自启、没有定时任务、没有后台模型循环；关掉网页不影响服务，停掉服务就全停。

## 目录

```
bin/karen            统一入口（start/talk/day/open/pause/budget/why/wire…）
bin/karen-live       从本机凭据文件注入密钥后启动（不打印、不进命令行）
src/karen/           内核：store / runtime / life_ops / mind / will / work / claims / web / metering / spend
config/              配置模板（真实配置 model.local.json 不进仓库）
tests/               121 项离线测试
tools/               离线会话演示、诊断脚本、接线自检
docs/                状态、预算、模型接线说明与证据
```

## 测试

```bash
for t in test_suite test_regressions test_life test_metering test_mind \
         test_will test_verify test_launcher test_web test_ui_render test_display; do
  PYTHONPATH=src python3 tests/$t.py
done
```

`test_ui_render` 需要无头 Chromium（`chromium` 或 `google-chrome-stable`），其余只用标准库。
模型调用一律打桩，跑测试不花钱、不联网。

## 数据与隐私

- 实例、账本、日志都在本机：`~/.local/share/karen/instance`、`~/.local/state/karen/spend.db`。
- 没有遥测、没有上报、没有远程账号。
- 只有你点发送时才外发，外发内容见上表；展示模式的模板见 `src/karen/display.py`。
- 密钥只从环境变量读取，不写进数据库、日志或回复。

## 能力边界

**已实测**：本机页面、离线模式、展示模式接线（合成提示得到正确回复）、账本计量与停止、
预算按占用扣减、页面消息按事件 id 去重、纯休息时零模型调用。

**已实现，但只用替身/离线测试验证**：意愿判断、纠正与撤销、历史断言核对、工作三层验收、
自主活动调度、暂停/恢复跨重启。这些在展示模式里**未启用**。

**未验证**：真实长对话的稳定性、跨模型迁移的普遍性、多实例并发写、进程级沙箱、
E01 来源认证、E17 投影重建、跨情境迁移的因果检验。

## 许可

本仓库**未附开源许可证**。保留所有权利；未经作者书面许可不得再分发。
若要以某种许可证发布，请自行添加 `LICENSE` 并更新本节。
