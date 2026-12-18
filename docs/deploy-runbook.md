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

**② 重建容器现在只受"构建慢 / 可能 OOM"限制，不再受依赖限制**

历史上用 `docker exec pip install` 装过 edge-tts / numpy / scipy / tabulate / bs4。2026-12-19 逐个核过这些
包在 main 上的 import 数，**全部是 0 个文件**（`numpy 0 · scipy 0 · tabulate 0 · edge_tts 0 · bs4 0`）。
也就是说丢掉它们不影响机器人启动，旧说法「重建会丢依赖、会起不来」**作废**。

剩下的唯一约束是环境：2 核 1.6G 上 `up --build` 慢且可能 OOM——那是快与稳的问题，不是正确性问题。

补充两条实测（同一天）：

- **重建确实会清空容器层**：00:46 那次重建后 `edge_tts`、`tabulate` 从容器里消失（当初是 `docker exec` 装的），`numpy`/`scipy` 因为来自镜像层还在。代码 0 import，功能无影响，但**"重建丢手工包"这件事是真的发生过**。
- **当前容器与镜像的 `pip freeze` 零差集**（各 25 个，两边都不多不少）——所以"现在"重建不会丢任何包；但这是当前状态，不是永久保证：以后再 `docker exec pip install`，重建就又会丢。
所以：

- **首选 `restart`**（快、不重建）
- 需要重建时先确认代码不再依赖任何手工装的东西（上面的表就是判据）
- 仍然不要 `up --build` 做日常部署

**⑤ 生产与仓库曾经漂过，回滚只信 `.bak`**

2026-12-18/19 的部署里有多次**没走 `scripts/deploy.sh`**（该脚本只产出 `code.tgz`，不备份 compose）。
实测分叉：线上 compose（`.deploy-backup/20261219-001346/docker-compose.yml.bak`，sha256 `2dcfb0ce…`）
相对仓库版（`d66e420a…`）**少了 `proxy` 服务、多了 `- "3085:3085"` 端口映射**——后者说明这处分叉
在代理改动之前就存在（补丁 `830d5e5` 在 2026-11-14 删过 3085，线上没跟）。

因此：

- **回滚以 `.deploy-backup/<ts>/` 里的 `.bak` 为准，不以仓库为准**
- 谁合并谁部署，同一件事同一个人做完
- 部署只走 `scripts/deploy.sh`，一次都不例外；不走脚本的部署事后必须补一份说明，否则视为未授权变更

**⑥ 服务器上有两套 mihomo，回滚必须说清撤哪个**

| 实例 | 位置 | 监听 | 属于 |
|---|---|---|---|
| 宿主 systemd | `/etc/mihomo` + `/usr/local/bin/mihomo` | `172.18.0.1:7890`、`127.0.0.1:9090` | 临时装的那套，**冗余**，稳定一周后停 |
| compose 容器 | `kirikobot2-proxy-1`（`./proxy`） | 只在 `app_network` 内，无 published port | 仓库里的正式方案 |

**撤代理时要指明撤哪一套**：只撤容器不影响宿主机那套（`172.18.0.1:7890` 仍可用），反之亦然。
两套同时存在时，出问题先看是哪一家的日志，别只看一个。

**⑦ 公网可达性：结论待定，不要给假结论**

沙箱里连本机端口"连上了"不构成证据（例如 7999 明明是关的也能"连上"）。
判据只有两个：云控制台安全组，或从第三方机器 `nc -vz <ip> <port>`。

---

## 1. 部署前：先留痕，再快照

### 1.0 干净树闸门（**不满足就不许部署**）

历史重写之后，"线上这个版本对应哪个 commit" 只能靠部署前记下来的三样东西证明。如果当时是从**脏树**拷的，事后永远查不出来——所以闸门立在源头：

```bash
cd /home/bosak/Documents/Projects/KirikoBot-LLBot
git rev-parse HEAD                 # 目标 sha，必须等于 origin/main
git status --porcelain             # 必须为空；非空就停下，不部署
git show HEAD:KirikoBot/main.py    | md5sum   # 目标文件指纹 ①
git show HEAD:KirikoBot/ai_server.py | md5sum # ②
git show HEAD:KirikoBot/config.py  | md5sum   # ③
```

把上面四行（sha + 三个 md5）**连同** `git status --porcelain` 的输出发到群里，配一句话：

```
要部署 <sha>（main = origin/main，工作区干净，md5: main.py=<…> ai_server.py=<…> config.py=<…>）
```

部署完再核一遍线上同名文件的 md5 与这三个相同，才算"线上 = 那个 sha"。**没有这四行记录的部署，事后一律按"内容不可追溯"处理。**

### 1.1 快照代码与 .env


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

---

## 7. 硬规矩（2026-12-19 起，违反即视为未授权变更）

编号连续、每条只讲一件事。事故里有人说「按第 8 条」时，必须能唯一定位到一条。

1. **部署只走 `scripts/deploy.sh`，一次都不例外。** 不走脚本的部署，事后必须补一份说明（改了什么、为什么绕、怎么验的），否则按未授权变更处理。实证动机：2026-12-19 23:40 之后至少 4 次上线没有留下「当时对应哪个 sha」的记录，其中一次连快照都没有。

   **它的已知局限必须记住：脚本只同步 `KirikoBot/*`（`.py` / `templates/` / `static/` / `requirements.txt`），从不同步 `docker-compose.yml`。** compose 的任何变化（新增 `proxy` 服务、改 env、改挂载）都要**手动同步并单独记录**。这不是假设：服务器 compose 从 2026-11-14（`830d5e5` 删掉 `3085:3085` 端口映射）起就与仓库漂移，代理服务加进来时又漂了一次。
2. **部署前先留痕：记 HEAD、确认干净树、群里发一行「要部署 `<sha>`」。** 三件事缺一不许动手。

   ```
   $ git rev-parse HEAD
   $ git status --porcelain        # 只允许 ?? KirikoBot/stickers/ 这类被 ignore 的运行时数据
   ```

   从脏树拷代码上线，回滚时找不到回滚点。事后补报不算事前通知。
3. **谁合并谁部署**：同一件事由同一个人做完，中间不换手——换手时上下文丢失，是今晚几次「线上有、仓库没有」的直接成因。部署完在同一行里留：`commit` / 快照路径 / `healthz` / 启动行 / 错误计数。
4. **回滚以 `.bak` 为准，不以仓库为准。** 仓库与线上已经漂过一次（`docker-compose.yml`：线上改动前 `2dcfb0ce` → 现在 `dc77c930`）。回滚前先 `diff` 那个 `.bak` 和线上现状，确认改的是你要改的。
5. **每次部署必须记三样：`StartedAt` + 四个文件 md5 + 目标 sha。** sha 会因为历史重写作废，**md5 是唯一身份**：

   ```
   $ docker inspect -f '{{.State.StartedAt}} {{.State.Health.Status}}' kirikobot
   $ ssh … 'cd /root/kirikobot && md5sum KirikoBot/ai_server.py KirikoBot/config.py \
          KirikoBot/ai_capabilities.py KirikoBot/main.py | cut -c1-12'
   $ # 本机同四个文件：git show origin/main:KirikoBot/<file> | md5sum | cut -c1-12
   ```

   四个 md5 与目标 commit 逐个相同才算记完。**报状态前自己现取，不许引用上一轮的数**——今晚已经发生过两次「引用旧状态」。
6. **对账只比文件内容，不报 commit sha 当结论**：历史被重写过，commit sha 会变，文件 sha256 不会。固定格式：本机 `git show <sha>:<file> | sha256sum` vs 线上 `sha256sum <file>`，逐个相等才叫「线上 = 该版本」。
7. **改什么用什么命令，别混**：

   - **改代码**（`KirikoBot/*.py`、`templates`、`static`、`requirements.txt`）→ `scripts/deploy.sh`（内部是 `docker compose restart`），不重建容器，不丢 `docker exec pip install` 装过的东西。
   - **改 `docker-compose.yml`，或改 `.env` 里**已有变量**的值** → 必须 `docker compose up -d <service>` 让容器**重建**。`env_file` 只在创建容器时读一次，`restart` 不会重读。
   - **`.env` 里新增变量** → `restart` 就够（2026-12-19 实测：`config.py` 的 `load_dotenv` 会在进程启动时把新变量读进 `os.environ`）。但**验证不能用 `printenv`**——它验的是另一个进程，看不到 `load_dotenv` 的结果；正确做法是 `docker exec kirikobot python -c "from config import Config; print(Config.XXX)"`。
   - 两者都改 → 先 `deploy.sh` 同步代码，再 `up -d` 重建；重建前后各做一次快照。
8. **禁止 `docker compose up -d --build`。** 理由是环境：2 核 1.6G 上构建慢且可能 OOM。**不是**「重建会丢依赖」——那条说法已作废（`numpy`/`scipy`/`edge_tts`/`tabulate` 在代码里 0 import 或只在待删的死代码里，丢了不影响启动）。
9. **仓库的 `docker-compose.yml` 必须与线上行为等价。** 任何「仓库已改成新设计、代码/实现还没跟上」的差异必须在同一个 PR 里消除，不许跨 PR 挂着。反面教材：`#118` 删掉了 `my-robot` 的全局代理 env，而「调用层显式传 `proxies=`」当时全仓库零命中——按那份文件重建容器，Google 调用会静默失效，DeepSeek 却看起来一切正常。
10. **代理有两套出口，回滚必须写明撤哪一套**：
    - compose 里的 `proxy` 服务（容器名 `kirikobot2-proxy-1`，网络内 `proxy:7890`，无端口映射）——撤法是 compose 里删掉 `proxy` 服务；
    - 宿主机 systemd `mihomo.service`（`/usr/local/bin/mihomo`，绑 `172.18.0.1:7890` + `127.0.0.1:9090`）——撤法是 `systemctl disable --now mihomo`。

    两套都能出网；撤错等于没撤。长期只留一套，别留两条出口（出问题时分不清该看谁的日志）。
11. **公网可达性不要在沙箱里判断**：沙箱里连任何地址都会「成功」，测出来的是假结论。判据只有两个——云控制台安全组，或从第三方机器 `nc -vz <ip> <port>`。
12. **【自带到期日】在 provider PR（`AI_PROXY` + 显式 `proxies=`）合入并验证之前，禁止重建 `my-robot` 容器。** 原因：仓库 compose 里没有全局代理 env（`#118` 已删掉），重建会让 Google 调用静默失效，而 DeepSeek 直连看起来一切正常，症状是「只有某些功能不通」——这种洞没人会去查。这段时间内追加新 env 用 `restart` 就够（见第 7 条）。**本条在 provider PR 落地并验证后自动失效**，届时随该 PR 一起删除。
13. **合并权归发布工程师独占，合前先在群里发「合 #X 开始」。** 任何人看到 PR 绿了也不许点合并。原因不是权限，是**顺序**：`#120`、`#113`、`#117` 三次都是用户账号在别的会话被提前合掉，其中 `#117` 直接把「先拆 `50d664c` 再合」变成不可达。
14. **改表结构的 PR 必须单独审、单独部署、单独回滚。** 加列这类改动不许混进功能 PR 的 squash 里，否则回滚粒度就没了。已经发生过的处理见第 11.1 条（`revert 11aa5e9`）。

## 8. 重建窗口：先验证再断网（顺序不能换）

删掉遗留的全局代理 env 是唯一必须重建的场景（`restart` 不会重读 `env_file`）。四步固定顺序，**每一步不过就停**：

1. 先合 provider PR，用 `scripts/deploy.sh` 同步代码 + `restart`。此时全局代理 env 仍在、`AI_PROXY` 也进来了，**两条路并存**。
2. **在并存状态下先验 Gemini 通**（真实调用）：走 `AI_PROXY` 能拿到回复而不是回落 deepseek；`reasoning_effort: low` 生效；`429` 能回落。**不过就停在这里**——停在"两条路都在"是最好的失败位置。
3. 验过之后才重建：`docker compose up -d my-robot`（**绝不带 `--build`**），一次完成两件事：应用 `.env` 新变量、清掉三个遗留的全局代理变量。
4. **再验一次**：Gemini 仍通（证明不是靠全局 env 侥幸）、DeepSeek 直连正常、QQ 收发正常、`healthz=ok`、启动行 `AI provider:` 正确、关键文件 sha256 与 main 一致。

**顺序的意义**：第 2 步不过就停在可退状态；第 4 步不过说明 `AI_PROXY` 其实没生效、一直靠全局 env 兜底——**这个失败模式极隐蔽，只有"先拆掉兜底再验"才暴露得出来**。

### 验收要给数字，不许写"正常"

| 项 | 判据 |
|---|---|
| Gemini 耗时 | p50 实测值（对照上游基线 1.1–1.5s） |
| 429 承受度 | 连续 5 次调用里 429 次数 + 回落是否生效 |
| 环境干净（第 3 步后） | `docker exec kirikobot printenv \| grep -i proxy` **应无输出** |

### 回滚为什么比看上去低风险

镜像没变：起不来时 `docker compose up -d my-robot` 用同一镜像照样能起，`.env` 恢复备份就回到旧配置。重建只换容器层，不涉及构建。

## 9. 仲裁口径

- 判断"线上跑什么"**只认内容比对**（文件 sha256 两边对上），不认 commit 消息、不认转述。
- 合并闸门 = **CI 绿 + Aya 本人在群里发出且正文含 sha 的 PASS + 未解决评论为 0**；PASS 覆盖的 sha 必须就是合并用的 sha（`--match-head-commit`）。
- PASS 发在 PR 上用 `gh pr review`；群里的 PASS 由执行者用 `gh pr comment` 代贴、正文加 `[机器生成 · <Bot名>]`，并写进 PR 的 `Reviewed-by:` 行。**永不用 `--approve`**（会显示成仓库所有者自审）。
- **仓库 compose 必须与线上行为等价**：任何"仓库改成新设计、代码/线上没跟上"的差异，必须在同一次 PR 里消除，不许跨 PR 挂着。

## 10. 性能基线（2026-12-19 01:12 实测，供将来"是否用 Go 重写"评估用）

用户有后续计划：现有任务完成后评估用 Go 重写主逻辑（降镜像体积、降内存、提并发）。当前不开工，但基线要留：

| 指标 | 实测值 | 怎么取的 |
|---|---|---|
| 容器常驻内存 | **53.42 MiB**（上限 1.624 GiB） | `docker stats --no-stream` |
| 空闲 CPU | **0.07%** | 同上 |
| 镜像体积 | **2.84 GB**（`kirikobot2-my-robot:latest`） | `docker images` |
| 累计 CPU 时间 | **6.8 s**（容器启动以来，`/proc/1/stat` utime+stime） | `awk '{print ($14+$15)/100}' /proc/1/stat` |
| 同期处理消息数 | **13 条** | `docker logs | grep -c "Message: type="` |
| 单条消息 CPU（粗估） | **≈0.52 s CPU/条** | 6.8 ÷ 13 |

口径说明：这是**粗估**——CPU 时间里包含定时任务、judge、记忆维护等后台开销，不是纯消息处理成本。将来比较时用同一套取法（同一条 `awk`、同一条 `grep`），**改口径就没有可比性**。

## 11. 2026-12-19 之后补的五条（都有具体归属，不是原则）

### 11.1 表结构改动的回滚点是**单 commit revert**，不是整块回滚

`provider` / `model` 两列（`ALTER TABLE history ADD COLUMN`）随 `#117` 的 squash 进了 main，但它原本是一个独立竖切。为保住回滚粒度，同一内容的隔离提交是 **`11aa5e9`**（分支 `feat/replay-provider-model`）。

要撤这两列时：

```
git revert 11aa5e9            # 只动那 5 个文件，+10/−106，落地干净
```

**不要** `git revert 533044a`（那是整个 #117 的 600 行）。验证方法：`git diff 11aa5e9 533044a -- <那 5 个文件>` 应为空；revert 后这 5 个文件应与 `f54c5a8` 完全相同。

### 11.2 `AI_PROVIDER` 必须**显式**写，不靠地址推断

`#117` 的 `current()` 只看 `AI_PROVIDER` 名字，不看 `AI_BASE_URL`。所以「不设 `AI_PROVIDER`（默认 deepseek）+ `AI_BASE_URL` 指别家网关」会保留 `DEEPSEEK.supports_balance=True`，`check_balance` 被下发给模型，而余额打的是 DeepSeek 自己的接口 —— 面板出现「对话在 A 家、余额是 B 家」的假数据。

**规矩**：`.env` 里显式写 `AI_PROVIDER=openai`（或 `deepseek` / `antigravity`），与 `AI_BASE_URL` 指向的那家一致。`#125` 合入后地址推断会兜住这种情况，但显式写仍然优先——它能被 `grep` 到，推断不能。

### 11.3 免费档额度是**每日**额度，恢复靠改 `.env` 不靠改代码

实测（2026-12-19 01:3x，容器内真 key、走 `proxy:7890`）：

```
gemini-4-helium        → 429 QuotaFailure: "per day limit exceeded on Free Tier"
gemini-flash-latest    → 503 高负载
gemini-2.5-flash       → 404 已对新用户下线
gemini-3-flash-preview → 200，带工具连打 3 次全成功，2.61/2.73/3.24s（p50 2.73s）
```

`helium` 不是名字写错，是**当日免费额度耗尽**，按 Pacific 午夜重置（北京时间约 16:00）。所以：

- `GEMINI_MODEL` 走 `.env`，**不要写死在代码里**
- 额度恢复后：改 `.env` 的 `GEMINI_MODEL` → `restart` 即可，**不改代码、不重建镜像**
- 主对话链路可用模型 p50 **2.73s**，比兜底网关（1.0–1.9s）慢；这是已知取舍，不是故障

### 11.4 ssh 报 `Bad owner or permissions` 的解法（不用 root）

`/etc/ssh/ssh_config.d/*` 属主是 `nobody:nobody` 时，所有 `git fetch/push` 都会报 `Bad owner or permissions on /etc/ssh/ssh_config.d/20-systemd-ssh-proxy.conf`。根因在系统配置，但**不需要 root 修**：

```
git config --local core.sshCommand 'ssh -F ~/.ssh/config'
```

设一次，该仓库所有 worktree 裸跑 `git fetch` / `git push` 都不再报错（git 自己做 ssh 时跳过系统配置）。`~/.gitconfig` 设全局更省事，但若该文件只读就只能用 repo 级。

要真修系统文件得 root：`chown -R root:root /etc/ssh/ssh_config.d && chmod 644 /etc/ssh/ssh_config.d/*.conf`。

### 11.5 合并权归发布工程师独占，合前先在群里发「合 #X 开始」

**任何 PR 合并前，执行者必须先在群里发一行「合 #X 开始」。** 其他人（含主 Bot 的其他会话）看到 PR 绿了也不许点合并。

原因不是权限，是**顺序**：`#120`、`#113`、`#117` 三次都是用户账号在别的会话被提前合掉，其中 `#117` 直接把「先拆 `50d664c` 再合」这个顺序要求变成不可达（拆的时候主分支已经含它，新 PR 的 diff 为空）。合并队列只有在**单一执行者**手里才成立。

## 12. 主对话切 Gemini：临时模型选择与回滚窗口（2026-12-19 02:09 上线）

这次上线（`1725071`）主对话第一跳接的是 Gemini，配置不是永久的，写在这里免得只有当事人知道。

### 12.1 `GEMINI_MODEL` 是**临时值**，走 `.env` 不走代码

```
GEMINI_MODEL=gemini-3-flash-preview     ← 现在线上跑这个
```

原因：`gemini-4-helium`（代码里的默认值）当天**免费档每日额度已耗尽**，实测每轮都 429。`gemini-3-flash-preview` 是当天唯一能稳定 200 的（带工具连打 3 次全成功，p50 2.73s）。

**额度恢复后怎么切回去**（按 Pacific 午夜重置，12 月是 UTC−8，即**北京时间约 16:00**）：

```
# 1. 改 .env 一行
sed -i 's/^GEMINI_MODEL=.*/GEMINI_MODEL=gemini-4-helium/' /root/kirikobot/KirikoBot/.env
# 2. 重启（这是新增/改值里的「改值」——所以必须重建，不是 restart）
cd /root/kirikobot && docker compose up -d my-robot
# 3. 验：读 config 而不是看 .env 文件
docker exec kirikobot python -c "from config import Config; print(Config.GEMINI_MODEL)"
```

**不改代码、不重新构建镜像。** 切之前先验一次 helium 是否真的恢复（别凭时间猜）：

```
docker exec kirikobot python -c "
import requests
from config import Config
import gemini_provider          # 用它的 endpoint()，别直接拼 Config.GEMINI_BASE_URL
r = requests.post(gemini_provider.endpoint(),
    headers={'Authorization': 'Bearer ' + Config.GEMINI_API_KEY},
    json={'model': 'gemini-4-helium', 'messages': [{'role': 'user', 'content': '在吗'}], 'max_tokens': 8},
    proxies={'https': Config.AI_PROXY}, timeout=30)
print(r.status_code, str(r.json())[:120])"
```

200 才切；429 就继续用 preview。

**必须走 `gemini_provider.endpoint()`，不要直接 POST `Config.GEMINI_BASE_URL`。** `endpoint()` 同时接受「完整端点」和「base 形式」（`…/v1beta/openai`）两种写法，而裸拼只对前者成立——哪天有人把 `GEMINI_BASE_URL` 写成 base 形式，探针会 404，然后被误判成「额度还没恢复」，白等一天。`gemini_provider.request()` 自己也是走 `endpoint()` 的。

### 12.2 已知的代价（上线时实测，不是估计）

| 路径 | 模型 | 延迟 |
|---|---|---|
| 主对话（Gemini 第一跳） | `gemini-3-flash-preview` | **3.85 / 4.63s**（p50 3.85，n=3） |
| 主对话（429 回落网关） | `deepseek-v4.1-flash-1214` | **1.82s** |
| 判官 | 网关 | 0.84 / 1.55s |
| 摘要 | 网关 | 3.85–6.49s ← 后台不发思考字段，走默认档 |

免费档是 **5 次/分钟**：连打 4 次真实主对话，第 4 次就 429 并回落。回落对用户无感（照常回复），但主对话整体比纯网关慢约 2 秒。这是有意的取舍，不是故障。

### 12.3 回滚必须 `up -d`，不能 `restart`

这次 `.env` 里同时有**新增**变量（`AI_PROVIDER` / `AI_API_KEY` / `AI_BASE_URL` / `AI_MODEL` / `GEMINI_*` / `AI_PROXY`）和**改值**的变量（`VISION_MODEL`：`deepseek-flash` → `qwen3.5-omni-flash`）。按第 7 条，改值必须重建容器：

```
tar -xzf /root/kirikobot/.deploy-backup/pre-gemini-<ts>/code.tgz -C /root/kirikobot
cp -p /root/kirikobot/.deploy-backup/pre-gemini-<ts>/.env.bak /root/kirikobot/KirikoBot/.env
cd /root/kirikobot && docker compose up -d my-robot      # 不是 restart
```

用 `restart` 会得到「以为回滚了、其实 `AI_PROVIDER` 还是 gemini、`VISION_MODEL` 还是新值」——静默错，比报错难查。

**只想关掉 Gemini、其余不动**的最小回滚（不用还原整个快照）：

```
sed -i 's/^AI_PROVIDER=.*/AI_PROVIDER=deepseek/' /root/kirikobot/KirikoBot/.env
cd /root/kirikobot && docker compose up -d my-robot
```

`gemini_active()` 要求「开关是 gemini + key 非空」同时成立，所以清空 `GEMINI_API_KEY` 也能关掉这一跳。

## 13. 查「重启后有多少错误」时，别用裸时间戳给 `docker logs --since`

2026-12-19 实测踩过一次：Aya 用 `docker logs --since "2026-12-19 02:33:47"` 数重启后的 `Judge returned non-JSON`，得到 **7 次**；而用 `--since 12m` 相对窗口重查是 **0 次**。差出来的 7 条全是重启**之前**的行。

原因：宿主机时区是 CST，而 `docker logs` 把不带时区的裸时间按**容器/主机的本地时间**解释，加上我们所有 `ai_calls.timestamp` 存的也是本地时间，两套口径一混，边界附近的计数量就对不上。

规矩：

- **数「重启后」的事情，一律用相对窗口**：`docker logs --since 5m`、`--since 12m`。窗口起点取「现在减去重启至今的时长」，别写绝对时间。
- **对数要带一个已知基准**：先 `docker inspect --format '{{.State.StartedAt}}'` 拿到 UTC 的 StartedAt，再用相对窗口。两个口径同时给出，别只报一个数。
- 数据库那一侧同理：`ai_calls.timestamp` 是**本地时间**字符串，`StartedAt` 是 **UTC**（ISO8601 带 Z）。拿 UTC 的时间串去比本地时间戳的列，必然错。
- 这条不是格式洁癖：那次差出来的 7 次会让「修复是否生效」的结论反过来。
