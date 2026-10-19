# 模型接线：已接通，1 次真实调用

2026-10-19 首次接线完成。模型 `cn:deepseek-v4.1-flash`（网关 `/v1/models` 实测存在），
`thinking: disabled` 的非思考配置，真实调用 1 次成功。

| 项 | 实测值 |
|---|---|
| 模型 id | `cn:deepseek-v4.1-flash`（网关返回 `only_reasoning: true`，已显式关闭思考） |
| attempt | 2 / 20（第 1 次被本进程网络闸门拦下，属于我的接线错误，按规则照常计入） |
| token | 输入 39，输出 22 |
| 花费 | 1 分（**上界**，不是账单，见下） |
| 回复 | 「先给缺水的薄荷浇水——它是这三者中唯一会因延迟而不可逆地枯萎的。」 |

## 价格：我没有真实单价

网关只提供 `credits: x0.11` 这种内部倍率，`/v1/pricing`、`/v1/usage`、`/v1/balance`
全部 404，本机配置里也没有该网关的人民币单价。按你的规则，内部单位不能当真实费用。

所以我用了**声明式上界**：输入 20 元/Mtok、输出 80 元/Mtok（约为常见官方列表价的
十倍）。效果是 ¥5 上限在任何实际价格下都不会被突破，代价是「花费」一栏是上界而非账单。
单次最坏预留 17 分，500 分上限下最多 29 次最坏情况。

**如果你知道实际单价，告诉我，我改 `pricing` 并重算已发生的 1 次。**

## 你需要做的三件事

### 1. 注入密钥（不要发在聊天里）

```bash
export KAREN_MODEL_API_KEY='...'      # 当前 shell 有效
```

程序只读这一个变量名。不扫描 `~/.config`、不读其他程序的凭据、不写进代码或日志。
`karen model status` 只显示"已设置/未设置"，从不打印内容。

### 2. 写一份配置文件（价格必须你填）

`config/model.local.json`（示例在 `config/model.example.json`）：

```json
{
  "base_url": "https://<你的 DeepSeek 端点>/v1",
  "model": "<核对后的型号 id>",
  "api_key_env": "KAREN_MODEL_API_KEY",
  "pricing": {
    "in_cny_per_mtok": 0.0,
    "out_cny_per_mtok": 0.0,
    "source": "<你在哪里看到的这个价格，哪天>"
  },
  "limits": {"max_attempts": 20, "total_cny": 5.0,
             "max_in_tokens": 4000, "max_out_tokens": 1024}
}
```

`pricing.source` 不是装饰：没有它，配置加载直接失败。**我不会替你填价格**——
猜一个价格会得到一个看起来被约束、实际没有被约束的预算。

### 3. 先核对型号，再花第一分钱

```bash
PYTHONPATH=src python3 -m karen.cli model probe --state /tmp/K --model-config config/model.local.json
```

`/models` 是免费端点，会列出可用型号并标出配置里写的那个是否在列表中。
把核对结果写进 `model` 字段，再跑一次单次测试：

```bash
PYTHONPATH=src python3 -m karen.cli model test --state /tmp/K --model-config config/model.local.json
```

## 已经生效的约束

| 约束 | 实现 | 测试 |
|---|---|---|
| 总费用 ≤ ¥5 | 预算以「分」存整数，按本期 period 硬上限 | M3 |
| 最多 20 次 attempt | 每次调用前计数，失败与重试都算 | M2 / M9 |
| 单次输入 ≤ 4000 token | 保守估算（CJK 1 字≈1 token，ASCII 4 字≈1 token），超限直接拒绝 | M7 |
| 单次输出 ≤ 1024 token | 写进请求的 `max_tokens` | —— |
| 未知费用不算 0 | 缺 `usage` 时预留保持占用，状态记 unknown | M5 |
| 调用前预留、调用后按实际结算 | 预留取最坏情况（满输入+满输出） | M4 |
| 日志不含原文 | 只存请求/回复的 sha256 与 token 数 | M8 |
| 不外发私人内容 | 发送前检查私人条目正文与密钥字面量 | M6 |

## 不会发生的事

- 不会自动续额度，不会变成无限后台调用。
- 不会因为调用失败就偷偷换模型重试；失败照常计入 attempt。
- 不会把 `cost_units=0` 当作零成本。内部单位与人民币是两个账本。
- 不会读取 `~/.hermes/config.yaml` 或任何其他程序的密钥。

## 网络闸门

启用模型不等于放开网络。进程内闸门只放行配置里的那一个端点
（当前 `127.0.0.1:7863`），其余连接与 DNS 一律拒绝；`base_url` 指向非本机地址时
直接拒绝运行，需要先走资源协商。M10 覆盖此行为。

## 当前状态

```
attempts  2 / 20        （1 次网络闸门拦截 + 1 次成功）
花费      1 分（上界）
密钥      已设置（不显示内容）
模型      cn:deepseek-v4.1-flash
```
