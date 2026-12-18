# AI 后端切换手册

调用层支持两类后端，靠 `AI_PROVIDER` 一个开关切换，默认 `deepseek`：

| 后端 | 传输 | 说明 |
|---|---|---|
| `deepseek` | OpenAI 兼容 HTTP（`requests`） | 默认，线上现在跑的就是它 |
| `antigravity` | Google Antigravity SDK（进程内 harness 子进程） | 可选，SDK 装进容器才可用 |

`antigravity` **不是硬依赖**：SDK 只写在 `requirements-optional.txt`，不进生产镜像；
装不上、没 key、harness 被停用，三种情况都会回落到 `deepseek`，业务不中断。

---

## 1. 为什么是可选依赖

SDK 会拉起一个 `localharness` 子进程，实测常驻 RSS 126–163MB，而服务器
available 只有约 700MB。默认不装、不启动，就不会在没人用的时候占内存；
要切的时候单独安装，回滚只是一行环境变量。

## 2. 安装（在容器里，不重建镜像）

```bash
docker exec kirikobot pip install google-antigravity==0.1.24
docker exec kirikobot python -c "import google.antigravity; print('sdk ok')"
```

⚠️ 这样装是**临时的**：`docker compose restart` 能活（容器没重建），但任何一次
`docker compose up -d --force-recreate` 或重建镜像都会把它丢掉。所以**每次重建
容器之后都要重装一遍**，否则开关开着、日志报「未安装 google-antigravity」、
静默回落 deepseek。想一劳永逸就把它加进 Dockerfile（当前刻意不加，见第 1 节）。

版本必须写死。SDK 还在演进，`type` 字段一变，`ToolWithSchema` / `CapabilitiesConfig`
的行为就会跟着变，所以切之前先跑冒烟：

```bash
cd /root/kirikobot/KirikoBot
python3 -m pytest tests/test_antigravity_sdk_smoke.py -q
```

## 2.4 通用 OpenAI 兼容网关（`AI_PROVIDER=openai`）

`AI_PROVIDER=openai` 表示「走一条通用的 OpenAI 兼容 HTTP 网关」，能力按保守集算：

| 能力 | deepseek | openai |
|---|---|---|
| `thinking` 私有字段 | **不发**（方言已整体删除） | **不发** |
| `reasoning_effort` | 思考发档位；关思考发 `"none"` | 思考发档位；关思考**省略字段** |
| 余额接口 | 有 | **无**（`/status.balance=false`，`/api/balance` 回 `supported:false`） |
| `reasoning_content` 回传 | 回传 | **不回传** |

思考只有一种表达：OpenAI 官方的 `reasoning_effort`。厂商私有的
`thinking:{"type":...}` 已经整体删除——实测 `reasoning_effort: "none"` 与
`thinking:{"type":"disabled"}` 行为等价（都不返回 reasoning 内容、token 数相同、
工具调用照常），留着两条路只会多出要维护的厂商分支。

「关掉思考」的取值由能力位 `reasoning_off_value` 声明：DeepSeek 是 `"none"`
（真机验过）；通用网关声明 `None`，此时**整个省略**该字段、退回服务端默认档——
发一个对方不认识的枚举值换来的是 400，不是静默忽略。

另外：名字仍是 `deepseek`、但 `AI_BASE_URL` 指向别家网关时，能力会自动退到
openai 那套保守集——判断依据是**实际落在哪**，不是开关叫什么。否则
`check_balance` 会拿 A 家的 key 去查 B 家的余额，面板上就是假数据。

## 2.5 普通代码部署用 `restart` 就够

只更新代码、`.env` 一个字没改时，**不要**对生产容器做 `--force-recreate`：

```bash
scripts/deploy.sh            # rsync + docker compose restart my-robot
```

容器环境在创建时就把 `.env` 读进去了，代码是同步进去的，`restart` 足够生效。
只有**改了 `.env`**（换 provider、换 key、改模型名）才需要 `up -d --force-recreate`，
因为 `restart` 不会重读 `env_file`。多做的重建除了多一次停机，还会把
`docker exec` 临时装的 SDK 一起丢掉。

## 3. 环境变量

改 `/root/kirikobot/KirikoBot/.env`（compose 的 `env_file` 指向 `./KirikoBot/.env`，
根目录那份 `.env` 没人读）。**线上现在没有 `AI_PROVIDER=` 这一行**（靠默认值在跑
deepseek），所以是追加而不是替换：

```bash
ENV_FILE=/root/kirikobot/KirikoBot/.env
# 有这行就替换、没有就追加：只 append 会让已有的 AI_PROVIDER=deepseek 赢过新值
grep -q '^AI_PROVIDER=' "$ENV_FILE" \
  && sed -i 's/^AI_PROVIDER=.*/AI_PROVIDER=antigravity/' "$ENV_FILE" \
  || echo 'AI_PROVIDER=antigravity' >> "$ENV_FILE"
grep -q '^GEMINI_API_KEY=' "$ENV_FILE" \
  && sed -i 's|^GEMINI_API_KEY=.*|GEMINI_API_KEY=<你的 key>|' "$ENV_FILE" \
  || echo 'GEMINI_API_KEY=<你的 key>' >> "$ENV_FILE"

# 1) 重建容器：env_file 只在创建时读，restart 不会重读
docker compose up -d --force-recreate my-robot
# 2) 重建会把 docker exec 装的包丢掉，重装
docker exec kirikobot pip install google-antigravity==0.1.24
# 3) 必须再重启一次：_load_sdk() 的失败结果在进程内被缓存
#    （_SDK_LOADED=True / _SDK_CACHE=None），不重启就一直判定「未安装」，回落 deepseek
docker compose restart my-robot
```

三步缺一不可。**只做 1+2 不做 3 是最阴的失败**：包已经装进容器、`python -c
"import google.antigravity"` 能过、§2 那个冒烟测试（新进程）也能过，但正在跑的
服务进程还记着「导入失败」，日志继续打「未安装 google-antigravity → 回落
deepseek」。`restart` 不会丢刚装的包（容器没重建），所以这一步只让进程重新导入。

反过来，只 `restart` 不重建的后果是：开关和回滚静默不生效，容器还是按旧环境
变量在跑。

| 变量 | 默认 | 作用 |
|---|---|---|
| `AI_PROVIDER` | `deepseek` | 切后端的总开关，填 `antigravity` 才走 SDK |
| `GEMINI_API_KEY` | 空 | **必需**。SDK 只认 AI Studio 的 Gemini API key，**不读** Antigravity IDE 的登录态 |
| `ANTIGRAVITY_MODEL` | `gemini-4-hydrogen` | SDK 侧的模型名 |
| `ANTIGRAVITY_THINKING` | `medium` | `minimal/low/medium/high/xhigh` |
| `ANTIGRAVITY_TIMEOUT` | `150` | 单轮墙钟上限（秒，含所有工具轮次） |
| `ANTIGRAVITY_MAX_MODEL_CALLS` | `12` | 单轮模型调用次数上限 |
| `ANTIGRAVITY_MAX_TOOL_CALLS` | `8` | 单轮工具调用次数上限 |
| `QUICK_CHAT_HOURLY_LIMIT` | `120` | 后台调用（判定/画像）每小时上限，防额度被一次烧光 |
| `ANTIGRAVITY_LOCK_WAIT` | `30` | 等 harness 锁的最长秒数，超时按「正忙」降级 |

走 OpenAI 兼容路径（目前就是 `deepseek`）时业务层只读这三个名字，旧的
`DEEPSEEK_*` 仍然有效，二者是回落关系，不用同时配：

| 新名字 | 回落 | 说明 |
|---|---|---|
| `AI_BASE_URL` | `DEEPSEEK_API` | 完整的 chat completions 地址 |
| `AI_API_KEY` | `DEEPSEEK_TOKEN` | 密钥 |
| `AI_MODEL` | `DEEPSEEK_MODEL` | 模型名 |
| `AI_REASONING_EFFORT` | `DEEPSEEK_REASONING_EFFORT` | 思考档位 |

## 4. 怎么确认「真的切过去了」

只看服务没报错是不够的——11-24 那次 DNS 断了 7 小时，机器表面一直正常，只是不说话。
按下面三步核：

1. **启动日志有一行后端声明**，重启后立刻看：

   ```bash
   docker logs kirikobot --since 2m | grep "AI provider"
   # 期望：AI provider: antigravity（model=gemini-4-hydrogen）
   ```

2. **一条真实消息能回**：在 QQ 里 @ 一次，回复正常且延迟可接受（首轮要等
   harness 起进程，通常多几秒）。

3. **调用记录带上了 provider**：

   ```bash
   docker exec kirikobot python3 -c "
   import sqlite3
   c = sqlite3.connect('/app/robot.db')
   for row in c.execute('''select provider, model, count(*)
                           from ai_calls
                           where timestamp > datetime('now','localtime','-10 minutes')
                           group by 1,2'''):
       print(row)
   "
   ```

   期望能看到 `antigravity` 行；如果全是 `deepseek` 或空，说明还在回落。

   这条命令早先踩过三个坑，都改在这里了：

   - 列名是 `timestamp`，不是 `created_at`；
   - `timestamp` 存的是**本地时间**（`datetime('now','localtime')`），窗口必须带
     `'localtime'`，否则 `datetime('now')` 是 UTC，8 小时前的记录会被算成「刚刚」；
   - 容器里**没有 `sqlite3` 可执行文件**（只有 python3 的 sqlite3 模块），所以走
     `python3 -c`。

## 5. 回落时的表现

开关开着却没用上 SDK 时，日志会打一条 warning（同一原因只打一次，恢复后重新计数）：

| 原因 | 日志 |
|---|---|
| 没装 SDK | `antigravity 未启用，已回落到 deepseek：未安装 google-antigravity（可选依赖，pip install 后重启即可）` |
| 没有 key | `antigravity 未启用，已回落到 deepseek：GEMINI_API_KEY 为空` |
| harness 停用 | `antigravity 未启用，已回落到 deepseek：harness 已被判定卡死并停用，重启服务可恢复` |

状态恢复时会打一条 `antigravity 恢复可用，切回 AI_PROVIDER=antigravity 路径`。

## 6. 回滚

改一行、重启：

```bash
ENV_FILE=/root/kirikobot/KirikoBot/.env
# 有这行就替换，没有就追加 —— 直接 sed 在缺行时是静默不改
grep -q '^AI_PROVIDER=' "$ENV_FILE" \
  && sed -i 's/^AI_PROVIDER=.*/AI_PROVIDER=deepseek/' "$ENV_FILE" \
  || echo 'AI_PROVIDER=deepseek' >> "$ENV_FILE"

docker compose up -d --force-recreate my-robot            # restart 不重读 env_file
docker logs kirikobot --since 1m | grep "AI provider"     # 期望: AI provider: deepseek
```

SDK 不用卸载，留着不影响 `deepseek` 路径（`available()` 为 False 就不会导入它）。

---

## 7. 主对话 = Gemini，后台 = 网关（两条链路）

`AI_PROVIDER` 那套是「主对话走哪个后端」的旧开关；现在主对话的默认形态是
**Gemini 第一跳 + 网关兜底**，两者是两条独立链路：

| 用途 | 端点 | 代理 | 每轮请求数 |
|---|---|---|---|
| 主对话 | `GEMINI_BASE_URL`（`.../v1beta/openai`，OpenAI 兼容） | 走 `AI_PROXY` | **恰好 1 次** |
| 判官 / 画像 / 记忆 / 摘要 / 视觉 | `AI_BASE_URL`（新网关，直连） | 不走 | 各按原逻辑 |
| 主对话回落 | `AI_BASE_URL` | 不走 | 失败后 1 次 |
| 工具后续措辞 | `AI_BASE_URL` | 不走 | 仅当 Gemini 没给 content |

三条不变式（`tests/test_gemini_routing.py` 按 URL 数次数，不看代码路径）：

1. **每轮恰好 1 次 Gemini**。免费档硬限 5 次/分钟，所以第一跳**不用带 `Retry`
   的 session**，失败也不重试；`AiServer.gemini_calls` 计数器在第二次调用时直接
   返回 `already_called`。
2. **不做 agent 式循环**。模型的 `content` 和 `tool_calls` 在同一条响应里：
   工具执行完直接用那段 `content` 发出去；只有「确实需要额外措辞、而响应里没有
   `content`」时才回网关补一句，并打 `followup_provider=background`。
3. **失败静默回落**。429 / 503 / 超时 / 空 `content` 都落到网关重发一次，日志
   打 `provider_fallback=gemini→background error=<类型>`，用户看不到报错。

**回滚**：把 `GEMINI_API_KEY` 清空并 `restart`（`config.py` 走 `load_dotenv()`，
不用重建容器）。整条第一跳关闭，行为和接入前完全一致。

**怎么确认真的在跑**：按第 4 节那条 SQL 看 `ai_calls`，应该同时出现
`gemini` 和网关（`deepseek`）两类行；只有 `deepseek` 说明第一跳在回落。
