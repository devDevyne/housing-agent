"""Messenger adapters with per-session serialization."""

import hashlib
import hmac
import html
import http.client
import json
import os
import re
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import parse_qs

from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey

from housing_agent.assistant import Assistant
from housing_agent.channels import LIMITS, _chunks, _endpoint, _post


def setting(name):
    return os.getenv("HOUSING_AGENT_" + name, "").strip()


class Bot:
    def __init__(self, workflow, profile, *, online=False, model="openai:gpt-4.1-mini"):
        self.online = online
        self.model = model
        self.guard = Lock()
        self.locks = {}
        self.workflow = workflow
        self.profile = profile
        self.sessions = {}
        self.seen = {}
        self.allowed = {
            channel: {s.strip() for s in setting(channel.upper() + "_ALLOWLIST").split(",") if s.strip()}
            for channel in LIMITS
        }

    def session_lock(self, channel, user, query):
        if user not in self.allowed[channel]:
            raise PermissionError
        if not isinstance(query, str) or not query.strip():
            raise ValueError
        with self.guard:
            return self.locks.setdefault((channel, user), Lock())

    def reply(self, channel, user, query):
        with self.session_lock(channel, user, query):
            return self._reply(channel, user, query)

    def _reply(self, channel, user, query):
        key = channel, user
        if key not in self.sessions:
            self.sessions[key] = Assistant(
                self.workflow, self.profile, offline=not self.online, model=self.model
            )
        assistant = self.sessions[key]
        try:
            result = assistant.respond(query.strip(), chat=True)
            if result["intent"] != "error":
                return result["text"]
        except Exception:
            assistant.pending = None
        return "요청을 처리할 수 없습니다."

    @contextmanager
    def webhook(self, channel, headers, raw):
        if not self.allowed[channel]:
            raise PermissionError
        timestamp = verify(channel, headers, raw)
        dm = None
        if channel == "discord":
            body = json.loads(raw)
            if body["type"] == 1:
                yield {"type": 1}
                return
            if body["type"] != 2:
                raise ValueError
            user = body.get("member", body)["user"]["id"]
            data = body["data"]
            if data.get("type", 1) == 3:
                target = data["resolved"]["messages"][data["target_id"]]
                if target["author"]["id"] != user:
                    raise PermissionError
                query = target["content"]
            else:
                [option] = data["options"]
                query = option["value"]
            event_id = body.get("id")
        elif raw.lstrip().startswith(b"{"):
            body = json.loads(raw)
            if body["type"] == "url_verification":
                yield {"challenge": body["challenge"]}
                return
            event = body["event"]
            if (body["type"] != "event_callback" or event["type"] != "message"
                    or event.get("channel_type") != "im" or "bot_id" in event
                    or "subtype" in event or not setting("SLACK_BOT_TOKEN")):
                raise PermissionError
            user, query, dm = event["user"], event["text"], event["channel"]
            event_id = body["event_id"]
        else:
            form = parse_qs(raw.decode(), max_num_fields=64)
            [user] = form["user_id"]
            [query] = form["text"]
            event_id = form.get("trigger_id", [None])[0]
        key = channel, user, event_id or (timestamp, hashlib.sha256(raw).digest())
        lock = self.session_lock(channel, user, query)
        deferred = channel == "discord" and self.online
        if deferred:
            app, token = body["application_id"], body["token"]
            if not re.fullmatch(r"[1-9][0-9]{0,19}", app) or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", token):
                raise ValueError
        with self.guard:
            now = time.time()
            self.seen = {k: expiry for k, expiry in self.seen.items() if expiry >= now}
            if key in self.seen:
                raise PermissionError
            self.seen[key] = timestamp + 300

        # Reject overlapping commands so confirmation cannot queue behind an unseen summary.
        if not lock.acquire(blocking=False):
            raise BusySession
        try:
            if deferred:
                yield {"type": 5, "data": {"flags": 64}}
                discord_patch(app, token, self._reply(channel, user, query))
                return
            text = self._reply(channel, user, query)
            if channel == "discord":
                yield {"type": 4, "data": {
                    "content": next(_chunks(text, LIMITS[channel])),
                    "flags": 64, "allowed_mentions": {"parse": []},
                }}
            elif dm:
                slack_dm(dm, html.escape(text, quote=False))
                yield {}
            else:
                yield {"response_type": "ephemeral", "text": html.escape(text, quote=False), "mrkdwn": False}
        except Exception:
            if assistant := self.sessions.get((channel, user)):
                assistant.pending = None
            raise
        finally:
            lock.release()


class BusySession(Exception):
    pass


def discord_patch(app, token, text):
    path = f"/api/v10/webhooks/{app}/{token}/messages/@original"
    first = next(_chunks(text, LIMITS["discord"]))
    payload = {"content": first, "allowed_mentions": {"parse": []}}
    with closing(http.client.HTTPSConnection("discord.com", timeout=10)) as client:
        client.request("PATCH", path, json.dumps(payload), {
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://github.com/devDevyne/housing-agent, 0.1)",
        })
        with client.getresponse() as response:
            if response.status != 200:
                raise ValueError


def slack_dm(channel, text):
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + setting("SLACK_BOT_TOKEN")}
    payload = {"channel": channel, "text": text, "mrkdwn": False, "unfurl_links": False, "unfurl_media": False}
    with closing(http.client.HTTPSConnection("slack.com", timeout=2)) as client:
        client.request("POST", "/api/chat.postMessage", json.dumps(payload), headers)
        with client.getresponse() as response:
            if response.status != 200 or json.loads(response.read(65536))["ok"] is not True:
                raise ValueError


def verify(channel, headers, raw):
    slack = channel == "slack"
    stamp = headers.get("X-Slack-Request-Timestamp" if slack else "X-Signature-Timestamp", "")
    if not re.fullmatch("[0-9]{1,12}", stamp) or abs(time.time() - int(stamp)) > 300:
        raise PermissionError
    if slack:
        secret = setting("SLACK_SIGNING_SECRET")
        message = b"v0:" + stamp.encode() + b":" + raw
        expected = "v0=" + hmac.digest(secret.encode(), message, "sha256").hex()
        signature = headers.get("X-Slack-Signature", "")
        if not secret or not hmac.compare_digest(expected.encode(), signature.encode()):
            raise PermissionError
    else:
        try:
            key = VerifyKey(bytes.fromhex(setting("DISCORD_PUBLIC_KEY")))
            signature = bytes.fromhex(headers.get("X-Signature-Ed25519", ""))
            key.verify(stamp.encode() + raw, signature)
        except (ValueError, BadSignatureError) as exc:
            raise PermissionError from exc
    return int(stamp)


def webhook_server(bot, port):
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path not in ("/slack", "/discord"):
                return self.send_error(404)
            response = None
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 262144:
                    raise ValueError
                raw = self.rfile.read(size)
                if len(raw) != size:
                    raise ValueError
                with bot.webhook(self.path[1:], self.headers, raw) as response:
                    data = json.dumps(response).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    self.wfile.flush()
            except Exception as exc:
                if response is not None:
                    return  # Already acknowledged. Never log transport errors or tokens.
                self.send_error(401 if isinstance(exc, PermissionError) else
                                409 if isinstance(exc, BusySession) else 400)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def poll(bot, offset):
    base = setting("TELEGRAM_API_BASE_URL") or "https://api.telegram.org"
    token = setting("TELEGRAM_BOT_TOKEN")
    parts, path = _endpoint("telegram", base, token, "0")
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    with closing(connection(parts.hostname, parts.port, timeout=40)) as client:
        client.request("POST", path.removesuffix("sendMessage") + "getUpdates",
                       json.dumps({"timeout": 30, "offset": offset, "allowed_updates": ["message"]}),
                       {"Content-Type": "application/json"})
        with client.getresponse() as response:
            if response.status != 200:
                raise ValueError
            body = json.loads(response.read(8_388_608))
            if body["ok"] is not True:
                raise ValueError
    for update in body["result"]:
        if update["update_id"] < offset:
            continue
        offset = update["update_id"] + 1
        message = update.get("message", {})
        chat = message.get("chat", {})
        user = str(message.get("from", {}).get("id", ""))
        if (chat.get("type") != "private" or str(chat.get("id")) != user
                or user not in bot.allowed["telegram"] or not message.get("text", "").strip()):
            continue
        text = bot.reply("telegram", user, message["text"])
        try:
            for chunk in _chunks(text, LIMITS["telegram"]):
                _post("telegram", parts, path, chunk, user)
        except Exception:
            bot.sessions["telegram", user].pending = None
            raise
    return offset


def run(workflow, args):
    bot = Bot(workflow, args.profile, online=args.online, model=args.model)
    if args.transport == "webhooks":
        with webhook_server(bot, args.listen_port) as server:
            server.serve_forever()
    if not bot.allowed["telegram"] or not setting("TELEGRAM_BOT_TOKEN"):
        raise ValueError("Telegram 토큰과 허용 사용자 ID를 설정하세요.")
    offset = 0
    while True:
        try:
            offset = poll(bot, offset)
        except Exception:
            raise ValueError("Telegram 수신 또는 전송 실패") from None
