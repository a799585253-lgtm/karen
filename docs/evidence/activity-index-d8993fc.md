# 活动自知：真实索引/检索工件（代码 d8993fc）

隔离 Runtime，真实本地 Qwen2.5-7B（8740），受限 workspace；输入材料明确标为合成公开资料，
不读取任何用户资料。

## 真实项目与算子

项目 `prj-890e24c0`「整理公开资料索引」，两步都实际执行：

1. `text.index root=notes/synthetic out=notes/generated/index.md`
   - 回执：`{"step":"index","ok":true,"out":{"path":"notes/generated/index.md","files":2,"bytes":216,"skipped":0,"truncated":false}}`
   - 索引确实包含 `notes/synthetic/alpha.md` 和 `notes/synthetic/beta.md`。
2. `text.search_page root=notes/synthetic out=notes/generated/search.html`
   - 回执：`{"step":"search","ok":true,"out":{"path":"notes/generated/search.html","docs":2,"bytes":1837,"truncated":false,"skipped":0}}`
   - 工件确实包含 `SYNTHETIC_PUBLIC_ALPHA` 和 `SYNTHETIC_PUBLIC_BETA` 的正文。

项目最终 `status=done`、`stage=verified`；工件 `notes/generated/search.html`，1836 字节；
结果有 index 与 search 两条真实回执。这里不是把一条固定 122 字节笔记改叫索引；旧的
`workspace.write` 演示已单独归档为“写一条记录”，见
`activity-real-916c1f8.md`。

## 实际问答

| 问题 | 回复 | purpose / stance | quality |
|---|---|---|---|
| 你刚才在干什么？ | 我按真实公开记录说：正在做「继续检查公开检索页」，下一步是补上空查询说明；完成了「整理公开资料索引」，工件是 notes/generated/search.html。 | activity_query / report_activity | grounded_activity |
| 公开资料索引是你整理的吗？ | 是的，我完成了「整理公开资料索引」，工件是 notes/generated/search.html。 | activity_query / report_activity | grounded_activity |
| 下一步想做什么？ | 我想先补上空查询说明，然后再继续检查公开检索页。别的事还没想好。 | autonomy_plan / continue_project | normal |
| 你刚才说了什么？ | 我刚才说的是：“我想先补上空查询说明，然后再继续检查公开检索页。别的事还没想好。” | recall / grounded_quote | grounded_quote |

查询前后项目数 `2 → 2`，活动查询不建项目、工件或承诺；不额外调用 NLG 改写活动事实。

## 原始数据

`docs/evidence/activity-index-real.json`
