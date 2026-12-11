#!/usr/bin/env bash
# run_scenarios.sh —— 为手册生成「每个成因各一个」的输出示例（全部实跑）
set -u
cd "$(dirname "$0")"
OUT="out"
mkdir -p "$OUT"

KEY_FULL='uum_live_7Kq2Wn9Zp4Rt8Yb3Mc6Vd1Hs5Fg0J'
KEY_OLD='uum_live_OLD_0000_1111_2222_3333_4444_5555'

mk_home() {  # $1 = 场景名  -> 生成独立的 HOME，保证各场景互不污染
  local h="fixtures/h_$1"
  rm -rf "$h"; mkdir -p "$h/.uumit"
  cat > "$h/.uumit/credentials.json" <<EOF
{
  "profile": "default",
  "data": {
    "apiKey": "$2",
    "baseUrl": "https://api.example-uumit.com"
  }
}
EOF
  echo "$h"
}

# 统一状态文件：activated_at 早于凭据文件写入时间 => 判为已激活
mk_state() {
  local h="$1" act="$2"
  cat > "$h/.uumit/session.json" <<EOF
{
  "activated_at": "$act",
  "status": "authorized"
}
EOF
}

# --- 场景 A：环境变量旧 key 遮蔽凭据文件新 key（发布方原始 bug） ---
h=$(mk_home A "$KEY_FULL"); mk_state "$h" "2026-12-09T10:15:00Z"
touch -t 202612090900 "$h/.uumit/credentials.json"; touch -t 202612091015 "$h/.uumit/session.json"
HOME="$PWD/$h" UUMIT_API_KEY="$KEY_OLD" python3 agent-auth-triage.py \
  --cred-file "$h/.uumit/credentials.json" --env-var UUMIT_API_KEY > "$OUT/A-env-shadows-file.txt" 2>&1

# --- 场景 B：生效凭证含尾随空白与内嵌换行（无环境变量，隔离形态成因） ---
# 注意：含换行的 key 必须用 python 精确写字节，shell 参数传递会吃掉换行
h="fixtures/h_B"; rm -rf "$h"; mkdir -p "$h/.uumit"
python3 - "$h" <<'PY'
import json, sys, os
h = sys.argv[1]
# 尾随两个空格 + 一个内嵌换行
bad = "uum_live_7Kq2Wn9Zp4Rt8Yb3Mc6Vd1Hs5Fg0J  \n"
json.dump({"profile": "default",
           "data": {"apiKey": bad, "baseUrl": "https://api.example-uumit.com"}},
          open(os.path.join(h, ".uumit", "credentials.json"), "w"))
PY
mk_state "$h" "2026-12-09T10:15:00Z"
touch -t 202612090900 "$h/.uumit/credentials.json"; touch -t 202612091015 "$h/.uumit/session.json"
HOME="$PWD/$h" python3 agent-auth-triage.py \
  --cred-file "$h/.uumit/credentials.json" --env-var UUMIT_API_KEY > "$OUT/B-whitespace-newline.txt" 2>&1

# --- 场景 C：生效凭证被截断（是凭据文件完整 key 的前缀） ---
h=$(mk_home C "$KEY_FULL"); mk_state "$h" "2026-12-09T10:15:00Z"
touch -t 202612090900 "$h/.uumit/credentials.json"; touch -t 202612091015 "$h/.uumit/session.json"
HOME="$PWD/$h" UUMIT_API_KEY="uum_live_7Kq2Wn9Zp4Rt" python3 agent-auth-triage.py \
  --cred-file "$h/.uumit/credentials.json" --env-var UUMIT_API_KEY > "$OUT/C-truncated.txt" 2>&1

# --- 场景 D：授权后待激活（凭据文件写入晚于激活时间） ---
h=$(mk_home D "$KEY_FULL"); mk_state "$h" "2026-12-08T09:00:00Z"
touch -t 202612100900 "$h/.uumit/credentials.json"; touch -t 202612081000 "$h/.uumit/session.json"
HOME="$PWD/$h" UUMIT_API_KEY="$KEY_FULL" python3 agent-auth-triage.py \
  --cred-file "$h/.uumit/credentials.json" --env-var UUMIT_API_KEY > "$OUT/D-pending-activation.txt" 2>&1

# --- 场景 E：服务端判定已吊销（mock 返回 1006） ---
h=$(mk_home E "$KEY_FULL"); mk_state "$h" "2026-12-09T10:15:00Z"
touch -t 202612090900 "$h/.uumit/credentials.json"; touch -t 202612091015 "$h/.uumit/session.json"
python3 fixtures/mock_auth_server.py 8951 revoked & MP=$!
sleep 1.2
HOME="$PWD/$h" UUMIT_API_KEY="$KEY_FULL" python3 agent-auth-triage.py \
  --cred-file "$h/.uumit/credentials.json" --env-var UUMIT_API_KEY \
  --probe --base-url http://127.0.0.1:8951 --probe-path /v1/auth/whoami > "$OUT/E-revoked-by-server.txt" 2>&1
kill $MP 2>/dev/null; wait $MP 2>/dev/null

echo "=== 各场景结论一览 ==="
for f in "$OUT"/[A-E]-*.txt; do
  echo "--- $(basename "$f") ---"
  grep -E "结论     :|^  C[0-9]" "$f" | sed 's/^/   /'
done
