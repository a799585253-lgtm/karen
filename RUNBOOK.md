# RUNBOOK

所有命令都在 `.` 下执行，且先 `export PYTHONPATH=src`。
没有第三方依赖；`python3 -V` 需 ≥ 3.11（本机 3.14.7 实测）。

## 1. 初始化一个实例

```bash
export PYTHONPATH=src
rm -rf /tmp/karen && python3 -m karen.cli init --state /tmp/karen --fixture
```

不加 `--fixture` 时工作区为空，这是默认；演示需要那三个文件时才加。

期望输出包含 `已初始化` / `实例 inst_…` / `模式 offline`。重复执行会拒绝并退出码 2，
除非加 `--force`（会删掉该目录，不影响其它路径）。

## 2. 连续交互

```bash
python3 -m karen.cli chat --state /tmp/karen
```

在提示符 `你 >` 后输入中文。输入 `帮助` 看指令，`退出` 离开。
非交互演示：

```bash
printf '清点\n继续\n退出\n' | python3 -m karen.cli chat --state /tmp/karen
```

## 3. 端到端演示（含纠错与重启）

路径 B（执行到完成）：

```bash
printf '继续\n继续\n事项\n退出\n' | python3 -m karen.cli chat --state /tmp/karen
```

第一次「继续」核对清单并建计划，第二次「继续」执行计划：真改 `notes/index.txt`，
回读校验行数一致后计划转 `done`。

路径 A（纠错 → 重审 → 退出）：

```bash
printf '继续\n更正 1 索引器把换行符算作内容变更，行数口径不同\n事项\n继续\n事项\n退出\n' \
  | python3 -m karen.cli chat --state /tmp/karen
```

退出后**重启**，第二次会话：

```bash
printf '状态\n继续\n退出\n' | python3 -m karen.cli chat --state /tmp/karen
```

第二次的「继续」应选择 `review:<plan>`，把该计划重审为 `abandoned` 并说明理由——
它不能永远停在 stale 占着候选。

## 4. 检查

```bash
python3 -m karen.cli doctor --state /tmp/karen   # 链、预算、恢复状态
python3 -m karen.cli audit  --state /tmp/karen   # JSON：链是否完好、多少 unknown
python3 -m karen.cli status --state /tmp/karen   # 人读视图
python3 -m karen.cli trace  --state /tmp/karen <decision_id>
python3 -m karen.cli export --state /tmp/karen --out /tmp/karen-export.json
```

`karen.cli` 没有 `status --budget` 开关；预算行始终包含在 `status` 输出里。

## 5. 运行控制

```bash
python3 -m karen.cli reconcile --state /tmp/karen   # 协调 unknown，不重做
python3 -m karen.cli pause  --state /tmp/karen
python3 -m karen.cli resume --state /tmp/karen
python3 -m karen.cli stop   --state /tmp/karen
```

暂停后 `继续` 会被拒绝；停止后只接受「状态」与「退出」。

## 6. 测试

```bash
PYTHONPATH=src python3 tests/test_suite.py        # 11/11，E 编号
PYTHONPATH=src python3 tests/test_regressions.py  # 14/14，R1–R11 与 F1–F3
```

两套都应在 `tests/*.json` 留下逐项证据。回归套件里 R9 会真的 `SIGKILL` 一个子进程。

## 7. 离线证明（两层，第二层才是真的）

第一层是进程内守卫（`src/karen/netblock.py`）：`socket.socket` 与 `getaddrinfo` 被替换，
对外连接直接抛 `NetworkBlocked`。它挡不住在守卫安装前就取到符号的代码。

第二层是网络命名空间，把整个测试套件放进一个**没有网络接口**的进程里跑：

```bash
bwrap --unshare-net --dev /dev \
  --ro-bind /usr /usr --ro-bind /lib /lib --ro-bind /lib64 /lib64 --ro-bind /etc /etc \
  --bind "$PWD" /work --proc /proc --tmpfs /tmp --chdir /work \
  -- env PYTHONPATH=src python3 tests/test_suite.py
```

先确认该命名空间确实不可达：

```bash
bwrap --unshare-net --dev /dev --ro-bind /usr /usr --ro-bind /lib /lib \
  --ro-bind /lib64 /lib64 --ro-bind /etc /etc --proc /proc --tmpfs /tmp -- \
  python3 -c "import socket;socket.create_connection(('1.1.1.1',443),timeout=2)"
```

应报 `OSError: Network is unreachable`。本机 `unshare -n` 无权限，`bwrap` 可用，这条路径已实测。

## 8. 崩溃恢复演练

```bash
# 会话中途 ctrl-C，或用 kill -9 杀掉 chat 进程，然后：
python3 -m karen.cli doctor --state /tmp/karen
```

若有动作中断，`恢复 unknown attempts=1`，且该 attempt 的状态是 `unknown`，不是 `succeeded`。
重跑 `tests/test_suite.py` 中的 `E06` 可复现同一行为。

## 9. 打包与全新目录验证（E24）

```bash
cd ~
rm -f karen-next-p1.zip
zip -qr karen-next-p1.zip karen-next -x '*/__pycache__/*' '*/tests/results.json'
mkdir -p /tmp/fresh && cd /tmp/fresh && rm -rf karen-next && unzip -q .-p1.zip
cd karen-next && export PYTHONPATH=src
python3 -m karen.cli init --state /tmp/fresh/inst && printf '清点\n退出\n' | python3 -m karen.cli chat --state /tmp/fresh/inst
```

## 10. 已知限制

- 只有路径级沙箱，没有进程/容器隔离；执行器只做文件读写，不执行任意代码。
- 单实例单写者；两个进程同时打开同一 `--state` 未做租约。
- 没有迁移工具、没有投影物化表（每次从事件重算）。
- 没有 V1/V2、情感、调度、委派、真实模型网关。
- 预算单位是内部配额，不是货币；离线调用不扣费。

## 11. 完整演示与分报告

```bash
PYTHONPATH=src python3 -m karen.cli demo --state /tmp/DEMO --out /tmp/demo.txt
```

依次覆盖：自主活动、意愿接受/拒绝、派单验收、私人保留与分享、资源批准/拒绝、
重启延续、纠错传播、账本审计。

```bash
PYTHONPATH=src python3 tests/test_life.py        # 16/16，含 H1 因果通路
cat docs/EHC.md                                   # E/H/C 分报告
```

## 12. 模型与数据

```bash
# 轨迹导出（不含私人内容，需要显式同意）
python3 -m karen.cli trajectories --state /tmp/DEMO --out /tmp/traj.jsonl --consent

# 本地模型端点（未配置即失败，不自动读密钥）
python3 - <<'PY'
import json; json.dump({"base_url":"http://127.0.0.1:8080/v1","model":"local",
                       "api_key_env":"LOCAL_KEY"}, open("/tmp/m.json","w"))
PY
```

当前没有任何付费模型接入；`gateway.LocalGateway` 需要显式传入配置文件。
