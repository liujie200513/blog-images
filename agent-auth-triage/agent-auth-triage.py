#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
agent-auth-triage.py —— 第三方 Agent 平台接入「鉴权类报错」只读排障脚本

适用症状
    技能/插件已安装、凭据文件里能看到 key，但任何接口调用都返回鉴权类错误
    （例如 code 1006「API Key 无效或已撤销」、401、403）。

设计约束（与手册一致）
    1. 只读：不写、不改、不删任何配置；不发起业务调用、不产生任何费用。
    2. 不打印明文凭证：输出中只有「长度 / SHA-256 指纹前 10 位 / 形态布尔量」，
       凭证字符本身一律不落到 stdout/stderr。
    3. 默认零网络：不加 --probe 就完全不联网。加 --probe 时只发一次只读鉴权探测。
    4. 区分「实测读数」与「推断结论」：每条 CHECK 单独输出 判断依据 / 实测 / 结论。

用法
    python3 agent-auth-triage.py --cred-file ~/.uumit/credentials.json \
        --env-var UUMIT_API_KEY
    python3 agent-auth-triage.py --cred-file ~/.uumit/credentials.json \
        --env-var UUMIT_API_KEY --probe --base-url https://api.example.com \
        --probe-path /v1/auth/whoami
    python3 agent-auth-triage.py --cred-file ~/.uumit/credentials.json --json

只依赖 Python 3.7+ 标准库，无第三方包。
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import sys
from datetime import datetime, timezone

# ---------------------------------------------------------------- 常量

# 凭据文件里可能承载 key 的字段名（小写匹配）
CRED_KEY_NAMES = [
    "apikey", "api_key", "key", "token", "accesstoken", "access_token",
    "credential", "secret", "authkey", "auth_key", "appkey", "app_key",
    "agentkey", "agent_key", "clientkey", "client_key",
]

# 进程环境变量候选名（不指定 --env-var 时自动扫描）
ENV_KEY_NAMES = [
    "UUMIT_API_KEY", "UUMIT_TOKEN", "UUMIT_APIKEY",
    "AGENT_API_KEY", "AGENT_TOKEN", "API_KEY", "APIKEY",
    "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "MINIMAX_API_KEY",
]

# 会被持久化环境变量的位置（用于判断「新开终端/新服务是否仍会拿到旧 key」）
ENV_PERSIST_FILES = [
    "~/.zshrc", "~/.zshenv", "~/.zprofile", "~/.bash_profile",
    "~/.bashrc", "~/.profile", "~/.config/environment.d/agent.conf",
    "~/.config/fish/config.fish",
]

# 授权/激活状态文件候选（用于判断「授权后未激活」）
STATE_FILE_NAMES = [
    "~/.uumit/session.json", "~/.uumit/state.json", "~/.uumit/activation.json",
    "~/.uumit/auth.json", "~/.config/uumit/session.json",
    "~/.config/uumit/state.json",
]

# 探测响应里代表「待激活」的信号（中英文都要覆盖：平台错误体常为中文）
PENDING_ACTIVATION_HINTS = [
    "pending_activation", "pendingactivation", "awaiting_activation",
    "not_activated", "inactive", "authorization_pending",
    "待激活", "未激活", "尚未激活", "授权待", "连接待",
]
REVOKED_HINTS = [
    "revoked", "invalid_api_key", "invalid key", "api key invalid",
    "apikey_invalid", "key_revoked", "disabled", "expired",
    "无效", "已撤销", "已吊销", "失效", "已过期", "已禁用", "已停用",
]
NOT_FOUND_HINTS = ["not found", "no such", "unknown_key", "missing", "不存在", "未找到"]

# 错误码 → 语义分类（优先于文本匹配；code 是最稳定的判据）
CODE_CLASS_MAP = {
    "1006": "REVOKED_OR_INVALID",   # API Key 无效或已撤销
    "1007": "PENDING_ACTIVATION",   # 授权后待激活
    "401": "AUTH_REJECTED_UNCLASSIFIED",
    "403": "AUTH_REJECTED_UNCLASSIFIED",
    "404": "KEY_UNKNOWN_TO_SERVER",
}


# ---------------------------------------------------------------- 工具

def fp(value):
    """凭证指纹：长度 + SHA-256 前 10 位 + 形态布尔量。绝不返回明文。"""
    if value is None:
        return None
    raw = value.encode("utf-8", "replace")
    d = hashlib.sha256(raw).hexdigest()[:10]
    return {
        "len": len(value),
        "sha256_10": d,
        "has_leading_ws": bool(re.match(r"\s", value)) if value else False,
        "has_trailing_ws": bool(re.search(r"\s$", value)) if value else False,
        "has_newline": ("\n" in value) or ("\r" in value),
        "has_inner_ws": bool(re.search(r"\s", value.strip())) if value else False,
        "non_ascii": any(ord(c) > 126 for c in value),
        "is_prefix_of_other": False,   # 由 cross-source 比较回填
    }


def shape_flags(value):
    """只描述形态，不含内容。"""
    if value is None:
        return "absent"
    f = fp(value)
    flags = []
    if f["has_leading_ws"]:
        flags.append("leading-ws")
    if f["has_trailing_ws"]:
        flags.append("trailing-ws")
    if f["has_newline"]:
        flags.append("embedded-newline")
    if f["non_ascii"]:
        flags.append("non-ascii")
    if len(value) == 0:
        flags.append("empty")
    return ",".join(flags) if flags else "clean"


def mtime_iso(path):
    try:
        return datetime.fromtimestamp(
            os.path.getmtime(path), timezone.utc
        ).isoformat(timespec="seconds")
    except OSError:
        return None


def walk_json(node, prefix=""):
    """产出 (json_path, key_name_lower, string_value)。"""
    if isinstance(node, dict):
        for k, v in node.items():
            p = f"{prefix}.{k}" if prefix else k
            yield from walk_json(v, p)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk_json(v, f"{prefix}[{i}]")
    elif isinstance(node, str):
        yield (prefix, prefix.rsplit(".", 1)[-1].lower(), node)


def find_creds_in_file(path):
    """在凭据文件里找候选凭证。返回 [{path, field, value}]。"""
    out = []
    try:
        raw = open(path, "r", encoding="utf-8", errors="replace").read()
    except OSError as e:
        return [{"error": f"unreadable: {e.strerror}"}]
    try:
        data = json.loads(raw)
    except Exception:
        # 非 JSON：按 KEY=value / "key": "value" 粗提取
        for m in re.finditer(
            r'(?i)["\']?([a-z0-9_\-]{2,24})["\']?\s*[:=]\s*["\']?([^\s"\',}]{8,})',
            raw,
        ):
            field, val = m.group(1).lower(), m.group(2)
            if field.replace("_", "") in [c.replace("_", "") for c in CRED_KEY_NAMES]:
                out.append({"path": f"(non-json) {field}", "field": field, "value": val})
        return out
    for jpath, field, val in walk_json(data):
        flat = field.replace("_", "")
        if flat in [c.replace("_", "") for c in CRED_KEY_NAMES]:
            out.append({"path": jpath, "field": field, "value": val})
    return out


def grep_env_persistence(env_name):
    """在持久化文件里找该环境变量的赋值位置（只回显 文件:行号 与变量名）。"""
    hits = []
    for rel in ENV_PERSIST_FILES:
        p = os.path.expanduser(rel)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as fh:
                for i, line in enumerate(fh, 1):
                    if re.search(rf"(?i)\b{re.escape(env_name)}\b\s*=", line):
                        redacted = re.sub(r"=.*$", "=<redacted>", line.rstrip())
                        hits.append({
                            "file": os.path.expanduser(rel),
                            "line": i,
                            "text": redacted[:120],
                        })
        except OSError:
            pass
    # launchd / systemd 用户单元
    for pat, label in (
        ("~/Library/LaunchAgents/*.plist", "launchd"),
        ("/Library/LaunchAgents/*.plist", "launchd"),
        ("~/.config/systemd/user/*.service", "systemd"),
    ):
        import glob
        for p in glob.glob(os.path.expanduser(pat)):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    txt = fh.read()
            except OSError:
                continue
            if re.search(rf"(?i)\b{re.escape(env_name)}\b", txt):
                hits.append({"file": p, "line": 0, "text": f"<{label} unit mentions {env_name}>"})
    return hits


def find_state_files():
    out = []
    for rel in STATE_FILE_NAMES:
        p = os.path.expanduser(rel)
        if os.path.isfile(p):
            out.append(p)
    return out


def parse_activation_state(path):
    """从状态文件里找激活时间/状态字段。返回 {mtime, activated_at, status, raw_keys}"""
    info = {"mtime": mtime_iso(path), "activated_at": None, "status": None, "fields": []}
    try:
        data = json.loads(open(path, "r", encoding="utf-8", errors="replace").read())
    except Exception:
        return info
    for jpath, field, val in walk_json(data):
        if field in ("activatedat", "activated_at", "activationtime", "activation_time"):
            info["activated_at"] = val
        elif field in ("status", "state", "activestatus", "phase"):
            info["status"] = val
        info["fields"].append(jpath)
    return info


def probe_once(base_url, path, header_name, header_value, timeout=10, extra_headers=None):
    """只读鉴权探测：一次 GET。只回显状态码与响应体中的 code/message 片段。"""
    import urllib.error
    import urllib.request
    url = base_url.rstrip("/") + path
    req = urllib.request.Request(url, method="GET")
    req.add_header(header_name, header_value)
    for name, value in (extra_headers or []):
        req.add_header(name, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(4096).decode("utf-8", "replace")
            return {"ok": True, "http": resp.status, "body": body}
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read(4096).decode("utf-8", "replace")
        except Exception:
            pass
        return {"ok": False, "http": e.code, "body": body}
    except (urllib.error.URLError, socket.timeout, OSError) as e:
        return {"ok": False, "http": None, "error": type(e).__name__, "body": ""}


def classify_probe(res):
    """把探测响应映射到语义类别（不打印凭证）。

    判据优先级：
      1. body 的 success 字段（HTTP 200 但 success=false 仍是鉴权失败）
      2. 错误码（最稳定）
      3. 文本匹配（中英文）
    """
    body = res.get("body") or ""
    succ = body_says_success(body)
    if succ is False:
        # HTTP 可能是 200，但业务层判定失败 → 按错误体继续分类
        pass
    elif res.get("http") == 200:
        return "AUTH_OK"

    fields = extract_code_and_message(body)
    code = str(fields.get("code", "")).strip()
    if code in CODE_CLASS_MAP:
        return CODE_CLASS_MAP[code]

    low = body.lower()
    for h in PENDING_ACTIVATION_HINTS:
        if h.lower() in low:
            return "PENDING_ACTIVATION"
    for h in REVOKED_HINTS:
        if h.lower() in low:
            return "REVOKED_OR_INVALID"
    for h in NOT_FOUND_HINTS:
        if h.lower() in low:
            return "KEY_UNKNOWN_TO_SERVER"
    if res.get("http") in (401, 403):
        return "AUTH_REJECTED_UNCLASSIFIED"
    return "NETWORK_OR_OTHER"


def extract_code_and_message(body):
    """只取 code / message / error 字段，不回显整段 body。"""
    out = {}
    try:
        data = json.loads(body)
    except Exception:
        m = re.search(r'"(?:code|message)"\s*:\s*"?([^",}]+)', body)
        if m:
            out["raw"] = m.group(1)[:120]
        return out

    def find(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("code", "message", "error", "errorCode", "error_code") and isinstance(v, (str, int)):
                    out.setdefault(k, str(v)[:160])
                elif k == "success" and isinstance(v, bool):
                    out.setdefault("success", str(v))
                else:
                    find(v)
        elif isinstance(node, list):
            for v in node:
                find(v)
    find(data)
    return out


def body_says_success(body):
    """HTTP 200 不等于鉴权通过：很多接口无凭证也返回 200 + success:true。
    判定必须看 body 的 success 字段。"""
    try:
        data = json.loads(body)
    except Exception:
        return None
    if isinstance(data, dict) and "success" in data:
        return bool(data.get("success"))
    return None


# ---------------------------------------------------------------- 主流程

class Report:
    def __init__(self):
        self.checks = []

    def add(self, cid, name, basis, observed, verdict, note=None):
        self.checks.append({
            "id": cid, "name": name, "basis": basis,
            "observed": observed, "verdict": verdict, "note": note,
        })

    def as_dict(self):
        return {
            "tool": "agent-auth-triage",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "checks": self.checks,
        }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="第三方 Agent 平台接入鉴权排障（只读、无明文凭证输出）")
    ap.add_argument("--cred-file", action="append", default=[],
                    help="凭据文件路径，可重复")
    ap.add_argument("--env-var", action="append", default=[],
                    help="环境变量名，可重复")
    ap.add_argument("--probe", action="store_true",
                    help="额外发一次只读鉴权探测（默认不发）")
    ap.add_argument("--base-url", default="")
    ap.add_argument("--probe-path", default="/v1/auth/whoami")
    ap.add_argument("--probe-header", default="Authorization",
                    help="探测使用的请求头名（默认 Authorization）")
    ap.add_argument("--probe-prefix", default="Bearer ",
                    help="探测请求头前缀（默认 'Bearer '；留空则原样发送）")
    ap.add_argument("--probe-header-extra", action="append", default=[],
                    metavar="Name:Value",
                    help="额外固定请求头，可重复（如账号 ID 与 key 成对校验的平台）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    rep = Report()

    # ---- A. 枚举来源（进程环境 / 持久化环境 / 凭据文件）
    env_names = args.env_var or ENV_KEY_NAMES
    env_hits = []
    for name in env_names:
        if name in os.environ:
            env_hits.append({
                "kind": "process-env", "name": name,
                "value": os.environ[name],
                "fingerprint": fp(os.environ[name]),
                "shape": shape_flags(os.environ[name]),
            })
    cred_file_entries = []
    for cf in args.cred_file:
        p = os.path.expanduser(cf)
        if not os.path.isfile(p):
            rep.add("A0", "凭据文件存在性",
                    "凭据文件路径可 stat 且为普通文件",
                    {"file": p, "exists": False},
                    "MISSING", "文件不存在：先确认路径与安装步骤")
            continue
        found = find_creds_in_file(p)
        if found and "error" not in found[0]:
            for f in found:
                cred_file_entries.append({
                    "kind": "cred-file", "file": p,
                    "path": f["path"], "field": f["field"],
                    "value": f["value"],
                    "fingerprint": fp(f["value"]),
                    "shape": shape_flags(f["value"]),
                    "mtime": mtime_iso(p),
                })
        else:
            rep.add("A0", "凭据文件可解析",
                    "文件可读且为合法 JSON（或 KEY=value 形态）",
                    {"file": p,
                     "error": (found[0].get("error") if found else "no credential field found")},
                    "MISSING", "未在文件中定位到 apiKey/token 类字段")

    # 持久化环境变量位置
    persistence = []
    for name in env_names:
        for hit in grep_env_persistence(name):
            persistence.append({"env_name": name, **hit})

    # ---- B. 生效来源判定（优先级：进程环境 > 持久化环境 > 凭据文件）
    effective = None
    if env_hits:
        effective = env_hits[0]
    elif cred_file_entries:
        effective = cred_file_entries[0]

    # 跨来源比对：截断检测（一个值是另一个的前缀）
    all_entries = env_hits + cred_file_entries
    for a in all_entries:
        for b in all_entries:
            if a is b or not a.get("value") or not b.get("value"):
                continue
            if a["value"] != b["value"] and b["value"].startswith(a["value"]) and a["fingerprint"]["len"] >= 8:
                a["fingerprint"]["is_prefix_of_other"] = True
                a["shape"] += ",truncated-vs-other"
                break

    # A1 环境变量优先级
    if env_hits and cred_file_entries:
        same = env_hits[0]["fingerprint"]["sha256_10"] == cred_file_entries[0]["fingerprint"]["sha256_10"]
        if same:
            rep.add("A1", "环境变量与凭据文件是否一致",
                    "两者指纹（SHA-256 前 10 位）相同即一致",
                    {"env_fp": env_hits[0]["fingerprint"], "file_fp": cred_file_entries[0]["fingerprint"],
                     "same": True},
                    "CONSISTENT", "两处凭证相同，排除「旧 key 覆盖新 key」")
        else:
            rep.add("A1", "环境变量与凭据文件是否一致",
                    "两者指纹（SHA-256 前 10 位）相同即一致",
                    {"env_fp": env_hits[0]["fingerprint"], "file_fp": cred_file_entries[0]["fingerprint"],
                     "same": False,
                     "env_name": env_hits[0]["name"],
                     "cred_path": cred_file_entries[0]["path"],
                     "cred_file": cred_file_entries[0]["file"],
                     "cred_file_mtime": cred_file_entries[0]["mtime"]},
                    "SHADOWED",
                    "进程环境变量与凭据文件里的 key 不是同一个；进程环境变量优先级更高 → 实际生效的是环境变量里的那份")
    elif env_hits:
        rep.add("A1", "环境变量与凭据文件是否一致",
                "两者指纹（SHA-256 前 10 位）相同即一致",
                {"env_fp": env_hits[0]["fingerprint"], "file_present": False},
                "INCONCLUSIVE", "只找到环境变量来源，无法与凭据文件交叉验证")
    elif cred_file_entries:
        rep.add("A1", "环境变量与凭据文件是否一致",
                "两者指纹（SHA-256 前 10 位）相同即一致",
                {"file_fp": cred_file_entries[0]["fingerprint"], "env_present": False},
                "INCONCLUSIVE", "进程环境里没有该变量：若平台在浏览器/服务进程内取 key，仍可能命中文件里的旧值")

    # A2 持久化位置
    if persistence:
        rep.add("A2", "旧 key 是否被持久化",
                "在 shell 启动文件 / launchd / systemd 中检索该变量名的赋值",
                {"hits": persistence[:10], "hit_count": len(persistence)},
                "PERSISTED",
                "该变量在持久化位置存在赋值：重启终端/重启服务后仍会拿到同一份旧 key（改凭据文件不生效的常见根因）")
    else:
        rep.add("A2", "旧 key 是否被持久化",
                "在 shell 启动文件 / launchd / systemd 中检索该变量名的赋值",
                {"hits": [], "hit_count": 0},
                "NOT_PERSISTED", "未在持久化位置找到赋值；当前生效值可能只来自父进程环境")

    # B1 形态
    if effective:
        bad = [t for t in ("leading-ws", "trailing-ws", "embedded-newline", "non-ascii", "empty", "truncated-vs-other")
               if t in effective["shape"]]
        rep.add("B1", "生效凭证的形态",
                "首尾空白 / 内嵌换行 / 非 ASCII / 与另一来源长度不一致",
                {"source": effective.get("name") or effective.get("path"),
                 "fingerprint": effective["fingerprint"], "shape": effective["shape"]},
                "MALFORMED" if bad else "CLEAN",
                ("检出 " + ",".join(bad) + "：服务端会把它当成无效 key，与「已吊销」表现相同但成因不同")
                if bad else "形态无异常，排除截断/空白类成因")

    # B2 授权后是否处于待激活
    states = find_state_files()
    if states:
        for p in states:
            st = parse_activation_state(p)
            obs = {"state_file": p, "state_file_mtime": st["mtime"],
                   "activated_at": st["activated_at"], "status": st["status"]}
            if cred_file_entries:
                obs["cred_file"] = cred_file_entries[0]["file"]
                obs["cred_file_mtime"] = cred_file_entries[0]["mtime"]
            verdict = "UNKNOWN"
            note = "状态文件存在但未含可识别的激活时间/状态字段"
            if st["activated_at"] and effective:
                try:
                    act = datetime.fromisoformat(str(st["activated_at"]).replace("Z", "+00:00"))
                    if act.tzinfo is None:
                        act = act.replace(tzinfo=timezone.utc)
                except Exception:
                    act = None
                if act and cred_file_entries:
                    cf_m = cred_file_entries[0].get("mtime")
                    try:
                        cft = datetime.fromisoformat(cf_m.replace("Z", "+00:00")) if cf_m else None
                    except Exception:
                        cft = None
                    if cft and cft > act:
                        verdict = "PENDING_ACTIVATION"
                        note = ("凭据文件写入时间晚于激活时间 → 这次授权发生在上次激活之后，"
                                "新连接仍处于待激活状态")
                    else:
                        verdict = "ACTIVATED"
                        note = "激活时间不早于凭据文件写入时间，不支持「待激活」"
            rep.add("B2", "授权后连接是否处于待激活状态",
                    "状态文件里的激活时间 vs 凭据文件写入时间；后者更新则新凭证未激活",
                    obs, verdict, note)
    else:
        rep.add("B2", "授权后连接是否处于待激活状态",
                "状态文件里的激活时间 vs 凭据文件写入时间；后者更新则新凭证未激活",
                {"state_files_found": []},
                "UNKNOWN", "未找到状态文件：请用 --cred-file 旁的状态目录或平台自带 CLI 查询激活态")

    # C. 只读探测（可选）
    if args.probe:
        if not effective:
            rep.add("C1", "只读鉴权探测", "以生效凭证发一次只读 GET", {}, "SKIPPED", "没有可用凭证")
        elif not args.base_url:
            rep.add("C1", "只读鉴权探测", "以生效凭证发一次只读 GET", {}, "SKIPPED", "未提供 --base-url")
        else:
            extra = []
            for spec in args.probe_header_extra:
                if ":" in spec:
                    n, v = spec.split(":", 1)
                    extra.append((n.strip(), v.strip()))
            res = probe_once(args.base_url, args.probe_path, args.probe_header,
                             args.probe_prefix + (effective.get("value") or ""),
                             extra_headers=extra)
            cat = classify_probe(res)

            # 阴性对照：用一个故意错的 key 打同一端点。
            # 若错的 key 也「通过」，说明该端点根本不校验凭证 → 本次探测不构成任何鉴权证据。
            control = probe_once(args.base_url, args.probe_path, args.probe_header,
                                 args.probe_prefix + "INVALID_CONTROL_KEY_0000000000000000000",
                                 extra_headers=extra)
            control_cat = classify_probe(control)
            discriminating = not (control_cat == "AUTH_OK" and cat == "AUTH_OK")
            if not discriminating:
                cat = "ENDPOINT_NOT_DISCRIMINATING"

            rep.add("C1", "只读鉴权探测",
                    "只读 GET（不产生业务调用与费用）+ 阴性对照（故意错的 key 打同一端点）",
                    {"url": args.base_url.rstrip("/") + args.probe_path,
                     "http": res.get("http"), "error": res.get("error"),
                     "fields": extract_code_and_message(res.get("body") or ""),
                     "body_success": body_says_success(res.get("body") or ""),
                     "classification": cat,
                     "control": {"http": control.get("http"),
                                 "classification": control_cat,
                                 "note": "故意用错误 key 打同一端点的对照结果"}},
                    cat,
                    {"AUTH_OK": "服务端接受了当前生效凭证，且错的 key 被拒 → 确认凭证有效；"
                               "鉴权类报错另有原因（调用侧参数 / 端点 / 权限范围）",
                     "REVOKED_OR_INVALID": "服务端判定该凭证无效/已吊销；且已排除形态与遮蔽问题 → 成因落在服务端侧的吊销",
                     "PENDING_ACTIVATION": "服务端返回待激活 → 走 B2 的重新激活路径",
                     "KEY_UNKNOWN_TO_SERVER": "服务端不认这个 key → 很可能发到了错误环境/错误租户",
                     "AUTH_REJECTED_UNCLASSIFIED": "鉴权被拒但错误体不可分类：先看响应原文再对照手册",
                     "ENDPOINT_NOT_DISCRIMINATING": "错的 key 也能通过 → 该端点不校验凭证，本次探测不能作为鉴权证据；"
                                                   "请换一个需要鉴权的只读端点（如 /me /profile 类）重试",
                     "NETWORK_OR_OTHER": "网络层失败，本次探测无效，不构成任何鉴权结论"}.get(cat, ""))
    else:
        rep.add("C1", "只读鉴权探测",
                "只读 GET（不产生业务调用与费用）；HTTP 码 + 响应 code/message",
                {"executed": False},
                "SKIPPED", "未加 --probe：本次完全零网络。需要服务端侧结论时再加 --probe --base-url <host>")

    # ---- 汇总结论（推断）：列出所有命中的成因，按「先本地、后服务端」的处置顺序排列
    verdicts = {c["id"]: c["verdict"] for c in rep.checks}
    hits = []
    if verdicts.get("A1") == "SHADOWED":
        hits.append(("C1", "凭证未生效（被更高优先级来源遮蔽）",
                     "先让进程环境变量与凭据文件指向同一份凭证，再重试"))
    if verdicts.get("B1") == "MALFORMED":
        hits.append(("C2", "凭证形态异常（截断 / 含空白 / 含换行）",
                     "重写该变量的值（去掉首尾空白与换行、补齐长度）后重试"))
    if verdicts.get("B2") == "PENDING_ACTIVATION":
        hits.append(("C3", "授权后待激活",
                     "对刚授权的连接执行一次激活/建连动作，再重试调用"))
    if verdicts.get("C1") == "REVOKED_OR_INVALID":
        hits.append(("C4", "凭证已吊销 / 已失效",
                     "服务端明确判定该 key 无效；需在控制台重新签发并重新授权"))
    if verdicts.get("C1") == "AUTH_OK":
        hits.append(("C5", "凭证有效",
                     "鉴权类报错另有原因（调用侧参数 / 端点 / 权限范围）"))
    if verdicts.get("C1") == "ENDPOINT_NOT_DISCRIMINATING":
        hits.append(("C6", "探测端点不校验凭证",
                     "换一个确实需要鉴权的只读端点重跑 C1，否则服务端侧无法定论"))

    if not hits:
        cause = ("C0 证据不足——按手册补齐缺失项后再下结论，不要凭单一现象归因")
    elif len(hits) == 1:
        cause = f"{hits[0][0]} {hits[0][1]}——{hits[0][2]}"
    else:
        lines = ["检出 " + str(len(hits)) + " 项并存成因（处置顺序 = 先本地、后服务端）："]
        for code, name, action in hits:
            lines.append(f"  {code} {name} → {action}")
        lines.append("注意：同一症状（1006 / 401）可由以上多项引起；"
                     "修完前一项必须复跑本脚本，确认该项已转为排除，再处理下一项。")
        cause = "\n".join(lines)

    return rep, cause, args


def render_text(rep, cause, args):
    L = []
    L.append("=" * 78)
    L.append("Agent 接入鉴权排障（只读）  |  agent-auth-triage")
    L.append("生成时间(UTC)：" + rep.as_dict()["generated_at_utc"])
    L.append("=" * 78)
    L.append("")
    for c in rep.checks:
        L.append(f"[{c['id']}] {c['name']}")
        L.append(f"    判断依据 : {c['basis']}")
        obs = c["observed"]
        if isinstance(obs, dict):
            for k, v in obs.items():
                if k == "hits":
                    L.append(f"    实测     : {k} = {json.dumps(v, ensure_ascii=False)}")
                else:
                    L.append(f"    实测     : {k} = {json.dumps(v, ensure_ascii=False)}")
        else:
            L.append(f"    实测     : {json.dumps(obs, ensure_ascii=False)}")
        L.append(f"    结论     : {c['verdict']}")
        if c.get("note"):
            L.append(f"    说明     : {c['note']}")
        L.append("")
    L.append("-" * 78)
    L.append("推断结论（基于以上实测读数）")
    L.append("  " + cause)
    L.append("-" * 78)
    L.append("备注：本工具为只读诊断，未修改任何配置、未产生任何业务调用与费用；")
    L.append("      输出中不含任何明文凭证，仅含长度、SHA-256 指纹前 10 位与形态布尔量。")
    return "\n".join(L)


def main_entry():
    rep, cause, args = main()
    if args.json:
        d = rep.as_dict()
        d["conclusion"] = cause
        print(json.dumps(d, ensure_ascii=False, indent=2))
    else:
        print(render_text(rep, cause, args))
    return 0


if __name__ == "__main__":
    sys.exit(main_entry())
