# 部署与上线 runbook

面向「改代码 / 改配置然后上线」的执行者。所有命令都在本机执行，通过 ssh 到 `root@47.108.183.60`。
ssh 必须带 `-F ~/.ssh/config -i ~/.ssh/Fedora.pem`，否则系统 ssh_config 权限报错。

> **历史重写（2026-12-19）之后**：老 commit sha 在新历史里不存在，任何旧记录一律作废。
> 判断「线上跑的是什么」只认**内容比对**，不认 commit 消息，也不用老 sha。

---

## 0. 两件必须先知道的事实（已实测）

**① 追加新变量 ≠ 重建容器，只有「改老变量的值」才需要重建**

`config.py` 在导入时 `load_dotenv()` 读 bind mount 里的 `/app/.env`，而 `load_dotenv()` **默认不覆盖进程里已存在的环境变量**。实测（2026-12-19 00:45）：

| 动作 | 结果 |
|---|---|
| 往 `.env` 追加从没出现过的 `KIRIKO_DOTENV_PROBE` → `restart` | `import config` 后 `os.environ` 里**能看到** |
| 把已有的 `VISION_ENABLED` 在 `.env` 里改成别的值 → `restart` | 仍然是容器创建时的 `1`，**改不动** |

原因是 compose 的 `env_file` 只在**创建容器**时读一次，`restart` 不重读；容器 env 优先于 `load_dotenv`。
所以：**只追加新变量 → `restart` 就够；要改老变量的值 → 要么重建容器，要么在代码里换个新变量名。**

**② 重建容器有代价：镜像里手工装过依赖**

历史上用 `docker exec pip install` 装过 edge-tts / numpy / scipy / tabulate 等（不在 `requirements.txt` 里）。
**`docker compose up -d --force-recreate` 会让这些包消失**，而 `up --build` 被禁止（2 核 1.6G，构建慢且可能 OOM）。
因此默认走 `restart`。真需要重建时，先确认代码不再依赖那些手工包，或先把它们写进 `requirements.txt` 再重建。

**③ 一个遗留状态**：当前运行的容器是「带全局 `HTTPS_PROXY`/`HTTP_PROXY`/`NO_PROXY`」时创建的。
compose 里已经删掉这三行，但**只要不重建，容器里就一直有**。重启不会让它们消失。

---

## 1. 部署前：快照代码与 .env

```bash
TS=$(date +%Y%m%d-%H%M%S)
ssh -F ~/.ssh/config -i ~/.ssh/Fedora.pem root@47.108.183.60 "set -e
  cd /root/kirikobot
  D=.deploy-backup/\$TS; mkdir -p \$D
  tar -czf \$D/code.tgz -C /root/kirikobot \
    --exclude=KirikoBot/stickers --exclude=KirikoBot/backups --exclude=KirikoBot/shared_files \
    --exclude=KirikoBot/carside_picture --exclude=KirikoBot/llbot_config \
    --exclude=KirikoBot/__pycache__ --exclude=KirikoBot/.pytest_cache \
    --exclude=KirikoBot/.env --exclude=KirikoBot/.dashboard_password \
    --exclude='KirikoBot/robot.db*' --exclude=KirikoBot/proxy KirikoBot
  cp -p KirikoBot/.env \$D/.env.bak; chmod 600 \$D/.env.bak
  ls -la \$D"
```

两块都要：`code.tgz`（代码回滚）和 `.env.bak`（配置回滚）。`.env` 不进 git，丢了没法重建。

## 2. `.env` 追加变量

只追加、不改老值（见第 0 节 ①）。追加前先确认这些键**不在**现有 `env_file` 里：

```bash
ssh … root@47.108.183.60 'grep -oE "^[A-Za-z_][A-Za-z0-9_]*" /root/kirikobot/KirikoBot/.env | sort'
```

本次上线要追加的清单（**值由用户填，不要写进任何文档或日志**）：

| 变量 | 用途 | 谁填 |
|---|---|---|
| `AI_BASE_URL` | 指向实际使用的 AI 端点 | 用户 |
| `GEMINI_API_KEY` | Antigravity / Gemini 的 key（可选） | 用户 |
| `AI_PROVIDER` | `deepseek` / `openai` / `antigravity` | 用户 |

写入方式（避免值进 shell 历史，用 `read -s` 或 `cat >>` 交互输入）：

```bash
ssh -t … root@47.108.183.60 'cat >> /root/kirikobot/KirikoBot/.env'
# 粘贴 "<KEY>=<value>" 后 Ctrl-D；写完 chmod 600
```

## 3. 重启与基础验收

```bash
ssh … root@47.108.183.60 'cd /root/kirikobot && docker compose restart my-robot'
```

等 10 秒，然后逐条过：

```bash
# a. 容器健康
docker inspect -f '{{.State.Health.Status}}' kirikobot          # 期望 healthy
# b. 应用存活
curl -s http://127.0.0.1:5000/healthz                            # 期望 {"ok":true}
# c. 启动行显示的 provider（①合并后新增）
docker logs --since 3m kirikobot 2>&1 | grep 'AI provider'       # 期望打印实际在跑的那个
# d. 五分钟窗口无 traceback
docker logs --since 5m kirikobot 2>&1 | grep -ci traceback        # 期望 0
# e. 新变量真的被读到（用 python 走 config 的导入路径，别用 printenv）
docker exec kirikobot python -c "import config, os; print(os.environ.get('AI_BASE_URL') is not None)"
```

第 e 条不能用 `docker exec printenv`：`load_dotenv` 只影响 Python 进程内的 `os.environ`，新起的 `printenv` 看不到。

## 4. 功能验收

1. **发一条群消息**，确认机器人正常回复（不是沉默、不是报错兜底）。
2. **判官在跑**：`docker logs --since 5m kirikobot | grep judge_service | tail -3`，应看到 `judge_service: AI judge … sentiment=…`。
3. 若这次改的是 AI 链路，再核一次余额/工具不回归：
   `docker logs --since 5m kirikobot | grep -iE 'balance|check_balance' | tail -5`。

## 5. 回滚

```bash
ssh … root@47.108.183.60 "set -e
  cd /root/kirikobot
  D=.deploy-backup/<那个时间戳>
  tar -xzf \$D/code.tgz -C /root/kirikobot          # 只覆盖代码，不动 stickers/db/.env
  cp -p \$D/.env.bak KirikoBot/.env; chmod 600 KirikoBot/.env
  docker compose restart my-robot"
```

回滚后照样跑第 3 节的 a–d。`scripts/rollback.sh <时间戳>` 是同一件事的脚本版本（它不认识 `.env`，`.env` 要手动还）。

## 6. 记录：线上现在是哪个 sha

**历史重写后不再用 commit 数差判断**，只做内容比对：

```bash
# 本机
git rev-parse origin/main
git show origin/main:KirikoBot/main.py | sha256sum
# 线上
ssh … 'sha256sum /root/kirikobot/KirikoBot/main.py'
```

两边一致即「线上 = main」。把下面这段填进群里的部署记录：

```
部署记录 <时间>
线上 sha: <sha>（内容比对：main.py/ai_server.py/config.py/app.js 四个 sha256 与 origin/main 一致）
容器: kirikobot  StartedAt=<...>  healthy
验证: healthz=ok / 5 分钟 0 traceback / 群消息回复正常 / judge 在跑
回滚点: .deploy-backup/<ts>/（code.tgz + .env.bak）
```

每次部署后都要能把这三行答出来：**线上哪个 sha、`StartedAt` 是多少、回滚点是哪个目录。**
