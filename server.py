#!/usr/bin/env python3
"""captain-board 静态服务器 + 本地修改接口。

静态托管 index.html / tracking.html，同时提供 REST API 供 CLI agent 修改看板数据。

用法：
  python3 server.py                # 只读模式（默认，适合直接发布上线）
  WRITES=1 python3 server.py       # 开启写接口（本地给 CLI agent 用时加这个）
  API_TOKEN=xxx WRITES=1 python3 server.py   # 写接口需要 Authorization: Bearer xxx

数据文件：
  board=main     -> data.json          （产品队长 · 需求进度看板）
  board=tracking -> tracking-data.json （埋点小队 · 埋点进度看板）
"""
import json
import os
import re
import sys
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROOT = os.path.dirname(os.path.abspath(__file__))
WRITES = os.environ.get("WRITES", "") == "1"
API_TOKEN = os.environ.get("API_TOKEN", "")

BOARDS = {
    "main": os.path.join(ROOT, "data.json"),
    "tracking": os.path.join(ROOT, "tracking-data.json"),
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
}

_locks = {b: threading.Lock() for b in BOARDS}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_board(board):
    with open(BOARDS[board], encoding="utf-8") as f:
        return json.load(f)


def save_board(board, data):
    path = BOARDS[board]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    # 留一份上一次的备份，改错了可以手动回滚
    if os.path.exists(path):
        import shutil
        shutil.copy2(path, path + ".bak")
    os.replace(tmp, path)


def deep_merge(base, patch):
    """dict 递归合并；list 和标量直接整体替换。返回新对象，不改动入参。"""
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def json_bytes(obj, status=200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return status, {"Content-Type": "application/json; charset=utf-8",
                    "Content-Length": str(len(body))}, body


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # ---------- helpers ----------

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def _reply(self, status, headers, body):
        self.send_response(status)
        self._cors()
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, obj, status=200):
        s, h, b = json_bytes(obj, status)
        self._reply(s, h, b)

    def _error(self, status, msg, **extra):
        self._json(dict(error=msg, **extra), status)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return None, "请求体为空"
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8")), None
        except (ValueError, UnicodeDecodeError) as e:
            return None, f"JSON 解析失败：{e}"

    def _board(self):
        q = parse_qs(urlparse(self.path).query)
        b = (q.get("board") or ["main"])[0]
        if b not in BOARDS:
            self._error(400, f"未知 board：{b}，可选值：{', '.join(BOARDS)}")
            return None
        return b

    def _write_guard(self):
        """写操作前置检查。返回 True 表示放行。"""
        if not WRITES:
            self._error(403, "当前服务是只读模式。请用 WRITES=1 启动（本地开发：WRITES=1 python3 server.py）")
            return False
        if API_TOKEN and self.headers.get("Authorization") != f"Bearer {API_TOKEN}":
            self._error(401, "缺少或错误的 API Token，请求头需带 Authorization: Bearer <token>")
            return False
        return True

    def _find_row(self, board, rid):
        data = load_board(board)
        for r in data["rows"]:
            if r["id"] == rid or r.get("ident") == rid:
                return data, r
        return data, None

    # ---------- HTTP methods ----------

    def do_OPTIONS(self):
        self._reply(204, {"Content-Length": "0"}, b"")

    def do_GET(self):
        path = urlparse(self.path).path
        q = parse_qs(urlparse(self.path).query)

        # ---- API ----
        if path == "/api/data":
            b = self._board()
            if not b:
                return
            return self._json(load_board(b))
        if path == "/api/rows":
            b = self._board()
            if not b:
                return
            data = load_board(b)
            rows = data["rows"]
            status = q.get("status", [None])[0]
            ident = q.get("ident", [None])[0]
            if status:
                rows = [r for r in rows if r["status"] == status]
            if ident:
                rows = [r for r in rows if r.get("ident") == ident]
            return self._json({"title": data["title"], "generated_at": data["generated_at"], "count": len(rows), "rows": rows})
        if path == "/api/weeks":
            b = self._board()
            if not b:
                return
            return self._json(load_board(b)["weeks"])
        m = re.match(r"^/api/rows/([^/?]+)$", path)
        if m:
            b = self._board()
            if not b:
                return
            _, row = self._find_row(b, m.group(1))
            if not row:
                return self._error(404, f"找不到需求：{m.group(1)}（可用 id 或 ident，如 INN-1463）")
            return self._json(row)
        m = re.match(r"^/api/weeks/(\d+)$", path)
        if m:
            b = self._board()
            if not b:
                return
            weeks = load_board(b)["weeks"]
            i = int(m.group(1))
            if i >= len(weeks):
                return self._error(404, f"周序号越界：共 {len(weeks)} 周（0 为最新）")
            return self._json(weeks[i])

        # ---- static files ----
        rel = path.lstrip("/") or "index.html"
        full = os.path.normpath(os.path.join(ROOT, rel))
        if not full.startswith(ROOT) or not os.path.isfile(full):
            return self._error(404, "not found")
        # 服务端源码、文档、备份、隐藏文件一律不对外提供（避免公网可下载源码）
        name = os.path.basename(full)
        if name.startswith(".") or os.path.splitext(name)[1].lower() in (".py", ".md", ".bak", ".tmp"):
            return self._error(404, "not found")
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            body = f.read()
        self._reply(200, {"Content-Type": CONTENT_TYPES.get(ext, "application/octet-stream"),
                          "Content-Length": str(len(body))}, body)

    def do_PUT(self):
        path = urlparse(self.path).path
        if path != "/api/data":
            return self._error(404, "not found")
        if not self._write_guard():
            return
        b = self._board()
        if not b:
            return
        body, err = self._read_body()
        if err:
            return self._error(400, err)
        if not isinstance(body, dict) or not isinstance(body.get("rows"), list):
            return self._error(400, "数据格式不对：必须是含 rows 数组的 JSON 对象")
        with _locks[b]:
            save_board(b, body)
        return self._json({"ok": True, "board": b, "rows": len(body["rows"]), "updated_at": now_iso()})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/api/rows":
            return self._error(404, "not found")
        if not self._write_guard():
            return
        b = self._board()
        if not b:
            return
        body, err = self._read_body()
        if err:
            return self._error(400, err)
        if not isinstance(body, dict) or not body.get("name"):
            return self._error(400, "新需求至少要有 name 字段")
        row = {
            "id": str(uuid.uuid4()),
            "ident": body.get("ident") or "",
            "url": body.get("url") or "",
            "business": body.get("business") or "未分类",
            "name": body["name"],
            "status": body.get("status") or "待开发",
            "squad": bool(body.get("squad")),
            "spent": body.get("spent") or {},
            "spent_total": body.get("spent_total") or 0,
            "dev": body.get("dev") or {},
            "feedback": body.get("feedback") or [],
            "deliverables": body.get("deliverables") or {},
            "figma": body.get("figma") or None,
            "figma_note": body.get("figma_note") or None,
            "demo": body.get("demo") or None,
            "created_at": body.get("created_at") or now_iso(),
            "last_activity": body.get("last_activity") or now_iso(),
        }
        with _locks[b]:
            data = load_board(b)
            if row["business"] not in data.get("business_order", []):
                data.setdefault("business_order", []).append(row["business"])
            data["rows"].insert(0, row)
            data["generated_at"] = now_iso()
            save_board(b, data)
        return self._json({"ok": True, "row": row}, 201)

    def do_PATCH(self):
        path = urlparse(self.path).path
        b = self._board()
        if not b:
            return
        if not self._write_guard():
            return
        body, err = self._read_body()
        if err:
            return self._error(400, err)
        if not isinstance(body, dict):
            return self._error(400, "PATCH 请求体必须是 JSON 对象")

        m = re.match(r"^/api/rows/([^/?]+)$", path)
        if m:
            with _locks[b]:
                data, row = self._find_row(b, m.group(1))
                if not row:
                    return self._error(404, f"找不到需求：{m.group(1)}（可用 id 或 ident，如 INN-1463）")
                merged = deep_merge(row, body)
                idx = data["rows"].index(row)
                data["rows"][idx] = merged
                data["generated_at"] = now_iso()
                save_board(b, data)
            return self._json({"ok": True, "row": merged})

        if path == "/api/data":
            with _locks[b]:
                data = load_board(b)
                data = deep_merge(data, body)
                save_board(b, data)
            return self._json({"ok": True, "board": b})

        m = re.match(r"^/api/weeks/(\d+)$", path)
        if m:
            i = int(m.group(1))
            with _locks[b]:
                data = load_board(b)
                if i >= len(data["weeks"]):
                    return self._error(404, f"周序号越界：共 {len(data['weeks'])} 周（0 为最新）")
                data["weeks"][i] = deep_merge(data["weeks"][i], body)
                save_board(b, data)
            return self._json({"ok": True, "week_index": i})
        return self._error(404, "not found")

    def do_DELETE(self):
        m = re.match(r"^/api/rows/([^/?]+)$", urlparse(self.path).path)
        if not m:
            return self._error(404, "not found")
        if not self._write_guard():
            return
        b = self._board()
        if not b:
            return
        with _locks[b]:
            data, row = self._find_row(b, m.group(1))
            if not row:
                return self._error(404, f"找不到需求：{m.group(1)}")
            data["rows"].remove(row)
            data["generated_at"] = now_iso()
            save_board(b, data)
        return self._json({"ok": True, "deleted": row["name"]})


def main():
    port = int(os.environ.get("PORT", "8000"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    mode = "读写" if WRITES else "只读"
    print(f"captain-board 服务已启动（{mode}模式）")
    print(f"  看板页面:  http://localhost:{port}/")
    print(f"  API 文档:  见 API.md")
    if WRITES:
        print(f"  写接口已开启" + ("，需要 Bearer Token" if API_TOKEN else "，未设置 Token（仅建议本机使用）"))
    srv.serve_forever()


if __name__ == "__main__":
    main()
