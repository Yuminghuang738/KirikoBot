#!/usr/bin/env bash
# refresh-proxy-nodes.sh — 从订阅链接刷新 mihomo 的 nodes.yaml
#
# 背景：服务器上 mihomo 的节点是 nodes.yaml 里的静态快照，节点到期/失效就断了，
# 而 compose 的重启策略救不了「节点没了」。这个脚本把刷新变成一条可复现的命令。
#
# 流程：读 sub.url → 拉订阅 → （必要时）base64 解码 → subconverter 转 clash →
#       抽出 proxies: 段 → 原子替换 nodes.yaml → 重启 proxy 容器。
#
# 已知限制：当前订阅是 36 条 vless（含 xhttp 等新传输），这台机器上的
# tindy2013/subconverter 快照解析结果为 0（"No nodes were found!"），所以脚本
# 会因 MIN_NODES 保护而**拒绝覆盖**旧的 nodes.yaml——这是设计意图，不是故障。
# 换一个能解析这些传输的转换器后，先用 --dry-run 确认节点数，再让它落盘。
#
# 安全边界（硬编码）：
#   * 订阅链接只从 $SUB_FILE 读，**不接受命令行参数、不打印、不进日志**
#   * 转换在临时目录里做，退出即清
#   * 新节点少于 $MIN_NODES 个时**不覆盖**现有 nodes.yaml（保留还能用的旧节点），退出码 3
#   * 覆盖前把旧文件备份成 nodes.yaml.bak.<时间戳>
#
# 用法：
#   scripts/refresh-proxy-nodes.sh [--dry-run] [--no-restart] [--min-nodes N] [--direct-fetch]
#
# 依赖：curl、docker；宿主机上要有可用的 subconverter 镜像（见 SUBCONV_IMAGE）。
set -euo pipefail

PROXY_DIR="${PROXY_DIR:-/root/kirikobot/proxy}"
SUB_FILE="${SUB_FILE:-$PROXY_DIR/sub.url}"
NODES_FILE="${NODES_FILE:-$PROXY_DIR/nodes.yaml}"
COMPOSE_DIR="${COMPOSE_DIR:-/root/kirikobot}"
SERVICE="${SERVICE:-proxy}"
# subconverter 镜像：钉成线上实际验证过的那个 digest（:latest 解析结果），
# 换 digest 就等于换解析能力，节点数会变——改之前先跑 --dry-run 对比。
SUBCONV_IMAGE="${SUBCONV_IMAGE:-tindy2013/subconverter@sha256:9fd004f00e90a7f67631f4d9a3f435c95b0fe58e7afdce8b8c6ca28c92826632}"
MIN_NODES="${MIN_NODES:-3}"
# 取订阅走代理：订阅域名直连会被 403（实测：直连 403、走 proxy 200，
# 与 UA 无关），所以默认经由同一套 mihomo 出去。宿主机上 mihomo 没有
# 发布端口，因此借 kirikobot 容器（它在 compose 网络里）执行 curl。
FETCH_CONTAINER="${FETCH_CONTAINER:-kirikobot}"
FETCH_PROXY="${FETCH_PROXY:-http://proxy:7890}"
DIRECT_FETCH=0
DRY_RUN=0
RESTART=1

log()  { printf '[refresh-proxy] %s\n' "$*"; }
err()  { printf '[refresh-proxy] ERROR: %s\n' "$*" >&2; }
die()  { err "$*"; exit 1; }

usage() {
    # 打印文件头的注释块（跳过 shebang），不写死行号——改脚本时用法说明不会跟着错位
    awk 'NR > 1 { if (/^#/) { sub(/^# ?/, ""); print; next } exit }' "$0"
    exit "${1:-0}"
}

while (( $# )); do
    case "$1" in
        --dry-run)     DRY_RUN=1 ;;
        --no-restart)  RESTART=0 ;;
        --min-nodes)   MIN_NODES="${2:?--min-nodes 需要一个数字}"; shift ;;
        --direct-fetch) DIRECT_FETCH=1 ;;
        -h|--help)     usage 0 ;;
        *)             err "未知参数: $1"; usage 2 ;;
    esac
    shift
done

[[ -s "$SUB_FILE" ]] || die "订阅文件不存在或为空: $SUB_FILE（应放在服务器上，权限 600，不进 git）"
[[ -d "$PROXY_DIR" ]] || die "代理目录不存在: $PROXY_DIR"
command -v curl >/dev/null || die "需要 curl"
command -v docker >/dev/null || die "需要 docker"

# 单飞：两个刷新同时跑会把 nodes.yaml 写坏
LOCK="$PROXY_DIR/.refresh.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
    die "已有 refresh 在跑（锁 $LOCK），本次退出"
fi

WORK="$(mktemp -d)"
SUBCONV_CID=""
cleanup() {
    [[ -n "${SRV_PID:-}" ]] && kill "$SRV_PID" >/dev/null 2>&1 || true
    [[ -n "$SUBCONV_CID" ]] && docker rm -f "$SUBCONV_CID" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

URL="$(tr -d '\r\n' < "$SUB_FILE")"
[[ -n "$URL" ]] || die "$SUB_FILE 是空的"
# 订阅地址要经 `curl -K -` 的配置文件传进去，先挡掉能破坏配置格式的字符
printf '%s' "$URL" | grep -qE '^[[:alnum:]:/_?=&%~.+-]+$' \
    || die "$SUB_FILE 里有异常字符，拒绝拼进 curl 配置"

log "拉订阅（来源 $SUB_FILE，内容不打印）"
if (( DIRECT_FETCH )); then
    log "取订阅：宿主机直连"
    printf 'url = "%s"\n' "$URL" | curl -fsSL --max-time 60 -K - -o "$WORK/sub.raw" \
        || die "直连拉订阅失败（订阅域名常对直连返 403，试试去掉 --direct-fetch）"
else
    log "取订阅：经 $FETCH_CONTAINER 走 $FETCH_PROXY"
    # URL 走 stdin 的 curl 配置（-K -），宿主机和容器里的 ps 都看不到订阅地址
    if ! printf 'url = "%s"\n' "$URL" | docker exec -i -e FETCH_PROXY_URL="$FETCH_PROXY" "$FETCH_CONTAINER" sh -c '
        curl -fsSL --max-time 60 -x "$FETCH_PROXY_URL" -K -
    ' > "$WORK/sub.raw"; then
        if [[ "$(docker inspect -f '{{.State.Running}}' "$FETCH_CONTAINER" 2>/dev/null)" != "true" ]]; then
            die "取订阅失败的原因不是代理：容器 $FETCH_CONTAINER 没在运行（它提供到 $FETCH_PROXY 的通道）。先确认机器人容器在跑，或用 --direct-fetch"
        fi
        die "经代理拉订阅失败（容器在跑，$FETCH_PROXY 或订阅域名有问题；可用 --direct-fetch 对比直连是否可行）"
    fi
fi
[[ -s "$WORK/sub.raw" ]] || die "订阅返回空内容"

# 订阅可能是 base64（vmess://… 列表），也可能是直接的 clash yaml。
if grep -q '^proxies:' "$WORK/sub.raw"; then
    log "订阅已是 clash yaml，跳过 subconverter"
    cp "$WORK/sub.raw" "$WORK/converted.yaml"
else
    log "交给 subconverter 转 clash（内容本地喂，不让它自己去拉订阅）"
    # 关键：订阅域名对直连返 403（实测直连 403、经 proxy 200，与 UA 无关），
    # 而 subconverter 容器自己没有任何代理。所以**不能**把原始订阅 URL 交给它——
    # 它去拉必失败。做法：subconverter 用 host 网络，另起一个只监听 127.0.0.1
    # 的静态文件服务，把它要拉的地址指向「我们已经经代理取到的那份内容」。
    # 副作用：订阅地址不进任何 argv，连 subconverter 也看不到它。
    if ss -ltn 2>/dev/null | grep -q ':25500 '; then
        die "端口 25500 已被占用（可能是别的会话留下的 subconverter），先清掉再跑"
    fi
    SUBCONV_CID="$(docker run -d --rm --network host "$SUBCONV_IMAGE")" \
        || die "启动 subconverter 失败（镜像 $SUBCONV_IMAGE 拉不到？）"
    READY=0
    for _ in $(seq 1 30); do
        if curl -fsS -o /dev/null "http://127.0.0.1:25500/version" 2>/dev/null; then READY=1; break; fi
        sleep 1
    done
    (( READY )) || die "subconverter 30 秒内没起来"

    SRV_PORT="$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')" \
        || die "取空闲端口失败"
    python3 -m http.server "$SRV_PORT" --bind 127.0.0.1 --directory "$WORK" >/dev/null 2>&1 &
    SRV_PID=$!
    SRV_READY=0
    for _ in $(seq 1 20); do
        if curl -fsS -o /dev/null "http://127.0.0.1:$SRV_PORT/sub.raw" 2>/dev/null; then SRV_READY=1; break; fi
        sleep 1
    done
    if (( ! SRV_READY )); then
        kill "$SRV_PID" 2>/dev/null || true
        die "本地内容服务没起来（端口 $SRV_PORT）"
    fi

    ENC_LOCAL="$(printf 'http://127.0.0.1:%s/sub.raw' "$SRV_PORT" \
        | python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.stdin.read().strip(),safe=""))')" \
        || { kill "$SRV_PID" 2>/dev/null || true; die "urlencode 失败（需要 python3）"; }
    # 实测同一条请求偶发 400（subconverter 刚起时的竞态），失败重试一次
    HTTP_CODE=000
    for attempt in 1 2; do
        HTTP_CODE="$(curl -s -o "$WORK/converted.yaml" -w '%{http_code}' --max-time 120 \
            "http://127.0.0.1:25500/sub?target=clash&url=$ENC_LOCAL&emoji=false&udp=true&tfo=false&new_name=true")" || true
        [[ "$HTTP_CODE" == "200" ]] && break
        log "转换第 $attempt 次返回 $HTTP_CODE，2 秒后重试"
        sleep 2
    done
    [[ "$HTTP_CODE" == "200" ]] || { kill "$SRV_PID" 2>/dev/null || true; die "subconverter 转换失败（HTTP $HTTP_CODE；body 为 No nodes were found 表示这个版本解析不了该订阅格式）"; }
    kill "$SRV_PID" 2>/dev/null || true
    if [[ "$HTTP_CODE" != "200" ]]; then
        die "subconverter 转换失败（http=$HTTP_CODE；docker logs $SUBCONV_CID 看原因）"
    fi
fi

# 抽出 proxies: 段（顶层键，到下一个小写字母开头的顶层键为止）
if ! awk '
    /^proxies:[[:space:]]*$/ { f = 1; print; next }
    f && /^[A-Za-z_]/        { f = 0 }
    f                        { print }
' "$WORK/converted.yaml" > "$WORK/nodes.new"; then
    die "抽取 proxies 段失败"
fi
[[ -s "$WORK/nodes.new" ]] || die "转换结果里没有 proxies 段"

# 只数 proxies: 下的二级条目（恰好两个空格 + "- "）；用 [[:space:]]* 会把
# ws-opts / headers 里的嵌套列表项也算成节点，MIN_NODES 就形同虚设。
COUNT="$(grep -cE '^  -[[:space:]]' "$WORK/nodes.new" || true)"
log "解析到 $COUNT 个节点（阈值 $MIN_NODES）"

if (( COUNT < MIN_NODES )); then
    err "节点数 $COUNT < $MIN_NODES，疑似订阅格式变了（xhttp/reality 之类认不全）"
    err "保留现有 $NODES_FILE 不动；如需强制覆盖，用 --min-nodes 0"
    exit 3
fi

if (( DRY_RUN )); then
    log "dry-run：不写 $NODES_FILE、不重启 $SERVICE"
    head -3 "$WORK/nodes.new" \
        | sed -E 's/(password|uuid|auth|psk|server|servername|sni|Host|path|public-key|short-id|ws-opts|reality-opts|headers):[^,}]*/\1: <redacted>/g'
    exit 0
fi

TS="$(date '+%Y%m%d-%H%M%S')"
if [[ -f "$NODES_FILE" ]]; then
    cp -p "$NODES_FILE" "$NODES_FILE.bak.$TS"
    log "旧节点已备份: $NODES_FILE.bak.$TS"
fi
install -m 600 "$WORK/nodes.new" "$NODES_FILE.tmp"
mv -f "$NODES_FILE.tmp" "$NODES_FILE"
log "已写入 $NODES_FILE（$COUNT 个节点）"

if (( RESTART )); then
    log "重启 $SERVICE"
    ( cd "$COMPOSE_DIR" && docker compose restart "$SERVICE" ) || die "重启 $SERVICE 失败"
    sleep 5
    PROXY_CID="$(cd "$COMPOSE_DIR" && docker compose ps -q "$SERVICE")"
    # --since 用本次启动时间：日志跨重启存活，固定 30s 窗口会漏也会误抓旧日志
    PROXY_STARTED="$(docker inspect -f '{{.State.StartedAt}}' "$PROXY_CID" 2>/dev/null || echo '')"
    if docker logs ${PROXY_STARTED:+--since "$PROXY_STARTED"} "$PROXY_CID" 2>&1 \
        | grep -qiE 'level=error|parse config error|failed to load|initial proxy.*fail'; then
        err "mihomo 启动日志里有错误，请人工看：docker logs --since 2m <proxy 容器>"
        err "回滚：cp $NODES_FILE.bak.$TS $NODES_FILE && cd $COMPOSE_DIR && docker compose restart $SERVICE"
        exit 4
    fi
    log "重启完成，日志未见 error"
fi

log "完成：$COUNT 个节点"
