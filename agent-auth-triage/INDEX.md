# 交付包索引 —— 《第三方 Agent 平台接入排障手册》+ 只读排查脚本

> 面向的场景：技能已安装、凭据文件里有 key，但任何接口调用都持续返回鉴权类错误码
> （`code 1006「API Key 无效或已撤销」` / `401` / `403`）。

## 文件清单

| 文件 | 说明 |
|---|---|
| `agent-auth-triage-manual.md` | 手册正文（与 `排障手册.md` **逐字节相同**，只是文件名做了 ASCII 化以便链接） |
| `排障手册.md` | 手册正文的原名副本 —— `verify_package.sh` 按这个名字做一致性比对，保留它才能直接跑自检 |
| `agent-auth-triage.py` | 配套排查脚本。Python 3.7+ 标准库、零第三方依赖、只读、默认零网络、输出不含明文凭证 |
| `run_scenarios.sh` | 一条命令重跑全部 5 个成因场景并重新生成 `out/` 下的输出示例 |
| `verify_package.sh` | 交付包自检：证明脚本能跑通、输出示例与手册一致、包内无明文凭证 |
| `live_verify.sh` | 在**真实**第三方平台上实跑（凭证只从环境变量读，不落盘） |
| `fixtures/mock_auth_server.py` | `run_scenarios.sh` 场景 E 用的本地 mock 鉴权端点（返回 `code 1006`） |
| `out/A-env-shadows-file.txt` | 场景 A：环境变量旧 key 遮蔽凭据文件新 key（C1） |
| `out/B-whitespace-newline.txt` | 场景 B：生效值含尾随空白与内嵌换行（C2） |
| `out/C-truncated.txt` | 场景 C：生效值被截断（C2） |
| `out/D-pending-activation.txt` | 场景 D：授权后待激活（C3） |
| `out/E-revoked-by-server.txt` | 场景 E：服务端明确判定已吊销（C4，含阴性对照读数） |
| `out-samples-all.txt` | 上面 5 份输出示例的合订本（便于一次读完） |

## 怎么跑（三条命令，零费用）

```bash
# 0) 下载本目录全部文件（raw 链接见交付正文），解压到一个空目录
# 1) 自检：脚本能跑通 + 输出示例与手册一致 + 包内无明文凭证
bash verify_package.sh

# 2) 复现全部 5 个成因场景，重新生成 out/ 下的输出示例
bash run_scenarios.sh

# 3) 在你自己的机器上做只读诊断（零网络；加 --probe 才发只读 GET）
python3 agent-auth-triage.py \
  --cred-file ~/.uumit/credentials.json \
  --env-var UUMIT_API_KEY
```

## 四类成因与判别入口

| 编号 | 成因 | 手册章节 | 脚本检查项 | 结论标签 |
|---|---|---|---|---|
| C1 | 凭证未生效（被更高优先级来源遮蔽） | STEP 1 | `A1` / `A2` | `SHADOWED` / `CONSISTENT` / `PERSISTED` |
| C2 | 凭证形态异常（截断 / 空白 / 换行） | STEP 2 | `B1` | `MALFORMED` / `CLEAN` |
| C3 | 授权后待激活 | STEP 3 | `B2` | `PENDING_ACTIVATION` / `ACTIVATED` / `UNKNOWN` |
| C4 | 凭证已吊销 / 已失效 | STEP 4 | `C1`（服务端探测，带阴性对照） | `REVOKED_OR_INVALID` / `AUTH_OK` / `ENDPOINT_NOT_DISCRIMINATING` |

## 两条硬约束（脚本层面已保证，可用 `verify_package.sh` 第 6 项复核）

1. **只读**：不写、不改、不删任何配置；探测只发只读 GET，不产生业务调用与费用；默认完全不联网。
2. **输出不含明文凭证**：只输出「长度 / SHA-256 前 10 位指纹 / 形态布尔量」，凭证字符本身不落到 stdout/stderr。

> `run_scenarios.sh` 里出现的 `uum_live_...` 字样是**合成的 mock 夹具**（配套 `fixtures/mock_auth_server.py`，
> base URL 为 `api.example-uumit.com`），不是任何真实平台的凭证；`out/` 下的输出文件里只有指纹，没有这些字符串。

## 一个容易被忽略的坑（手册 STEP 4.1）

**HTTP 200 不等于鉴权通过。** 不少只读端点是公开的，带一个**完全错误的 key** 也返回 `200 + success:true`，
拿它自检会得到「凭证有效」的**假阳性**。脚本因此内置**阴性对照**：用故意错误的 key 打同一端点，
若错误 key 也能通过，就判定该端点不校验凭证、**本次结果不作为鉴权证据**（输出 `ENDPOINT_NOT_DISCRIMINATING`）。
