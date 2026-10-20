# 公开投影与输入完整性（11dbcd5）

隔离 Runtime + 隔离账本；合成事件，不读取真实私人内容/真实账本。

## 公开消息/活动

写入合成事件：

- `private:true` 的 user message；
- `shared:false` 的 user message；
- `visibility:private` 的 user message；
- `space:personal` 的 user message；
- `visibility:private` 的 `notice {kind:project}`；
- 公开 assistant 外壳，meta.source_event 指向私人 user 事件；
- 两条相同文本 `UI_SAME_TEXT` 的独立事件；
- 公开 user/notice 各一条；
- text 为数字的异常 payload；
- 45 条较新的私人消息（测试向前补足）。

实际 `/api/state` 投影：

```text
messages 4 条，activity 1 条
5 个私有标记 + 私人外壳全部被过滤
UI_PUBLIC_ONE / UI_PUBLIC_ACTIVITY 保留
UI_SAME_TEXT 出现两次，事件 id 不同
messages id 单调递增
私有事件本身仍在 events 表，未删除
```

## 输入上限

```text
POST /api/say 458 字
→ HTTP 400
→ code=input_too_long, limit=400
→ user_message 数量不变
→ 模型调用数不变

POST /api/say 400 个 emoji
→ HTTP 200，离线记录，不调用模型

LocalChat.say 401 字
→ InputTooLong，在落库/理解前拒绝
```

## 原话完整性

```text
公开用户消息 166 字（160 甲 + 尾部不可遗漏）
→ _grounded_quote 返回 175 字符引用，尾部保留，source event id 可核对

公开助手消息 300+ 字
→ _grounded_quote 返回 313 字符引用，助手尾部保留

只有私人来源
→ 没有找到可核对的原话，不猜，不泄露 sentinel
```

## 回归

```text
test_web 15/15
test_dialogue_semantics 81/81
test_resident 62/62
test_localgen 10/10
test_workbench_boundary 13/13
test_local_life 8/8
authority 6/6 normal
experience 8 normal / 1 grounded_quote
```

代码 SHA：`11dbcd5e2563df5be148b8021d37f8eafb354ed4`。

## 8890 实地入口检查

```text
GET /                         → 200；页面含 id="cnt" 与“最多400字”，无 maxlength
POST /api/say 458 个“甲”      → HTTP 400，code=input_too_long，length=458，limit=400
/api/state messages 数         → 请求前后均为 40，没有把截断输入写成消息
```

实际实例 pid=306433，`local=True cloud=0/0`。原 8765 未动。

