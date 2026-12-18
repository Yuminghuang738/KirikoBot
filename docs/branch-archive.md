# 分支与孤儿 commit 档案

> **2026-12-19 说明**：仓库做过一次 `git filter-repo` 历史重写，**所有旧 sha 都已作废**。
> 本文里出现的旧 sha（如 `0efc681`、`c702245`）**只作为历史记录出现，`git cat-file` 查不到**，
> 不要拿去 checkout 或比对。`refs/archive/orphan/<12位>` 里的**名字也不是对象 id**——
> 重写后 ref 名保留了下来，但它指向的是一个全新对象（例：`refs/archive/orphan/01969d8f105d`
> → 对象 `f6fd8df92f66…`）。权威列表看 `git for-each-ref refs/archive/orphan`（当前 145 条）。

2026-12-18 分支清理的完整留档。清理前本地 97 条分支 + 2 条远端，清理后 4 条（main + 3 条活动分支）。

## 规矩（此后生效）

1. 删分支前先 `git tag archive/<分支名> <sha>`，再 `git branch -D`；不许直接删。
2. 孤儿 commit 已用 `refs/archive/orphan/<sha>` 永久钉住（145 个），`git gc --prune=now` 不会清掉。
3. 完整对象备份：服务器 `/root/kirikobot-archive/kirikobot-orphans-2026-12-18.bundle`（145 refs，195M，sha256 `148b2491dea530fbc7a2f0f29c80df4c…`）。
   恢复方式：`git fetch <bundle> 'refs/archive/orphan/*:refs/archive/orphan/*'`（需在本仓库内，因为 bundle 排除了 main 已有对象）。
4. 判定分支内容是否已在 main 的方法：`git branch --merged` 和 `git cherry` 在 **squash 合并**下都会误报（squash 把 N 个 commit 压成 1 个，逐 commit 的 patch-id 对不上，`git cherry` 会全打 `+`）。可靠判据是**逐文件比内容**：
   ```bash
   base=$(git merge-base origin/main <branch>)
   for f in $(git diff --name-only $base <branch>); do
     [ "$(git rev-parse origin/main:$f)" = "$(git rev-parse <branch>:$f)" ] \
       && echo "SAME $f" || echo "DIFF $f"
   done
   ```
   全 SAME = 内容已在 main，可删。有 DIFF 就得看是「main 更新」还是「分支真有增量」。

## 一、已删除的分支（94 条）

| 分支 | commit | 依据 |
|---|---|---|
| `chore/remove-amp-heads` | `89e66b48a3` | patch-id 等价（squash 合入） |
| `chore/remove-low-value-features` | `b3bdc322ea` | patch-id 等价（squash 合入） |
| `chore/remove-more-tools-and-raw-output` | `8284c92364` | patch-id 等价（squash 合入） |
| `chore/remove-push-and-version` | `e77c20ab14` | patch-id 等价（squash 合入） |
| `chore/v1.20.1-container-rename` | `d39371f5fd` | patch-id 等价（squash 合入） |
| `deploy-tree` | `edaab62e64` | patch-id 等价（squash 合入） |
| `docs/branch-workflow` | `6e9803baf9` | 祖先已在 main |
| `docs/improvement-backlog` | `c70ca9d860` | 祖先已在 main |
| `docs/readme-refresh` | `cffe2db2f9` | patch-id 等价（squash 合入） |
| `docs/rewrite-readme` | `b546e62961` | patch-id 等价（squash 合入） |
| `eval/ab-baseline-and-lock` | `3dbd8716c2` | patch-id 等价（squash 合入） |
| `eval/learning-ablation` | `8b59734e1e` | patch-id 等价（squash 合入） |
| `eval/rich-user-subset` | `433da71259` | patch-id 等价（squash 合入） |
| `feat/affection-asymmetric` | `eb0aaa7ba9` | patch-id 等价（squash 合入） |
| `feat/chat-style-and-history` | `3def2448c8` | patch-id 等价（squash 合入） |
| `feat/cuter-persona` | `2ed003600e` | patch-id 等价（squash 合入） |
| `feat/decay-accelerates` | `f68e999923` | patch-id 等价（squash 合入） |
| `feat/deepseek-search-and-rate-limit` | `29039d7d36` | patch-id 等价（squash 合入） |
| `feat/deploy-scripts` | `866d1ccb93` | 祖先已在 main |
| `feat/dsh-autonomous-delivery` | `fa549d9379` | patch-id 等价（squash 合入） |
| `feat/dsh-native-web-embed` | `979a12a57f` | patch-id 等价（squash 合入） |
| `feat/dsh-runtime-and-credentials` | `5b938e61e5` | patch-id 等价（squash 合入） |
| `feat/dsh-stage2-agent-tool` | `bb3f9f1e07` | patch-id 等价（squash 合入） |
| `feat/dsh-web-console` | `e3643c2ff4` | patch-id 等价（squash 合入） |
| `feat/enrich-persona` | `b3bdc322ea` | patch-id 等价（squash 合入） |
| `feat/file-transfer-via-harness` | `1d42c6128e` | patch-id 等价（squash 合入） |
| `feat/human-multi-turn-and-pacing` | `bb3f9f1e07` | patch-id 等价（squash 合入） |
| `feat/memory-incremental` | `6fdb45a2c6` | patch-id 等价（squash 合入） |
| `feat/memory-layers-context` | `dc85d21862` | 祖先已在 main |
| `feat/memory-layers-schema` | `3659e8fa23` | 祖先已在 main |
| `feat/night-mode` | `68a5dfaf72` | patch-id 等价（squash 合入） |
| `feat/profile-and-stickers` | `7530b8ff9e` | patch-id 等价（squash 合入） |
| `feat/profile-merge` | `9594e84796` | patch-id 等价（squash 合入） |
| `feat/remove-hitokoto` | `c8474cd1ae` | patch-id 等价（squash 合入） |
| `feat/remove-news-hotsearch` | `8cefdf7d53` | patch-id 等价（squash 合入） |
| `feat/remove-self-learning` | `5a30f981ca` | patch-id 等价（squash 合入） |
| `feat/tarot-single-message` | `a3627fa301` | patch-id 等价（squash 合入） |
| `feature/v1.13.0-amp-head` | `b9e535542f` | patch-id 等价（squash 合入） |
| `feature/v1.14.0-amp-crawl` | `c59741d7cb` | patch-id 等价（squash 合入） |
| `feature/v1.15.0-quote-and-context` | `95dad3bf91` | patch-id 等价（squash 合入） |
| `feature/v1.16.0-persona` | `83426fe618` | patch-id 等价（squash 合入） |
| `feature/v1.17.0-temper` | `f036994df7` | patch-id 等价（squash 合入） |
| `feature/v1.19.0-voice` | `11882d8b20` | patch-id 等价（squash 合入） |
| `feature/v1.20.0-speaker-awareness` | `fdced43fd7` | patch-id 等价（squash 合入） |
| `fix/auth-exempt-download` | `5371018645` | patch-id 等价（squash 合入） |
| `fix/ci-hardening` | `2ffd56c895` | 祖先已在 main |
| `fix/dashboard-password-log` | `fb4a5a879c` | 祖先已在 main |
| `fix/download-and-global-artifact` | `bc3d11befa` | patch-id 等价（squash 合入） |
| `fix/dsh-channel-and-markdown-cleanup` | `a3094706fc` | 祖先已在 main |
| `fix/dsh-cmd-args` | `4d770ecab8` | patch-id 等价（squash 合入） |
| `fix/dsh-default-db` | `909778d1e1` | patch-id 等价（squash 合入） |
| `fix/dsh-isolation-and-channel-separation` | `d620631670` | patch-id 等价（squash 合入） |
| `fix/dsh-timeout-and-embed-iframe` | `df40e96c0a` | patch-id 等价（squash 合入） |
| `fix/leaderboard-decay` | `75c309076b` | patch-id 等价（squash 合入） |
| `fix/learning-legacy-precision` | `5eaa55466a` | patch-id 等价（squash 合入） |
| `fix/learning-min-followup` | `5669be0489` | patch-id 等价（squash 合入） |
| `fix/memory-private-trigger` | `4b514e9f88` | patch-id 等价（squash 合入） |
| `fix/memory-retry-on-failure` | `c4cb34f0ec` | patch-id 等价（squash 合入） |
| `fix/memory-summary-quality` | `7a731db1c8` | 祖先已在 main |
| `fix/persona-and-continuity-enhancement` | `fbcc75029c` | patch-id 等价（squash 合入） |
| `fix/profiles-page` | `6d56f0ec46` | patch-id 等价（squash 合入） |
| `fix/ratelimit-bypass-for-artifacts` | `824934a981` | patch-id 等价（squash 合入） |
| `fix/scheduler-endpoint` | `8ef684d4ff` | patch-id 等价（squash 合入） |
| `fix/send-file-smart-image` | `832c19684a` | patch-id 等价（squash 合入） |
| `fix/send-file-traversal` | `f409131106` | 祖先已在 main |
| `fix/v1.12.1-explain-raw` | `9134b54ee4` | patch-id 等价（squash 合入） |
| `fix/v1.14.1-history-orphans` | `ebe506e131` | patch-id 等价（squash 合入） |
| `fix/v1.16.1-quote-context` | `4a8fe639aa` | patch-id 等价（squash 合入） |
| `fix/v1.18.0-mood-cooldown` | `8e991f1615` | patch-id 等价（squash 合入） |
| `fix/v1.19.1-persona-restore` | `c4e82cc8f6` | patch-id 等价（squash 合入） |
| `fix/v1.19.2-context-tool` | `4fb4112152` | patch-id 等价（squash 合入） |
| `fix/web-search-blocked` | `12c760182e` | patch-id 等价（squash 合入） |
| `fix/webhook-body-limit` | `eb384a1f79` | 祖先已在 main |
| `integ-deploy2` | `090a2a79d3` | patch-id 等价（squash 合入） |
| `integ-eval` | `32e016f563` | patch-id 等价（squash 合入） |
| `integ-final` | `d96eb6873f` | patch-id 等价（squash 合入） |
| `perf/dsh-speed-safety-session` | `1230f9ff2a` | patch-id 等价（squash 合入） |
| `perf/learning` | `402d2a89c5` | patch-id 等价（squash 合入） |
| `perf/v1.16.2-cache-prefix` | `f036994df7` | patch-id 等价（squash 合入） |
| `perf/web-search` | `05d0168d78` | patch-id 等价（squash 合入） |
| `release/v1.10.0` | `e564eec14f` | patch-id 等价（squash 合入） |
| `release/v1.11.0` | `a94129427c` | patch-id 等价（squash 合入） |
| `release/v1.11.1` | `dba210a0e4` | patch-id 等价（squash 合入） |
| `release/v1.12.0` | `5ade995e30` | patch-id 等价（squash 合入） |
| `release/v1.6.1` | `d0c52500dc` | patch-id 等价（squash 合入） |
| `release/v1.7.0` | `ac41d6f431` | patch-id 等价（squash 合入） |
| `release/v1.8.0` | `735a84a7b0` | patch-id 等价（squash 合入） |
| `release/v1.9.0` | `10be67e655` | patch-id 等价（squash 合入） |
| `test/memory-eval` | `daaca38e00` | 祖先已在 main |
| `test/memory-eval-dataset` | `a301d87ae6` | 祖先已在 main |
| `eval/hint-variant` | `463e2c80bf` | 有独有 commit，已打 archive tag |
| `feat/affection-events-and-profile-v2` | `648dd514f9` | 有独有 commit，已打 archive tag |
| `release/v1.6.0` | `31c99d92af` | 有独有 commit，已打 archive tag |
| `pr94` | `f3a70d73c9` | 有独有 commit，已打 archive tag |

## 二、孤儿 commit（145 个，已用 refs/archive/orphan 钉住）

| commit | 日期 | 标题 |
|---|---|---|
| `01969d8f10` | 2026-11-08 | Merge pull request #48 from Yuminghuang738/feat/dsh-autonomous-delivery |
| `04a6185983` | 2026-11-08 | index on main: fea3f54 Merge pull request #40 from Yuminghuang738/feat/dsh-web-console |
| `063f03168e` | 2026-11-08 | Merge pull request #38 from Yuminghuang738/fix/dsh-cmd-args |
| `0648bc5160` | 2026-11-14 | docs(readme): 重写 README 并附图标规格 |
| `06d4772cb8` | 2026-11-13 | Merge remote-tracking branch 'origin/test/memory-eval' into HEAD |
| `090a2a79d3` | 2026-10-31 | Merge remote-tracking branch 'origin/feat/tarot-single-message' into integ-deploy2 |
| `09b5c4e839` | 2026-11-13 | On main: WIP on main: feat/dsh-web-console follow-up |
| `0ed88009ec` | 2026-11-13 | Merge remote-tracking branch 'origin/fix/memory-summary-quality' into HEAD |
| `0f3ea23d60` | 2026-11-14 | fix(memory-eval): 公开数据集去掉 QQ/群号，scope 按 history id 反查 |
| `1230f9ff2a` | 2026-11-08 | perf(dsh): 思考等级调优至 low、注入安全与提速行为守则、会话死锁自愈 |
| `17503224ce` | 2026-11-08 | Merge pull request #49 from Yuminghuang738/fix/ratelimit-bypass-for-artifacts |
| `17a67f9642` | 2026-09-11 | chore: 版本号 1.6.0 → 1.6.1 |
| `1822e6bd04` | 2026-11-14 | chore(icon): 换成新版 Q 版狐耳女孩图标，README 删图标解释 |
| `183b3a11ea` | 2026-11-13 | Merge commit 'b7a39a6' into HEAD |
| `1bcff611f0` | 2026-11-13 | Merge branch 'test/memory-eval' into HEAD |
| `1cf0f99cc1` | 2026-11-11 | Merge pull request #50 from Yuminghuang738/fix/persona-and-continuity-enhancement |
| `1d42c6128e` | 2026-11-08 | feat(file): 支持通过 OneBot 发送本地文件与 Harness 搜找文件自动回传 |
| `1e5b3af842` | 2026-10-31 | fix(profile): 重新分析合并进已有画像，不再整体覆盖 |
| `2100bea5e0` | 2026-09-12 | index on feature/v1.13.0-amp-head: b9e5355 feat: 每日箱头推荐推送（群友申请） |
| `240dcc7a88` | 2026-11-13 | Merge commit '7a731db' into HEAD |
| `25a73deec1` | 2026-11-13 | index on main: 13df836 Merge pull request #67 from Yuminghuang738/fix/memory-eval-variants |
| `263526f6c1` | 2026-10-31 | test(eval): 增加 --rich-users，只评测画像丰富的用户 |
| `27e306ceb0` | 2026-11-08 | Merge pull request #39 from Yuminghuang738/fix/dsh-default-db |
| `2885bd5a0b` | 2026-11-12 | fix(chat): 重构断句算法，保证语义完整且绝不丢尾句 |
| `2d31d36f97` | 2026-11-14 | docs(stage6): 好感度并入画像统一模型/迁移/回滚 spec |
| `2d8afe805d` | 2026-11-13 | Merge commit 'a269851' into HEAD |
| `2daa634186` | 2026-11-11 | fix(file): 彻底解决二进制文件发送失败问题，改为静默兜底上传 + 强制直链发送 |
| `33ff777499` | 2026-10-31 | Merge pull request #30 from Yuminghuang738/feat/remove-self-learning |
| `3e869fbb79` | 2026-11-12 | Merge pull request #53 from Yuminghuang738/fix/semantic-safe-message-chunking |
| `433da71259` | 2026-10-31 | Merge remote-tracking branch 'origin/eval/ab-baseline-and-lock' into eval/rich-user-subset |
| `44d0545b9b` | 2026-11-11 | feat(dsh): 深度性能优化 - 关闭思考链、注入常用插件与国内镜像源 |
| `49dd8114fc` | 2026-11-14 | docs(stage6): spec 里的真实 QQ 号改化名 |
| `4b4f495a4f` | 2026-11-13 | WIP on main: 13df836 Merge pull request #67 from Yuminghuang738/fix/memory-eval-variants |
| `4d770ecab8` | 2026-11-08 | fix(dsh): 修复 dsh 命令行参数格式，通过环境变量注入 DSH_PATCH_PATH |
| `4e775fb0cd` | 2026-11-13 | index on main: 8170c65 Merge pull request #53 from Yuminghuang738/fix/semantic-safe-message-chunking |
| `525851c7fb` | 2026-09-09 | feat: 管理面板夜间模式 + 全局动效 |
| `5371018645` | 2026-11-08 | fix(auth): 将 /download/ 产物下载路由加入鉴权白名单，允许群友免密点击直链下载 |
| `561629a2d4` | 2026-11-13 | Merge branch 'fix/memory-summary-quality' into HEAD |
| `563b8c27bf` | 2026-11-13 | Merge remote-tracking branch 'origin/feat/memory-layers-context' into HEAD |
| `5669be0489` | 2026-10-31 | Merge pull request #27 from Yuminghuang738/fix/learning-legacy-precision |
| `56bde8419c` | 2026-11-13 | Merge commit 'daaca38' into HEAD |
| `5a30f981ca` | 2026-10-31 | feat: 全面移除自学习（学习笔记、判官学习判定、学习 API 与面板） |
| `5aa4ed973e` | 2026-11-13 | docs(memory): 定稿 v4 probe 口径与两跑噪声 |
| `5b27fe53c7` | 2026-11-08 | Merge pull request #37 from Yuminghuang738/feat/dsh-runtime-and-credentials |
| `5b938e61e5` | 2026-11-08 | feat(dsh): 容器内打包 Node 22 + DSH 并实现凭据/端点全自动对齐 |
| `5c3f8d901d` | 2026-11-13 | docs(stage3): 16→24 窗口的真实会话追问连续性证据 |
| `5e05e0ae52` | 2026-09-14 | index on feature/v1.14.0-amp-crawl: c59741d feat: 箱头库支持从 Wikipedia 定期自动扩充 |
| `5eaa55466a` | 2026-10-31 | fix(learning): 私聊学习判定：「回复不当」需明确不满；工具失误不需抱怨 |
| `60c3032b8e` | 2026-10-31 | feat: 移除时政新闻、游戏新闻、B站热搜（及通用热搜爬虫） |
| `60d75871c2` | 2026-11-13 | Merge remote-tracking branch 'origin/docs/improvement-backlog' into HEAD |
| `618548e1b6` | 2026-10-31 | Merge remote-tracking branch 'origin/feat/affection-asymmetric' into integ-deploy |
| `653df79e61` | 2026-11-14 | docs(backlog): 追加 R19 分句回归与真实数据证据 |
| `65948c8b8f` | 2026-10-31 | Merge pull request #25 from Yuminghuang738/feat/decay-accelerates |
| `65cb29004f` | 2026-11-12 | index on main: d0489eb fix(dsh): 修复推送通道错乱与Markdown输出净化 |
| `66d1a86e92` | 2026-09-09 | feat: 管理面板夜间模式 + 全局动效 |
| `66d1b82f24` | 2026-11-18 | chore(repo): 恢复 DEVELOPMENT_GUIDE 跟踪，补临时文件忽略规则 |
| `68664e7370` | 2026-11-08 | Merge pull request #35 from Yuminghuang738/feat/dsh-stage2-agent-tool |
| `6fd0dee196` | 2026-09-09 | On feat/night-mode: wip: bootstrap/merge_db 未提交改动 |
| `733bd8efe8` | 2026-10-31 | Merge remote-tracking branch 'origin/feat/affection-asymmetric' into integ-check |
| `73701560d8` | 2026-11-13 | Merge commit 'daaca38' into HEAD |
| `75c309076b` | 2026-10-31 | Merge remote-tracking branch 'origin/feat/decay-accelerates' into fix/leaderboard-decay |
| `7663d3fdcd` | 2026-10-31 | Merge pull request #32 from Yuminghuang738/docs/readme-refresh |
| `77abab56ec` | 2026-11-08 | Merge pull request #46 from Yuminghuang738/fix/download-and-global-artifact |
| `77c0fd24cf` | 2026-09-14 | On feature/v1.14.0-amp-crawl: user rename |
| `7919b59b90` | 2026-11-13 | fix(memory-eval): resume 覆盖全部 case 时不再覆盖已完成的结果文件 |
| `7a2b86154f` | 2026-11-14 | feat(persona): 人设加入断句规则，先按语义断行再由 splitter 兜底 |
| `7e2d64e05d` | 2026-11-08 | Merge pull request #45 from Yuminghuang738/fix/dsh-isolation-and-channel-separation |
| `80fb8e7c56` | 2026-11-08 | Merge pull request #41 from Yuminghuang738/feat/dsh-native-web-embed |
| `820af899df` | 2026-11-14 | docs(backlog): 修正 R19 样本时间范围 |
| `824934a981` | 2026-11-08 | fix(ratelimit): 同一回合派生的文件/图片产物继承发送授权，彻底解决图片被限流器静默误杀丢弃的严重缺陷 |
| `832c19684a` | 2026-11-08 | fix(file): send_file 遇到图片格式自动走气泡图片发送，解决群文件上传被富媒体风控拦截的问题 |
| `83c103b13a` | 2026-09-12 | feat: 人物设定统一到唯一来源并补齐身份 |
| `8b59734e1e` | 2026-10-31 | test(eval): 增加 learn_on / learn_off 自学习消融变体（笔记进说话人块） |
| `8cefdf7d53` | 2026-10-31 | feat: 移除时政新闻、游戏新闻、B站热搜（及通用热搜爬虫） |
| `8dc2b55a3c` | 2026-11-12 | fix(dsh): 修复 CI 失败并补齐纯文本输出双保险 |
| `909778d1e1` | 2026-11-08 | fix(dsh): DshClient 未显式传 db 时自动获取 DatabaseManager，保证 session_id 始终持久化 |
| `92603ba47f` | 2026-10-31 | Merge pull request #26 from Yuminghuang738/fix/leaderboard-decay |
| `9374ed907b` | 2026-11-08 | Merge pull request #34 from Yuminghuang738/feat/human-multi-turn-and-pacing |
| `950bc2e02c` | 2026-11-14 | docs(stage7): 固定耗时复算口径，修正基线 p50/p90 |
| `9594e84796` | 2026-10-31 | Merge remote-tracking branch 'origin/fix/memory-retry-on-failure' into feat/profile-merge |
| `9639eaa906` | 2026-11-13 | docs(stage3): 校正常量名/token 基线，私聊样本改转述 |
| `96a1f08f29` | 2026-11-14 | fix(music): 直链只认全球可路由地址，拒绝 Tailscale/CGNAT 段 |
| `970472263d` | 2026-11-08 | Merge pull request #36 from Yuminghuang738/feat/file-transfer-via-harness |
| `979a12a57f` | 2026-11-08 | feat(dsh): 完整内嵌 DSH 官方原生 WebUI 并映射 3085 端口 |
| `98278e613f` | 2026-09-09 | index on feat/night-mode: 66d1a86 feat: 管理面板夜间模式 + 全局动效 |
| `9aae3d236a` | 2026-11-13 | Merge commit 'a301d87' into HEAD |
| `9d7bd9afdc` | 2026-11-13 | data(memory): v4 probe 数据集 120+20，题面与关键词手写 |
| `9f0c77d0b4` | 2026-10-31 | wip: 排行榜按衰减后分数排序（待合入 #25） |
| `ac41fa14e0` | 2026-06-11 | Initial commit |
| `adedb52153` | 2026-11-08 | Merge pull request #43 from Yuminghuang738/fix/send-file-smart-image |
| `afd5908d39` | 2026-11-08 | Merge pull request #42 from Yuminghuang738/fix/dsh-timeout-and-embed-iframe |
| `b23ad3ae02` | 2026-11-14 | docs(stage7): DSH 指标口径与线上基线 |
| `b405043715` | 2026-11-13 | Merge remote-tracking branch 'origin/fix/send-file-traversal' into HEAD |
| `b6ba380b07` | 2026-11-13 | Merge branch 'test/memory-eval' into HEAD |
| `b721023ef3` | 2026-11-14 | fix(music): 校验音频文件头、改走 llbot 可达地址、卡片失败回退文字直链 |
| `b78af0ad02` | 2026-11-13 | docs(persona): 阶段 4 扩写草案 4,768→6,910 字 + 锚点清单 |
| `b825e1613b` | 2026-11-14 | fix(music): 兜底直链回退到请求 Host，并限制音频 30MB 上限 |
| `b8d09e72b3` | 2026-11-13 | On main: WIP on main: TTS integration follow-up |
| `b9a5ed9afc` | 2026-10-31 | Merge pull request #31 from Yuminghuang738/feat/remove-news-hotsearch |
| `bb3f9f1e07` | 2026-11-08 | feat(dsh): 阶段二架构落地：新增超级大脑 (dsh_agent) 工具桥接 DeepSeek Harness |
| `bbef98e6c1` | 2026-09-12 | On feature/v1.13.0-amp-head: wip: user renamed Kiriko to 雾子 |
| `bc3d11befa` | 2026-11-08 | feat: 增加 /download 安全下载直链双保险，支持跨场景用户级产物检索与秒级补发 |
| `bc5e1c3096` | 2026-11-13 | docs(memory): 填四变体实测并给结论 |
| `bd509c0f2d` | 2026-09-18 | feat: 接入语音；人设回滚为可爱傲娇，情绪改为愈发傲娇到摆烂 |
| `c08a9b99d2` | 2026-12-18 | fix(metrics): 成本按 provider 计价，非 deepseek 记 0 并统计未计价条数 |
| `c0bd0bb162` | 2026-11-14 | merge: 同步 main 并解决 eval 测试冲突 |
| `c1fff90544` | 2026-11-08 | Merge pull request #44 from Yuminghuang738/perf/dsh-speed-safety-session |
| `c30b77410d` | 2026-11-13 | Merge remote-tracking branch 'origin/feat/deploy-scripts' into HEAD |
| `c3ee73acf0` | 2026-10-31 | Merge remote-tracking branch 'origin/feat/tarot-single-message' into integ-deploy |
| `c56a245967` | 2026-11-13 | fix(memory): C/needle 锚点上限压到 72 条，避免任何变体都看不到 |
| `c5d0f31b69` | 2026-11-13 | Merge remote-tracking branch 'origin/fix/dashboard-password-log' into HEAD |
| `c8474cd1ae` | 2026-10-31 | feat: 移除一言服务与死的推送常量 |
| `c945f57b93` | 2026-11-12 | WIP on main: d0489eb fix(dsh): 修复推送通道错乱与Markdown输出净化 |
| `c9dc079347` | 2026-10-31 | Merge pull request #28 from Yuminghuang738/eval/rich-user-subset |
| `cffe2db2f9` | 2026-10-31 | docs(readme): 按当前代码刷新数字、规则与描述 |
| `d0489ebd12` | 2026-11-12 | fix(dsh): 修复推送通道错乱与Markdown输出净化 |
| `d11952f64c` | 2026-11-14 | fix(music): 兜底直链只输出公网 base，内网 host 不生成链接 |
| `d1ad2465f8` | 2026-09-12 | feat: 人物设定统一到唯一来源并补齐身份 |
| `d620631670` | 2026-11-08 | feat(dsh): 任务与产物解耦、消除特化提示词、多轮产物自动记忆重发与会话严格防串台 |
| `d74afd3a02` | 2026-11-08 | Merge pull request #47 from Yuminghuang738/fix/auth-exempt-download |
| `d7979740f0` | 2026-11-08 | feat: 优化多轮对话连续追问与拟人分段短句发送 |
| `d96eb6873f` | 2026-10-31 | Merge remote-tracking branch 'origin/perf/learning' into integ-final |
| `dc4f5937a7` | 2026-11-13 | index on main: 8170c65 Merge pull request #53 from Yuminghuang738/fix/semantic-safe-message-chunking |
| `dc8d4fd4a5` | 2026-11-13 | docs(persona): 按 Aya 审阅修正问句矛盾/分层措辞/表情频率/LEAK_MARKERS |
| `dd8a6fdf6e` | 2026-11-13 | Merge remote-tracking branch 'origin/fix/webhook-body-limit' into HEAD |
| `df2b9edde1` | 2026-11-13 | Merge remote-tracking branch 'origin/test/memory-eval-dataset' into HEAD |
| `df40e96c0a` | 2026-11-08 | fix(dsh): 将超时放宽至 10 分钟 (600s) 并将超级大脑页面完全重构为官方 WebUI iframe 原生内嵌 |
| `e06cb2e526` | 2026-10-31 | Merge pull request #29 from Yuminghuang738/eval/learning-ablation |
| `e0a02d280f` | 2026-10-31 | Merge pull request #24 from Yuminghuang738/feat/profile-merge |
| `e20ca484e7` | 2026-11-12 | Merge pull request #51 from Yuminghuang738/fix/dsh-channel-and-markdown-cleanup |
| `e3643c2ff4` | 2026-11-08 | feat(dsh): 内嵌 DSH (DeepSeek Harness) Web 控制台面板与 API |
| `e6057db247` | 2026-12-18 | docs(backlog): R20 验收拆前后端两栏，接口移除写进契约 |
| `e730b253ca` | 2026-11-08 | WIP on main: fea3f54 Merge pull request #40 from Yuminghuang738/feat/dsh-web-console |
| `e87a59f456` | 2026-11-18 | fix(chat): 把 history 传进 user message，恢复连续短追问锚定 |
| `eb29fce5e6` | 2026-11-13 | Merge commit '7a731db' into HEAD |
| `ebb9c1fb9f` | 2026-11-13 | docs(memory): 填 v3 A/B 评分并加四变体对照规则 |
| `edaab62e64` | 2026-10-31 | Merge pull request #33 from Yuminghuang738/feat/remove-hitokoto |
| `f069facde2` | 2026-11-13 | Merge commit 'dc85d21' into HEAD |
| `f0c6dd9efb` | 2026-11-08 | fix(dsh): 优化 dsh_client 命令行参数传递与子进程环境变量继承 |
| `f214259556` | 2026-11-12 | Merge pull request #52 from Yuminghuang738/fix/ci-dsh-deliver-markdown |
| `f68e999923` | 2026-10-31 | feat(affection): 好感衰减随离开时长加速（方案 A） |
| `fa549d9379` | 2026-11-08 | feat(dsh): 主模型与 DSH 彻底解耦，引入自主 QQ 交付工具 dsh_deliver |
| `fbcc75029c` | 2026-11-11 | fix(persona): 强化多轮会话上下文连续度，扩写人设至深度立体感 |
| `fdced43fd7` | 2026-09-22 | chore: 换 compose 项目名以更换设备，容器改名为 kirikobot |
| `fea3f54c6d` | 2026-11-08 | Merge pull request #40 from Yuminghuang738/feat/dsh-web-console |

## 三、保留下来的分支

| 分支 | 状态（2026-12-18 23:50 核对） | 处置 |
|---|---|---|
| `main` | 唯一发布分支（此表是 2026-12-19 的历史快照，当前 main 的 sha 请现取 `git rev-parse origin/main`） | — |
| `fix/antigravity-hardening` | #95 已合并（`c702245`），4 个文件与 main 逐字节相同 | tag `archive/fix-antigravity-hardening` → 删 |
| `feat/dashboard-api-contract` | #96 已合并（`0efc681`），3 个文件与 main 相同 | tag `archive/feat-dashboard-api-contract` → 删 |
| `feat/antigravity-provider` | #94 已合并；仅 `ai_server.py`/`antigravity_provider.py`/同名单测与 main 不同，差异全是 #95 加固**后来加的**（main 更新） | tag `archive/feat-antigravity-provider` → 删 |
| `feat/dashboard-dsh-removal` | 未合并，worktree `.worktrees/yui-dsh` 占用，等 DSH 后端移除 PR 同窗口 | 保留 |
| `docs/branch-archive` | 本文档所在分支，文档尚未进 main | 提 PR 合入后删 |
| `feat/ai-capability-layer`、`feat/ai-provider-standardize` | 2026-12-18 新出现的活动分支（各自只领先 main 1 个 commit） | 保留，等 PR |

归档 tag：`archive/affection-events-and-profile-v2`、`archive/release-v1.6.0`、`archive/eval-hint-variant`、`archive/eval-ab-baseline-and-lock`（后两个此前已有）。

## 四、orphan refs 命名去重（2026-12-18）

此前 `refs/archive/orphan/*` 同时存在两套命名：`<12位>` 和 `<完整40位>`，共 290 条，指向同一批 145 个 commit。已统一成 12 位。

| 项 | 结果 |
|---|---|
| 去重前 | 290 条（145 × 12位 + 145 × 40位） |
| 去重前校验 | 145 对逐条比对 objectname，`matched_same_sha=145 mismatch=0 no_short=0` |
| 去重操作 | `git update-ref -d` 删除 40 位那一套，保留 12 位 |
| 去重后 | 145 条，全是 12 位 |
| 映射备份 | `.git/sora/archive-refs-before-dedupe-20261218.txt`（290 行，refname + sha） |
| 损失检查 | fsck 不可达对象前后一致、**0 个不可达 commit**（判定标准只看 commit，不看 blob 总数） |

`git fsck --unreachable` 的总行数不为 0 是正常的（历史重写后还留着一些未打包的 blob/tree）；**判定标准只看「unreachable commit == 0」**，不要看总行数——这些 blob 已经不是贴纸了（贴纸对象已归零）。

## 五、gc 政策（硬规矩，合并前必读）

1. **删分支的唯一姿势**：`git tag archive/<分支名> <sha>` → 确认 tag 指向正确 → `git branch -D <分支名>`。禁止裸 `-D`。
2. **禁止 `git gc --prune=now` 与 `git gc --aggressive`**。日常只允许 `git gc --auto`；手动整理用 `git gc --prune=2.weeks.ago`。
   理由：now 会一次性清掉全部不可达 blob（数量随对象进出漂动，别把具体数字写死）；其中一部分是尚未归档的历史残留，先留缓冲。
3. **删分支前跑一遍体检**：`git fsck --unreachable | grep 'unreachable commit'` 必须是空输出。有输出就先 tag 钉住再动。
4. **判「内容是否已在 main」按上面规矩 4 的逐文件比对**，别用 `git branch --merged` 或 `git cherry`（squash 合并下都会误报）。
5. **贴纸历史已于 2026-12-19 用 `git filter-repo` 清掉（已完成，不要再做第二次）**：表情包（`KirikoBot/stickers/`，含改名前的旧路径 `QQRobot/stickers/`）与 `robot.db.bak` 已从全部历史移除，`.git` 从 GB 级降到 **~20MB 量级**（这个数随 `git fetch` 增长，别当常量引用；2026-12-19 实测 18–21MB 之间浮动），`git rev-list --objects --all | grep -c 'KirikoBot/stickers/'` = **0**。
   **保留的规则**：贴纸和 DB 备份都是**运行时数据，不许进仓库**（`.gitignore` 里有 `KirikoBot/stickers/`、`*.db.new-*`、`*.db.local-before-sync.*`）。
   **再重写要满足的代价条款仍然有效**：任何再次改写历史的操作会换掉所有 commit sha、作废所有人的对账与审查记录，必须事先 announce + 全量 bundle 备份 + 用户明确点头，并且是单独窗口。**默认永不执行。**
6. **bundle 兜底**：`/root/kirikobot-archive/kirikobot-orphans-2026-12-18.bundle`（195M，145 refs）是这批对象的离仓副本；仓库重建后再被清理时从这里取回。

## 六、依赖一致性的验收方式

判定「某个包能不能从 requirements.txt 删 / 镜像里这个包用不用留」，**唯一标准是代码里有没有 import 它**，不是比对镜像里装了什么，也不是「镜像里有所以必须保留」——那个思路会把垃圾一直供着。

```bash
# 对 requirements.txt 里每个包跑一遍，0 处输出 = 代码不依赖它
grep -rn --include='*.py' -E '^\s*(import|from)\s+(<包名>)' KirikoBot/
# 也要看动态导入：__import__ / importlib.import_module 里出现包名字符串
```

2026-12-18 实测结论：

| 包 | 代码里 import 数 | 结论 |
|---|---|---|
| `numpy`、`scipy`、`tabulate`、`bs4` | **0** | 镜像里的纯垃圾，重建不会丢任何在用的东西 |
| `edge_tts` | 0 处（**历史**：曾仅被 `tts_engine.py:2`、`tts_service.py:13` 引用，这两份死代码已随语音功能下线删除，现文件不存在） | 已删除，符合预期 |
| `beautifulsoup4` | 0 | 删新闻爬虫那次就从 requirements.txt 移除了，现在不在里面（提交 sha 见本章开头说明：**旧 sha 作废、不能拿去 `cat-file`**）|

**`docker compose up --build` 的禁令保留，但理由换成**：服务器 2 核 1.6G，在上面构建又慢又可能 OOM，而且当前不需要重建镜像。
**不要再用「重建会丢依赖」当理由**——已核实不成立。requirements.txt 与镜像的剩余差异属于「镜像有闲杂包」，等 tts 删干净后，下次有正当理由重建时一起清，在那之前不用管。
