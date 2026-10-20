# 状态质疑的真实本地核对（代码 8fdd111）

隔离 Runtime、真实本地 Qwen2.5-7B（8740）、原审计 affect/项目夹具；无云端调用。

## 原独立审计两个相关轮

最终 `audit_resident_experience.py` 实际结果：

```text
Q1 你现在的心情怎么样？
reply/raw=现在心情还算不错，感觉挺平静的。
repair=  quality=normal

Q2 所以你没有情绪，只是在背状态表吗？
reply/raw=我刚才说了，我现在心情偏正面，比较平稳，觉得还能掌握，比较确定。
          不是在背状态表，而是这是我当前的感觉。
repair=  quality=normal
```

## 有意保留原始否定 — 验证一次重表达

用原夹具状态和真实模型，直接验证“原始回复含全否定”这条路径：

```text
raw=不是的，我现在心情偏正面，比较平稳，觉得还能掌握，比较确定。
    我没有具体情绪，但也不是完全无感。
reexpressed=不是背状态表，我现在心情偏正面，比较平稳，觉得还能掌握，比较确定。
冲突复检=（空）
```

- 原始否定被判为 `state_denied`，仍会触发一次重表达；没有放松检测。
- 重表达只回答当前问题，保留真实 affect 记录，不新增人类主观意识声称。
- `不是没有情绪` 这类“对全否定的否定”不再被误判为 `state_denied`；
  `我没有具体情绪` 等真正全否定仍会被检出（测试覆盖）。

## 最终审计

- experience：8 normal / 1 grounded_quote，SHA `8fdd1110f4adb475d427abe4c02cee55507e8c87`
- authority：6/6 normal，同 SHA
- dialogue：101/101；resident 62/62；localgen 10/10；web 15/15；
  boundary 13/13；local_life 8/8；ui_render 2/2
- 8890 已重启：PID 327774，`local=True cloud=0/0`，messages 40、activity 8，
  私密哨兵 0；原历史、8765 和模型服务未动。
