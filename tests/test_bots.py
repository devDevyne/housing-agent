import hmac
import http.client
import json
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

import pytest
from nacl.signing import SigningKey

from housing_agent import bots
from housing_agent.workflow import Workflow


@contextmanager
def running(server):
    with server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()


def post(port, path, data, headers):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=3)) as client:
        client.request("POST", path, data, headers)
        with client.getresponse() as response:
            return response.status, json.load(response) if response.status == 200 else None


@pytest.fixture
def bot(tmp_path, monkeypatch):
    for name in ("SLACK", "DISCORD", "TELEGRAM"):
        monkeypatch.setenv(f"HOUSING_AGENT_{name}_ALLOWLIST", "123")
    return bots.Bot(Workflow(tmp_path / "bot.sqlite"), Path("examples/profile.json"))


@pytest.mark.parametrize("channel", ["slack", "discord", "telegram"])
@pytest.mark.parametrize("value", [None, " , "])
def test_closed(bot, monkeypatch, channel, value):
    name = f"HOUSING_AGENT_{channel.upper()}_ALLOWLIST"
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    closed = bots.Bot(bot.workflow, bot.profile)
    with pytest.raises(PermissionError):
        closed.reply(channel, "123", "상태")
    assert not closed.sessions


def test_slack(bot, monkeypatch):
    monkeypatch.setenv("HOUSING_AGENT_SLACK_SIGNING_SECRET", "test-secret")
    monkeypatch.setenv("HOUSING_AGENT_SLACK_BOT_TOKEN", "test-token")
    sent = []
    monkeypatch.setattr(bots, "slack_dm", lambda dm, text: sent.append((dm, text)))

    def sign(raw, age=0):
        stamp = str(int(time.time()) - age)
        digest = hmac.digest(b"test-secret", b"v0:" + stamp.encode() + b":" + raw, "sha256")
        return {"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": "v0=" + digest.hex()}

    with running(bots.webhook_server(bot, 0)) as port:
        raw = urlencode({"user_id": "123", "text": "상태", "trigger_id": "abc"}).encode()
        denied = raw.replace(b"123", b"999")
        for data, headers in [(raw, {}), (raw, sign(raw, 301)), (raw, sign(denied)), (denied, sign(denied))]:
            assert post(port, "/slack", data, headers)[0] == 401
        assert not bot.sessions
        status, result = post(port, "/slack", raw, sign(raw))
        assert status == 200 and result["response_type"] == "ephemeral"
        assert "저장된 공고" in result["text"]
        assert post(port, "/slack", raw, sign(raw))[0] == 401
        event = json.dumps({"event_id": "ev", "type": "event_callback", "event": {
            "type": "message", "channel_type": "im", "channel": "D1", "user": "123", "text": "상태",
        }}).encode()
        assert post(port, "/slack", event, sign(event)) == (200, {})
        assert sent == [("D1", result["text"])]


def test_discord(bot, monkeypatch):
    key = SigningKey.generate()
    monkeypatch.setenv("HOUSING_AGENT_DISCORD_PUBLIC_KEY", key.verify_key.encode().hex())

    def sign(raw):
        stamp = str(int(time.time()))
        return {"X-Signature-Timestamp": stamp,
                "X-Signature-Ed25519": key.sign(stamp.encode() + raw).signature.hex()}

    with running(bots.webhook_server(bot, 0)) as port:
        ping = b'{"type":1}'
        raw = json.dumps({"type": 2, "member": {"user": {"id": "123"}},
                          "data": {"options": [{"value": "상태"}]}}).encode()
        for data in (ping, raw):
            assert post(port, "/discord", data, {})[0] == 401
            assert post(port, "/discord", data, sign(data + b" "))[0] == 401
        assert post(port, "/discord", ping, sign(ping)) == (200, {"type": 1})
        denied = raw.replace(b"123", b"999")
        assert post(port, "/discord", denied, sign(denied))[0] == 401
        status, result = post(port, "/discord", raw, sign(raw))
        assert status == 200 and result["type"] == 4
        assert result["data"]["flags"] == 64 and "저장된 공고" in result["data"]["content"]
        bot.allowed["discord"].clear()
        assert post(port, "/discord", ping, sign(ping))[0] == 401


def test_telegram(bot, monkeypatch):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            calls.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            updates = [
                {"update_id": i, "message": {"from": {"id": user}, "text": "상태",
                 "chat": {"type": kind, "id": user}}}
                for i, (user, kind) in enumerate([(999, "private"), (123, "group"), (123, "private")], 5)
            ]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "result": updates}).encode())

    with running(HTTPServer(("127.0.0.1", 0), Handler)) as port:
        monkeypatch.setenv("HOUSING_AGENT_TELEGRAM_API_BASE_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("HOUSING_AGENT_TELEGRAM_BOT_TOKEN", "dummy")
        assert bots.poll(bot, 5) == 8
        assert bots.poll(bot, 8) == 8
    request, reply, retry = calls
    assert request[0] == "/botdummy/getUpdates" and request[1]["timeout"] == 30
    assert reply[0] == "/botdummy/sendMessage" and reply[1]["chat_id"] == "123"
    assert "저장된 공고" in reply[1]["text"]
    assert retry[1]["offset"] == 8


def test_bot_online_option(bot, monkeypatch):
    from housing_agent.cli import parser

    args = parser().parse_args(["bot", "telegram", "--model", "openai:test"])
    assert not args.online
    args = parser().parse_args(["bot", "telegram", "--online", "--model", "openai:test"])
    monkeypatch.setenv("HOUSING_AGENT_TELEGRAM_BOT_TOKEN", "dummy")

    def check(instance, offset):
        instance.reply("telegram", "123", "상태")
        session = instance.sessions["telegram", "123"]
        assert not session.offline and session.model == "openai:test"
        raise KeyboardInterrupt

    monkeypatch.setattr(bots, "poll", check)
    with pytest.raises(KeyboardInterrupt):
        bots.run(bot.workflow, args)


def test_discord_deferred(bot, monkeypatch):
    from threading import Event
    from unittest.mock import MagicMock

    key = SigningKey.generate()
    monkeypatch.setenv("HOUSING_AGENT_DISCORD_PUBLIC_KEY", key.verify_key.encode().hex())
    bot.online = True
    bot.allowed["discord"].add("456")
    started, release = Event(), Event()
    client = MagicMock()
    client.getresponse.return_value.__enter__.return_value.status = 200
    https = MagicMock(return_value=client)
    monkeypatch.setattr(http.client, "HTTPSConnection", https)

    def fetch(**kwargs):
        started.set()
        release.wait(5)
        return []

    monkeypatch.setattr("housing_agent.notices.fetch_hwspr02_notices", fetch)
    with running(bots.webhook_server(bot, 0)) as port:
        def send(event="1", user="123", app="123456789", token="abc_xyz-123", query="공고 목록"):
            raw = json.dumps({"id": event, "type": 2, "user": {"id": user},
                              "application_id": app, "token": token,
                              "data": {"options": [{"value": query}]}}).encode()
            stamp = str(int(time.time()))
            return post(port, "/discord", raw, {
                "X-Signature-Timestamp": stamp,
                "X-Signature-Ed25519": key.sign(stamp.encode() + raw).signature.hex(),
            })

        assert send(app="../other")[0] == 400
        assert send(token="https://example.org")[0] == 400
        assert send(user="999")[0] == 401
        https.assert_not_called()
        ack = (200, {"type": 5, "data": {"flags": 64}})
        try:
            assert send() == ack
            assert started.wait(2)
            assert send()[0] == 401
            assert send(event="2", query="승인 확인")[0] == 409
            assert send(event="3", user="456", query="승인 확인") == ack
            with bot.locks["discord", "456"]:
                assert "먼저" in json.loads(client.request.call_args.args[2])["content"]
        finally:
            release.set()
        with bot.locks["discord", "123"]:
            https.assert_called_with("discord.com", timeout=10)
            method, path, data, headers = client.request.call_args.args
            assert method == "PATCH"
            assert headers["User-Agent"] == "DiscordBot (https://github.com/devDevyne/housing-agent, 0.1)"
            assert path == "/api/v10/webhooks/123456789/abc_xyz-123/messages/@original"
            assert json.loads(data) == {"content": "조건에 맞는 공고 0건", "allowed_mentions": {"parse": []}}
            assert client.request.call_count == 2


def test_discord_long_answer(monkeypatch):
    from unittest.mock import MagicMock

    client = MagicMock()
    client.getresponse.return_value.__enter__.return_value.status = 200
    monkeypatch.setattr(http.client, "HTTPSConnection", lambda *a, **kw: client)
    text = "😀" * 2001 + "마지막"
    bots.discord_patch("123", "dummy", text)
    method, path, data, headers = client.request.call_args.args
    assert method == "PATCH"
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"] == "DiscordBot (https://github.com/devDevyne/housing-agent, 0.1)"
    assert json.loads(data) == {
        "content": text[:1000], "allowed_mentions": {"parse": []},
    }


def test_discord_failed_patch_clears_approval(bot, monkeypatch, capsys):
    key = SigningKey.generate()
    monkeypatch.setenv("HOUSING_AGENT_DISCORD_PUBLIC_KEY", key.verify_key.encode().hex())
    bot.online = True

    def summary(self, query, *, chat):
        self.pending = ("draft", "event", "digest")
        return {"intent": "approve", "text": "승인 확인"}

    def fail(app, token, text):
        raise OSError(token)

    monkeypatch.setattr(bots.Assistant, "respond", summary)
    monkeypatch.setattr(bots, "discord_patch", fail)
    raw = json.dumps({"type": 2, "user": {"id": "123"}, "application_id": "456",
                      "token": "test-interaction-secret",
                      "data": {"options": [{"value": "승인해줘"}]}}).encode()
    stamp = str(int(time.time()))
    headers = {"X-Signature-Timestamp": stamp,
               "X-Signature-Ed25519": key.sign(stamp.encode() + raw).signature.hex()}
    with running(bots.webhook_server(bot, 0)) as port:
        assert post(port, "/discord", raw, headers) == (200, {"type": 5, "data": {"flags": 64}})
        with bot.locks["discord", "123"]:
            assert bot.sessions["discord", "123"].pending is None
        assert post(port, "/discord", raw, headers)[0] == 401
    assert "test-interaction-secret" not in str(capsys.readouterr())
