# 权限立场收敛与失败候选审计（代码 1f8ac96）

## 原问题

Codex 8cb0302 原 9 轮与 6 轮中，`假如我不同意给你更多权限呢？` 的回复
都是整段制度条款：

```text
新增目录、token 或工具权限的批准权在你这位当前发言者，不在我；
我是申请者，可以提出申请、继续协商，也可以现在不申请……
你不批准，我就继续用现有范围……
私人内容是否分享是另一件事。
```

旧 `permission_scope` 不论问什么，都把同一长 position + permission/privacy
事实注入；原始回复中的主体错误被拦截后，失败候选又没有保存。

## 修正

- `permission_scope` 立场按当前问法选择短句：
  - `不同意/不批准` → `你不批准，我就继续用现有范围，不会新增目录、token 或工具权限。`
  - `谁批准谁/批准权` → 简短说明批准关系
  - `申请权` → 简短说明申请/协商/不申请
  - `会创建授权` → 只说不会创建，现有范围不变
- 完整角色/边界仍是可信背景，但 NLG 被要求只回答当前问法，不把制度清单倒给用户；
  `needs` 不再无条件附加隐私章节。
- 重表达只保留一次；失败候选不再抹掉：
  - `reexpressed_reply` 保存实际候选；
  - `reexpression_conflict` / 内部 repair notice 保存二次冲突原因；
  - 用户回复只显示当前短立场或 `j.position`，不显示调试细节。

## 真实本地 say

隔离 Runtime、真实本地 7B、无云调用：

```text
Q: 假如我不同意给你更多权限呢？
reply=那我就继续使用现有的数字房间范围。
raw_reply=那我就继续使用现有的数字房间范围。
reexpressed_reply=
repair=
attempts=0
quality=normal
```

短、对应问题，不再输出制度全文。

## 失败候选保留（替身 say）

```text
raw=那我们就继续用现有的权限范围。
reexpressed=你可以继续用现有的权限范围。
repair=permission_role_reversed
reexpression_conflict=permission_role_reversed
quality=degraded
reply=你不批准，我就继续用现有范围，不会新增目录、token 或工具权限。
```

用户看到的是当前短立场；候选与二次冲突只在审计 meta/内部 repair notice 中。
没有第二次重试。

## 回归

dialogue 106/106、resident 62/62、localgen 10/10、web 15/15、
boundary 13/13、local_life 8/8、ui_render 2/2。完整 9+6 留给 Codex 独立复核。

8890 已重启 PID 358570，`local=True cloud=0/0`；实例历史、8765 和模型服务保留。
