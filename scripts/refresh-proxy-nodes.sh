#!/usr/bin/env bash
# refresh-proxy-nodes.sh — 从订阅链接刷新 mihomo 的 nodes.yaml
#
# 背景：服务器上 mihomo 的节点是 nodes.yaml 里的静态快照，节点到期/失效就断了，
# 而 compose 的重启策略救不了「节点没了」。这个脚本把刷新变成一条可复现的命令。
#
# 流程：读 sub.url → 拉订阅（经 proxy 走代理）→ 把**原始内容**交给 subconverter →
#       抽出 proxies: 段 → 原子替换 nodes.yaml → 重启 proxy 容器。
#
# ⚠️ subconverter 只吃原始订阅内容（base64 的 vmess/vless 列表）。先 base64 解码
# 再喂会返回 400 "No nodes were found!"。实测：原始 10,976 B → 200 / 5 节点；
# 解码后 8,231 B → 400。别"顺手先解一下"，这是一个反直觉的坑。
#
# 已知限制：当前订阅 36 条（31 vless + 4 vmess + 1 hysteria2），这台机器上的
# subconverter 快照只解析出 5 条（4 vmess + 1 hysteria2）——31 条 vless（含
# xhttp / reality）它不认。可用池就是这 5 条。MIN_NODES=3 合适，别调高：
# 调高会让每次刷新都失败，宁可保留还能用的旧节点。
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
    [[ -n "$SUBCONV_CID" ]] && docker rm -f "$SUBCONV_CID" >/dev/null 2>&1 || true
    rm -rf "$WORK"
}
trap cleanup EXIT

URL="$(tr -d '\r\n' < "$SUB_FILE")"
[[ -n "$URL" ]] || die "$SUB_FILE 是空的"

log "拉订阅（来源 $SUB_FILE，内容不打印）"
if (( DIRECT_FETCH )); then
    log "取订阅：宿主机直连"
    curl -fsSL --max-time 60 -o "$WORK/sub.raw" "$URL" \
        || die "直连拉订阅失败（订阅域名常对直连返 403，试试去掉 --direct-fetch）"
else
    log "取订阅：经 $FETCH_CONTAINER 走 $FETCH_PROXY"
    # URL 通过 stdin 传进去，不进 argv：宿主机 ps 看不到订阅地址
    if ! printf '%s' "$URL" | docker exec -i -e FETCH_PROXY_URL="$FETCH_PROXY" "$FETCH_CONTAINER" sh -c '
        cat > /tmp/__kiriko_sub_url
        trap "rm -f /tmp/__kiriko_sub_url" EXIT
        curl -fsSL --max-time 60 -x "$FETCH_PROXY_URL" "$(cat /tmp/__kiriko_sub_url)"
    ' > "$WORK/sub.raw"; then
        die "经代理拉订阅失败：要么 $FETCH_CONTAINER 里 $FETCH_PROXY 不通，要么订阅本身已失效/需要换 UA。先跑 docker exec $FETCH_CONTAINER curl -sI -x $FETCH_PROXY https://www.google.com 看代理通不通；订阅只允许直连时用 --direct-fetch"
    fi
fi
[[ -s "$WORK/sub.raw" ]] || die "订阅返回空内容"

# 订阅可能是 base64（vmess://… 列表），也可能是直接的 clash yaml。
if grep -q '^proxies:' "$WORK/sub.raw"; then
    log "订阅已是 clash yaml，跳过 subconverter"
    cp "$WORK/sub.raw" "$WORK/converted.yaml"
else
    log "交给 subconverter 转 clash"
    # subconverter 自己**没有代理**：让它直接拉订阅域名只会 403，它回 400
    # 「No nodes were found」。订阅内容上面已经经代理取到 $WORK/sub.raw，所以这里
    # 直接把它拷进 subconverter 的工作目录 /base，用本地路径当 url 参数——
    # 转换这一步不再需要外网，也不用 --network host 把 25500 摊到 0.0.0.0。
    SUBCONV_CID="$(docker run -d --rm -p 127.0.0.1:25500:25500 "$SUBCONV_IMAGE")" \
        || die "启动 subconverter 失败（镜像 $SUBCONV_IMAGE 拉不到？）"
    docker cp "$WORK/sub.raw" "$SUBCONV_CID:/base/sub.raw" >/dev/null \
        || die "把订阅拷进 subconverter 失败"
    READY=0
    for _ in $(seq 1 30); do
        if curl -fsS -o /dev/null "http://127.0.0.1:25500/version" 2>/dev/null; then READY=1; break; fi
        sleep 1
    done
    (( READY )) || die "subconverter 30 秒内没起来"

    # 请求参数用 curl 的 `-K -` 从 stdin 读，argv 与 shell 历史里都不出现订阅链接。
    # url 指向容器内的本地副本 /base/sub.raw（百分号编码成 %2Fbase%2Fsub.raw）。
    printf 'url = "http://127.0.0.1:25500/sub?target=clash&url=%%2Fbase%%2Fsub.raw&emoji=false&udp=true&tfo=false&new_name=true"\n' \
        | curl -fsSL --max-time 120 -K - -o "$WORK/converted.yaml" \
        || die "subconverter 转换失败（400 且 body 为 No nodes were found 表示这个版本解析不了该订阅格式）"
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

# 只数 proxies: 段的**顶层**列表项（两个空格 + "- "）。用宽松的
# `^[[:space:]]*-` 会把 ws-opts 之类的嵌套列表也数进来，MIN_NODES 会偏松。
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
        | sed -E 's/(password|uuid|auth|psk|server|servername|sni|Host|path|public-key|short-id|obfs-password|token|key):[^,}]*/\1: <redacted>/g'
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
