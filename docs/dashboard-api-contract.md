# 控制面板 API 契约

状态：生效中（v1，2026-12-18）
拥有者：Yui（前端）与 Ren（后端）共同维护
唯一事实来源：本文件。前端只能消费这里写明的字段；后端改任何路由、字段、状态码，先改这里再改代码。

## 1. 这份契约管什么

- 管：`KirikoBot/templates/dashboard.html` + `static/js/app.js` 消费的 HTTP / SSE 接口。
- 不管：LLBot 自己的 `/api/*`（面板通过 `/llbot-api/*` 同源代理访问，见第 6 节）、DeepSeek 上游接口。
- 机读部分：第 5 节的 `json contract` 代码块是**规范数据**。`tests/test_dashboard_api_contract.py` 直接解析它，做三件事：
  1. `app.js` 里每个 `fetch` / `EventSource` 的路径都能在 `main.app.url_map` 里匹配到（防 404）；
  2. 反向：`url_map` 里每条规则都在本契约登记过（防新增接口不写契约）；
  3. 对可安全 GET 的接口实际发一次请求，断言响应体的键名和类型（防改名后页面白屏）；
  4. 对一组只读/必然被拒的坏请求断言 `4xx + {ok:false, error:str}`（防失败态被改成 200 或空 body，前端 toast 变成 `undefined`）。
- 新增页面 / 新卡片时，必须在第 5 节加条目、在第 3 节加页面索引，并在 `app.js` 里真正调用。
- 字段分两档：`required` 是页面依赖的字段，缺了就白屏，测试按类型硬校验；`optional` 是正在上线/下线的字段，**存在则校验类型，不存在不算漂移**。`optional` 里的条目必须写明为什么可选，下线完成后一起删掉。

## 2. 认证与通用约定

- 面板默认启用 HTTP Basic Auth（`dashboard_auth`）。除 `/healthz` 与 `/webhook` 外，所有接口都要求凭据；浏览器首次访问会弹登录框。
- 成功响应一律 `application/json`（`/`、`/stream`、`/stickers/*`、`/download/*` 除外）。
- 业务失败统一形如 `{"ok": false, "error": "<中文原因>"}`，并带非 2xx 状态码。前端必须显示 `error`，不许留白。
- `ok: true` 是面板判断成功的主依据；HTTP 状态码是第二依据。
- 时间字段是本地时间字符串，格式 `YYYY-MM-DD HH:MM:SS`（部分接口为 `YYYY-MM-DD`）。
- `null` 有明确含义（例如 `p50_ms: null` = 没有样本），不要当成 0。

## 3. 页面 → 接口索引

| 页面（`data-page`） | 接口 |
|---|---|
| overview 总览 | `GET /status`、`GET /api/stats`、`GET /api/reminders`、`GET /api/scheduler` |
| logs 实时日志 | `GET /stream`（SSE） |
| chat 对话记录 | `GET /api/history` |
| messages 群消息 | `GET /api/messages` |
| profiles 用户画像 | `GET /api/profiles`、`GET /api/affection`、`GET /api/groups` |
| reminders 提醒 | `GET/POST /api/reminders`、`DELETE /api/reminders/{id}` |
| tarot 塔罗 | `GET /api/tarot` |
| stickers 表情包 | `GET /api/stickers`、`/api/stickers/categories`、`DELETE /api/stickers/{filename}`、`POST /api/stickers/orphans/cleanup`、`POST /api/stickers/organize`、`GET /api/stickers/organize/progress`、`GET /api/stickers/duplicates`、`GET /api/stickers/duplicates/progress`、`POST /api/stickers/duplicates/cleanup` |
| groups 群管理 | `GET /api/groups`、`GET /api/groups/{id}/purge-preview`、`DELETE /api/groups/{id}` |
| activity 群活跃 | `GET /api/groups/{id}/stats` |
| history 聊天回看 | `GET /api/groups/{id}/messages`、`GET /api/groups/{id}/threads` |
| ai AI 用量 | `GET /api/ai/metrics` |
| settings 群设置 | `GET /api/settings/groups`、`GET/PATCH/DELETE /api/settings/{scope}/{id}`、`GET /api/rate-limits`、`POST /api/rate-limits/{gid}` |
| llbot 连接状态 | `GET /llbot-api`、`GET /llbot-api/{sub}`（login-info / dashboard/stats / device-info / quick-login-list / login-qrcode）、`GET /llbot-api/logs/stream`（SSE） |
| webqq WebQQ | iframe 直载 `llbot_public_url`，不走接口 |
| 全局状态条 | `GET /status`、`GET /api/balance`、`GET /llbot-api` |

## 4. 关键参数与失败态（人读部分）

### 4.1 总览 / 日志

- `GET /status`：无参数。永远是轻量聚合，不查历史表；`tools` 是当前启用工具数，`groups` 是种子群数；`balance` 是当前落点能不能查余额（`true`/`false`），为 `false` 时面板隐藏「查询余额」入口。
- `GET /api/balance`：能力不支持时返回 200 + `{"ok": false, "supported": false, "error": "当前 AI 后端不支持余额查询"}`，且**不会**去调 DeepSeek 的余额接口（避免把别家的余额当成当前后端的）；支持时原样返回余额并补 `"supported": true`。
- `GET /api/scheduler`：返回 `running`、`check_interval`、`active_groups`。**没有** `next_morning`——早安推送功能已移除，面板不再展示该项。
- `GET /stream`：SSE，每 0.5 秒推一批日志条目数组；条目字段 `time`、`level`、`name`、`msg`，`display` 是服务端已转义好的 HTML 片段。心跳为 `: keepalive` 注释行，前端忽略。

### 4.2 对话 / 群消息 / 画像

- `GET /api/history`：最近 50 条，倒序。`has_tools` 是布尔（有没有工具调用），`tool_calls` 是原始 JSON 字符串，`reasoning` 是思维链原文（可能为空串）。
- `GET /api/history` 的 `provider` / `model`（**可选，字符串**）：这条回复由哪个模型生成，`provider` 是 `gemini` / `gateway` / `deepseek`，`model` 是具体名（如 `gemini-4-helium`、`deepseek-v4.1-flash-1214`）。**用户消息为空字符串，老数据可能没有这两个字段。** 前端只在助手回复上显示短名小标签（`gemini-4-helium` → `Gemini`、`deepseek-v4.1-flash-1214` → `DS-4.1`），完整名放 `title` 悬停可见；空值 / 缺失 / 非字符串一律不渲染，不占位。这两个字段**是字符串，前端不做任何数值运算**（不 `toFixed`、不 `+` 拼接计算）。
- `GET /api/messages`：最近 100 条群消息，`content` 截断到 100 字。
- `GET /api/profiles`：后端已把老画像 `normalize` 成 `stable` / `recent` 两层，前端只按新结构读。`memories` 是最多 3 条共同记忆字符串。
- 画像页同时读 `GET /api/affection`（全局好感度，一人一条）和 `GET /api/groups`（把 `group_id` 映射成群名）。这两个失败时页面仍要渲染画像，好感度块降级显示「暂无记录」。

### 4.3 提醒

- `POST /api/reminders` body：`content`（必填）、`remind_time`（必填，`YYYY-MM-DD HH:MM:SS`，必须是未来）、`repeat_daily`（布尔）、可选 `user_name` / `user_id` / `group_id`。
- 时间格式错或时间在过去 → 400；数据库写失败 → 500。
- `DELETE /api/reminders/{id}`：成功返回 `deleted` 是数字 id；失败 500。

### 4.4 表情包

- `GET /api/stickers`：可带 `?category=`；DB 无记录时回退扫描文件目录，此时 `file_hash`、`collected_at` 为空串。每个条目都会被补上 `url`。
- `GET /api/stickers/categories`：`[{name, count}]`，DB 异常时返回空数组而不是 500。
- `DELETE /api/stickers/{filename}`：文件不存在 404；删除失败 500。
- `POST /api/stickers/orphans/cleanup`：清理「DB 有记录、文件已丢」的孤立行，返回清理条数。
- 批量分类：`POST /api/stickers/organize` 启动后台任务（已在跑 → 400）；轮询 `GET /api/stickers/organize/progress`；`DELETE /api/stickers/organize` 可取消（面板当前没接取消按钮）。
- 去重：`GET /api/stickers/duplicates` 启动扫描（已在跑且未带 `force=1` → 400），轮询 `/progress`；`POST /api/stickers/duplicates/cleanup?dry_run=1|0` 先预览再执行。`scan_result` / `cleanup_result` 在任务没跑完时为 `null`。

### 4.5 群管理 / 群活跃 / 聊天回看

- `GET /api/groups`：`msg_count` 是该群历史消息数，`last_active` 是最后一条消息时间。
- `GET /api/groups/{id}/purge-preview`：`counts` 是「删除这个群会删掉什么」的计数表（键见 `db.group_purge_preview`，前端只展示有值的项）。
- `DELETE /api/groups/{id}` body：`{"leave": true|false}`。`leave` 为真时尝试让机器人退群，`left` 表示是否成功，`leave_error` 是失败原因。数据删除不可撤销。
- `GET /api/groups/{id}/stats?date=YYYY-MM-DD`：单日统计，`hourly` 固定 24 个数（0–23 点）。
- `GET /api/groups/{id}/days`：有消息的日期列表，供日期选择器用。面板目前用原生 `<input type="date">`，**尚未接这个接口**（见第 7 节）。
- `GET /api/groups/{id}/messages`：`page` 默认 1、`size` 默认 100（上限 500），可选 `date`、`q`（关键词）、`user`（昵称精确匹配）。`items` 为页内正序，含机器人自己的发言（`is_bot: true`）。
- `GET /api/groups/{id}/threads?date=&gap=`：按话题聚类，`gap` 为分钟（默认 10，1–240）。`threads[].messages` 与 messages 接口同形。

### 4.6 AI 用量

- `GET /api/ai/metrics?hours=N`（1–720，默认 24）。
- `totals`：调用数、失败数、成功率（百分数，不是小数）、各类 token；另有 `cost_usd`（**将移除**，见下）。
- `latency`：`avg_ms` / `p50_ms` / `p95_ms` / `max_ms`，没有样本时为 0。
- `hourly`：固定 24 个桶（按消息时间的本地小时），空库也返回 24 个 0。
- `by_source`：按来源聚合，`avg_ms` 是整数；另有 `cost_usd`（**将移除**，原为 4 位小数）。
- `recent_errors`：最多 10 条，`error` 截断到 160 字。
- **`cost_usd` 将移除，前端已做容错（2026-12-18）**：
  - 现状：`totals.cost_usd` 与 `by_source[].cost_usd` 只按 DeepSeek 峰谷价估算，没有 provider/model 维度，切到其他 provider 后就是假数字；对应价格表已删除。
  - 计划：Ren 随后端 PR 从响应里删掉这两个字段（先删字段，再删 `estimate_cost_usd`）。
  - 前端行为：`cost_usd` 不是有限数值（`null` / `undefined` / 键不存在 / 非数字）时，**成本卡片与「成本」列整体不渲染**，不显示 0、不显示 `$NaN`；调用数、token 数、延迟、失败数照常显示。因此后端删字段（或删失败回滚）都不需要跟着回滚前端。
  - 契约口径：这两个字段在机读块里从 `required` 移到 `optional`——存在则校验类型，不存在不算漂移。等 Ren 删干净后，把 `optional` 条目一起删掉。

### 4.7 功能开关 / 限流

- `GET /api/settings/groups`：`features` 是功能定义（`key` / `label` / `desc` / `category`），`groups` 在群信息上多一个 `disabled`（已关闭的 key 数组）。
- `GET /api/settings/{scope}/{id}`：`scope` 只能是 `group` / `user`，否则 400。`settings` 是「key → 是否启用」的完整映射，未配置的键也在里面。
- `PATCH` body：`{"key": "...", "enabled": true}`；非法 key → 400，保存失败 → 500。返回更新后的完整 `settings`。
- `DELETE`：恢复该 scope 的全部默认（全部开启），返回新的 `settings`。
- `GET /api/rate-limits`：`groups[].limit` 一定存在（没配过也给默认值），字段 `user_enabled` / `user_window_min` / `user_max` / `group_enabled` / `group_window_min` / `group_max`。`usage` 是运行时快照，面板暂未使用。
- `POST /api/rate-limits/{gid}`：只更新 body 里出现的字段；非法数值 400，保存失败 500。返回 `limit`。
- `DELETE /api/rate-limits/{gid}`：删除该群限流配置，恢复默认；面板当前没接重置按钮。

### 4.8 超级大脑（DSH）

- `GET /api/dsh/status`：运行时状态。`sessions` 是 `[{target, session_id}]`；`web_ui` 固定 `"native"`，表示面板用同源页而不是 iframe。
- `GET /api/dsh/tasks`：`status` / `session` / `limit`（1–100）筛选；`tasks` 倒序。`stats` 固定看最近 100 条终态任务，`p50_ms` / `p90_ms` / `success_rate` / `reject_rate` / `recovery_rate` 没有样本时为 `null`。`arguments` / `result` 各最多 500 字。
- `GET /api/dsh/plugins`：读取 `~/.dsh/profiles/headless` 的 `package.json` / `dsh.profile`，读不到就返回空数组 / 空对象，不报错。
- `POST /api/dsh/execute`：Web 控制台手动委派。面板**从来没有调用**（R20 后连超级大脑页本身也没了）。
- **R20 进度（2026-12-19）**：前端这一半已完成——导航入口、任务面板、三块卡片和 `app.js` 里全部 DSH 调用都删了，所以本节三条 GET 现在**没有面板消费者**（机读块 `panel: false`）。接口本身仍在服务端跑（Ren 的后端 PR 再删路由），契约继续登记它们；等后端删掉后，本节和机读块这四条一起移除。

### 4.9 LLBot 同源桥

- `GET /llbot-api`：桥自身健康。`ok` 为真表示密码已配置且上游可达；`reason` ∈ `ready` / `no-password` / `unreachable` / `bad-password`；`data` 是上游 `login-info` 的 `data`。
- `GET|POST|... /llbot-api/{sub}`：透明代理到 LLBot WebUI 的 `/api/{sub}`，服务端注入 `x-webui-token`，密码永远不下发浏览器。
- 上游 JSON 形如 `{"success": true, "data": ...}`；代理失败时返回 `{"success": false, "message": "..."}` 并带 502 / 503 / 504。
- SSE 子路径（含 `stream` / `events`）按流式转发，不缓冲。

## 5. 机读契约

以下 JSON 块是规范数据。修改接口时必须同步改这里；测试会解析它并和 `url_map` / 实际响应比对。

```json contract
{
  "version": 1,
  "endpoints": [
    {
      "id": "healthz", "method": "GET", "path": "/healthz", "panel": false,
      "consumer": "docker healthcheck", "probe": true,
      "required": {"ok": "bool"}
    },
    {
      "id": "dashboard", "method": "GET", "path": "/", "panel": false,
      "consumer": "浏览器加载 dashboard.html", "probe": false, "required": {}
    },
    {
      "id": "status", "method": "GET", "path": "/status", "panel": true,
      "consumer": "app.js:updateStatus/overviewHTML", "probe": true,
      "required": {"ok": "bool", "model": "str", "thinking": "str", "tools": "int", "groups": "int", "uptime": "int", "scheduler": "bool", "stickers": "int", "balance": "bool"}
    },
    {
      "id": "stream", "method": "GET", "path": "/stream", "panel": true,
      "consumer": "app.js:startLogSSE (EventSource)", "probe": false, "required": {},
      "note": "text/event-stream；每条 data 是日志条目数组"
    },
    {
      "id": "stats", "method": "GET", "path": "/api/stats", "panel": true,
      "consumer": "app.js:overviewHTML", "probe": true,
      "required": {"totals": "dict", "tools": "list", "totals.group_messages": "int", "totals.chat_turns": "int", "totals.tarot_draws": "int", "totals.user_profiles": "int", "totals.tarot_cards": "int", "tools[].name": "str", "tools[].count": "int"}
    },
    {
      "id": "tarot", "method": "GET", "path": "/api/tarot", "panel": true,
      "consumer": "app.js:tarotHTML", "probe": true,
      "required": {"records": "list", "records[].user_id": "str", "records[].card": "str", "records[].time": "str"}
    },
    {
      "id": "history", "method": "GET", "path": "/api/history", "panel": true,
      "consumer": "app.js:chatHTML", "probe": true,
      "required": {"records": "list", "records[].user_id": "str", "records[].group_id": "str|null", "records[].role": "str", "records[].content": "str", "records[].has_tools": "bool", "records[].time": "str", "records[].tool_calls": "str", "records[].reasoning": "str"},
      "optional": {"records[].provider": "str", "records[].model": "str"}
    },
    {
      "id": "profiles", "method": "GET", "path": "/api/profiles", "panel": true,
      "consumer": "app.js:profilesHTML", "probe": true,
      "required": {"profiles": "list", "profiles[].user_id": "str", "profiles[].user_name": "str", "profiles[].profile": "dict", "profiles[].memories": "list", "profiles[].msg_count": "int", "profiles[].updated": "str"},
      "note": "profile 已 normalize 为 stable/recent 两层"
    },
    {
      "id": "affection", "method": "GET", "path": "/api/affection", "panel": true,
      "consumer": "app.js:profilesHTML", "probe": true,
      "required": {"affection_records": "list", "total": "int", "affection_records[].user_id": "str", "affection_records[].user_name": "str", "affection_records[].affection_score": "num", "affection_records[].interaction_count": "int", "affection_records[].positive_count": "int", "affection_records[].negative_count": "int", "affection_records[].relationship": "str", "affection_records[].emoji": "str", "affection_records[].components": "list"}
    },
    {
      "id": "messages", "method": "GET", "path": "/api/messages", "panel": true,
      "consumer": "app.js:messagesHTML", "probe": true,
      "required": {"records": "list", "records[].user_id": "str", "records[].user_name": "str", "records[].content": "str", "records[].time": "str"}
    },
    {
      "id": "reminders", "method": "GET", "path": "/api/reminders", "panel": true,
      "consumer": "app.js:overviewHTML/remindersHTML", "probe": true,
      "required": {"reminders": "list", "reminders[].id": "int", "reminders[].user_id": "str", "reminders[].group_id": "str|null", "reminders[].user_name": "str", "reminders[].content": "str", "reminders[].remind_time": "str", "reminders[].fired": "bool", "reminders[].repeat_daily": "bool"}
    },
    {
      "id": "reminders_create", "method": "POST", "path": "/api/reminders", "panel": true,
      "consumer": "app.js:addReminder", "probe": false,
      "required": {"ok": "bool", "created": "dict"}, "errors": {"400": "content/remind_time 缺失、过去时间或格式错误", "500": "数据库写入失败"}
    },
    {
      "id": "reminders_delete", "method": "DELETE", "path": "/api/reminders/{reminder_id}", "panel": true,
      "consumer": "app.js:delReminder", "probe": false,
      "required": {"ok": "bool", "deleted": "int"}, "errors": {"500": "删除失败"}
    },
    {
      "id": "balance", "method": "GET", "path": "/api/balance", "panel": true,
      "consumer": "app.js:queryBalance", "probe": false,
      "required": {"ok": "bool", "supported": "bool"},
      "note": "supported=false 时另有 error，后端不会去查余额；supported=true 时另有 data.balance_infos[{total_balance,currency}] 或 error。会访问 DeepSeek，不做自动探针"
    },
    {
      "id": "scheduler", "method": "GET", "path": "/api/scheduler", "panel": true,
      "consumer": "app.js:overviewHTML", "probe": true,
      "required": {"running": "bool", "check_interval": "int", "active_groups": "list"}
    },
    {
      "id": "stickers", "method": "GET", "path": "/api/stickers", "panel": true,
      "consumer": "app.js:stickersHTML", "probe": true,
      "required": {"stickers": "list", "total": "int", "stickers[].filename": "str", "stickers[].file_hash": "str", "stickers[].category": "str", "stickers[].content_desc": "str", "stickers[].emotion": "str", "stickers[].file_size": "int", "stickers[].collected_at": "str", "stickers[].url": "str"},
      "note": "可选 ?category=；DB 为空时回退扫描目录"
    },
    {
      "id": "sticker_categories", "method": "GET", "path": "/api/stickers/categories", "panel": true,
      "consumer": "app.js:stickersHTML", "probe": true,
      "required": {"categories": "list", "categories[].name": "str", "categories[].count": "int"}
    },
    {
      "id": "sticker_category", "method": "PATCH", "path": "/api/stickers/{filename}/category", "panel": false,
      "consumer": "暂无面板调用", "probe": false,
      "required": {"ok": "bool", "updated": "dict"}, "errors": {"400": "分类为空或不在白名单", "500": "数据库更新失败"}
    },
    {
      "id": "sticker_delete", "method": "DELETE", "path": "/api/stickers/{filename}", "panel": true,
      "consumer": "app.js:delSticker", "probe": false,
      "required": {"ok": "bool", "deleted": "str"}, "errors": {"404": "文件不存在", "500": "文件删除失败"}
    },
    {
      "id": "sticker_orphans", "method": "POST", "path": "/api/stickers/orphans/cleanup", "panel": true,
      "consumer": "app.js:cleanupOrphans", "probe": false,
      "required": {"ok": "bool", "cleaned": "int"}, "errors": {"500": "清理失败"}
    },
    {
      "id": "sticker_organize", "method": "POST", "path": "/api/stickers/organize", "panel": true,
      "consumer": "app.js:organizeStickers", "probe": false,
      "required": {"ok": "bool", "msg": "str"}, "errors": {"400": "批量分类已在运行"}
    },
    {
      "id": "sticker_organize_progress", "method": "GET", "path": "/api/stickers/organize/progress", "panel": true,
      "consumer": "app.js:organizeStickers 轮询", "probe": true,
      "required": {"running": "bool", "total": "int", "completed": "int", "failed": "int", "errors": "list", "started_at": "num|null"}
    },
    {
      "id": "sticker_organize_cancel", "method": "DELETE", "path": "/api/stickers/organize", "panel": false,
      "consumer": "暂无面板调用（无取消按钮）", "probe": false,
      "required": {"ok": "bool", "msg": "str"}
    },
    {
      "id": "sticker_duplicates", "method": "GET", "path": "/api/stickers/duplicates", "panel": true,
      "consumer": "app.js:scanDuplicates", "probe": false,
      "required": {"ok": "bool", "msg": "str"}, "errors": {"400": "扫描已在运行（可用 ?force=1 强制）"},
      "note": "GET 会启动后台扫描，测试不做自动探针"
    },
    {
      "id": "sticker_duplicates_progress", "method": "GET", "path": "/api/stickers/duplicates/progress", "panel": true,
      "consumer": "app.js:scanDuplicates/cleanupDuplicates 轮询", "probe": true,
      "required": {"running": "bool", "scan_result": "dict|null", "cleanup_result": "dict|null"}
    },
    {
      "id": "sticker_duplicates_cleanup", "method": "POST", "path": "/api/stickers/duplicates/cleanup", "panel": true,
      "consumer": "app.js:cleanupDuplicates", "probe": false,
      "required": {"ok": "bool", "msg": "str"}, "errors": {"400": "当前有任务在跑"},
      "note": "?dry_run=1 预览、0 执行"
    },
    {
      "id": "groups", "method": "GET", "path": "/api/groups", "panel": true,
      "consumer": "app.js:profilesHTML/groupsHTML/_groupOptions", "probe": true,
      "required": {"groups": "list", "total": "int", "groups[].group_id": "str", "groups[].group_name": "str", "groups[].msg_count": "int", "groups[].last_active": "str"}
    },
    {
      "id": "group_purge_preview", "method": "GET", "path": "/api/groups/{group_id}/purge-preview", "panel": true,
      "consumer": "app.js:deleteGroup", "probe": true,
      "required": {"ok": "bool", "group_id": "str", "counts": "dict"}
    },
    {
      "id": "group_delete", "method": "DELETE", "path": "/api/groups/{group_id}", "panel": true,
      "consumer": "app.js:confirmDeleteGroup", "probe": false,
      "required": {"ok": "bool", "group_id": "str", "deleted": "dict", "left": "bool", "leave_error": "str"},
      "note": "body: {\"leave\": bool}；破坏性操作，不做自动探针"
    },
    {
      "id": "group_stats", "method": "GET", "path": "/api/groups/{group_id}/stats", "panel": true,
      "consumer": "app.js:loadActivity", "probe": true,
      "required": {"ok": "bool", "group_id": "str", "stats": "dict", "stats.date": "str", "stats.total": "int", "stats.active_users": "int", "stats.images": "int", "stats.top": "list", "stats.hourly": "list"}
    },
    {
      "id": "group_threads", "method": "GET", "path": "/api/groups/{group_id}/threads", "panel": true,
      "consumer": "app.js:loadThreads", "probe": true,
      "required": {"ok": "bool", "group_id": "str", "threads": "list", "threads[].index": "int", "threads[].title": "str", "threads[].start": "str", "threads[].end": "str", "threads[].size": "int", "threads[].participants": "list", "threads[].messages": "list"}
    },
    {
      "id": "group_days", "method": "GET", "path": "/api/groups/{group_id}/days", "panel": false,
      "consumer": "暂无面板调用（日期用原生 input）", "probe": true,
      "required": {"ok": "bool", "days": "list"}
    },
    {
      "id": "group_messages", "method": "GET", "path": "/api/groups/{group_id}/messages", "panel": true,
      "consumer": "app.js:loadHistory", "probe": true,
      "required": {"ok": "bool", "group_id": "str", "items": "list", "total": "int", "page": "int", "pages": "int", "items[].user_name": "str", "items[].content": "str", "items[].timestamp": "str", "items[].message_seq": "int|null", "items[].reply_to_seq": "int|null", "items[].is_bot": "bool"}
    },
    {
      "id": "ai_metrics", "method": "GET", "path": "/api/ai/metrics", "panel": true,
      "consumer": "app.js:loadAiUsage", "probe": true,
      "required": {"ok": "bool", "hours": "int", "totals": "dict", "latency": "dict", "by_source": "list", "hourly": "list", "recent_errors": "list", "totals.calls": "int", "totals.failed": "int", "totals.success_rate": "num", "totals.prompt_tokens": "int", "totals.completion_tokens": "int", "totals.reasoning_tokens": "int", "totals.cache_hit_tokens": "int", "totals.cache_miss_tokens": "int", "totals.tokens": "int", "latency.avg_ms": "int", "latency.p50_ms": "int", "latency.p95_ms": "int", "latency.max_ms": "int", "hourly[].hour": "int", "hourly[].calls": "int", "hourly[].tokens": "int", "by_source[].source": "str", "by_source[].calls": "int", "by_source[].failed": "int", "by_source[].tokens": "int", "by_source[].avg_ms": "int", "recent_errors[].timestamp": "str", "recent_errors[].source": "str", "recent_errors[].error": "str"},
      "optional": {"totals.cost_usd": "num|null", "by_source[].cost_usd": "num|null"}
    },
    {
      "id": "settings_groups", "method": "GET", "path": "/api/settings/groups", "panel": true,
      "consumer": "app.js:settingsHTML/SettingsRefreshGroupList", "probe": true,
      "required": {"ok": "bool", "features": "list", "groups": "list", "features[].key": "str", "features[].label": "str", "features[].desc": "str", "features[].category": "str", "groups[].disabled": "list"}
    },
    {
      "id": "settings_get", "method": "GET", "path": "/api/settings/{scope_type}/{scope_id}", "panel": true,
      "consumer": "app.js:SettingsLoad", "probe": true,
      "required": {"ok": "bool", "settings": "dict"}, "errors": {"400": "scope_type 不是 group/user"}
    },
    {
      "id": "settings_patch", "method": "PATCH", "path": "/api/settings/{scope_type}/{scope_id}", "panel": true,
      "consumer": "app.js:SettingsToggle", "probe": false,
      "required": {"ok": "bool", "settings": "dict"}, "errors": {"400": "非法 scope 或 key", "500": "保存失败"}
    },
    {
      "id": "settings_reset", "method": "DELETE", "path": "/api/settings/{scope_type}/{scope_id}", "panel": true,
      "consumer": "app.js:SettingsReset", "probe": false,
      "required": {"ok": "bool", "settings": "dict"}, "errors": {"400": "非法 scope", "500": "重置失败"}
    },
    {
      "id": "rate_limits", "method": "GET", "path": "/api/rate-limits", "panel": true,
      "consumer": "app.js:settingsHTML", "probe": true,
      "required": {"ok": "bool", "groups": "list", "usage": "dict", "groups[].limit": "dict", "groups[].limit.user_enabled": "bool", "groups[].limit.user_window_min": "int", "groups[].limit.user_max": "int", "groups[].limit.group_enabled": "bool", "groups[].limit.group_window_min": "int", "groups[].limit.group_max": "int"}
    },
    {
      "id": "rate_limit_save", "method": "POST", "path": "/api/rate-limits/{group_id}", "panel": true,
      "consumer": "app.js:SettingsSaveLimit", "probe": false,
      "required": {"ok": "bool", "limit": "dict"}, "errors": {"400": "数值非法", "500": "保存失败"}
    },
    {
      "id": "rate_limit_reset", "method": "DELETE", "path": "/api/rate-limits/{group_id}", "panel": false,
      "consumer": "暂无面板调用（无重置按钮）", "probe": false,
      "required": {"ok": "bool"}, "errors": {"500": "重置失败"}
    },
    {
      "id": "dsh_status", "method": "GET", "path": "/api/dsh/status", "panel": false,
      "consumer": "暂无面板调用（R20 前端已移除，后端待删）", "probe": true,
      "required": {"available": "bool", "dsh_bin": "str", "version": "str", "workspace": "str", "patch_file": "str", "timeout": "int", "max_concurrency": "int", "sessions": "list", "web_ui": "str"}
    },
    {
      "id": "dsh_tasks", "method": "GET", "path": "/api/dsh/tasks", "panel": false,
      "consumer": "暂无面板调用（R20 前端已移除，后端待删）", "probe": true,
      "required": {"tasks": "list", "stats": "dict", "statuses": "list", "sessions": "list", "filters": "dict", "tasks[].id": "int", "tasks[].timestamp": "str", "tasks[].status": "str", "tasks[].duration_ms": "int", "tasks[].session_key": "str", "tasks[].session_recovered": "int", "tasks[].queue_wait_ms": "int", "tasks[].error": "str", "tasks[].arguments": "str", "tasks[].result": "str", "stats.n": "int", "stats.p50_ms": "int|null", "stats.p90_ms": "int|null", "stats.success_rate": "num|null", "stats.rejected": "int", "stats.reject_rate": "num|null", "stats.window": "int", "stats.session_tasks": "int", "stats.recovery_rate": "num|null", "filters.status": "str", "filters.session": "str", "filters.limit": "int"}
    },
    {
      "id": "dsh_plugins", "method": "GET", "path": "/api/dsh/plugins", "panel": false,
      "consumer": "暂无面板调用（R20 前端已移除，后端待删）", "probe": true,
      "required": {"bundles": "list", "dependencies": "dict", "profile_dir": "str"}
    },
    {
      "id": "dsh_execute", "method": "POST", "path": "/api/dsh/execute", "panel": false,
      "consumer": "暂无面板调用（R20 前端已移除，后端待删）", "probe": false,
      "required": {"ok": "bool", "task": "str", "session_key": "str", "timeout": "int", "status": "str", "result": "str"}, "errors": {"400": "任务内容为空"}
    },
    {
      "id": "affection_leaderboard", "method": "GET", "path": "/api/affection/leaderboard", "panel": false,
      "consumer": "暂无面板调用（好感度已并入画像页）", "probe": true,
      "required": {"leaderboard": "list", "group_id": "str|null", "leaderboard[].user_id": "str", "leaderboard[].affection_score": "num", "leaderboard[].relationship": "str", "leaderboard[].emoji": "str"}
    },
    {
      "id": "affection_user", "method": "GET", "path": "/api/affection/{user_id}", "panel": false,
      "consumer": "暂无面板调用", "probe": true,
      "required": {"user_id": "str", "group_id": "str|null", "affection_score": "num", "interaction_count": "int", "positive_count": "int", "negative_count": "int", "relationship": "str", "emoji": "str", "global_score": "num", "components": "list"}
    },
    {
      "id": "affection_adjust", "method": "POST", "path": "/api/affection/adjust", "panel": false,
      "consumer": "暂无面板调用", "probe": false,
      "required": {"ok": "bool", "adjusted": "dict"}, "errors": {"400": "user_id 为空或 delta 为 0", "500": "数据库更新失败"}
    },
    {
      "id": "sticker_file", "method": "GET", "path": "/stickers/{filename}", "panel": true,
      "consumer": "app.js:stickersHTML <img>", "probe": false, "required": {}
    },
    {
      "id": "download", "method": "GET", "path": "/download/{filename}", "panel": false,
      "consumer": "群友下载生成产物（非面板）", "probe": false, "required": {},
      "errors": {"403": "敏感文件", "404": "文件不存在"}
    },
    {
      "id": "llbot_bridge", "method": "GET", "path": "/llbot-api", "panel": true,
      "consumer": "app.js:llbotApi('')/refreshLLBotPill", "probe": false,
      "required": {"ok": "bool", "reason": "str", "message": "str"},
      "note": "会访问 LLBot WebUI，不做自动探针"
    },
    {
      "id": "llbot_proxy", "method": "ANY", "path": "/llbot-api/{sub}", "panel": true,
      "consumer": "app.js:llbotApi(path)/startLLBotLogs", "probe": false,
      "required": {"success": "bool"},
      "note": "透传上游；失败时 502/503/504 且带 message"
    },
    {
      "id": "webhook", "method": "POST", "path": "/webhook", "panel": false,
      "consumer": "LLBot 事件推送", "probe": false, "required": {"status": "str"},
      "errors": {"400": "无效 JSON", "403": "签名校验失败", "413": "请求体过大"}
    },
    {
      "id": "webhook_root", "method": "POST", "path": "/", "panel": false,
      "consumer": "LLBot 事件推送（同上）", "probe": false, "required": {"status": "str"},
      "errors": {"400": "无效 JSON", "403": "签名校验失败", "413": "请求体过大"}
    }
  ],
  "error_probes": [
    {"id": "reminders_create_400", "method": "POST", "path": "/api/reminders", "body": {}, "status": 400,
     "required": {"ok": "bool", "error": "str"}},
    {"id": "settings_get_400", "method": "GET", "path": "/api/settings/nope/1", "status": 400,
     "required": {"ok": "bool", "error": "str"}},
    {"id": "settings_patch_400", "method": "PATCH", "path": "/api/settings/group/1",
     "body": {"key": "__not_a_feature__", "enabled": true}, "status": 400,
     "required": {"ok": "bool", "error": "str"}},
    {"id": "affection_adjust_400", "method": "POST", "path": "/api/affection/adjust",
     "body": {"user_id": "1", "delta": 0}, "status": 400,
     "required": {"ok": "bool", "error": "str"}},
    {"id": "sticker_category_400", "method": "PATCH", "path": "/api/stickers/probe.png/category",
     "body": {}, "status": 400,
     "required": {"ok": "bool", "error": "str"}},
    {"id": "dsh_execute_400", "method": "POST", "path": "/api/dsh/execute", "body": {}, "status": 400,
     "required": {"ok": "bool", "error": "str"}}
  ],
  "known_drift": [],
  "infra_routes": [
    {"method": "HEAD", "path": "/", "reason": "Flask 自动为 GET 规则提供 HEAD"},
    {"method": "OPTIONS", "path": "/", "reason": "Flask 自动提供 OPTIONS"}
  ]
}
```

## 6. 已漂移 / 已收敛

| 项 | 现状 | 处理 |
|---|---|---|
| `POST /api/scheduler/morning` | **后端没有这条路由**（全仓库无 `morning` 处理函数），总览页「🌅 手动早安」按钮点下去 404，被 `catch` 成「请求失败」。 | **已收敛（2026-12-18）**：删掉按钮和 `schedAction()`。早安推送功能早已整体移除，契约不登记不存在的路由。 |
| `/api/scheduler` 的 `next_morning` | `app.js` 原读 `sch.next_morning` 显示「下次早安」，后端从未返回该字段，永远显示 `—`。 | **已收敛（2026-12-18）**：总览「定时任务」卡片删掉「下次早安」一行，只显示后端真实返回的三个字段。 |
| `/api/ai/metrics` 的 `cost_usd` | 字段本身是真的，但口径只对 DeepSeek 有效，价格表已删，Ren 将随后端 PR 移除。 | **前端已容错（2026-12-18）**：`cost_usd` 不是有限数值就隐藏成本卡片与成本列，token/延迟不受影响；契约里降级为 `optional`。后端删字段不需要前端跟着改，删失败回滚也不需要前端跟着回滚。 |
| `/api/dsh/*` 四条 | R20 只做了前端：面板入口、任务面板与调用都没了，接口仍在服务端返回数据。 | **前端已移除（2026-12-19）**：契约保留四条、改标 `panel: false`；Ren 的后端 PR 删路由后，再把这四条从契约里整条删掉。 |

以后若出现新的两边不一致：先在这一节登记（方法、路径、证据、以哪边为准），测试会把「已知漂移」钉住；后端补上路由或前端删掉调用后，测试会提示更新本契约，不允许静默漂移。

## 7. 后端有、面板未接（不是漂移，是待定）

反向盘点时发现以下接口没有 `app.js` 调用。它们仍在契约里（`panel: false`），不删，但要说明用途：

| 接口 | 原因 | 建议 |
|---|---|---|
| `GET /api/affection/leaderboard` | 独立好感度页已并入画像页，画像页直接读 `/api/affection`。 | 保留给其他客户端 / 将来榜单卡片。 |
| `GET /api/affection/{user_id}` | 同上，画像页不需要单人详情。 | 保留。 |
| `POST /api/affection/adjust` | 面板没有手动调分 UI。 | 需要时再加，先确认产品意图。 |
| `PATCH /api/stickers/{filename}/category` | 面板只能整体批量分类，没有单张改分类的入口。 | 可接「点击标签改分类」。 |
| `DELETE /api/stickers/organize` | 批量分类没有取消按钮。 | 可接取消按钮。 |
| `GET /api/groups/{id}/days` | 日期选择器用原生 `<input type="date">`，没拉「有消息的日期」。 | 可接成下拉日期，避免选到空日期。 |
| `DELETE /api/rate-limits/{gid}` | 群设置页没有「重置限流」按钮。 | 可接，和功能开关的重置按钮并排。 |
| `POST /api/dsh/execute` | 面板从来没有手动执行表单；R20 前端已把超级大脑页整个删掉。 | 随 R20 后端的路由删除一起删。 |
| `GET /healthz` | 容器健康检查用，不是面板数据。 | 保留。 |
| `GET /download/{filename}` | 给群友下载生成产物，绕过 QQ 文件风控。 | 保留。 |

## 8. 变更流程

1. 后端要改路由 / 字段 / 状态码：先提 PR 改本文件（第 5 节机读块 + 第 4 节说明），再改代码。
2. 前端要加页面 / 卡片：先在本文件登记接口与字段，再改 `app.js`。
3. 两边都改同一个接口时，契约条目在同一个 PR 里更新，不允许分两次。
4. 本地验证：`python3 -m pytest tests/test_dashboard_api_contract.py -q -p no:cacheprovider`；全量：`python3 -m pytest tests/ -q -p no:cacheprovider`。
5. CI 红了先看是不是契约测试：`fetch 路径不存在` = 404 漂移；`字段缺失/类型不符` = 白屏漂移；`路由未登记` = 新接口没写契约。
