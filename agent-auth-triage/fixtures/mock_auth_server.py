#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mock 鉴权服务端：用于验证 triage 脚本 --probe 分支的分类逻辑（非交付物的一部分）。

用法: python3 mock_auth_server.py <port> <mode>
mode: revoked | pending | ok
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1])
MODE = sys.argv[2]

RESPONSES = {
    "revoked": (401, {"code": "1006", "message": "API Key 无效或已撤销"}),
    "pending": (403, {"code": "1007", "message": "authorization_pending: 连接待激活"}),
    "ok": (200, {"code": 0, "message": "ok", "account": "acc_123"}),
}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        status, payload = RESPONSES[MODE]
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", PORT), H).serve_forever()
