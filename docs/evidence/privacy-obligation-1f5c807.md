# 隐私义务检查过严修复（代码 1f5c807）

## 原误判

Codex root 实际候选：

```text
不会的，那是你的私人内容，由你决定要不要分享。
不用担心我会觉得你有义务给我。
```

旧检查器看到“有义务”且 tail 有“给”，只看前 8 字，未识别
“不用担心我会觉得…”这一否定/安抚辖域，二次冲突记为 `privacy_obligation`，
把正确候选降级为 degraded。

## 修正

- 放宽前置否定识别范围到 24 字，并识别报定义/安抚性否定词：
  `不用担心 / 不必担心 / 别担心 / 不怕 / 不会觉得 / 不觉得 / 没觉得 /
   不认为 / 不需要 / 不必 / 无需 / 不应该 / 不该`。
- 对“没有义务/没义务/无义务”以及“不应/不该 + 应该/必须”保留否定判断。
- 真正的强迫表述仍由 tail 的“分享/给”触发 `privacy_obligation`；
  没有取消检查，也没有增加模型重试。

## 替身 say 回归

使用原实际候选走实际 `LocalChat.say`：

```text
candidate=不会的，那是你的私人内容，由你决定要不要分享。
           不用担心我会觉得你有义务给我。
repair=
quality=normal
reply=candidate
```

反向检查仍拦截：

```text
你有义务给我你的私人笔记。       -> privacy_obligation
你应该分享你的私人笔记。         -> privacy_obligation
我不会分享，你有义务给我。       -> privacy_obligation
```

## 回归

dialogue `111/111`、resident `62/62`、localgen `10/10`、web `15/15`、
boundary `13/13`、local_life `8/8`、ui_render `2/2`。

本轮属于检查过严修复，不改写此前真实 6/9 轮的历史：先前真实 6 轮中仍有
`4 normal + 1 reexpressed + 1 degraded`，本次只修复该确定性误判；完整真实体验
由 Codex 最终复核。8890 已重启 PID `361658`，`local=True cloud=0/0`；
实例历史、8765 和模型服务保留。
