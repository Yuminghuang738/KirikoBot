#!/usr/bin/env bash
# refresh-proxy-nodes.sh — 从订阅链接刷新 mihomo 的 nodes.yaml
#
# 背景：服务器上 mihomo 的节点是 nodes.yaml 里的静态快照，节点到期/失效就断了，
# 而 compose 的重启策略救不了「节点没了」。这个脚本把刷新变成一条可复现的命令。
#
# 流程：读 sub.url → 拉订阅 → （必要时）base64 解码 → subconverter 转 clash →
#       抽出 proxies: 段 → 原子替换 nodes.yaml → 重启 proxy 容器。
#
# 安全边界（硬编码）：
#   * 订阅链接只从 $SUB_FILE 读，**不接受命令行参数、不打印、不进日志**
#   * 转换在临时目录里做，退出即清
#   * 新节点少于 $MIN_NODES 个时**不覆盖**现有 nodes.yaml（保留还能用的旧节点），退出码 3
#   * 覆盖前把旧文件备份成 nodes.yaml.bak.<时间戳>
#
# 用法：
#   scripts/refresh-proxy-nodes.sh [--dry-run] [--no-restart] [--min-nodes N]
#
# 依赖：curl、docker；宿主机上要有可用的 subconverter 镜像（见 SUBCONV_IMAGE）。
set -euo pipefail

PROXY_DIR="${PROXY_DIR:-/root/kirikobot/proxy}"
SUB_FILE="${SUB_FILE:-$PROXY_DIR/sub.url}"
NODES_FILE="${NODES_FILE:-$PROXY_DIR/nodes.yaml}"
COMPOSE_DIR="${COMPOSE_DIR:-/root/kirikobot}"
SERVICE="${SERVICE:-proxy}"
# subconverter 镜像：默认钉一个版本标签；生产上想钉 digest 就覆盖这个变量。
SUBCONV_IMAGE="${SUBCONV_IMAGE:-tindy2013/subconverter:0.9.0}"
MIN_NODES="${MIN_NODES:-3}"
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
if ! curl -fsSL --max-time 60 -o "$WORK/sub.raw" "$URL"; then
    die "拉订阅失败：网络不通或订阅已失效"
fi
[[ -s "$WORK/sub.raw" ]] || die "订阅返回空内容"

# 订阅可能是 base64（vmess://… 列表），也可能是直接的 clash yaml。
if grep -q '^proxies:' "$WORK/sub.raw"; then
    log "订阅已是 clash yaml，跳过 subconverter"
    cp "$WORK/sub.raw" "$WORK/converted.yaml"
else
    log "交给 subconverter 转 clash"
    SUBCONV_CID="$(docker run -d --rm -p 127.0.0.1:25500:25500 "$SUBCONV_IMAGE")" \
        || die "启动 subconverter 失败（镜像 $SUBCONV_IMAGE 拉不到？）"
    READY=0
    for _ in $(seq 1 30); do
        if curl -fsS -o /dev/null "http://127.0.0.1:25500/version" 2>/dev/null; then READY=1; break; fi
        sleep 1
    done
    (( READY )) || die "subconverter 30 秒内没起来"

    # 用 python 做 urlencode，避免把长订阅链接塞进 shell 拼接里出错
    ENC="$(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1],safe=""))' "$URL")" \
        || die "urlencode 失败（需要 python3）"
    curl -fsSL --max-time 120 -o "$WORK/converted.yaml" \
        "http://127.0.0.1:25500/sub?target=clash&url=$ENC&emoji=false&udp=true&tfo=false&new_name=true" \
        || die "subconverter 转换失败"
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

COUNT="$(grep -cE '^[[:space:]]*-[[:space:]]' "$WORK/nodes.new" || true)"
log "解析到 $COUNT 个节点（阈值 $MIN_NODES）"

if (( COUNT < MIN_NODES )); then
    err "节点数 $COUNT < $MIN_NODES，疑似订阅格式变了（xhttp/reality 之类认不全）"
    err "保留现有 $NODES_FILE 不动；如需强制覆盖，用 --min-nodes 0"
    exit 3
fi

if (( DRY_RUN )); then
    log "dry-run：不写 $NODES_FILE、不重启 $SERVICE"
    head -3 "$WORK/nodes.new" | sed -E 's/(password|uuid|server|servername|sni):[^,}]*/\1: <redacted>/g'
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
    if docker logs --since 30s "$(docker compose -f "$COMPOSE_DIR/docker-compose.yml" ps -q "$SERVICE")" 2>&1 \
        | grep -qiE 'level=error|parse error|failed to'; then
        err "mihomo 启动日志里有错误，请人工看：docker logs --since 2m <proxy 容器>"
        err "回滚：cp $NODES_FILE.bak.$TS $NODES_FILE && cd $COMPOSE_DIR && docker compose restart $SERVICE"
        exit 4
    fi
    log "重启完成，日志未见 error"
fi

log "完成：$COUNT 个节点"
