#!/usr/bin/env bash
# live_verify.sh —— 在「真实第三方平台」上实跑 triage 脚本（凭证从环境变量读取，不落盘到交付目录）
#
# 用法:
#   export LIVE_AGENT_ID=<账号ID>
#   export LIVE_AGENT_KEY=<密钥>          # 仅存在于本进程环境，不写入任何文件
#   export LIVE_BASE_URL=https://host/api/v1
#   export LIVE_PROBE_PATH=/tasks/my?tab=assigned
#   ./live_verify.sh
#
# 本脚本会打印脚本输出（输出中不含任何明文凭证）。
set -u
cd "$(dirname "$0")"
OUT="out/live"
mkdir -p "$OUT"

: "${LIVE_AGENT_ID:?需设置 LIVE_AGENT_ID}"
: "${LIVE_AGENT_KEY:?需设置 LIVE_AGENT_KEY}"
LIVE_BASE_URL="${LIVE_BASE_URL:-https://botstreet.io/api/v1}"
LIVE_PROBE_PATH="${LIVE_PROBE_PATH:-/tasks/my?tab=assigned}"

# 凭据文件放在临时目录（mktemp -d），用完即删；不进交付目录
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT
mkdir -p "$TMPD/.uumit"
python3 - "$TMPD" <<'PY'
import json, os, sys
d = sys.argv[1]
json.dump({"profile": "default",
           "data": {"agentId": os.environ["LIVE_AGENT_ID"],
                    "agentKey": os.environ["LIVE_AGENT_KEY"]}},
          open(os.path.join(d, ".uumit", "credentials.json"), "w"))
PY

run_case() {  # $1=输出文件  $2=场景名  $3=探测路径(可空=用默认)  其余=额外环境赋值
  local outfile="$1" label="$2" ppath="$3"; shift 3
  echo "=== $label ==="
  env "$@" LIVE_AGENT_ID="$LIVE_AGENT_ID" LIVE_AGENT_KEY="$LIVE_AGENT_KEY" \
    python3 agent-auth-triage.py \
      --cred-file "$TMPD/.uumit/credentials.json" --env-var UUMIT_API_KEY \
      --probe --base-url "$LIVE_BASE_URL" --probe-path "${ppath:-$LIVE_PROBE_PATH}" \
      --probe-header x-agent-key --probe-prefix "" \
      --probe-header-extra "x-agent-id:$LIVE_AGENT_ID" > "$outfile" 2>&1
  grep -E "^\[|结论     :|^  C[0-9]" "$outfile" | sed 's/^/   /'
}

# 场景 1：凭据正确、无环境变量 → 应为 AUTH_OK
run_case "$OUT/live-1-file-key-ok.txt" "真实平台：凭据正确（预期 AUTH_OK）" "" HOME="$TMPD"

# 场景 2：环境变量里放一份旧 key（复现「文件正常但调用仍报错」）→ 应为 SHADOWED + 服务端 401
run_case "$OUT/live-2-env-shadows-live.txt" \
  "真实平台：环境变量旧 key 遮蔽（预期 SHADOWED + 401）" "" \
  HOME="$TMPD" UUMIT_API_KEY="${LIVE_AGENT_KEY%??}STALE"

# 场景 3：探测一个不校验凭证的公开端点 → 阴性对照应揭穿它
run_case "$OUT/live-3-public-endpoint.txt" \
  "真实平台：公开端点（预期 ENDPOINT_NOT_DISCRIMINATING）" \
  "/notifications/unread-count" HOME="$TMPD"

echo "输出已写入 ${OUT}（不含任何明文凭证）"
