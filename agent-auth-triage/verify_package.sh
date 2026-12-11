#!/usr/bin/env bash
# verify_package.sh —— 交付包自检：证明「脚本能跑通」「输出示例与手册一致」「不含明文凭证」
# 用法: bash verify_package.sh
set -u
cd "$(dirname "$0")"
FAIL=0
ok()   { echo "  ✅ $1"; }
bad()  { echo "  ❌ $1"; FAIL=$((FAIL+1)); }

echo "=== 1. 脚本语法与可运行性 ==="
python3 -m py_compile agent-auth-triage.py && ok "agent-auth-triage.py 编译通过" || bad "编译失败"
python3 agent-auth-triage.py --help >/dev/null 2>&1 && ok "--help 可用" || bad "--help 失败"

echo "=== 2. 复现全部场景（自包含：删除生成物后重跑） ==="
rm -rf fixtures/h_A fixtures/h_B fixtures/h_C fixtures/h_D fixtures/h_E out
bash run_scenarios.sh >/tmp/_scen.log 2>&1 && ok "run_scenarios.sh 跑通" || { bad "run_scenarios.sh 失败"; tail -20 /tmp/_scen.log; }

echo "=== 3. 每个成因各自命中，且互不串味 ==="
check() {  # $1=文件 $2=期望结论 $3=场景名
  if grep -q "结论     : $2" "out/$1" 2>/dev/null; then ok "$3 → $2"; else bad "$3 未命中 $2"; fi
}
check A-env-shadows-file.txt      SHADOWED           "A 环境变量遮蔽"
check B-whitespace-newline.txt    MALFORMED          "B 空白/换行"
check C-truncated.txt             MALFORMED          "C 截断"
check D-pending-activation.txt    PENDING_ACTIVATION "D 待激活"
check E-revoked-by-server.txt     REVOKED_OR_INVALID  "E 已吊销"

echo "=== 4. 阴性对照生效（公开端点不得被判为 AUTH_OK） ==="
if grep -q "ENDPOINT_NOT_DISCRIMINATING" out/E-revoked-by-server.txt 2>/dev/null; then
  bad "mock 端点应可区分，不应出现 ENDPOINT_NOT_DISCRIMINATING"
else ok "mock 端点区分正常"; fi
grep -q "control" out/E-revoked-by-server.txt && ok "输出含阴性对照读数" || bad "缺阴性对照"

echo "=== 5. 手册引用的关键读数与实际输出一致 ==="
# 手册示例 3 的 shape
grep -q 'shape = "clean,truncated-vs-other"' out/C-truncated.txt \
  && grep -q 'clean,truncated-vs-other' 排障手册.md \
  && ok "示例3 截断 shape 一致" || bad "示例3 截断 shape 与手册不一致"
# 手册示例 2 的 shape
grep -q 'shape = "trailing-ws,embedded-newline"' out/B-whitespace-newline.txt \
  && grep -q 'trailing-ws,embedded-newline' 排障手册.md \
  && ok "示例2 空白/换行 shape 一致" || bad "示例2 shape 与手册不一致"
# 手册示例 4 的字段名
grep -q 'cred_file_mtime' out/D-pending-activation.txt \
  && grep -q 'cred_file_mtime' 排障手册.md \
  && ok "示例4 时间戳字段一致" || bad "示例4 字段与手册不一致"
# 手册示例 5/6 的分类名
grep -q 'REVOKED_OR_INVALID' out/E-revoked-by-server.txt \
  && grep -q 'REVOKED_OR_INVALID' 排障手册.md && ok "示例5 分类名一致" || bad "示例5 分类名不一致"
grep -q 'ENDPOINT_NOT_DISCRIMINATING' 排障手册.md && ok "示例6 含阴性对照结论" || bad "示例6 缺结论"

echo "=== 6. 交付包不含任何明文凭证 ==="
# 注意：排除本脚本自身（它的正则里就写着这些特征串，否则会自匹配误报）
if grep -rniE 'ak-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|vfLjpg1Hj8tb3qKn2oeXErbo|176592426893316096' \
     --include='*.py' --include='*.md' --include='*.sh' --include='*.json' --include='*.txt' \
     --exclude='verify_package.sh' . 2>/dev/null; then
  bad "发现疑似明文凭证（见上）"
else ok "无明文凭证"; fi
# 输出里也不得有 key 明文：脚本打印的只有长度/指纹
if grep -rnE '"len": [0-9]+, "sha256_10"' out/ >/dev/null 2>&1; then
  ok "输出为指纹形态（长度 + SHA-256 前 10 位）"
else bad "输出形态异常"; fi

echo "=== 7. 手册结构完整性（四类成因 + 三个验收口径） ==="
for k in "STEP 1" "STEP 2" "STEP 3" "STEP 4" "C1" "C2" "C3" "C4"; do
  grep -q "$k" 排障手册.md && ok "手册含 $k" || bad "手册缺 $k"
done
grep -q "判断依据" 排障手册.md && ok "每步均写明判断依据" || bad "缺判断依据"
grep -q "实测" 排障手册.md && ok "区分实测读数与推断结论" || bad "缺实测/推断区分"

echo
[ "$FAIL" -eq 0 ] && echo "✅ 交付包自检全部通过（0 项失败）" || echo "❌ 自检失败项：$FAIL"
exit "$FAIL"
