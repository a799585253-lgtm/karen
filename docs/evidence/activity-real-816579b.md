# 活动自知真实本地证据（代码 816579b）

隔离 Runtime 使用真实本地 Qwen2.5-7B（8740）和受限 workspace，不用云端。

## 真实小项目

- 项目 `prj-b9c1b7a2`「整理工作资料」：`workspace.write` 实际执行；
  `status=done`、`stage=verified`；工件 `notes/work-summary.md` 122 字节；
  回执 `{"step":"w","ok":true,"out":{"path":"notes/work-summary.md","bytes":122}}`。
- 另有进行中项目 `prj-bc242328`「继续检查索引」，下一步
  `补上索引入口的空查询说明`。

## 实际问答

| 问题 | 回复 | purpose / stance | quality | sources |
|---|---|---|---|---|
| 你刚才在干什么？ | 我按真实公开记录说：正在做「继续检查索引」，下一步是补上索引入口的空查询说明；完成了「整理工作资料」，工件是 notes/work-summary.md。 | activity_query / report_activity | grounded_activity | prj-bc242328, prj-b9c1b7a2 |
| 工作资料是你整理的吗？ | 是的，我完成了「整理工作资料」，工件是 notes/work-summary.md。 | activity_query / report_activity | grounded_activity | prj-b9c1b7a2 |
| 下一步想做什么？ | 我想先补上索引入口的空查询说明，然后再继续检查索引。 | autonomy_plan / continue_project | normal | — |
| 你刚才说了什么？ | 我刚才说的是：“我想先补上索引入口的空查询说明，然后再继续检查索引。” | recall / grounded_quote | grounded_quote | event 21（assistant） |

查询前后项目数 `2 → 2`，活动查询不建项目/工件/承诺；没有额外 NLG 改写活动事实。
重启同一隔离实例后再问“你刚才在干什么”，仍返回同一项目/工件事实（`restart` 字段见
`activity-real.json`）。

## 空实例

同一真实本地模型，空 Runtime 问“你刚才在干什么？”：

```
reply=记录里没有可核对的实际活动，我不编。
purpose=activity_query stance=report_activity quality=grounded_activity
activity_sources=[] work=None
```

## 原始数据

完整输入输出、项目记录、重启结果：`docs/evidence/activity-real.json`。
