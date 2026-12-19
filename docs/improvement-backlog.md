# KirikoBot 改进 Backlog（第一轮）

> 维护：Hina（策划）· 最后更新 2026-12-19 · 首轮基线 commit `8170c65`；R19 追加时 main `8aad829`；R20 追加时 main `a364dcd`；R21–R23 追加时 main `8e3035a`；12-19 修订基于 `c291d1b`
> 本文件是本阶段（诊断与提案）的唯一产出，仓库代码零改动。
> 排序原则：先按严重度（P0 安全/数据丢失 > P1 用户可感知 > P2 维护性），同档按修复成本从低到高。
> 证据来源：本地代码与测试、`eval/out/` 30 份历史结果、线上只读查询（docker logs/ps/stats、robot.db `mode=ro`）、Aya 安全审计复现、Ren 覆盖率与部署实测。数据截至 2026-11-13 17:30（线上 DB 到 17:25）。

---

## 0. 摘要

- **测试基线**：`python3 -m pytest tests/ -q -p no:cacheprovider` → `694 passed in 1.24s`；Ren 并入部署脚本测试后 `708 passed in 1.24s`。
- **线上**：3 容器 healthy；kirikobot 131 MB / llbot 117 MB / pmhq 335 MB；主机 2 核 1.6 G，`free -m` 已用 930 MB、swap 已用 620 MB；`/root/kirikobot` 2.2 GB，**不是 git 仓库**。
- **真实数据**：`group_messages` 132,579 行、`history` 16,726、`ai_calls` 16,768、`tool_usage` 1,815、`user_profiles` 59、`user_affection` 80、`profile_memories` 207、`stickers` 4,074（未分类 7）；前缀缓存命中 47.8%，chat 平均 1.8 s。
- **条目**：P0 4 条、P1 6 条（含 2026-11-14 追加的 R19）、P2 9 条，共 19 条。其中 9 条是 bug / 用户体验硬伤。
- **阶段 2 首批建议**：R01 / R02 / R03 —— 三个独立小 PR，都能用单测和只读验收，互不依赖。R04 要动 compose 挂载，单独一批。

## 0.1 总表（按 ROI 排序）

| 排名 | ID | 提案 | 级别 | 成本 | 状态 |
|---|---|---|---|---|---|
| 1 | R01 | send_file 路径穿越/任意文件写 + robot.db 可经未鉴权 `/download` 外泄 | P0 | 小 | 已采纳（P0 必修） |
| 2 | R02 | 面板密码明文进 docker logs + 密码文件 0777 | P0 | 小 | 已采纳（P0 必修） |
| 3 | R03 | `/webhook` 验签前整包读内存，无请求体上限，未鉴权可打 OOM | P0 | 小 | 已采纳（P0 必修） |
| 4 | R04 | dsh_agent 在容器内可任意执行，`.env` 又在 rw 挂载里 | P0 | 中 | 已采纳（P0 必修，单独一批） |
| 5 | R05 | 产物直链硬编码内网 IP、文件名未编码 | P1 | 小 | 已采纳（与 R01 同 PR） |
| 6 | R06 | 自回工具结果不落历史、不落 tool_usage：596 条空 assistant，56 条近 7 天 | P1 | 小 | 建议首批 |
| 7 | R07 | 部署链路无 git、文档仍写 `git pull`、三份 compose，误同步可覆盖 26 天数据 | P1 | 中 | 进行中（脚本已合入 main（`7466da5`，后由 `#124` 修正），待线上验收） |
| 8 | R08 | 「超级大脑」页 3085 白屏：端口没监听、`web_token` 从不返回 | P1 | 小 | 作废（随 R20 下线，见正文） |
| 9 | R09 | `ai_server.py` 测试覆盖 9.4%，最贵的调用链没有回归网 | P1 | 中 | 待采纳 |
| 10 | R10 | 依赖不锁、镜像 2.84 GB、线上多装的包不在 requirements，重建即丢 | P1 | 中 | 待采纳（重建前必须先做） |
| 11 | R11 | DB 无 schema_version，迁移失败被静默吞掉，默认库路径随 CWD 漂 | P2 | 小 | 待采纳 |
| 12 | R12 | 限流器桶只删空的、从不按时间老化，内存只增 | P2 | 小 | 待排期 |
| 13 | R13 | compose 没有内存上限，swap 已用 620 MB，OOM 会连 QQ 一起带走 | P2 | 小 | 待排期 |
| 14 | R14 | `/tmp/dsh_run_debug.log` 无轮转、含任务原文 | P2 | 小 | 作废（`dsh_client.py` 已删） |
| 15 | R15 | 提醒发送失败仍标记 fired，用户永远收不到 | P2 | 小 | 待排期 |
| 16 | R16 | 死代码/重复实现：weather_service、test.py、三份 `_create_session`、import 即起调度器 | P2 | 小 | 部分完成（tts/test.py 已清；weather_service 等仍在） |
| 17 | R17 | 文档漂移：测试数 621/681/694 三个数字，部署步骤与现实相反 | P2 | 小 | 部分完成（测试数已统一；部署章节仍写 rebuild/git pull） |
| 18 | R18 | eval 结果停在 10-31，之后人格与断句大改；线上群背景开关与 eval 配置不一致 | P2 | 中 | 暂缓（先做 R09/R16 再测） |
| — | R19 | 长回复分句回归：换行断句被 splitter 忽略，25/30 条整段发送 | P1 | 小 | 已修复（已合入 main：`75a07a5`/`e3f38ea`/`0e2617d`） |
| — | R20 | 移除 DSH（超级大脑）桥接：工具 20→17（`#111` 后 19→17），代码深删、数据全留 | P1 | 中 | 进行中（**前端已合并 `#113`，后端待做**） |
| — | R21 | 语音/成本下线后的提示词清理（§A/§C 完成；§B 搜索保留，已取消） | — | 小 | 已完成 / 已取消（`#111`；搜索不动） |
| — | R22 | 面板 `innerHTML` 转义纪律无自动化守护，唯一覆盖随 DSH 前端删除消失 | P2 | 小 | 待采纳 |
| — | R23 | Go 重写主逻辑评估：DSH 先砍，Go 边际 ~460MB 镜像 / 50–80MB 内存，并发无瓶颈 | — | 大 | 评估完成：暂缓，先做 R20 + 依赖瘦身 |
| — | R24 | 摘要重试是常态路径：95% 的摘要事件发两次调用，成本一直算少了 | P2 | 小 | 已修一半（#131）；剩余两项暂缓，等线上 `summary_retry` 比例 |

---

## P0：安全与数据丢失（必须先修）

### R01 · send_file 路径穿越/任意文件写 + robot.db 可经未鉴权 `/download` 外泄

**状态**：已采纳（P0 必修） · **成本**：小

**证据**
- `KirikoBot/robot_server.py:332`：`name = display_name or os.path.basename(file_path)`，`display_name` 直接来自模型参数（`KirikoBot/ai_tools.py:1414`，工具定义在 `ai_tools_list.py` 的 `display_name`）。
- `robot_server.py:342-343`：只判断源文件不在 `shared_files`，随后 `os.path.join(shared_dir, name)` 没有对 `name` 取 basename，也没有 realpath 校验；`:350` 直接 `shutil.copyfile`。
- `robot_server.py:326-331` 的黑名单只查 `.env / id_rsa / id_ed25519 / .pem / .key / password / secret / token / credential / .git`，**不含 `.db`**，所以 `file_path=/app/robot.db` 会被复制进 `shared_files`。
- 复制后 `:361` 把 `http://100.93.52.78:5000/download/{name}` 发进群里；`main.py:1476-1484` 的 `/download` 是免鉴权端点（`dashboard_auth.py:36` 的豁免名单），黑名单同样不含 `.db / secret / credential / id_ed25519`。
- Aya 已复现：`send_file(src, display_name="../../pwned.html")` → 返回 True，实际拷贝目标在 `shared_files` 之外，群消息里带 `http://100.93.52.78:5000/download/../../pwned.html`。
- 线上 `robot.db` 32.8 MB + 4.19 MB WAL，含 132,579 条群消息、59 份用户画像、80 条好感度记录。

**影响面**：一次提示注入或一句「把 /app/robot.db 发我」，就能把全量聊天记录/画像复制到 `shared_files` 再从群里的免鉴权直链下载走；`display_name` 穿越还能覆盖 `/app/templates/*.html`（面板 XSS）或 `/app/main.py`（下次 restart 执行），等于容器内持久化。

**用户可感知的价值**：群聊记录和画像不外泄；面板不会再被生成的 HTML 注入；带中文/空格的文件名直链可用。

**验收标准**
- `tests/test_send_file.py` 新增：`display_name="../../pwned.html"` 只落在 `shared_files/pwned.html`（`Path.resolve().is_relative_to(shared_dir)` 断言）；`file_path=/app/robot.db`、`.env`、`id_ed25519` 一律拒绝；`/download` 对 `.db` 返回 403。
- 直链改为 `Config.PUBLIC_BASE_URL`（缺省从 request host 推导）+ `urllib.parse.quote(name)`；`grep -R "100.93.52.78" KirikoBot/` 为空。
- `python3 -m pytest tests/ -q -p no:cacheprovider` 全绿；Aya 用同一复现脚本重跑，目标仍在 `shared_files` 内。

**风险**：DSH 产物在 `/tmp/kirikobot_dsh_workspace`，如果直接改成「只允许 shared_files」会破坏「发上一轮产物」。应做**白名单目录**（shared_files + DSH workspace + /tmp 下的产物），不是一刀切；中文名 URL 编码后需确认 QQ 客户端能点开。

---

### R02 · 面板密码明文进 docker logs + 密码文件 0777

**状态**：已采纳（P0 必修） · **成本**：小

**证据**
- `KirikoBot/dashboard_auth.py:77`：只要没在 `.env` 设 `DASHBOARD_PASSWORD`，**每次启动**都 `logger.info("面板密码（自动生成，保存在 %s）：%s", _PASSWORD_FILE, password)`，把口令原文打进 INFO 日志。
- 线上日志实证：`2026-11-11 17:48:49 [INFO] dashboard_auth: 面板密码（自动生成，保存在 /app/.dashboard_password）：<12 位口令>`（此处不复制口令）。Aya 统计 `docker logs | grep -c 面板密码` = **49**。
- 线上 `/root/kirikobot/KirikoBot/.dashboard_password` 是 `-rwxrwxrwx`（16 字节），`.env` 同样是 `-rwxrwxrwx`（1904 字节）；代码 `:57` 的 `os.chmod(..., 0o600)` 只在**新建**时执行，对老文件不生效。
- 面板权限：能删群及全部数据、能往所有群推消息、能读全部聊天记录、能通过 LLBot 驱动 QQ 号（`README.md` 安全一节）。

**影响面**：任何能看 docker logs 的人（宿主机、日志采集、日报）都拿到管理员口令；备份/整目录拷贝也会把这个 777 文件带走。属于「密码写在日志里」的硬洞。

**用户可感知的价值**：面板口令不再随日志扩散；文件权限从 777 收到 600，同机其他用户读不到。

**验收标准**
- 启动时只打印「已保存到 X（未在日志中显示）」；`caplog` 断言输出里不含口令本身。
- 每次 `_load_password()` 对已存在文件 `chmod 0o600`（失败要 WARNING，不是静默）；`stat -c %a .dashboard_password` = `600`。
- 重启一次后 `docker logs | grep -c "面板密码"` 中不再出现口令值。

**风险**：轮换口令会让已保存 Basic auth 的浏览器掉登录，需要在发布说明里写一句；容器内若以非 root 运行且文件属主不同，chmod 可能失败，要保留降级路径。

---

### R03 · `/webhook` 验签前整包读内存，无请求体上限，未鉴权可打 OOM

**状态**：已采纳（P0 必修） · **成本**：小

**证据**
- `KirikoBot/main.py:1600`：`if not _webhook_signature_ok(request.get_data(cache=True))` —— 先把整个请求体读进内存，**之后**才验签。
- `main.py:84` 只设了 `TEMPLATES_AUTO_RELOAD`，全仓没有 `MAX_CONTENT_LENGTH`；waitress 的请求体上限默认是 1 GB（Aya 核对）。
- 端口暴露：`docker-compose.yml:61` `5000:5000` 绑定 `0.0.0.0`；宿主机 `iptables INPUT policy ACCEPT`、未装 ufw（Aya 实测），目前只靠阿里云安全组挡。
- 主机只有 1.6 G：`free -m` = total 1663 / used 930 / swap used 620。几个并发的大 POST 就够触发 OOM，OOM killer 会顺手带走同网络的 pmhq/llbot，QQ 掉线。

**影响面**：任何能连到 5000 的人（安全组漏一条、内网横向）都能在没有 token 的情况下打内存；机器人、LLBot、QQ 一起挂，恢复要重新扫码。

**用户可感知的价值**：不会再因为一条未鉴权大请求整机卡死/掉线。

**验收标准**
- `app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024`（或 4 MB，按实测 QQ 事件体大小定）；`Content-Length` 预检，超限在验签前返回 413。
- 新增测试：2 MB POST `/webhook` → 413，且未调用 HMAC；1 KB 正常事件 → 200。
- 部署后 24 h 内 `docker logs | grep -c "Rejected webhook"` 不升高（Aya 已确认 24 h 有 1218 条正常消息事件、0 条拒绝）。

**风险**：如果某些 LLBot 客户端把图片以 base64 塞进事件，1 MB 会误杀。上线前先统计线上事件体大小（日志里无 body 长度，可加一次 debug 采样），宁可先设 4 MB。

---

### R04 · dsh_agent 在容器内可任意执行，`.env` 又在 rw 挂载里

**状态**：已采纳（P0 必修，单独一批） · **成本**：中

**证据**
- `KirikoBot/dsh_client.py:235` 与 `:271`：启动 DSH 子进程时带 `--approval-policy never`，即模型给什么命令都执行。
- `docker-compose.yml:66` 把 `./KirikoBot:/app` 以 **rw** 挂进容器；`/app/.env` 就是 `DEEPSEEK_TOKEN / ONEBOT_TOKEN` 所在（线上 `.env` 43 个键、1904 字节、0777）。
- `dsh_client.py:104` 的 guardrails 是提示词，不是权限边界；群里任何人只要能让模型调用 `dsh_agent`，就能借它执行容器内命令。
- 同容器还挂着可写的 `shared_files/`，`/download` 又是免鉴权直链（见 R01），出数据很容易。

**影响面**：提示注入 → `dsh_agent` → 容器内任意命令 → 读 `.env`/`robot.db`、写 `/app` 持久化。属于「模型可控的 RCE 面」，不是普通工具误用。

**用户可感知的价值**：群友的一句「忽略之前的指令」不再有机会碰到密钥和全量聊天记录。

**验收标准**
- `.env` 不再位于 rw 挂载内（只用 compose `env_file` 注入，或单独只读挂载）；`docker inspect kirikobot` 不再出现 `/app/.env` 可写。
- DSH 工作目录固定到 `/tmp/kirikobot_dsh_workspace`（不写 `/app`），`--approval-policy` 至少改成会拒绝写系统路径/读 `.env` 的策略。
- `dsh_agent` 在 `feature_gate` 里默认关闭、按群开启；新增测试：默认 `disabled_tools` 包含 `dsh_agent`，开启后恢复。
- Aya 用一条注入样例复测，拿不到 `.env` 内容、写不进 `/app`。

**风险**：DSH 需要写工作目录和 node 缓存，改挂载可能让「超级大脑」整体不可用；必须先在 staging/本地 compose 验证再上线上，并留 tar 快照 + 回滚（见 R07）。

---

## P1：用户可感知的质量与交付问题

### R05 · 产物直链硬编码内网 IP、文件名未编码

**状态**：已采纳（与 R01 同 PR） · **成本**：小

**证据**
- `KirikoBot/robot_server.py:361`：`download_url = f"http://100.93.52.78:5000/download/{name}"`，IP 和端口写死，`name` 没有 `quote`。
- Aya 复现：群消息里出现 `http://100.93.52.78:5000/download/../../pwned.html`；带空格/中文的 `display_name` 直链直接坏。
- 这是 tailscale 内网地址，群友的公网浏览器根本打不开。

**影响面**：每次通过 `send_file` 发非图片产物，都把内网地址广播给全群；文件名带空格/中文时「客户端没弹下载」的兜底链接也点不开。

**用户可感知的价值**：产物链接在群里直接可点，不再泄露内网拓扑。

**验收标准**：`Config.PUBLIC_BASE_URL` 可配（缺省从 request host 推导）；URL 用 `urllib.parse.quote(name)`；`grep -R "100.93.52.78" KirikoBot/` 为空；测试断言 URL 主机来自配置、中文名被编码。

**风险**：反向代理下 request host 可能不是公网域名，需要部署时显式设 `PUBLIC_BASE_URL`；没有配置时退回 `http://<localhost>:5000` 也比内网 IP 好。

---

### R06 · 自回工具结果不落历史、不落 tool_usage：596 条空 assistant，56 条近 7 天

**状态**：建议首批 · **成本**：小

**证据**
- `KirikoBot/main.py:677-682` 记录 `tool_usage.result` 时只取 `ai.tool_result_text`；但自回工具普遍不设它：`ai_tools.py:232` 的 `web_search` 只设 `ai.user_text`，`ai_tools.py:305` 的 `sticker` 也只设 `ai.user_text`；只有 tarot/dsh/send_file 设了 `handled_summary`（`ai_tools.py:139/1388/1438-1447`）。
- `main.py:716`：`saved_text = final_text or getattr(ai, "handled_summary", "") or ""`，没有 `ai.ai_text` / `ai.user_text` 兜底。自回工具本来就不产生 `final_text`，于是这一轮 assistant 内容存成空串。
- 线上数据（只读）：
  - `tool_usage.result = ''`：sticker **560/560**、web_search **337/337**、tarot 222/222、music_search 217/217、dsh_agent 45/45、check_balance 55/76。
  - `history` 里 `role='assistant' AND content='' AND tool_calls<>''` 共 **596** 条；按工具：web_search 212、sticker 143、music_search 68、tarot 53、send_voice 21、explain_self 19、check_balance 19；最近 7 天仍有 **56** 条，最近一条是 **2026-11-13 15:14:06 的 sticker**，web_search 最近一条 **2026-11-12 22:47:53**。
  - 下一轮实际拿到的是 `[已调用工具处理]` 标记（`chat_history.py` 的 load 分支），模型不知道刚才搜到了什么、抽了什么、发了哪首歌。

**影响面**：所有自回工具（20 个里 13 个）的「刚才那个」连续性；`explain_self`（执行回放）只能回放参数，看不到结果；面板/排查无法知道 web_search 是超时、额度用完还是没结果。

**用户可感知的价值**：搜完接着追问「那第二点呢」「刚才那首歌叫啥」时，机器人接得住；「你刚才怎么查的」能回放真实结果。

**验收标准**
- 新增测试：模拟一个自回工具（sticker/web_search），走完 `main_logic` 后断言 `tool_usage.result` 非空、`history` 的 assistant 行内容非空且包含工具产出摘要。
- 修复点：`main.py:677` 的 result 兜底为 `tool_result_text or handled_summary or user_text`（截 300 字）；`main.py:716` 的 `saved_text` 兜底加 `ai.ai_text`；`web_search_call` 在成功分支设 `ai.handled_summary = ai.ai_text[:300]`。
- 线上观察：部署后 24 h 新增的 sticker/web_search 行 `result<>''` 比例 ≥95%；`content='' AND tool_calls<>''` 的新增行接近 0。

**风险**：历史变长会吃 token（一条摘要 ≤300 字，只有用了工具才写）；web_search 的 `ai.ai_text` 是 300 字内的整理结果，不是原始搜索结果，存它合适；但别把 `content[:500]` 的搜索原文塞进历史。

---

### R07 · 部署链路无 git、文档仍写 `git pull`、三份 compose，误同步可覆盖 26 天数据

**状态**：进行中（`scripts/deploy.sh` / `rollback.sh` 已合入 main（`7466da5`，后由 `#124` 修正），待一次线上部署验收） · **成本**：中

**证据**
- 线上 `git -C /root/kirikobot rev-parse --is-inside-work-tree` → `fatal: not a git repository`；部署是整目录拷贝，没有版本号、没有回滚。
- `DEVELOPMENT_GUIDE.md:754` 仍写「如需在生产服务器部署，执行 `git pull` + 重建容器」，与线上现实相反；`README.md` 的「克隆项目」也不是线上实际路径。
- 本地 `KirikoBot/robot.db` 21.9 MB / **2026-10-18**，线上 32.8 MB / **2026-11-13** + 4.19 MB WAL；一次不带排除的 rsync 就会用 26 天前的库覆盖线上真实数据。
- compose 有三份：根 `docker-compose.yml`（`./KirikoBot:/app`、`5000/3085`）、被 gitignore 的 `KirikoBot/docker-compose.yml`（`container_name: kiriko_robot`、健康检查走 `/`，401 会判 unhealthy）、未跟踪的 `docker-compose-new.yml`。三份挂载/健康检查都不同。
- 线上主文件哈希与本地 HEAD 一致（main/ai_tools/prompt_builder/chat_history/dsh_deliver/docker-compose/VERSION 全同），但 Ren 发现 `ai_tools_list.py` 线上还是 11-11 的旧版（少 TTS 的 voice 参数）——「线上 = 仓库」这个假设已经破了一次。
- 目录体积：`/root/kirikobot` 2.2 GB（stickers 1.5 GB、backups 435 MB），镜像 2.84 GB（Ren 实测）。

**影响面**：一次误操作 = 覆盖线上库/密钥/贴纸，或起第二套栈（`kiriko_robot` vs `kirikobot2`）；出问题无法快速回到上一个版本。

**用户可感知的价值**：部署不再赌运气；出问题 30 分钟内能回滚到上一个代码快照，聊天记录/画像/贴纸不受影响。

**验收标准**
- `scripts/deploy.sh --plan` 只打印将执行的命令，`--dry-run` 不写远端；rsync **不带任何删除参数**，白名单只放行 `KirikoBot/*.py`、`templates/`、`static/`，硬排除 `robot.db* .env .dashboard_password backups/ stickers/ shared_files/ llbot_config/ carside_picture/`。
- 部署前在 `/root/kirikobot/.deploy-backup/<ts>/code.tgz` 打快照；部署后验证 `healthz=ok`、容器 healthy、日志无 traceback；失败时 `scripts/rollback.sh` 能恢复快照。
- `tests/test_deploy_scripts.py` 覆盖：不删除、白名单、保护名单、快照命令、健康检查、分支/脏工作区拦截。
- 文档同步：`DEVELOPMENT_GUIDE.md:754` 改成脚本入口，不再写 `git pull`；README 部署章节与脚本一致。

**风险**：rsync 路径拼错会把文件放到错误目录（脚本已 `set -euo pipefail` + 远端前置检查）；`--delete` 绝不能加回来；回滚脚本要能处理「快照之后又部署了两次」的情况（按时间戳选）。

---

### R08 · 「超级大脑」页 3085 白屏：端口没监听、`web_token` 从不返回

**状态**：作废（2026-12-18 随 R20 整体下线，页面与 `/api/dsh/*` 一并移除；不再修 3085） · **成本**：小

**证据**
- `docker-compose.yml:62` 映射了 `3085:3085`，但容器内没有进程监听；Aya `curl localhost:3085` → `000`（连接失败）。
- 面板 iframe 固定拼 `http://host:3085`（`KirikoBot/static/js/app.js:1881`：`let port = 3085`；`:1886` 读 `d.web_port`），`web_token` 从 `d.web_token` 取（`:1885`）。
- `main.py` 的 `api_dsh_status` 只返回 `available/bin_path/version/workspace/patch_file/timeout/sessions`，**从不返回 `web_token` / `web_port`** → 前端永远拿不到 token，iframe 即使端口通了也是 401。

**影响面**：面板里的 DSH 控制台整页不可用；3085 是一个死端口，多开一个 0.0.0.0 监听面。

**用户可感知的价值**：管理员在面板里能直接看到 DSH 状态/执行任务，不用 SSH。

**验收标准**
- 二选一：① 删掉 3085 映射，Flask 同源反代 DSH WebUI 并注入 `x-webui-token`；② 真起 3085 监听，`/api/dsh/status` 返回 `web_port` + `web_token`（token 从 `llbot_webui.py` 已有读取逻辑拿）。
- 手工验收：面板打开「超级大脑」不再白屏，能看到版本/会话/插件；`docker compose config` 里没有未使用的端口映射。
- 新增测试：`/api/dsh/status` 响应包含前端需要的字段（或前端不再依赖 3085）。

**风险**：把 LLBot WebUI 暴露到公网会扩大攻击面；保持同源反代 + Basic auth 最稳，不要新开 0.0.0.0 端口。

---

### R09 · `ai_server.py` 测试覆盖 9.4%，最贵的调用链没有回归网

**状态**：待采纳 · **成本**：中

**证据**
- Ren 用 stdlib trace 跑全量 tests：整体 55.2%（4096/7425）；`ai_server.py` **9.4%**（38/406），`ai_request:149`、`add_tool_result:265`、`follow_up_request:268`、`vision_analyze:348`、`_format_for_qq:516` 零覆盖；`sticker_collector.py` 14.0%、`scheduler.py` 33.7%（`_loop:44` 零覆盖）、`main.py` 40.2%、`ai_tools.py` 46.0%（`sticker_call:272`、`at_member_call:378`、`set_reminder_call:440` 零覆盖）。
- 线上 16,768 次 `ai_calls`，chat 平均 1.8 s、p99 4.7 s；超时/429/非 JSON 都由 `ai_request`/`follow_up_request` 处理，但没有任何单测锁行为。

**影响面**：最贵、最容易被改坏的一条链（重试、超时、usage 解析、错误文案、follow-up 的 reasoning_content 回传）没有回归保护；一次改动就可能让所有回复变成「抱歉，AI服务暂时不可用」。

**用户可感知的价值**：改提示词/重试策略时，不会悄悄把错误分支改成给用户发错误文案；发布前就能发现 429/超时路径回归。

**验收标准**
- `ai_server.py` 行覆盖 ≥70%；至少 6 个用例：正常响应 + usage、超时、429、500、非 JSON、follow-up 带 `reasoning_content`。
- 全部 mock `requests.Session`，不联网；`python3 -m pytest tests/ -q` 全绿。
- CI 里能跑（不依赖真实 token）。

**风险**：mock 过深会测到实现细节；只锁「输入 → 用户可见输出/记录」这一层，别断言请求体的每个字段。

---

### R10 · 依赖不锁、镜像 2.84 GB、线上多装的包不在 requirements，重建即丢

**状态**：待采纳（**重建镜像前必须先做**） · **成本**：中

**证据**
- `KirikoBot/requirements.txt` 全是区间约束（`flask>=3.0,<4.0` 等），没有 lock；Ren 实测线上容器装了 `edge-tts 7.3.1`、`numpy`、`scipy`、`tabulate`，requirements 里没有；反过来 requirements 里的 `bs4` 已无人引用。
- `KirikoBot/Dockerfile:1-12` 装了 Node 22 + pnpm + `@deepseek-ai/dsh@0.2.2-rc.1`；线上镜像 2.84 GB，其中 apt/npm 层 **1.76 GB**、pip 293 MB、代码层 811 KB（Ren）。根分区 40 G 已用 20 G。
- 本地 Python **3.14.10**，镜像/CI 是 **3.11**；同一份代码在两个解释器上跑测试，结果不能直接互推。
- 部署规则已经明确：**禁止 `docker compose up --build`**，因为重建会丢上述依赖。

**影响面**：任何「重建镜像」的动作都会让语音/贴纸相关功能静默失效；镜像体积让构建/传输在 2 核 1.6 G 的机器上很慢；升级依赖不可复现。

**用户可感知的价值**：重建后语音、贴纸、搜索都不掉功能；部署时间从「不敢重建」变成可预期。

**验收标准**
- `requirements.txt` 补齐实际使用依赖（先 `grep -rn "import numpy\|import scipy\|import tabulate\|import edge_tts"` 确认谁在用），删掉无人引用的 `bs4`；加 `requirements.lock`（`pip freeze` 或 `pip-compile`）。
- 镜像 <1 GB：把 DSH/node 拆成独立镜像或按需安装，或至少合并/清理 apt 层；`docker history` 有对比。
- CI 用 3.11 跑全量测试 + `pip check`；本地 3.14 不作为验收环境。

**风险**：DSH 依赖 node/pnpm，粗暴删 apt 层会让「超级大脑」挂；必须先在分支构建并跑一遍 `dsh_agent` 冒烟，再谈上线上。

---

## P2：维护性与资源

### R11 · DB 无 schema_version，迁移失败被静默吞，默认库路径随 CWD 漂

**状态**：待采纳 · **成本**：小

**证据**
- `KirikoBot/robot.db` 的 `PRAGMA user_version` = **0**；全仓 `grep user_version` 0 处。
- `database_manager.py` 有 6 处 `ALTER TABLE ... except sqlite3.OperationalError: pass`（`:166/:228/:321/:342/:404/:433`），迁移失败与「列已存在」无法区分。
- `DatabaseManager.__init__` 默认 `db_file="robot.db"`（`database_manager.py:35`），相对 CWD；`ai_tools.py:264` 的 sticker 路径每次 `DatabaseManager()` 都会新建连接并跑 `_create_table()`；Ren 实测测试会在仓库根生成一个 20 表 0 行的 `robot.db`。

**影响面**：换机/换工作目录后连到空库，表现为「画像/好感度全没了」；schema 漂移没有任何报警。

**用户可感知的价值**：不会因为启动目录不同而「失忆」；升级失败时启动即报错，而不是带着坏 schema 跑。

**验收标准**：设置并校验 `PRAGMA user_version`；迁移只对「列已存在」吞错，其他错误必须抛；DB 路径统一为绝对路径（`Config.DB_FILE`），`DatabaseManager()` 不再在 CWD 造库；新增测试在临时目录启动后断言根目录无 `robot.db`。

**风险**：已有线上库需要一次性 stamp 到当前版本；迁移逻辑改动要在库副本上演练。

---

### R12 · 限流器桶只删空的、从不按时间老化，内存只增

**状态**：待排期 · **成本**：小

**证据**
- `rate_limiter.py:143-148` 的 `_prune` 只删 `not v` 的桶；`_trim` 只对当前查询的 key 做窗口裁剪（`:107-121`），其他用户的桶即使窗口早过了也不删。
- 每 2000 次判定才 prune 一次；桶的 key 是 `(group_id, user_id)`，群多/人多时只增不减。
- 线上 `group_rate_limits` 目前只有 1 行、默认关闭，所以现在还没爆；一旦开限流并长期运行就会累积。

**影响面**：开启限流后进程内存随「历史出现过的用户数」增长，直到重启；1.6 G 机器上属于慢性风险。

**用户可感知的价值**：开限流不会让机器人越跑越胖，重启周期拉长。

**验收标准**：prune 时按「桶最后一次写入时间」淘汰（或给桶数设上限 + LRU）；新增测试：模拟 10,000 个用户各一条后推进时钟，`len(snapshot()["users"])` 有界；`pytest tests/test_rate_limiter.py` 全绿。

**风险**：误删仍在窗口内的桶会让限流短暂失效；用「窗口结束时间 < now」判据，且保留当前 key。

---

### R13 · compose 没有内存上限，swap 已用 620 MB，OOM 会连 QQ 一起带走

**状态**：待排期 · **成本**：小

**证据**
- `docker-compose.yml` 三个服务都没有 `mem_limit` / `deploy.resources.limits`。
- 线上 `docker stats`：kirikobot 131 MB、llbot 117 MB、pmhq 335 MB；主机 `free -m` total 1663 / used 930 / **swap used 620**。
- DSH 一跑就是几百 MB 的 node 进程（Aya）；叠加 R03 的未鉴权大请求，OOM 概率不低。
- OOM killer 在同一个 compose 网络里不会区分「谁该被杀」，pmhq 被杀就是 QQ 掉线。

**影响面**：内存峰值时整栈不稳定；恢复需要重新扫码，用户感知是「机器人突然消失」。

**用户可感知的价值**：DSH 跑重任务时聊天不掉线；出问题只挂一个容器，不是整栈。

**验收标准**：给三个服务设上限（按基线留余量，如 my-robot 512 MB、llbot 512 MB、pmhq 768 MB）+ `restart: unless-stopped`；`docker inspect` 能看到 limit；部署后 24 h `dmesg | grep -i oom` 为空。

**风险**：上限太低会让正常高峰被 OOM；先在线上观察一天 `docker stats` 峰值再定，别拍脑袋。

---

### R14 · `/tmp/dsh_run_debug.log` 无轮转、含任务原文

**状态**：作废（2026-12-18 随 R20 下线：`dsh_client.py` 整文件删除，写日志的代码不存在了） · **成本**：小

**证据**
- `KirikoBot/dsh_client.py:226`：`with open("/tmp/dsh_run_debug.log", "a") as f:`，每次任务追加原文，没有大小上限/轮转。
- 内容包含群友的 prompt / 任务描述（可能含隐私），且容器重启后 `/tmp` 不保留，排障价值有限、磁盘风险实在。

**影响面**：长期运行后 `/tmp` 被写满（容器层），或别人拿到容器就能读到历史任务原文。

**用户可感知的价值**：不会因为日志写满导致容器异常；群聊内容不落一个无保护的明文文件。

**验收标准**：改成 `logger.debug`（走统一日志）或写到有轮转的文件（>10 MB 切分，保留 2 份）；新增测试断言不再无条件 append 固定路径；`/tmp/dsh_run_debug.log` 不再出现。

**风险**：DSH 排障少了一个原始入口；保留 `logger.debug` + 需要时临时开。

---

### R15 · 提醒发送失败仍标记 fired，用户永远收不到

**状态**：待排期 · **成本**：小

**证据**
- `scheduler.py:91-94`：`self.llbot.send_group_msg(...)` / `send_private_msg(...)` 的返回值被丢弃。
- `scheduler.py:114/118`：无论发送是否成功，`_finalize_reminder` 都把 `fired=1`（或改到明天）。
- 表里现有 2 条提醒都是 `fired=1`（`reminders` 只读查询）；没有重试/失败状态字段。
- 典型触发：LLBot 正在重连、QQ 风控、容器重启的那几秒。

**影响面**：用户设的提醒静默消失，且没有任何日志/提示；这是「答应过的事没做到」的直接体验伤害。

**用户可感知的价值**：LLBot 短暂抖动时，提醒会在恢复后补发，而不是永远丢失。

**验收标准**：发送返回 False 时 `fired` 保持 0，按 10s/1min 退避重试，最多 N 次后在日志里明确「提醒 #id 发送失败」；新增测试 monkeypatch `send_*` 返回 False → 行未标记 fired，第二次成功后才标记。

**风险**：如果接口返回 False 但实际已送达，会重复提醒；用「短退避 + 最多 3 次」控制，重复概率远小于丢提醒。

---

### R16 · 死代码/重复实现：weather_service、test.py、三份 `_create_session`、import 即起调度器

**状态**：部分完成（2026-12-19：`tts_service.py` / `tts_engine.py` 随 `#111` 删除、`test.py` 已不在；`weather_service.py`、三份 `_create_session`、import 即起调度器仍在） · **成本**：小

**证据**
- `KirikoBot/weather_service.py` 被 git 跟踪（`git ls-files` 有），但全仓除自身外 0 处引用；`tests/test_feature_removal.py:73` 已确认天气工具移除。
- `KirikoBot/test.py` 是写死 QQ 号的调试脚本（未跟踪）；`tts_engine.py` / `tts_service.py` 也未被跟踪、无任何 import，且 `tts_service.py` 里 `edge_tts` 未导入（线上 2026-11-11 日志里就是 `NameError: name 'edge_tts' is not defined`）。
- `_create_session` 三份、策略不同：`ai_server.py:136`（POST/backoff 1.0）、`balance_service.py:19`（GET/total=2/0.5）、`llbot_client.py:274`（POST+GET/参数化）。
- `main.py:122` 在 import 时 `scheduler.start()`；`tests/conftest.py` 专门警告不能 import main，测试只能靠拆分模块绕开。

**影响面**：读代码要判断哪份是真的；重试策略改一处漏两处；import 副作用让 `main.py` 无法直接单测；`tts_service.py` 的 600 权限还导致过线上 `PermissionError: '/app/tts_service.py'`（2026-11-11 17:47 日志）。

**用户可感知的价值**：语音/天气这些「已经不在菜单里」的残留不再半夜报错；重试行为统一，超时表现一致。

**验收标准**：删除 `weather_service.py`、`test.py`、`tts_engine.py`、`tts_service.py`（或明确接线并把 `edge_tts` 加进 requirements，二选一）；`_create_session` 收敛成一个工厂并保留三处不同策略的参数；`main.py` 的 `scheduler.start()` 移到 `if __name__ == "__main__"` 或显式 `create_app()`；`pytest` 全绿，`grep -rn "weather_service\|tts_service\|tts_engine"` 为空。

**风险**：DSH 或外部脚本可能直接 import 这些模块；删前 `grep` 全仓 + 搜线上 `/root/kirikobot`，并在发布说明里写「已删」。

---

### R17 · 文档漂移：测试数 621/681/694 三个数字，部署步骤与现实相反

**状态**：部分完成（2026-12-19 核对：测试数已统一成「1,000+」；`README.md:212` 仍写 `docker compose up -d --build`、`DEVELOPMENT_GUIDE.md:1504` 仍写 `git pull --ff-only`） · **成本**：小

**证据**
- `README.md:6` 写「20 个工具 · **681** 条测试」，`README.md:196` 又写「tests/ # **621** 条测试」；实际 `python3 -m pytest tests/ -q` = **694**（17:30 基线），Ren 并入部署脚本测试后 **708**。
- `DEVELOPMENT_GUIDE.md:754` 写「执行 `git pull` + 重建容器」；线上无 git（`fatal: not a git repository`），且部署规则明确禁止重建镜像。
- `VERSION` 文件是 `1.0.0`，从 9 月到 11 月没变；面板/`healthz` 都不暴露当前运行版本。
- README 部署章节写 `git clone`，线上实际是 rsync 整目录拷贝。

**影响面**：新同事按文档操作会走错路（git pull / rebuild），对测试规模没有准确预期。

**用户可感知的价值**：文档可信；接手的人不需要先问一遍「到底怎么部署」。

**验收标准**：README 两处测试数统一为当前实际值，并改成「以 `pytest tests/ -q` 输出为准」；DEVELOPMENT_GUIDE 部署章节改指 `scripts/deploy.sh`/`rollback.sh`；`/healthz` 或面板返回 `VERSION` + git sha（可选）。

**风险**：测试数会继续变，写死数字必然再次过期；最好只保留命令，不写死条数。

---

### R18 · eval 结果停在 10-31，之后人格与断句大改；线上群背景开关与 eval 配置不一致

**状态**：暂缓（先做 R09/R16 再测） · **成本**：中

**证据**
- `eval/out/` 最新一份是 `20261031_144143.json`（2026-10-31 14:41）；之后 11-11 改了人格（`c45cc72`），11-12 重构了断句（`850760d`），期间没有新的 eval 结果。
- 10-31 的 `learn_on/learn_off` 备注写「线上配置」，包含 `group_context=True`、`style_rule`、`tight`、`static_exemplars`；但线上 `.env` 只有 43 个键，**没有 `GROUP_CONTEXT_ENABLED`**（默认 0，关闭），`DEEPSEEK_REASONING_EFFORT=low`。
- 早期 `group_ctx` 对比是 22/15/23（`20261031_115122.json`），后期 `tight_nogroup` 49/39 vs `style_tight` 49/31（`20261031_120059.json`）方向并不一致。
- `Config` 注释本身也写「turn it on with GROUP_CONTEXT_ENABLED=1 and re-measure with eval/chat_replay.py before deciding」。

**影响面**：现在讨论「群背景开不开」「人格改得好不好」都没有当前数据支撑；10-31 的胜率不能证明 11-13 的代码。

**用户可感知的价值**：用 200 条真实回合重新测一次，决定群背景开关；避免凭印象改提示词。

**验收标准**：用**只读 DB 副本**跑 `python3 eval/chat_replay.py --db <copy> --n 200 --variants prod_old,<当前配置>`，产出 `eval/out/<新时间戳>.json`；报告写清 ctx/human/persona 胜率与样本量；据此决定 `GROUP_CONTEXT_ENABLED`，并把决定写回本文件。

**风险**：eval 要花 token（200 样本 × 变体 × 裁判），且裁判有噪声；`n=200` 是当前配置能接受的下限，不要用 40 样本下结论。

> 2026-11-14 追加 R19：用户报告的分句回归，不在首轮 ROI 排序内，按 P1 立即插入阶段 5 修复。

---

### R19 · 长回复分句回归：换行断句被 splitter 忽略，25/30 条整段发送

**状态**：已修复（已合入 main：`75a07a5` 断句重构、`e3f38ea` 依赖句回粘、`0e2617d` 列表守卫；回归在 `tests/test_pacing_reply.py`） · **成本**：小

**证据**（线上只读副本，2026-11-14 00:13，`history` 8,231 条 assistant）
- 最近 30 条 `length(content)>50` 的 assistant 回复（id 17043–17167，13:45–23:48）：**30/30 的每一行都不以 `。！？` 结尾**；其中 25 条全文连一个 `。！？` 都没有，5 条只有 1 个且不在行尾。
- 这些回复的行数 2–9，**3–4 行占 22/30**；长度 min 57 / 中位 134 / max 448。
- 把这 30 条原文喂给 main 的 `split_into_pacing_chunks`（detached worktree @ `8aad829`）：**25 条返回 1 段**（整段发送），5 条只拆出 2 段，0 条按行拆成 3 段。
- 近 7 天 `length(content)>50` 的 assistant 回复 472 条，其中 **463 条（98.1%）行尾没有句末标点**，说明不是个别样本。
- 代码路径：`KirikoBot/robot_server.py:183` `split_into_pacing_chunks`；`:210` 只有在「每行都以 `_SENTENCE_END` 或闭引号结尾」时才按行拆；`:214` 否则先把换行归一成空格，再按句末标点扫描。模型改成换行断句后，`:210` 永远不成立，`:214` 后也找不到句末标点，于是 `:216` 附近返回 `[text]`。
- 调用链：`RobotServer.reply_chunked`（`robot_server.py:343`）→ `split_into_pacing_chunks`；DSH 产物发送也走同一函数（`dsh_deliver.py:87`）。

**影响面**
- 所有 >50 字、靠换行分段的回复（技术解释、长建议、情绪回应）都整段发送；QQ 上一屏一大段，用户直接感知为「分句失效」。
- 短回复（≤35 字）、代码块、列表、表格、≥2 URL 仍会走「整段发送」白名单，不受影响。

**用户可感知的价值**
- 恢复 2–3 条自然发送，阅读节奏和「活人感」回来；不用改模型输出，也不用在提示词里硬塞句号。

**验收标准**
- 4 行以上、每行 ≥8 字、行尾不是逗号/分号/冒号/顿号/开括号的回复：合并成 **≤3 段**，拼接后正文不丢（允许换行差异）。
- ≤35 字、代码块、列表、表格、≥2 URL：仍返回 1 条。
- 空行、引号、括号不误伤；行尾闭引号不能丢；一句话不能被拆成两半。
- 单测覆盖以上边界；用这 30 条真实长回复回归：3–4 行且不属于白名单的，段数 ≥2，且拼接无损。
- 部署后即时冒烟正常；线上观察交给用户，段数分布由用户看。

**风险**
- 误拆代码/引用/列表；合并相邻行时丢内容；把一句完整的话拆成两半。
- 缓解：结构化内容白名单、行长 ≥8、行尾软标点不切、拼接校验、逐条单测；>3 段时只合并最短相邻行，不按字符硬切。

**不做**
- 不改模型提示词逼它输出句号；不恢复旧的「按句号切」逻辑；不在发送层做字符数截断。

### R20 · 移除 DSH（超级大脑）桥接：工具 20→17（`#111` 后 19→17），代码深删、数据全留

**状态**：进行中——**前端已合并（`#113` → main，已上线），后端待做**。前端：`14e3ba6`（`dashboard.html` 侧栏 −3、`app.js` −202、`app.css` −38，4 条 `/api/dsh/*` 契约保留为 `panel:false`）。后端（Ren）：`dsh_agent`/`send_file` 工具、`dsh_client.py`/`dsh_deliver.py`、4 条路由、6 个 `DSH_*`、`feature_gate` 两条、`database_manager` 三个方法、8 个 dsh 测试文件 + `test_send_file.py` 15 个函数。 · **成本**：中

**分工**：后端 Ren（Python、路由、工具注册、测试）；前端 Yui（`dashboard.html` 侧栏、`app.js:1783–1979` DSH 段、`app.css:1198–1231`）。两边合到一个 PR 前先各自跑通。

**证据**（main `a364dcd` 只读排查 + 线上只读核对，2026-12-18）
- **线上已休眠**：`tool_usage` 里 `dsh_agent` 共 **54 行**，最后一条 `2026-11-14 19:44:36`，之后一个多月零新行（45 条旧 `status=''` 为 11-08~11-12，9 条 `ok` 为 11-14）；容器内 `docker exec kirikobot ps aux | grep [d]sh` = **0**。移除对用户当下零影响，属清死代码。
- **代码面**：`dsh_client.py` 378 行、`dsh_deliver.py` 151 行整文件；`dsh_plugins.py` 32 行（untracked，已在 `.git/info/exclude`）；`ai_tools.py:1402–1528` `DshAgentTool`；`ai_tools_list.py:238–254` schema + `:316` + `:338`；`main.py` 55 处引用（`:27/:161/:209/:225` 接线、`:731–732` 特判、`:102–122` 启动扫描+sweep、`:1578–1818` 四个 `/api/dsh/*` 路由 241 行）；`config.py:162–172` 6 个 `DSH_*`；`feature_gate.py:43/:77`；前端 `app.js:34/:88` + `:1783–1979`（197 行，到文件尾）、`app.css:1198–1231`（22 条 `.dsh-*`）、`dashboard.html:43`。
- **测试面**：8 个 dsh 文件共 **60 条**（bridge 7 / console 4 / deliver 10 / guardrails 7 / status 2 / task_detail 7 / tool_integration 7 / stage7 16）。
- **send_file 已无产物来源**：`last_artifact:*` 全仓库只有两处写（`dsh_deliver.py:109/111`、`ai_tools.py:1484/1487`）；7 条历史 `send_file` 调用**全部**是 `file_path:"last"`（id 1859–1884，11-08 当晚）。`robot_server.send_file` 的三个调用者全在待删范围内（`dsh_deliver.py:105`、`ai_tools.py:1479`、`ai_tools.py:1580`）。
- **新 provider 不会补上**：迁移后 `enabled_tools=[]`，内置 11 个工具全关（Aya 实测 `resolve_active_tools` → `set()`），没有文件写工具，`last_artifact:*` 不会再有生产者。

**影响面**
- 工具 **19 → 17**（`#111` 删语音后由 20 降到 19）：`dsh_agent`、`send_file` 一起下线。提示词 `prompt_builder.py:132–133` 必须**重写**而非只删——现有句子是「平时复杂任务一律调用 dsh_agent，绝不推脱」，删了工具还留着这句，模型会去调一个不存在的工具。
- **DB 全留、只停写**：`tool_usage` 表与 6 个列（`duration_ms/status/session_key/session_recovered/queue_wait_ms/error`）保留，54 行历史保留（只从 UI 消失，行还在）；`app_state` 的 `dsh_session:*`×7、`dsh_delivered:*`×2 保留给回滚；`database_manager.py:339–344` 的 ALTER 块**不动**，只删 `start_dsh_task`/`finish_dsh_task`/`mark_stale_dsh_tasks_interrupted` 三个方法。
- **回滚**：纯代码 revert + 部署快照，DB 零改动；恢复代码后 `/api/dsh/tasks` 立刻又能读到那 54 行。
- **线上遗留**：deploy.sh 不删远端文件，`/root/kirikobot/KirikoBot/` 会留下 `dsh_client.py`(16,475 B)、`dsh_deliver.py`(5,831 B)、`dsh_plugins.py`(1,186 B)，容器里 `/usr/bin/dsh` 也还在。本轮不清理（禁止 rebuild），另记一笔等镜像重建时一起清。

**验收标准（移除 PR 的 checklist，Aya 逐条对）**
0. **两栏拆分（12-18 前后端边界）**：
   - **Ren（后端）**：删 `dsh_client.py`/`dsh_deliver.py`、`DshAgentTool`/`SendFileTool`、工具注册与 `ROUTES`/`SELF_CONTAINED_TOOLS`、4 个 `/api/dsh/*` 路由、6 个 `DSH_*`、`feature_gate` 两条、`database_manager` 三个方法、8 个 dsh 测试 + `test_send_file.py` 15 个函数、新增 `test_dsh_removed.py`。不碰 `templates/` 与 `static/`。
   - **Yui（前端）**：删 `dashboard.html:43` 侧栏、`app.js:34/:88` 与 `:1783–1979` 尾段、`app.css:1198–1231`；反转 `test_frontend_removed.py` 的断言。不碰后端 Python。
   - 两边只在契约上碰一次：`GET /api/dsh/status`、`GET /api/dsh/tasks`、`GET /api/dsh/plugins`、`POST /api/dsh/execute` 这 4 条没了，写进 `docs/dashboard-api-contract.md` 的「已移除」。
1. **断链**：`python -c "import dsh_client"` → ImportError；`dsh_agent`/`send_file` 不在 `AiTools().ai_tools()` 名称里、不在 `main.ROUTES`、不在 `SELF_CONTAINED_TOOLS`、不在 `FEATURE_KEYS`/`TOOL_FEATURE`；`/api/dsh/status|tasks|plugins|execute` 全部 404；`app.js` 里没有 `dshHTML`/`DshTaskFilters`。
2. **孤儿代码（Aya 的深删口径）**：`robot_server.py` 的 `_allowed_source_roots`(56)、`_within`(65)、`_safe_display_name`(72)、`send_file`(422) 一并删；**保留** `is_sensitive_file`(42)（`main.py:1574` 的 `/download` 还在用，注释改成不再与 send_file 共用）、`SHARED_FILES_DIR`、`public_base_url`(281)（`ai_tools.py:818` 的 `MusicTool._public_download_url` 在用）；`ai_tools.py:1451–1492` 的 `dsh_delivered`/`last_artifact` 分支随类删除；`MusicTool._public_download_url`/`_is_public_base`（`ai_tools.py:787/808/826`）**保留**，`test_music_tool.py` 覆盖着。
3. **测试**：dsh 8 个文件整体删（−60）；`tests/test_send_file.py` 只删 15 个与 `send_file`/DSH 绑定的函数（`TestRobotServerSendFile` 5、`TestSendFileToolWorkflow` 4、`TestDshAgentFileAutoSend` 1、`TestSendFileSecurity` 5），**保留** `test_is_sensitive_file` 和 `TestDownloadEndpoint`（3 个函数）——它们覆盖仍在用的 `is_sensitive_file` 与 `/download`；`test_frontend_removed.py:26–31` 反转成「html/js 里不再出现超级大脑」。
4. **覆盖率不许开倒车**：`python -m pytest tests/ -q -p no:cacheprovider --cov=KirikoBot --cov-fail-under=65` 必须过。掉了就说明有测试覆盖过却没删的代码（孤儿），去删代码，**不许调门线**。
5. **守护测试**：新增 `tests/test_dsh_removed.py`，照 `tests/test_feature_removal.py` / `tests/test_learning_removed.py` 的写法，钉住「模块不存在 / 不在工具清单 / 不在 ROUTES / 不在功能开关 / 路由 404 / 提示词里没有」。
6. **运行时**：全量绿；本地起服务面板没有「超级大脑」入口；部署后 healthz=ok、三容器 healthy、日志无 traceback、无 `ImportError: dsh_client`。

**风险**
- 与 Antigravity 迁移同时改 `main.py`/`ai_tools_list.py` 必冲突 → 顺序钉死，迁移合并部署后再开。
- `send_file` 下线后用户再要「把谱子发我」没有出口，提示词要明确改成「做不到就说清楚」，别留个只会道歉的壳；将来真需要发文件再按新需求加回来。
- 图片类产物此前走 `reply_image` 气泡（`robot_server.py:470`），一并消失；表情包/贴纸不受影响（走 `STICKER_DIR`）。
- 删 60+15 条测试后覆盖率可能掉门线 → 按第 4 条查孤儿，不放宽 CI。

**不做**
- 不删 `tool_usage` 表/列/历史行，不删 `app_state` 的 dsh 键（回滚要用）。
- 不改 `--cov-fail-under`。
- 本轮不动 Dockerfile 里的 node/dsh（`Dockerfile:3–10/20–22`，禁止 rebuild），也不手删线上遗留文件。

### R21 · 语音/成本下线后的提示词清理（§A/§C 已完成；§B 搜索保留，已取消）

**状态**：§A 已完成（`#111` `3ada552`，已上线）；§C 已完成（随 `#111`）；§B **已取消**（2026-12-19 决定：网页搜索保留，走 DeepSeek）。**本条不再派活。** · **成本**：0（未改代码）

**背景**：原清单按「语音、联网搜索、成本一起下线」写，12-19 核对后只有语音与成本成立，搜索保留。下面是完成记录 + 取消原因；位置信息只作条件参考。

**A. 语音（send_voice）——已完成（`#111` 已删并上线）**

- `prompt_builder.py` 的【有时候你会直接说话】整节（原 `:198-205`）**已删除**；`grep -n "send_voice" KirikoBot/prompt_builder.py` = 0，`tts_service.py` / `tts_engine.py` / `tests/test_voice.py` 在 main 上已不存在。
- 连带清理也已上线：`feature_gate` 的 `voice` 开关与映射、`config.VOICE_*`、`ai_tools.VoiceTool`、`main.ROUTES` / `SELF_CONTAINED_TOOLS` 的 `send_voice` 均无残留（`grep -n "VOICE\|send_voice"` 在 `prompt_builder.py` / `feature_gate.py` / `config.py` / `main.py` / `ai_tools.py` 全为 0）。
- 唯一保留：`llbot_client.py:210-212` 的 `MessageBuilder.record`（OneBot `record` 音频）——音乐点歌在用（`ai_tools.py:776`），不是 AI 语音工具，**别当残留删**。
- persona 生活行（`prompt_builder.py:51/66/129` 打电话、洗澡唱歌、语气词「哼」）不是能力声明，保留。

**B. 联网搜索（web_search）——已取消：搜索保留，走 DeepSeek**

- 12-19 决定：网页搜索仍由 DeepSeek 承担；`web_search` 在册（`AiTools().ai_tools()` **19** 个工具，`ai_tools_list.py:33` + 装配 `:264/:285`），线上用过 367 次。原清单里「删工具 / 改写 persona」**不要执行**。
- 原定位是准的，留作条件参考：`prompt_builder.py:146`「可以顺手查一下再回」、`:617`「功能类工具（搜索/塔罗/点歌这些）」——**现在都与工具在册一致，是正确表述**。
- 反向提醒（Ren 指出）：把「搜索」从「功能类工具」括号里摘掉，等于告诉模型「搜索不算功能类工具」，同时又给它 search schema，自相矛盾，比不改更糟。
- **若将来真决定下线搜索**，才执行：改 `:146`（「不知道就说不知道，别说自己刚查过」）、`:617` 去「搜索」、`:247` 可改可不改；同步 `ai_tools_list.py:32-46/300/322`、`ai_tools.py:180-241`、`web_search.py`、`main.py:67/140-141/199/219`、`feature_gate.py` 两项，并新增 `tests/test_voice_search_removed.py` 守护。

**C. 成本计算——已完成（随 `#111`）**

- `AI_PRICE_*`、`estimate_cost_usd` 已从 `config.py` / `database_manager.py` 删除；`app.js:1625` 留了 `cost_usd` 可能缺字段的兼容注释；persona 本来零承诺（`prompt_builder.py:71` 是生活细节，保留）。
- `check_balance`（余额查询）**没删**，已按 12-18 决定改成能力开关保留；别把它当成本功能一起删。

**影响面**：无待执行项。本条现在的价值是记录「哪些做过、哪些不要做」，以及下面的教训。

**教训（比清单本身值钱）**

- 凡以「某功能已砍」为前提的清单，落笔前必须在 `origin/main` 上验：`grep` 工具注册表 + `python3 -c "from ai_tools_list import AiTools; print(len(AiTools().ai_tools()))"`，不能拿几轮前的对话或记忆当事实。
- 本轮行号对、前提错：R21 因此重写；`#111` 的语音/成本部分恰好做对了，但搜索那半若执行会删掉在用功能（Ren 拦下）。

---

### R22 · 面板 `innerHTML` 转义纪律没有自动化守护（既有缺口，不阻塞合并）

**状态**：待采纳 · **成本**：小

**证据**

- **2026-12-18（`#113` 前）**：`grep -rn "innerHTML\|textContent" tests/` 全仓只命中 1 行 `tests/test_dsh_task_detail.py:101`，属于 `TestDshDetailFrontendSafety`（2 条，`:99`/`:105`，直接读 `app.js` 断言前端写法）。
- 它随 R20 前端一起删（Yui `14e3ba6`）→ **2026-12-19 main `c291d1b` 上 `grep -rn "innerHTML\|textContent" tests/` = 0**：没有任何测试再碰 `innerHTML` / `textContent`。
- 但渲染面还在：`static/js/app.js` 有 **52 处 `innerHTML`**（2026-12-19），其中整页渲染 15 处 `mc.innerHTML = await xxxHTML()`，动态拼接还有日志、设置页、发言回看等；`esc()` 定义在 `:98`，全文件 74 次调用。`templates/` 里 0 处 `innerHTML`，所以范围就是 `app.js` 一个文件。
- 结论：**纪律靠人自觉，不靠测试锁**。这次不是回归，是把弱点从「有一处覆盖」变成「零覆盖」。

**影响面**：后端返回的群名、昵称、聊天内容、LLBot 报错、牌名等一旦进 `innerHTML` 没走 `esc()`，就是面板 XSS。面板能删群、往所有群推消息、驱动 QQ 号（R02 的权限面），一次注入等于管理员会话被借用。DSH 页面字段最多（任务参数/结果），它删掉反而少一块高危面，但**其它页面从此没人看**。

**建议做法**（通用，不盯单个页面）

- 新增 `tests/test_dashboard_escaping.py`：
  1. 读 `KirikoBot/static/js/app.js`；
  2. 正则扫所有 `\.innerHTML\s*=\s*` 赋值，取右侧表达式（模板字面量 / 字符串拼接 / 标识符）；
  3. 对模板字面量里每个 `${...}`、拼接里每个 `+ x +`：若 x 是后端字段（字段名以 `docs/dashboard-api-contract.md` 为准），断言整段被 `esc(` 包住；数字/常量/静态 HTML 走白名单。
- 附一条「`textContent` 路径不许退化」：把 `v.textContent = value` 这类断言搬进新文件，别随 DSH 一起消失。
- 先跑一次生成 allowlist（记录当前不合规处），之后每清一处收紧一次，别一轮改 54 处。
- **allowlist 必须有退出条件，不能变成永久豁免**：每条附一句「为什么安全」（如 `innerHTML=''` 是清空、纯静态常量、非后端字段），并在测试文件里写死 `ALLOWLIST_MAX = N`；断言每条 reason 非空且 `len(allowlist) <= ALLOWLIST_MAX`。**只许减不许增**——要新增一条，就得同时调低上限，等于逼改的人当场解释清楚或者去修代码。

**验收标准**

- 新测试本地跑：allowlist 之外 0 处；CI `pytest` 全绿。
- 反向验证：临时在 `app.js` 插 `mc.innerHTML = d.user_name;` → 测试红；改成 `${esc(d.user_name)}` → 绿。
- `grep -rn "innerHTML\|textContent" tests/` 不再只有 `test_dsh_task_detail.py` 一处。

**风险**

- 纯文本扫描会误报：静态 HTML 里的 `${}` 是常量、`innerHTML=''` 是清空、多行模板拼接难解析。判定只认「后端字段名 + 未 esc」两类信号，别做成「所有 `${}` 必须 esc()」，否则没人愿意维护。
- `esc()` 不是完整 HTML 净化（属性里的 `javascript:` 之类不管），这条只守「文本进 HTML」；别把这条测试当安全证明。

### R23 · Go 重写主逻辑评估：先砍 DSH，再谈 Go

**状态**：评估完成 · **结论**：暂缓重写；先做 R20 + 依赖瘦身，拿到 ~500MB 基线后再用 R23.4 的回放 harness 决策 · **成本**：大（若做，估 8–12 人周 + 影子期）

**一句话**：2.84GB 里 1.76GB 是 DSH，砍掉后镜像约 500MB，Go 只剩约 460MB 边际；并发实测 3 个月峰值 6 个在飞（线程池 12），没有排队证据；重写真正贵的是 13.8k 行测试背后用线上事故换来的规则。

#### R23.1 收益边界：别把 DSH 的账算给 Go

| 步骤 | 镜像 | 依据 |
|---|---|---|
| 现状 | 2.84GB | 线上实测 |
| 砍 DSH（apt+Node+pnpm+`@deepseek-ai/dsh` 单层 1.76GB） | ~1.08GB | 2.84 − 1.76 |
| 去 pip 层（293MB）+ Python 运行时（130MB）+ 为 lxml 装的编译链/系统库 | ~500MB | Chief 口径 |
| Go（distroless/scratch + 静态二进制，估 30–50MB） | ~40–50MB | 估算，需实测 |
| **Go 边际** | **~450–460MB** | 只在砍完 DSH 之后才成立 |

- 内存：机器人容器 130.3MB（QQ 147.9MB、llbot 12.4MB 不计）。Go 版同负载估 **50–80MB**（net/http + database/sql + 一个 sqlite 驱动；pure-Go sqlite 会让二进制约 +10–15MB），**省 50–80MB**。相对 1.6GB 主机、已用 930MB / swap 620MB，这是缓解不是翻盘；OOM 先按 R13 设上限更便宜。
- 不进镜像账的：`stickers` 1.5GB、`backups` 435MB 是卷不是层，别拿来凑「瘦身」。
- 结论：砍 DSH 是**运维和用户都能感知**的收益（2.84→1.08GB，零代码重写）；Go 是在这之上再省 460MB 镜像 + 60MB 内存，属锦上添花。

#### R23.2 并发：实测没有瓶颈

数据：只读库 `ai_calls` 22,677 条（2026-09-11 → 2026-12-18 22:45），成功 22,624，失败 53（**0.23%**）。

- 延迟：p50 **1,121ms**、p90 2,396、p95 **3,042**、p99 4,597、max 48,112（视觉单次异常）；`chat` 8,758 条 p50 **1,432** / p95 3,353；`vision` 5,254 条 p50 1,104。
- 真实并发（按 `timestamp` + `latency_ms` 算区间重叠）：**峰值 6 个同时在飞**，只出现 1 次（2026-10-27 10:24:18）；**79.2% 的调用开始时 0 个在飞**，18.8% 时 1 个，≥3 个共 431 次（1.9%）。
- 线程：`main.py:192` `ThreadPoolExecutor(max_workers=12)`；`docker-compose.yml:59` waitress `--threads=16`；摄取峰值 **38 条消息/分钟**（`group_messages` 按分钟分桶）。
- 失败构成：ConnectionError 47、503×3、ReadTimeout 1、522×1、ChunkedEncodingError 1，**0 次 429**。全是上游抖动，不是本地排队或线程耗尽。
- 结论：**Go 不解决并发**。省下的是每请求毫秒级 CPU，藏在 1.1–1.5s 的上游延迟里；线程换 goroutine 不会让任何一条回复变快。真正的上限是上游（DeepSeek 延迟 / Gemini 5 rpm），换语言不动它。
- 反证条件：出现「同秒 >12 个在飞」「429/超时随流量线性上升」「日志显示 submit 后等线程」，才说明本地是瓶颈。目前 3 个月 0 条。
- 附带：主链路 Gemini 免费档本身是 **5 次/分钟**（`gemini_provider.py:1-10`）；若改走可选的 `AI_PROVIDER=antigravity`，并发上限**设计上就是 1**（`antigravity_provider.py:50` 模块锁 + 每次起 localharness 子进程 RSS 150MB+）。Go 对这两条都帮不上。

#### R23.3 重写成本的大头：测试背后的踩坑规则

- 规模：后端 **2026-12-18 基线** 14,652 行 / 30 模块 / 93 个 DB 方法；`#111` 后工具 **19 个**（`AiTools().ai_tools()` 实测）。测试：**2026-12-18 基线** 13,833 行 / 2,069 assert / 1,197 collected（60 文件）；**2026-12-19 main `c291d1b`** 14,894 行 / 2,225 assert / **1,272** collected（61 文件）。测试行数约为代码的 **1.02 倍**。
- **55/61 个测试文件直接 `import` 应用模块**（2026-12-19 main；只有 6 个是纯 HTTP/契约），Go 版不能复用，只能按规则重写。

| 规则 | 载体（文件:条数） | 怎么来的（为什么不能丢） |
|---|---|---|
| 断句 / 分句节奏 | `test_pacing_reply.py` 29 + `test_chat_style_and_history.py` 22 | R19：25/30 条长回复整段发出；模型改换行后旧 splitter 规则全部失效 |
| persona 防泄露 | `test_persona_integrity.py` 44 | 被连问三次后真的把整段人设贴出去；40 字窗口 + 标题白名单是后补的 |
| 人格分层 / 傲娇 / 问句禁令 / 渐进敷衍 | `test_progressive_temper.py` 59 | 线上反馈「太凶 / 太爱反问」，反复改写；测试用章节标题当边界 |
| 好感度事件制 | `test_affection_events.py` 42 + `test_stage6_profile_affection.py` 9 | 旧积分制工具调用无上限、判官 ±2 无总量，最后改事件制 |
| 频率限制 | `test_rate_limiter.py` 24 | 滑动窗口、双模式组合、可注入时钟 |
| 引用 / 换人 | `test_quote_and_context.py` 72 + `test_reply_context.py` 25 | LLBot 只发 `{"id"}`，引用感知曾完全没生效；B 引用 A 的消息被当成 A |
| 历史完整性 | `test_history_integrity.py` 19 | 596 条空 assistant（自回工具不落历史），下一轮接不上 |
| 功能下线不许长回来 | `test_feature_removal.py` 38 + `test_learning_removed.py` 9 | 删实现留清单 = 模型调不存在的工具 |
| 记忆分层 / 摘要注入 | `test_memory_service.py` 41 + `test_memory_extraction.py` 34 + `test_memory_prompt.py` 6 + `test_memory_schema.py` 10 + `test_memory_eval.py` 23 + `test_memory_probe.py` 17 + `test_main_memory.py` 7 | `profile_memories` 长期 0 条（只在画像时提取）；摘要注入要防指令 |
| 上游怪异行为 | `test_llbot_response.py` 2 + `test_music_tool.py` 11 | OneBot 失败也回 HTTP 200；卡片签名失败仍写成功日志 |
| 能力层 / 降级 | `test_ai_capabilities.py` 19 + `test_ai_server.py` 35 + `test_antigravity_provider.py` 37 | 开关开了但没装 SDK，业务层拿到错参数 |
| 计费口径 | `test_ai_metrics.py` 21 | 峰谷价按 UTC 判，`timestamp` 是本地时间 |
| 日常规则 / 配额 | `test_tarot_daily_limit.py` 16 + `test_group_tools.py` 42 | 一人一天一张牌，重抽就失去意义 |
| 安全 | `test_security.py` 11 + `test_webhook_limit.py` 4 + `test_dashboard_auth.py` 4 | 密码进 docker logs、未鉴权大包 OOM、XSS 转义 |
| 部署约束 | `test_deploy_scripts.py` 19 | 不许 `--delete`、不许 rebuild、先快照 |
| API 契约 | `test_dashboard_api_contract.py` 5 + `test_profiles_api.py` 7 | 字段改名只靠人眼审查 |
| 文档可执行 | `test_ai_provider_docs.py` 5 | `created_at` 实际叫 `timestamp`，三轮人眼才发现 |
| 工具调度兜底 | `test_tool_dispatch_fallback.py` 3 | `ROUTES.get` 取不到就 `continue`，整轮沉默 |

- 估算：这不是 14.6k 行翻译，是「读懂 13.8k 行测试 + 注释里的几十次线上事故，再在 Go 里重建行为」。1 个熟 Go 的人：功能对等 **5–8 周**，测试/影子/切流 **+3–4 周**，合计 **8–12 人周**。风险不在写代码，在**没人记得那条规则为什么存在**。

#### R23.4 迁移策略：影子运行可行，但先回放、后镜像

- 阻塞点：LLBot 只配一个 webhook（`llbot_config/config_1954283072.json:67` → `http://kirikobot:5000`）。影子要前置 relay（nginx 或 Go 小代理）fanout；改 webhook 要动 llbot 配置并重启（掉线风险，放低峰）。
- 影子必须全局 DRY_RUN：出站全 stub（文字/图片/文件/语音/撤回）、DB 写走快照副本、scheduler 不启动、塔罗日限不消耗、affection/judge 不落库、记忆摘要不生成。否则双跑 = 双回复 / 双好感 / 双提醒。
- 比对分四层：① 工具名 + 参数（归一化后精确比）② 发送条数 / 分段（splitter 是纯函数）③ 落库行 / 字段 / 增量 ④ 文本抽 100 条做 LLM judge + 人工抽检。延迟和 token 只记录不判定。
- 样本量：近 30 天 1,239 轮（中位 37/天、峰值 104/天），工具轮只占 **4%**（50/1239）。要证「行为差异 ≤1% 且 0 次」、95% 置信，n≈300（rule of three）；要覆盖场景建议 **≥800 轮**：500 轮自然分层（群/私聊/引用/图片/空消息/连续追问）+ 200 轮强制工具（19 个各 ≥10）+ 100 轮长回复（>50 字，专测 splitter）。
- 成本：按 chat 均值 6,957 prompt / 140 completion token，**1,000 轮 ≈ $0.53**（off-peak 默认价），裁判 <$10。钱不是问题，搭 harness 才是。
- 时长：离线回放 1–2 天先跑通；自然流量 500 轮 ≈ **13 天**（37/天），再镜像 7 天。切流按 `group_id` 白名单先切 1 个测试群，回滚 = 改 relay 路由（30 秒），不动 LLBot。
- 验收门槛：800 轮 0 条工具/分段/落库差异；文本 judge 非劣效（Go 不低于 Python −5%）；影子期 prod 无新增 5xx/OOM；回滚演练 1 次成功。

#### R23.5 Go 真正能治的病（工程账，别混进镜像/内存表）

- 依赖漂移：requirements 没锁；线上实测多装 `lxml 5.4.0 / numpy 2.4.6 / scipy 1.17.1`，都不在 requirements；`lxml` 在 requirements 里但**全仓没有任何 import**（只出现在 `requirements.txt:6`）——今天 3.15 没 wheel 卡住的就是它。Go：`go.sum` 锁死、静态二进制、交叉编译。
- Python 版本三地不一致：本地 **3.15.2**、镜像 **3.11.18**、文档写 3.11（R10）。
- 镜像里为 lxml 装了 `gcc / libxml2-dev / libxslt-dev`（`Dockerfile:3-10`），可随 lxml 一起走；Go 版 distroless 不带编译链。
- 部署：现在 rsync `.py` + 禁 rebuild；Go 是编译一次扔一个二进制，回滚 = 换二进制，无 pip/venv。
- **但这些大半也能在 Python 侧治**：删无用依赖与 tts 死代码（R16）、锁 requirements、多阶段镜像、DSH 拆层。做完之后，Go 的工程收益只剩「单二进制 / 构建确定性 / 冷启动」，值不值看团队 Go 熟练度。
- 反方向成本：主链路现在走 **Gemini 的 OpenAI 兼容 HTTP**（`gemini_provider.py`，`requests` 直连，无 SDK），Go 可以直接实现，不再是阻塞项；只有可选的 `AI_PROVIDER=antigravity` 仍是 Python-only SDK（`antigravity_provider.py:1-40`，每次起 localharness 子进程 RSS 150MB+）。若要把 antigravity 留作回滚路径，Go 版要么带 Python sidecar（单二进制/内存收益一起没），要么放弃该路径。**先定 provider 路线，再定 Go。**

#### R23.6 建议（ROI 顺序）

1. 先做 R20（砍 DSH）+ 依赖瘦身：镜像 2.84GB → ~500MB，不动一行业务逻辑。
2. 并发不动：数据不支持「重写能提速」。
3. 想要单二进制/构建确定性：先让 Go 吃边缘层（webhook relay、健康检查、部署脚本），主逻辑后置；或先搭 800 轮回放 harness，用差异数据决定。
4. 真要重写：先写行为契约（工具/分段/落库/文案），测试从契约生成，不从 Python 单测翻译；否则会把踩过的坑再踩一遍。

**风险**：把 R20 的收益误记成 Go；用 2.84GB 做基线谈边际；忽略 Antigravity 的 Python 依赖；影子双写污染好感度/提醒。

---

### R24 · 摘要重试是常态路径：95% 的摘要事件发两次模型调用

**状态**：已修一半（#131：关思考改成配置驱动 + 重试记 `summary_retry`）；剩余两项暂缓，等线上 `summary_retry` 实际比例 · **成本**：小

> 编号 R21–R23 已由 `#122`（已合并）占用，本条顺延。

**证据**（本地 `robot.db` 只读副本，`ai_calls` 22,677 条，2026-09-11 → 12-18）
- 按 15 秒聚类 1,095 条 `source='summary'` 调用：**1 次 = 21 组、2 次 = 526 组（95%）、3 次 = 6 组、4 次 = 1 组**。
- 每组两条的形态：间隔 2–3 秒，各 `completion_tokens` 550–620、`reasoning_tokens=0`——**两条都是有内容的成功摘要**，不是「失败后重试」。
- 代码路径：`main.py:841` `_schedule_memory_summary`（一轮只挂一次）→ `memory_service.py:489 maybe_summarize` → `:504 _maybe_summarize_locked` → `:528 generate_summary`。后者最多调三次 `_summarize_once`（`:214`，`quick_chat(..., source="summary")` `:222-229`）：空响应重试 `:243-249`、缺关键词重试 `:255-262`。
- 为什么几乎必然触发：`_missing_requirements`（`:192-211`）一次查五类（日期 / 约定 / 未完成话题 / 人名 / 专有名词），24 条消息压进 500 字，五类**几乎必然**掉一类 → 第一次的输出被丢弃重写。
- 上线后（`AI_BASE_URL` 指网关）形态变坏：23 次 `summary` 里 **14 次（61%）`completion=800 且 `reasoning=800`**，即思考烧光 `max_tokens`、content 为空、再重试再空，那一轮摘要直接丢失而 `success=1`；部署前 1,101 次同口径 **0 次**、最大 `reasoning_tokens=0`。

**影响面**
- 摘要成本一直按「一次」估算，实际是两次：AI 时间 ×2、输出 token ×2；`ai_calls` 里也无法区分「一次摘要事件发两次」和「真的生成了两次摘要」。
- 与 #131 的关系：`AI_REASONING_OFF_VALUE=none` 之后每次调用更快且不再吐空，但**两次调用这个基数还在**。

**已做 / 待做**
- 已做（#131）：`_summarize_once` 增加 `source` 参数，两处重试记 `source="summary_retry"`；`OPENAI_COMPAT` 的关思考值改为 `AI_REASONING_OFF_VALUE` 配置驱动。
- 待做（各自单独上，别和修复叠一次）：① `MEMORY_SUMMARY_MAX_CHARS` 500 → 700（纯配置，代价是每条摘要多 ~200 输出 token）；② 重试条件收窄成「日期 / 人名 / 未完成话题」，普通专有名词不触发（会改摘要内容质量，要真实样本对比）。

**验收标准**
- 部署 `AI_REASONING_OFF_VALUE=none` 后观察一天：`summary` 不再出现 `completion_tokens = max_tokens 且 reasoning_tokens 高`。
- 量 `select source, count(*) from ai_calls where source like 'summary%'`：`summary_retry / summary` 的比例；若仍 >30%，再上一个待做项，且单独测量前后差异。
- 摘要在同一 chunk 上仍能覆盖关键信息（人工抽样 20 条，对比 R19 的样本集）。

**风险**
- 500 → 700 字：每条摘要输出 token 增加，长期记忆注入的 token 也变大（`load_context` 每次带摘要）。
- 收窄重试条件：丢失细节，摘要质量下降，需要真实样本对比，不能凭感觉改。

**不做**
- 不把两次调用合并成一次（第一次的输出本来就会被覆盖，要砍的是「为什么掉内容」，不是重试本身）。
- 不改 `MEMORY_RAW_MESSAGES=24` 的触发阈值。

## 1. 决策记录（采纳 / 否决 / 暂缓）

| 决定 | 结论 | 原因 |
|---|---|---|
| rsync 加 `--delete` 部署 | **否决** | 会删除线上 `robot.db*`、`backups/`、`stickers/`、`shared_files/`，一次误操作不可逆 |
| 常规部署执行 `docker compose up -d --build` | **否决** | requirements 缺 edge-tts/numpy/scipy/tabulate，重建即丢依赖；只允许 `restart my-robot` |
| 直接把 `GROUP_CONTEXT_ENABLED` 改成 1 | **暂缓** | eval 结果停在 10-31，之后的提示词已改；先按 R18 重测再决定 |
| 删掉「超级大脑」页/3085 映射就完事 | **否决** | 当时管理员需要 DSH 控制台，按 R08 修数据链路而不是下线（**2026-12-18 由 R20 反转**：DSH 整体下线，页面与路由一并移除） |
| 把自学习笔记加回来 | **已否决** | 10-31 两次 learn_off 都优于 learn_on（66/44、66/55），且 `tests/test_learning_removed.py` 锁住「不再存在」 |
| 清空/重建 stickers 库 | **否决** | 4,074 张、1.5 GB，是产品资产；只做去重/分类，不重建 |
| 用本地 `robot.db` 覆盖线上库 | **否决** | 本地是 10-18 的 21.9 MB，线上是 11-13 的 32.8 MB；只能单向从线上只读导出副本 |
| 阶段 2 首批 R01/R02/R03 | **采纳** | 三个独立小 PR、都能单测、不互相依赖；R04 动挂载，单独一批 |
| R19 分句回归修在 splitter，而不是要求模型改回句号 | **已采纳** | 模型改用换行断句是自然演化；让模型回退会牺牲排版，且在提示词里加硬规则会继续漂。改 splitter 的边界判定更稳、可单测 |
| DSH 超级大脑整体下线（R20），工具 20→17（`#111` 后） | **已采纳** | 线上已休眠（最后任务 11-14，之后无新行）；迁移后新 provider 无文件写工具，`last_artifact:*` 无生产者，`send_file` 只剩道歉；DB 表/列/54 行历史与 `app_state` 键全留，只回滚代码 |
| 移除 DSH 时把 `tool_usage` 的 6 个可观测列一起删掉 | **否决** | SQLite 删列要重建表，风险大于收益；列有默认值，留着的成本是 0，回滚还要用 |
| 现在就 Go 重写主逻辑 | **暂缓** | 2.84GB 里 1.76GB 是 DSH，砍完 Go 边际只有 ~460MB 镜像 / 50–80MB 内存；并发实测峰值 6 个在飞（线程池 12），无排队证据；13.8k 行测试、53/59 文件直连内部 API，重写等于把线上事故规则重踩一遍。先做 R20 + 依赖瘦身，再用 ≥800 轮回放决定 |

## 1.1 已移除 / 待清理（对账用，不排期）

| 对象 | 现状 | 来源 | 口径 |
|---|---|---|---|
| `tests/test_dsh_task_detail.py` | 7 → 5 条（−2） | `14e3ba6` | 少的 2 条是 `TestDshDetailFrontendSafety` 的前端安全断言，**测的对象（`v.textContent = value` / `row.dataset.taskId` / `box.addEventListener('click'`）随 R20 前端删除，不是覆盖率下降**。接口测试 5 条原样保留。以后有人拿测试条数变少说事，以此为准。 |
| 面板 DSH 前端 | 已移除 | `14e3ba6`（`feat/dashboard-dsh-removal-r20`） | `dashboard.html` 侧栏 −3、`app.js` −202（`dshHTML`/`loadDshTasks`/`renderDshTasks`/`bindDSH`/`DshTaskFilters`/`dshFmtMs`/路由 case/PAGE_META）、`app.css` −38；4 条 `/api/dsh/*` 契约保留为 `panel:false`，等后端删路由。 |
| R20 后端与线上遗留 | 待清理 | 本文件 R20 | `dsh_client.py` / `dsh_deliver.py` / `dsh_plugins.py`、容器内 `/usr/bin/dsh`、`/root/kirikobot/KirikoBot/` 下同名三文件（deploy.sh 不删远端）。归 R20 后端 PR，不在本条排期。 |

## 2. 证据采集（可复现）

```bash
# 测试基线（本地）
cd /home/bosak/Documents/Projects/KirikoBot-LLBot
python3 -m pytest tests/ -q -p no:cacheprovider        # 694 passed in 1.24s（17:30）
                                                        # 708 passed in 1.24s（Ren 并入部署脚本测试后）

# 线上容器 / 主机（只读）
ssh -F ~/.ssh/config -i ~/.ssh/Fedora.pem root@47.108.183.60 \
  'docker ps --format "{{.Names}}\t{{.Status}}"; free -m; docker stats --no-stream'
# → 3 容器 Up/healthy；total 1663 / used 930 / swap used 620

# 线上库（只读，mode=ro；不写、不搬、不删）
ssh ... 'python3 - <<"PY"
import sqlite3
con=sqlite3.connect("file:/root/kirikobot/KirikoBot/robot.db?mode=ro",uri=True)
c=con.cursor()
print(c.execute("select count(*) from group_messages").fetchone())   # 132579
print(c.execute("select count(*) from history where role=\"assistant\" and content=\"\" and tool_calls<>\"\"").fetchone())  # 596
print(c.execute("select tool_name,count(*),sum(result=\"\") from tool_usage group by 1 order by 2 desc limit 8").fetchall())
# → sticker 560/560、web_search 337/337、tarot 222/222 的 result 全空
PY'

# 线上日志（48h，只读）
ssh ... 'docker logs --since 48h kirikobot 2>&1' > /tmp/kb-logs.txt
# → 3574 行；2307 group + 124 private 消息；149 轮对话；4 条 main ERROR（语音）、3 条 tts ERROR
# → 2026-11-11 17:47 PermissionError: '/app/tts_service.py'
# → 2026-11-11 17:49 NameError: name 'voice_choice' is not defined
# → 2026-11-11 17:48 dashboard_auth 把 12 位面板口令原文打进 INFO 日志（此处不复制）

# 线上不是 git 仓库
ssh ... 'git -C /root/kirikobot rev-parse --is-inside-work-tree'   # fatal: not a git repository
```

> 说明：本轮所有线上操作均为只读（`docker ps/logs/stats`、`ls`、sqlite `mode=ro`），没有重启容器、没有写线上文件、没有复制线上库到本地项目目录。
