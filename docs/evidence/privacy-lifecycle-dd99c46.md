# 隐私历史过滤与 LocalGen 生命周期（dd99c46）

## 1. 私人历史不再通过公开外壳进入对话

合成隔离实例写入：

- `user_message {text: SYNTHETIC_PRIVATE_SENTINEL, private: true}`
- `assistant_message {visibility: private, meta: {topic: SYNTHETIC_PRIVATE_TOPIC, position: ...}}`
- 一条公开 assistant，但其 `meta.source_event` 指向上述私人 user 事件

实际结果：

```
_dialog_facts(cur)          -> 只含 PUBLIC_EARLIER_OK / PUBLIC_TOPIC，无私人哨兵
_last_assistant_meta(cur)   -> PUBLIC_TOPIC（跳过私人 meta 与私密引用外壳）
_previous_user_event(cur)   -> (3, PUBLIC_EARLIER_OK)，向前找公开发言
_judged_context(...)        -> 无 SYNTHETIC_PRIVATE
understand/表达 prompt      -> 无 SYNTHETIC_PRIVATE
公开历史仍可回忆            -> “你刚才说的是：PUBLIC_EARLIER_OK”
```

`payload.recent_turns` 也过滤私密引用，因此 `_context`、`understand`、`judge` 的旧入口不会借公开 assistant 文本恢复私人来源。

## 2. LocalGen 首次附着与健康

mock HTTP（无模型、无 GPU）：

```
首次复用也实际校验清单       verify 调用 1 次
同一对象再次 start            verify 仍为 1 次（stat 未变不重复哈希）
首次校验失败即拒             problems=[synthetic hash mismatch] -> LocalUnavailable
身份变化拒绝                 /props 模型路径变化 -> LocalUnavailable，不 spawn
空 /health 不算就绪          _health() == False
加载中不就绪即拒             /health {} -> LocalUnavailable
启动超时清理自有进程         terminate=True, wait=True
503 总期限有界               0.40s（deadline_s=0.4）
```

实现要点：

- `start()` 无论复用还是新加载，先 `_ensure_verified()`；同一对象用文件 stat 指纹缓存，文件变化失效。
- `/health` 只接受 `status == "ok"`；空 dict、非 JSON、异常字段都不算就绪。
- 端口有服务但 `/props` 无法识别 → 拒绝，不 spawn、不终止外部进程。
- 自己启动的子进程超时/身份不符 → terminate → wait → 必要时 kill 并再 wait。
- `generate()` 单次 timeout 取剩余 deadline，503/网络错误统一 `LocalUnavailable`。

## 3. 回归

```
test_dialogue_semantics 33/33
test_localgen 10/10
test_resident 62/62
test_web 12/12
test_workbench_boundary 13/13
test_local_life 8/8
```

真实 8890 重启后 `pid=278092`，本地复用既有 8740（未重复 spawn），一次对话成功；`local=True`、`cloud=0/0`。
