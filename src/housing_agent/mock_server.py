import http.client
import json
import sqlite3
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def submit(port, key, application):
    request = Request(
        f"http://127.0.0.1:{port}/applications",
        data=json.dumps({"key": key, "application": application}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            return json.load(response)["receipt"]
    except (
        HTTPError,
        URLError,
        http.client.HTTPException,
        OSError,
        TypeError,
        ValueError,
        KeyError,
    ) as exc:
        raise ValueError(
            "모의 접수를 확인하지 못했습니다. 서버를 확인하고 같은 승인 명령으로 재시도하세요."
        ) from exc


def make_server(port, path):
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS receipts (request_key TEXT PRIMARY KEY, payload TEXT, receipt TEXT)"
        )

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/applications":
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError("Invalid payload size")
                request = json.loads(self.rfile.read(size))
                key = str(uuid.UUID(request["key"]))
                application = request["application"]
                if not isinstance(application, dict) or not application.get(
                    "notice_id"
                ):
                    raise ValueError("Invalid mock application")
                payload = json.dumps(application, sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError, KeyError):
                self.send_error(400, "Invalid mock application")
                return
            with closing(sqlite3.connect(path, timeout=30)) as db, db:
                db.execute(
                    "INSERT OR IGNORE INTO receipts VALUES (?, ?, ?)",
                    (key, payload, f"MOCK-{uuid.uuid4().hex[:12].upper()}"),
                )
                stored, receipt = db.execute(
                    "SELECT payload, receipt FROM receipts WHERE request_key = ?",
                    (key,),
                ).fetchone()
            if stored != payload:
                self.send_error(409, "The request key was already used")
                return
            body = json.dumps({"receipt": receipt, "simulated": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve(port, path):
    with make_server(port, path) as server:
        print(f"모의 접수 서버 http://127.0.0.1:{port}", flush=True)
        server.serve_forever()
