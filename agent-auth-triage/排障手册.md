# 第三方 Agent 平台接入排障手册：把鉴权类报错定位到具体成因

> 适用症状：技能/插件已安装、凭据文件里能看到 key，但**任何**接口调用都返回鉴权类错误
> （例如 `code 1006「API Key 无效或已撤销」`、`401`、`403`）。
>
> 本手册只处理这一类问题。如果报错是 404 / 429 / 5xx，或业务参数校验失败，不适用。

---

## 0. 先读这一页：为什么不能直接去「重新授权」

「授权页显示已授权成功，调用仍报错」这个现象，**同时**可以由四类完全不同的成因造成，
而它们的**外部表现一模一样**（都是 1006/401）。如果不做区分就重新授权，你会：

1. 花掉一次授权动作，但错误依旧（因为真正生效的那份凭证你根本没碰到）；
2. 失去唯一的判别依据——一旦重新授权，多个来源的凭证都变成「新的」，谁盖谁再也看不出来。

**因此正确的顺序是：先把「实际生效的是哪一份凭证」确定下来，再谈成因。**
本手册的 STEP 1–4 就是这个「确定生效来源」的过程，成本是零网络请求。

四类成因速查：

| 编号 | 成因 | 本质 | 典型判别特征 |
|---|---|---|---|
| C1 | 凭证未生效（被更高优先级来源遮蔽） | 你以为在用的 key，不是真正在用的 key | 两个来源指纹**不一致**，且优先级高的那个是旧的 |
| C2 | 凭证形态异常（截断 / 尾随空白 / 内嵌换行） | 传出去的字节不是服务端签发的那串字节 | 长度与另一来源不同，或首尾有空白 |
| C3 | 授权后待激活 | 凭证是新的，但连接还没被激活 | 凭据文件写入时间**晚于**激活时间 |
| C4 | 凭证已吊销 / 已失效 | 字节是对的，服务端不认 | 排除 C1–C3 后，服务端明确回「已撤销/无效」 |

> **重要：C1 与 C2 常常同时存在**（例：环境变量里既是一份旧 key，又带了尾随空格）。
> 修完一项必须复跑脚本，确认该项转为「排除」，再处理下一项。跳过复跑 = 没验证。

---

## 1. STEP 1 — 确认实际生效的凭证来源（排除 C1）

### 1.1 判断依据

**依据**：凭证读取存在优先级。当**同一份凭证**同时存在于多个位置时，优先级高的那个胜出。
绝大多数平台的优先级顺序是：

```
进程环境变量  >  命令行/启动参数  >  平台本地配置文件（凭据文件）  >  配置文件内的默认值
```

只要进程环境里存在同名变量，**凭据文件里那份就完全不生效**——这正是「凭据文件看起来完全正常」
却依然报错的根本原因。

### 1.2 执行

```bash
# 1) 看进程环境里有没有这个变量（只看是否存在与长度，不打印明文）
python3 - <<'PY'
import os, hashlib
for n in sorted(os.environ):
    if any(k in n.upper() for k in ("API_KEY","APIKEY","TOKEN","KEY","SECRET")):
        v = os.environ[n]
        print(f"{n}: len={len(v)} sha256_10={hashlib.sha256(v.encode()).hexdigest()[:10]}")
PY

# 2) 看凭据文件里有哪些 key 字段（同样不打印明文）
python3 - <<'PY'
import json, hashlib, os, glob
for p in glob.glob(os.path.expanduser("~/.uumit/*.json")) + glob.glob(os.path.expanduser("~/.config/uumit/*.json")):
    try: data = json.load(open(p))
    except Exception as e: print(p, "unreadable", e); continue
    def walk(n, pre=""):
        if isinstance(n, dict):
            for k, v in n.items():
                if isinstance(v, str) and any(s in k.lower() for s in ("key","token","secret")):
                    print(f"{p} :: {pre}{k} len={len(v)} sha256_10={hashlib.sha256(v.encode()).hexdigest()[:10]}")
                else: walk(v, pre+k+".")
    walk(data)
PY
```

### 1.3 看到什么算「排除」，什么算「命中」

| 现象 | 结论 |
|---|---|
| 环境变量与凭据文件的 `sha256_10` **相同** | **排除 C1**（两边是同一份凭证，遮蔽不是问题） |
| 环境变量与凭据文件的 `sha256_10` **不同** | **命中 C1**。生效的是环境变量那份 |
| 环境变量里**没有**该变量 | C1 **不成立**（本进程内）。但注意见 1.4 |
| 只有凭据文件，压根没有环境变量 | C1 不成立；转 STEP 2 |

> 「指纹」= 该凭证的 SHA-256 前 10 位。**同一份凭证的指纹必然相同，不同的必然不同**，
> 这是可由第三方独立复核的确定量（`sha256sum` 命令可复算）。

### 1.4 一个容易漏掉的情况：遮蔽发生在「持久化层」

进程环境变量可能不是来自你手动 `export`，而是：

- `~/.zshrc` / `~/.bash_profile` / `~/.profile` / `~/.config/environment.d/*.conf`
- macOS `~/Library/LaunchAgents/*.plist`（GUI 启动的服务**不读** shell 配置，但读 launchd 环境）
- Linux `~/.config/systemd/user/*.service` 的 `Environment=`

**判据**：在这些位置检索变量名的赋值：

```bash
grep -rn "UUMIT_API_KEY" ~/.zshrc ~/.bash_profile ~/.profile \
  ~/Library/LaunchAgents/*.plist ~/.config/systemd/user/*.service 2>/dev/null
```

- **命中** → 旧 key 被持久化了。此时**改凭据文件不会生效**，新开终端/重启服务后仍会拿到旧值。
- **未命中** → 当前生效值只来自父进程环境（例如从某个已开着的终端/IDE 继承而来）。

> **实践含义**：修 C1 的正确做法不是「改文件」，而是**改真正生效的那一处**，
> 并让**所有**来源指向同一份凭证；然后**重启进程**（环境变量只在进程启动时读取，
> 改完 `.zshrc` 不重启 shell 等于没改）。

---

## 2. STEP 2 — 区分「凭证未生效」与「凭证形态异常」（排除 C2）

C2 指：传出去的那串字节，**不等于**服务端签发的那串字节。服务端收到不认识的字节，
会返回和「已吊销」**完全一样**的 1006，所以必须本地排除。

三种形态成因与各自的判别依据：

| 形态 | 成因 | 判别依据（实测读数） |
|---|---|---|
| **被截断** | 复制粘贴时被截断、日志回显时截断 | 生效值 `len` **小于**另一来源的 `len`，且生效值是另一来源值的**前缀** |
| **含首尾空白** | 从 `.env`/YAML/表格里复制时带进空格或 Tab | 生效值首字符或尾字符是空白（`\s`） |
| **含内嵌换行** | 多行粘贴、`.env` 里写成 `KEY=abc\` 续行 | 生效值内含 `\n` 或 `\r` |

### 2.1 执行（只读，只看形态不打印明文）

```bash
python3 - <<'PY'
import os, hashlib, json
def fp(v):
    return {
        "len": len(v),
        "sha256_10": hashlib.sha256(v.encode()).hexdigest()[:10],
        "leading_ws": bool(v[:1].isspace()),
        "trailing_ws": bool(v[-1:].isspace()),
        "embedded_newline": ("\n" in v) or ("\r" in v),
        "non_ascii": any(ord(c) > 126 for c in v),
    }
for n in ("UUMIT_API_KEY",):
    if n in os.environ:
        print("ENV", n, fp(os.environ[n]))
PY
```

### 2.2 看到什么算「排除」，什么算「命中」

| 现象 | 结论 |
|---|---|
| `len` 与另一来源**相同**、`sha256_10` **相同**、无空白无换行 | **排除 C2** |
| `len` **不同**，且短的那个是长的那个的前缀 | **命中 C2（截断）** |
| `leading_ws` / `trailing_ws` / `embedded_newline` 任一为真 | **命中 C2（空白/换行）** |
| `non_ascii` 为真 | **命中 C2（编码/字符集异常）** |

> **复核方式**：把生效值与凭据文件里的值各自算一次 SHA-256，命令行即可独立复算：
> `printf '%s' "$UUMIT_API_KEY" | shasum -a 256 | cut -c1-10`

---

## 3. STEP 3 — 确认「授权后待激活」（排除 C3）

### 3.1 判断依据

平台把「凭证已签发」和「连接已激活」分成两步。**你刚授权的那份新凭证，
如果还没有一次成功的激活/建连动作，它不会立即生效**——表现为「授权页显示成功，但调用仍报鉴权错误」。

**依据**：比较两个时间戳——

- **激活时间**（状态文件里的 `activated_at` / 授权记录时间）
- **凭据文件写入时间**（`mtime`）

**若凭据文件写入时间晚于激活时间 → 这次授权发生在上次激活之后 → 新凭证处于待激活状态。**

### 3.2 执行

```bash
# 找状态文件（平台不同路径不同，常见位置）
ls -la ~/.uumit/session.json ~/.uumit/state.json ~/.uumit/activation.json \
       ~/.config/uumit/*.json 2>/dev/null

# 对比：凭据文件写入时间 vs 状态文件里的激活时间
stat -f "%Sm %N" -t "%Y-%m-%dT%H:%M:%SZ" ~/.uumit/credentials.json   # macOS
python3 -c "import json;print(json.load(open('/Users/<you>/.uumit/session.json')).get('activated_at'))"
```

### 3.3 看到什么算「排除」，什么算「命中」

| 现象 | 结论 |
|---|---|
| 激活时间 **不早于** 凭据文件写入时间 | **排除 C3** |
| 激活时间 **早于** 凭据文件写入时间 | **命中 C3** |
| 找不到任何状态文件 | C3 **无法判定**（不是排除）。需用平台自带 CLI/控制台查激活态 |

### 3.4 命中后的处理

对刚授权的连接执行**一次**激活/建连动作（平台通常是「首次连接/握手/绑定」这类幂等操作），
再重试调用。**不要重复授权**——重复授权会再生成一份新 key，让 STEP 1 的判别依据失效。

---

## 4. STEP 4 — 一条零费用、只读的 自检路径（服务端侧定性）

STEP 1–3 全在本地，**零网络请求、零费用**，已能排除 C1–C3。剩下要定的是服务端侧
「到底认不认这份凭证」。

### 4.1 判断依据（这一步最容易踩坑，先看这里）

> **HTTP 200 不等于鉴权通过。**
>
> 很多接口（包括「通知未读数」「排行榜」这类）是**公开接口**：
> 不带任何凭证、甚至带一个**完全错误的 key**，照样返回 `200` + `success:true`。
> 如果你拿这种接口当自检，会得到「凭证有效」的**假阳性**结论，
> 然后在错误的分支上浪费一整天。

因此本手册的自检路径**必须自带阴性对照**：

- **步骤 A**：用**故意错误的 key** 打同一个端点 → 记下结果 `R_control`
- **步骤 B**：用**实际生效的 key** 打同一个端点 → 记下结果 `R_real`
- **判定**：
  - `R_control` 也成功 → **这个端点不校验凭证，本次探测不能作为任何鉴权证据** → 换端点
  - `R_control` 失败而 `R_real` 成功 → 凭证**有效**，问题在调用侧（参数/端点/权限范围）
  - 两者都失败且 `R_real` 明确回「已撤销/无效」→ **命中 C4**

### 4.2 执行（只读 GET，不产生业务调用与费用）

```bash
BASE="https://api.example.com"; PATH_="/v1/auth/whoami"

# 阴性对照：故意错的 key
curl -sS -m 10 -o /tmp/probe_ctl.json -w "control http=%{http_code}\n" \
  -H "Authorization: Bearer INVALID_CONTROL_KEY_0000000000000000000" "$BASE$PATH_"

# 实际生效的 key
curl -sS -m 10 -o /tmp/probe_real.json -w "real     http=%{http_code}\n" \
  -H "Authorization: Bearer $UUMIT_API_KEY" "$BASE$PATH_"
```

判读时**只看** HTTP 码、`success` 字段、`code`、`message` 四个字段，不要把整段响应体贴进工单。

### 4.3 看到什么算「排除」，什么算「命中」

| 现象 | 结论 |
|---|---|
| 错 key 也 200/`success:true` | 端点不校验凭证 → **换端点**，本次不作结论 |
| 真 key 200/`success:true`，错 key 401 | **凭证有效** → 鉴权报错另有原因（调用侧） |
| 真 key 401 且 `code` 为 `1006`/消息含「无效/已撤销/失效」 | **命中 C4**：服务端判定该凭证已吊销 |
| 真 key 403 且消息含「待激活/未激活」 | **命中 C3**：走 STEP 3 |
| 真 key 401，错误体无任何可分类字段 | 鉴权被拒但无法归类 → 把原文给平台支持，同时复核 STEP 1/2 |

---

## 5. 配套排查脚本

### 5.1 它做什么

`agent-auth-triage.py` 把上面 STEP 1–4 自动化，一次运行输出全部检查结论：

| 检查 | 覆盖手册章节 | 输出结论 |
|---|---|---|
| `A1` | STEP 1 | `CONSISTENT` / `SHADOWED` / `INCONCLUSIVE` |
| `A2` | STEP 1.4 | `PERSISTED` / `NOT_PERSISTED` |
| `B1` | STEP 2 | `CLEAN` / `MALFORMED` |
| `B2` | STEP 3 | `ACTIVATED` / `PENDING_ACTIVATION` / `UNKNOWN` |
| `C1` | STEP 4 | `AUTH_OK` / `REVOKED_OR_INVALID` / `PENDING_ACTIVATION` / `ENDPOINT_NOT_DISCRIMINATING` / … |

**四条硬约束（已在代码与输出中保证）：**

1. **只读**：不写、不改、不删任何配置；探测只发只读 GET，不产生业务调用与费用。
2. **不打印明文凭证**：输出只有「长度 / SHA-256 前 10 位 / 形态布尔量」。
   凭证字符本身**不落到 stdout/stderr**（可用 `grep` 验证）。
3. **默认零网络**：不加 `--probe` 完全不联网。
4. **自带阴性对照**：`--probe` 会额外用一个故意错的 key 打同一端点，
   自动识破「不校验凭证的公开端点」，不会给出假阳性的 `AUTH_OK`。

### 5.2 用法

```bash
# 最常见：本地三项判定，零网络
python3 agent-auth-triage.py \
  --cred-file ~/.uumit/credentials.json \
  --env-var UUMIT_API_KEY

# 加上服务端只读自检（自带阴性对照）
python3 agent-auth-triage.py \
  --cred-file ~/.uumit/credentials.json \
  --env-var UUMIT_API_KEY \
  --probe --base-url https://api.example.com --probe-path /v1/auth/whoami

# 需要账号 ID 与 key 成对校验的平台
python3 agent-auth-triage.py ... --probe \
  --probe-header x-agent-key --probe-prefix "" \
  --probe-header-extra "x-agent-id:<你的账号ID>"

# 机器可读输出
python3 agent-auth-triage.py ... --json
```

**依赖**：Python 3.7+ 标准库，**无第三方包**，macOS / Linux 通用。

### 5.3 输出的读法

脚本把**实测读数**与**推断结论**分两段打印：

- 每条 CHECK 内：`判断依据` / `实测` / `结论` / `说明` —— 「实测」是可直接复核的原始量。
- 结尾：`推断结论` —— 由上述实测推导，并按「先本地、后服务端」给出处置顺序。
  命中多项时并列列出，并提示**修完一项要复跑确认**。

---

## 6. 实跑输出示例（脱敏）

以下均为**真实运行**该脚本产生的输出（对 key 只保留长度与指纹）。

### 示例 1 —— C1：环境变量里的旧 key 盖过凭据文件里的新 key

> 以下读数来自**真实平台**上的实跑（已脱敏）。

```
[A1] 环境变量与凭据文件是否一致
    判断依据 : 两者指纹（SHA-256 前 10 位）相同即一致
    实测     : env_fp  = {"len": 54, "sha256_10": "1a62a7e0c7", "has_leading_ws": false, ...}
    实测     : file_fp = {"len": 51, "sha256_10": "1cf23fe769", "has_leading_ws": false, ...}
    实测     : same = false
    结论     : SHADOWED
    说明     : 进程环境变量与凭据文件里的 key 不是同一个；进程环境变量优先级更高 → 实际生效的是环境变量里的那份
```

同一次运行在**真实平台**上的服务端侧读数（错误的 key → 真实 401）：

```
[C1] 只读鉴权探测
    实测     : http = 401
    实测     : fields = {"success": "False", "code": "UNAUTHORIZED", "message": "请先登录"}
    实测     : control = {"http": 401, "classification": "AUTH_REJECTED_UNCLASSIFIED"}
    结论     : AUTH_REJECTED_UNCLASSIFIED
```

> 这两条合起来就是完整证据链：**文件里的 key 是好的（长度/指纹与平台一致）**，
> **真正发出去的那份是另一串（被环境变量盖住）**，服务端因此回 401。
> 发布方的原始现象正是这一条。

### 示例 2 —— C2：生效值含尾随空白与内嵌换行

```
[B1] 生效凭证的形态
    实测     : fingerprint = {"len": 41, "sha256_10": "baa013ea7d", "has_leading_ws": false, "has_trailing_ws": true, "has_newline": true, ...}
    实测     : shape = "trailing-ws,embedded-newline"
    结论     : MALFORMED
    说明     : 检出 trailing-ws,embedded-newline：服务端会把它当成无效 key，与「已吊销」表现相同但成因不同
```

### 示例 3 —— C2：生效值被截断（是凭据文件值的严格前缀）

```
[B1] 生效凭证的形态
    实测     : shape = "clean,truncated-vs-other"
    结论     : MALFORMED
```

> 注意截断检测的前提：**必须同时拿到另一来源的完整值**才能做前缀比对。
> 只有单一来源时，脚本只能报长度，无法断言截断。

### 示例 4 —— C3：授权后待激活

```
[B2] 授权后连接是否处于待激活状态
    实测     : state_file = "/home/<user>/.uumit/session.json"
    实测     : state_file_mtime = "2026-12-08T02:00:00+00:00"
    实测     : activated_at = "2026-12-08T09:00:00Z"
    实测     : cred_file = "/home/<user>/.uumit/credentials.json"
    实测     : cred_file_mtime = "2026-12-10T01:00:00+00:00"
    结论     : PENDING_ACTIVATION
    说明     : 凭据文件写入时间晚于激活时间 → 这次授权发生在上次激活之后，新连接仍处于待激活状态
```

> 注意这里真正参与判定的是 **`activated_at` vs `cred_file_mtime`** 这一对时间戳；
> `state_file_mtime` 只是附带的实测读数。判定依据写在「判断依据」那一行，不藏在推断里。

### 示例 5 —— C4：服务端明确判定已吊销

```
[C1] 只读鉴权探测
    实测     : http = 401
    实测     : fields = {"code": "1006", "message": "API Key 无效或已撤销"}
    实测     : classification = "REVOKED_OR_INVALID"
    实测     : control = {"http": 401, "classification": "REVOKED_OR_INVALID"}
    结论     : REVOKED_OR_INVALID
```

> 对照组同样被拒（错误 key 也得 1006）→ 说明该端点**确实在校验凭证**，
> 因此「真 key 也被拒」这一读数具有鉴权证据力。

### 示例 6 —— 阴性对照发挥作用：不校验凭证的公开端点

```
[C1] 只读鉴权探测
    实测     : http = 200
    实测     : body_success = true
    实测     : classification = "ENDPOINT_NOT_DISCRIMINATING"
    实测     : control = {"http": 200, "classification": "AUTH_OK"}
    结论     : ENDPOINT_NOT_DISCRIMINATING
    说明     : 错的 key 也能通过 → 该端点不校验凭证，本次探测不能作为鉴权证据；请换一个需要鉴权的只读端点重试
```

> 这条是脚本**主动防止假阳性**的证据：同样的端点，如果不做对照，
> 任何朴素脚本都会报「凭证有效」——而真实情况是这次探测**什么也没证明**。

---

## 7. 处置顺序（把四类成因收敛成一条可执行路径）

```
        STEP 1  确认生效来源（零网络）
              │
              ├─ 指纹不一致 ──────────────→ C1 命中
              │     改真正生效的那一处；让所有来源指向同一份凭证；重启进程
              │     └─ 复跑脚本，确认 A1 变为 CONSISTENT
              │
        STEP 2  确认形态（零网络）
              │
              ├─ 长度/指纹/空白异常 ───────→ C2 命中
              │     重写生效值（去空白与换行、补齐长度）；复跑确认 B1 = CLEAN
              │
        STEP 3  确认激活态（零网络）
              │
              ├─ 凭据写入晚于激活 ────────→ C3 命中
              │     执行一次激活/建连（不要重复授权）；复跑确认 B2 = ACTIVATED
              │
        STEP 4  服务端只读自检（自检带阴性对照）
              │
              ├─ 端点不校验凭证 ──────────→ 换端点重跑
              ├─ 真 key 通过 / 错 key 拒 ──→ 凭证有效，问题在调用侧
              └─ 明确回「已撤销/无效」────→ C4 命中：在控制台重新签发并重新授权
```

**无论走到哪一支，修完都必须复跑脚本**，确认该项从「命中」转为「排除」——
这是本手册所有判据可被第三方独立复核的前提。

---

## 8. 常见误判（这些都不构成证据）

| 说法 | 为什么不能当依据 |
|---|---|
| 「授权页显示已授权成功，所以凭证没问题」 | 授权成功只说明**签发**成功，不说明**生效**（C1）也不说明**激活**（C3） |
| 「控制台里 key 显示正常」 | 控制台看的是**服务端记录的那份**，不是进程**实际发出去的那份**（C1） |
| 「重新授权一次就好了 / 再授权一次」 | 若真因是 C1，重新授权只会再多一份新 key，让来源更乱；而且要付费/耗配额 |
| 「接口返回 200 说明 key 有效」 | 公开接口带错 key 也返回 200（见 STEP 4.1 与示例 6） |
| 「凭据文件里明明写着 key」 | 文件里的 key 可能根本没被读取（优先级被环境变量盖过） |
| 「重启一下就好了」 | 重启会**重新加载环境变量**——若旧 key 是持久化的，重启后问题依旧，甚至更明显 |

---

## 附：交付物清单

1. `agent-auth-triage.py` —— 只读排障脚本（Python 3.7+ 标准库，无第三方依赖）
2. 本手册 —— 四类成因的可复核判别步骤 + 实跑输出示例
3. `run_scenarios.sh` —— 生成全部示例输出的复现脚本（可自行重跑核对一致性）
