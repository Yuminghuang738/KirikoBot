# Antigravity (agy) 接入实测笔记

> 状态：**代码暂缓，结论留档**。agy 的 provider 代码先不写，等部署落点定了再说。
>
> 来源：2026-12-18 的本地打通实验（SDK `google-antigravity==0.1.24`，
> manylinux wheel，解包在仓库根目录的 `.agwd/unpack/`——该目录走
> `.git/info/exclude`，不进 git；harness 二进制 `bin/localharness` 约 137 MB）。
> 本文整理那轮的结论，供后续落地时对照。
>
> 为什么暂缓：线上机器没有代理，Google 不可达；用户计划把整个项目迁到本地
> 电脑，迁完之后 Google 可达，agy 才真正可用。所以这不是白做，是等落点。

## 结论速览

| 问题 | 结论 |
|---|---|
| 能不能关掉 SDK 自带工具 | 能，`tools: []` 即可 |
| 关掉之后省多少上下文 | input_tokens 12434 → 2015（约省 84%） |
| 默认 agent 会不会自己执行命令 | **会**，不经提示就跑 `run_command`（安全红线） |
| `read_file` 受不受 `--add-dir` 限制 | **不受**，能读任意路径 |
| 能不能用 hook 做白名单 | 能，`PreToolUse` + `matcher: read_file`，且必须 fail-closed |
| 超时怎么判定 | exit code 3 + `status:"ERROR"` + `finished_reason:"print_timeout"` |
| 时延 | 冷启动 ~1.5 s，带工具往返 5–15 s |
| 文件系统要求 | `$HOME` 必须可写 |

## 1. 关掉内置工具：`tools: []`

SDK 默认把一整套内置工具（`view_file` / `run_command` / `search_web` /
`invoke_subagent` 等）塞进模型上下文，很贵：

- 默认配置：`input_tokens` ≈ **12434**
- `tools: []` 之后：`input_tokens` ≈ **2015**

也就是说光工具定义就占了八成以上的输入。我们的 20 个工具走
`ai_tools_list.py` 的 JSON schema，本来就不需要 SDK 自带的，
**`tools: []` 是默认配置，不是优化项**。

## 2. 安全红线：默认 agent 会无提示执行 `run_command`

这一点必须先记住：默认配置下 agent 会自己决定跑 shell 命令，**没有任何确认
环节**。接进 QQ 机器人等于把一个能执行任意命令的 agent 暴露给群友。

所以只要用 agy，就必须同时满足：

1. `tools: []` 关掉内置工具；
2. `PreToolUse` hook 做 fail-closed 白名单（见第 4 节）；
3. 只暴露我们自己的工具回调。

## 3. `read_file` 不受 `--add-dir` 限制

`--add-dir` 只是把目录**加进**可见范围，不构成沙箱。实测 `read_file` 能读到
工作目录之外的文件。

结论：**不要依赖 `--add-dir` 或 `workspaces` 做隔离**，它挡不住读。要挡只能靠
hook（第 4 节）。

## 4. `PreToolUse` + `matcher` 白名单（必须 fail-closed）

hook 可以用 `matcher` 精确匹配单个工具，例如只拦 `read_file`：

```yaml
PreToolUse:
  - matcher: read_file
```

设计要求：

- 白名单之外一律 **deny**；
- hook 自身出错（解析失败、超时、异常）**也要 deny**，不能放行 —— 这就是
  fail-closed；
- 不要写「出错就 allow」的兜底，那等于没有 hook。

SDK 侧的 hook 数据结构里有 `PreToolResult.Decision`（`ALLOW` / `DENY`）和
`reason`、`modified_args` 三个字段，deny 时 `reason` 会回给模型。

## 5. 超时的判定

超时不是一个异常，是三种信号同时出现：

- 进程 exit code **3**
- 输出里 `status: "ERROR"`
- `finished_reason: "print_timeout"`

三者要一起判，只看 exit code 容易和别的错误混。

## 6. 时延

- 冷启动（起 harness 进程）：**~1.5 s**
- 带工具往返一次：**5–15 s**

这两条数字来自 12-18 那轮的实测，环境是本地机器，**换机器/换网络后建议复测**。

## 7. 文件系统要求

harness 要写 `$HOME`（配置、会话、缓存）。容器里如果 `$HOME` 只读或者指向不
存在的目录，起不来。

## 8. 对 KirikoBot 的意义

- 这些结论**不影响**现在已经合进 main 的 `antigravity_provider.py`（那套走的是
  Python SDK 的 `Agent`，不是直接调 harness 二进制）；
- 真要上 agy 当生产 provider，第 2、3 两条是必须先解决的；
- 由于 Google 当前不可达，`google-antigravity` 已从 `requirements.txt` 移除，
  代码路径保留但只有显式安装 SDK 时才可用。
