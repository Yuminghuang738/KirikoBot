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
# subconverter 容器要加入 compose 网络，才能按容器名访问 FETCH_CONTAINER
NETWORK="${NETWORK:-kirikobot2_app_network}"
SERVE_PORT="${SERVE_PORT:-18123}"
# 宿主端口由 docker 随机分配（见下），不需要预设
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
    err "已有 refresh 在跑（锁 $LOCK）"
    err "如果是上次被中断留下的：确认没有 refresh 进程后，mv 掉这个锁文件再重跑"
    err "（锁是 flock，进程死了内核会自动释放；锁文件本身残留不代表仍在跑）"
    die "本次退出"
fi

WORK="$(mktemp -d)"
SUBCONV_CID=""
cleanup() {
    [[ -n "$SUBCONV_CID" ]] && docker rm -f "$SUBCONV_CID" >/dev/null 2>&1 || true
    docker exec "$FETCH_CONTAINER" sh -c \
        'kill "$(cat /tmp/__kiriko_http.pid)" 2>/dev/null; rm -f /tmp/__kiriko_http.pid /tmp/__kiriko_sub.raw' \
        >/dev/null 2>&1 || true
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
        die "经代理拉订阅失败（容器 $FETCH_CONTAINER / 代理 $FETCH_PROXY）；确认 proxy 容器在跑，或用 --direct-fetch"
    fi
fi
[[ -s "$WORK/sub.raw" ]] || die "订阅返回空内容"

# 订阅可能是 base64（vmess://… 列表），也可能是直接的 clash yaml。
if grep -q '^proxies:' "$WORK/sub.raw"; then
    log "订阅已是 clash yaml，跳过 subconverter"
    cp "$WORK/sub.raw" "$WORK/converted.yaml"
else
    log "交给 subconverter 转 clash"
    # subconverter 自己出网会被订阅域名挡（直连 403），所以不把外链交给它：
    # 先把订阅内容落到 FETCH_CONTAINER，用容器里的 python 起个临时 http 服务，
    # subconverter 只在 compose 内网去取。两边都不需要访问外网。
    docker exec -i "$FETCH_CONTAINER" sh -c 'cat > /tmp/__kiriko_sub.raw' < "$WORK/sub.raw" \
        || die "把订阅内容写进 $FETCH_CONTAINER 失败"
    # 端口可能被上一次残留的 http.server 占着：从 $SERVE_PORT 起逐个试，
    # 每试一个就自检一次「容器内能不能把这个文件读出来」，读得出才算起好了。
    SERVED=""
    for p in $(seq "$SERVE_PORT" $((SERVE_PORT + 9))); do
        docker exec -i "$FETCH_CONTAINER" sh -c \
            "nohup python3 -m http.server $p --directory /tmp >/dev/null 2>&1 & echo \$! > /tmp/__kiriko_http.pid"
        sleep 1
        if docker exec "$FETCH_CONTAINER" python3 -c '
import sys, urllib.request
urllib.request.urlopen(sys.argv[1], timeout=5).read()
' "http://127.0.0.1:$p/__kiriko_sub.raw" >/dev/null 2>&1; then
            SERVED="http://$FETCH_CONTAINER:$p/__kiriko_sub.raw"
            SERVE_PORT="$p"
            break
        fi
        docker exec "$FETCH_CONTAINER" sh -c \
            'kill "$(cat /tmp/__kiriko_http.pid)" 2>/dev/null; rm -f /tmp/__kiriko_http.pid' || true
    done
    [[ -n "$SERVED" ]] || die "在 $FETCH_CONTAINER 里起临时 http 服务失败（试了 $SERVE_PORT..$((SERVE_PORT + 9)) 都不通）"

    # 宿主端口交给 docker 随机分配：固定 25500 一旦有残留容器占着，
    # 新容器起不来、请求却打到旧容器上（表现为莫名其妙的 400）
    SUBCONV_CID="$(docker run -d --rm --network "$NETWORK" -p "127.0.0.1::25500" "$SUBCONV_IMAGE")" \
        || die "启动 subconverter 失败（镜像 $SUBCONV_IMAGE 拉不到？）"
    SUBCONV_PORT=""
    for _ in $(seq 1 20); do
        SUBCONV_PORT="$(docker port "$SUBCONV_CID" 25500/tcp 2>/dev/null | head -1 | sed 's/.*://')"
        [[ -n "$SUBCONV_PORT" ]] && break
        sleep 1
    done
    [[ -n "$SUBCONV_PORT" ]] || die "拿不到 subconverter 的宿主端口"
    READY=0
    for _ in $(seq 1 30); do
        if curl -fsS -o /dev/null "http://127.0.0.1:$SUBCONV_PORT/version" 2>/dev/null; then READY=1; break; fi
        sleep 1
    done
    (( READY )) || die "subconverter 30 秒内没起来（宿主端口 $SUBCONV_PORT）"

    ENC="$(printf '%s' "$SERVED" | python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.stdin.read().strip(),safe=""))')" \
        || die "urlencode 失败（需要 python3）"
    printf 'url = "http://127.0.0.1:%s/sub?target=clash&url=%s&emoji=false&udp=true&tfo=false&new_name=true"\n' \
        "$SUBCONV_PORT" "$ENC" \
        | curl -fsSL --max-time 120 -K - -o "$WORK/converted.yaml" \
        || die "subconverter 转换失败（400 且 body 为 No nodes were found 表示当前订阅格式这个版本解析不了）"
fi

# 抽 proxies: 段（顶层键，到下一个小写字母开头的顶层键为止）
if ! awk '
    /^proxies:[[:space:]]*$/ { f = 1; print; next }
    f && /^[A-Za-z_]/        { f = 0 }
    f                        { print }
' "$WORK/converted.yaml" > "$WORK/nodes.new"; then
    die "抽取 proxies 段失败"
fi
[[ -s "$WORK/nodes.new" ]] || die "转换结果里没有 proxies 段"

COUNT="$(grep -cE '^[[:space:]]*-[[:space:]]' "$WORK/nodes.new" || true)"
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
