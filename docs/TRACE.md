# 两条真实端到端 trace（返修后）

全部来自 `docs/evidence/` 的实际运行输出，不是构造的示例。
两条路径都从 `init --fixture` 开始，没有给任何"你要重视核查"之类的指令。

---

## 路径 B：核对 → 建计划 → 执行 → 完成

日志：`docs/evidence/session_exec.log`

### B1 第一次「继续」

```
决策 dec_2fa41fb0bd364efc（评估器 v0.2.0，状态版本 5）
选择「核对清单」：notes/index.txt 记 alpha.md 为 3 行，实际 4 行。
  信念 #1；计划 plan:p_e08b80 已建立可执行步骤与完成条件
  观测事件 #13、#17
  打分前三：
    reconcile:notes/index.txt  +0.2820
    inspect:alpha.md           +0.1400
    inspect:beta.md            +0.1400
```

候选来自磁盘：`_scan_manifests()` 读 `notes/index.txt` 的内容，发现它有
`alpha.md 3 行 …` 这种"文件名 + 行数"的行，才提出"核对清单"这个候选。
不是靠文件名写死的。

"3 行 vs 4 行"由两次真实读取得出：一次读清单（观测 #13），一次读 `alpha.md`（#17），
行数在代码里数出来，两个数字都来自各自的观测事件。

### B2 计划带着可执行的步骤

计划不是一句标题，它存了：

```
action          rewrite_manifest_entry
target          notes/index.txt
params          {"ref": "alpha.md", "lines": 4, "target_file": "notes/alpha.md"}
completion_test notes/index.txt 记录的 alpha.md 行数等于 4
```

### B3 第二次「继续」：真的执行

```
决策 dec_1c2a3f81b04b4284（评估器 v0.2.0，状态版本 21）
执行计划 plan:p_e08b80：done
  清单记录 alpha.md 4 行，要求 4
  产物观测事件 #33
```

`notes/index.txt` 在磁盘上真的从 `3 行` 变成了 `4 行`；随后重新读取该文件，
用 `find_manifest()` 解析回读内容，确认记录值等于要求值，才把计划标 `done`。
如果回读不匹配，状态会是 `failed` 并写明原因，三次失败后转 `abandoned`（R5 覆盖）。

---

## 路径 A：纠错 → 计划转 stale → 重审 → 退出

日志：`docs/evidence/session_correct.log`

### A1 同样的核对，同样的计划

```
决策 dec_ccf98f814e8b473c（评估器 v0.2.0，状态版本 5）
选择「核对清单」：notes/index.txt 记 alpha.md 为 3 行，实际 4 行。
  信念 #1；计划 plan:p_d2e8e6 已建立可执行步骤与完成条件
```

### A2 用户更正

```
你 > 更正 1 索引器把换行符算作内容变更，行数口径不同
凯伦 > 已更正信念 #1（事件 #22）。原记录保留，未被改写。
        依赖它的 1 个计划被标为 stale：plan:p_d2e8e6
        下一次「继续」会先重审它们，并给出保留/退出结论。
```

数据库里：`beliefs#1` 被置 `superseded` + `valid_to` + `superseded_by`，新增
`belief_superseded` 事件；`plans.plan:p_d2e8e6` 从 `pending` 转 `stale`；历史观测条数不变。

### A3 「事项」显示它确实卡住了

```
陈旧（需重审）：
  plan:p_d2e8e6  把 notes/index.txt 中 alpha.md 的行数改为 4
  （完成条件：notes/index.txt 记录的 alpha.md 行数等于 4）
  — belief 1 superseded: 索引器把换行符算作内容变更，行数口径不同
```

### A4 第三次「继续」：重审必须给结论

```
决策 dec_75e6d7d660ba4c34（评估器 v0.2.0，状态版本 26）
重审计划 plan:p_d2e8e6：abandoned
  依赖信念已被更正
  该计划已离开 stale，不再占用候选。
  打分前三：
    review:plan:p_d2e8e6       +0.3545
    reconcile:notes/index.txt  +0.2820
    inspect:alpha.md           +0.1400
```

判定规则是结构性的，不是关键词：计划依赖的信念**全部**被关闭时，前提不成立，
计划退出。判据写在 `_replan()` 里，可复算。

### A5 结束状态

```
状态版本 34　事件 34　账本链 完好
有效信念 1 条：
  #2 [human_testimony] 更正：索引器把换行符算作内容变更，行数口径不同
计划 待办 0　陈旧 0　失败 0　完成 0　退出 1
```

计划离开了 stale，不再无限重复；也没有被偷偷改回 pending。

---

## 修复前的三个具体病症，现在的回归

| 病症 | 现在的行为 | 回归 |
|---|---|---|
| 同路径再读返回旧回执，信念混用旧字节与新内容 | 每次读都是新观测；实测 117 字节/4 行 → 33 字节/5 行 | R1 |
| 计划"执行"只是列目录，永远 pending | 真改文件、回读校验、`done` | R4 |
| unknown 直接被重做，覆盖别人后来的编辑 | 拒绝重试；`reconcile` 判 conflict 并保留外部编辑 | R7 R8 |

## 这条 trace 证明与不证明什么

**证明**：真实读写、后读校验、回执可追、计划有执行与完成条件、纠错不删史、
依赖重审有结论、账本可验、状态跨进程。

**不证明**：她"在乎"核查；也不证明换一个模型会有同样行为。选择变化来自
确定性打分函数，其中"已有先验信念"是一项显式输入。这是 H 的工程通路，不是 C。
