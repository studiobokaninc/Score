"""cmd_493: 試験用の偽 Calendar(127.0.0.1 の空き番地で動く HTTP サーバ)。呼ばれた口を数える。"""
import json
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USERS = [
    {"id": 7, "email": "boss@studio.invalid", "role": "admin", "name": "Boss"},
    {"id": 8, "email": "staff@studio.invalid", "role": "user", "name": "Staff"},
]


class FakeCalendar:
    def __init__(self):
        self.calls = Counter()
        self.mode = "ok"          # "ok" / "error500"
        self.delay = {}           # path -> 秒(応答を遅らせる)
        self.status = {}          # path -> その口だけ返す失敗の番号(cmd_498)
        self.tasks = {}           # task_id -> /api/tasks/{id} の返り(cmd_498)
        self.my_tasks = []        # /api/me/tasks の返り(cmd_498)
        self.uploads = []         # POST /api/assets の本文(cmd_498)
        self.replies = {}         # path -> 足す返り(cmd_498)
        self.valid_tokens = set()
        self.reject_all = False   # True: どの控えも 401
        self.issued = 0
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def _handle(self):
                path = self.path.split("?")[0]
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                with fake.lock:
                    fake.calls[(self.command, path)] += 1
                time.sleep(fake.delay.get(path, 0))
                if fake.mode == "error500":
                    return self._send(500, {"detail": "down"})
                if path == "/api/auth/token":
                    with fake.lock:
                        fake.issued += 1
                        token = f"secret-token-{fake.issued}"
                        fake.valid_tokens.add(token)
                    return self._send(200, {"access_token": token})
                token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
                if fake.reject_all or token not in fake.valid_tokens:
                    return self._send(401, {"detail": "unauthorized"})
                if path in fake.status:
                    return self._send(fake.status[path], {"detail": "x"})
                if self.command == "POST" and path == "/api/assets":
                    fake.uploads.append(body)
                if self.command != "GET":
                    return self._send(200, {"id": 1})
                if path.startswith("/api/tasks/") and path.count("/") == 3:
                    tid = path.rsplit("/", 1)[1]
                    if tid.isdigit() and int(tid) in fake.tasks:
                        return self._send(200, fake.tasks[int(tid)])
                if path in fake.replies:
                    return self._send(200, fake.replies[path])
                if path == "/api/me/tasks":
                    return self._send(200, fake.my_tasks)
                if path == "/api/users":
                    return self._send(200, USERS)
                if path == "/api/me":
                    uid = int(self.headers.get("X-Actor-User-Id") or 0)
                    me = next((u for u in USERS if u["id"] == uid), None)
                    return self._send(200, me) if me else self._send(404, {"detail": "no"})
                if path == "/api/projects":
                    return self._send(200, [{"id": 1, "name": "P1", "status": "active"}])
                if path == "/api/projects/1":
                    return self._send(200, {"id": 1, "name": "P1"})
                if path == "/api/shots/1":
                    return self._send(200, {"id": 1, "project_id": 1, "shot_code": "c001", "seq_code": "s01", "status": "wip"})
                if path == "/api/tasks/1":
                    return self._send(200, {"id": 1, "project_id": 1, "shot_id": 1, "type": "FX", "status": "wip"})
                return self._send(200, [])

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def logins(self):
        return self.calls[("POST", "/api/auth/token")]

    def writes(self):
        return sum(n for (m, p), n in self.calls.items() if m != "GET" and p != "/api/auth/token")

    def close(self):
        self.server.shutdown()
        self.server.server_close()
