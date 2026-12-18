"""One-way public notice notifications. Never expose endpoints or response bodies."""

import html
import http.client
import json
import os
import re
import unicodedata
from contextlib import closing
from urllib.parse import urlsplit

from housing_agent.notices import LOOPBACK_HOSTS

LIMITS = {"slack": 4000, "discord": 2000, "telegram": 4096}
LABELS = {"new": "신규", "correction": "정정", "opened": "접수개시", "updated": "변경"}
WEBHOOKS = {
    "slack": ({"hooks.slack.com"}, "/services/"),
    "discord": ({"discord.com", "discordapp.com"}, "/api/webhooks/"),
}


def _clean(value):
    cleaned = "".join(
        c for c in value if c.isspace() or unicodedata.category(c) not in {"Cc", "Cf"}
    )
    return " ".join(cleaned.split())


def _public_url(item):
    for url in (item["detail_url"], item["myhome_url"]):
        if not url or any(c.isspace() or unicodedata.category(c) in {"Cc", "Cf"} for c in url):
            continue
        try:
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.hostname:
                return url
        except ValueError:
            continue
    return None


def format_alerts(alerts: list[dict]) -> str:
    blocks = []
    for item in alerts:
        def price(key):
            return f"{item[key]:,}원" if item[key] is not None else "미정"

        title, region, complex_name, supply = (
            _clean(item[key]) for key in ("title", "region", "complex_name", "supply_type")
        )
        announced, opens, closes = (
            _clean(item[key] or "미정") for key in ("announced_on", "opens_on", "closes_on")
        )
        url = _public_url(item)
        block = (
            f"[{LABELS[item['alert_type']]}] {title}\n"
            f"{region} · {complex_name} · {supply}\n"
            f"최소 보증금 {price('min_deposit_won')} / 월세 {price('min_rent_won')}\n"
            f"공고 {announced} · 접수 {opens} ~ {closes}"
        )
        blocks.append(f"{block}\n{url}" if url else block)
    if blocks:
        blocks.append("추가 확인은 housing-agent ask 명령을 사용하세요.")
    return "\n\n".join(blocks)


def _chunks(text, limit):
    # Count UTF-16 units conservatively without splitting supplementary characters.
    start = 0
    while start < len(text):
        end = start
        units = 0
        while end < len(text):
            units += 2 if ord(text[end]) > 0xFFFF else 1
            if units > limit:
                break
            end += 1
        if end == start:
            raise ValueError("Chunk limit too small")
        if end < len(text):
            for separator in ("\n\n", "\n"):
                boundary = text.rfind(separator, start, end)
                if boundary > start:
                    end = boundary + len(separator)
                    break
        yield text[start:end]
        start = end


def _endpoint(channel, url, token, chat=""):
    if not url.isascii() or "%" in url or re.search(r"[\x00-\x20\x7f\\?#]", url):
        raise ValueError
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS
    if parts.username is not None or parts.port == 0:
        raise ValueError
    if local:
        if not re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?", parts.netloc.lower()):
            raise ValueError
    elif parts.scheme != "https":
        raise ValueError
    if channel == "telegram":
        if not local and parts.netloc.lower() != "api.telegram.org":
            raise ValueError
        if parts.path not in ("", "/") or not re.fullmatch(r"[A-Za-z0-9_:-]+", token):
            raise ValueError
        if not re.fullmatch(r"-?\d+|@[A-Za-z0-9_]{5,}", chat):
            raise ValueError
        return parts, f"/bot{token}/sendMessage"
    hosts, prefix = WEBHOOKS[channel]
    if not local and (
        parts.netloc.lower() not in hosts
        or not parts.path.startswith(prefix)
        or not parts.path.removeprefix(prefix).strip("/")
        or any(segment in (".", "..") for segment in parts.path.split("/"))
    ):
        raise ValueError
    return parts, parts.path or "/"


def _post(channel, parts, path, text, chat_id):
    if channel == "discord":
        payload = {"content": text, "allowed_mentions": {"parse": []}}
    elif channel == "telegram":
        payload = {"text": text, "chat_id": chat_id}
    else:
        payload = {"text": text, "mrkdwn": False}
    # Direct connections ignore proxy environment variables and never follow redirects.
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    with closing(connection(parts.hostname, parts.port, timeout=10)) as client:
        headers = {"Content-Type": "application/json", "User-Agent": "housing-agent/0.1"}
        client.request("POST", path, json.dumps(payload).encode(), headers)
        with client.getresponse() as response:
            if not 200 <= response.status < 300:
                raise ValueError
            if channel == "telegram":
                body = json.loads(response.read(65536))
                if not isinstance(body, dict) or body.get("ok") is not True:
                    raise ValueError


def notify(selection: str, text: str, *, dry_run: bool) -> dict:
    """Load CLI dotenv-backed settings and return only fixed, non-secret statuses."""
    token = os.getenv("HOUSING_AGENT_TELEGRAM_BOT_TOKEN", "")
    chat = os.getenv("HOUSING_AGENT_TELEGRAM_CHAT_ID", "")
    urls = {
        "slack": os.getenv("HOUSING_AGENT_SLACK_WEBHOOK_URL"),
        "discord": os.getenv("HOUSING_AGENT_DISCORD_WEBHOOK_URL"),
        "telegram": os.getenv("HOUSING_AGENT_TELEGRAM_API_BASE_URL") or "https://api.telegram.org",
    }
    selection = selection.strip().lower()
    if selection == "all":
        targets = [key for key in WEBHOOKS if urls[key]]
        if token or chat:
            targets.append("telegram")
        if not targets:
            return {"all": {"ok": False, "status": "unconfigured"}}
    else:
        targets = dict.fromkeys(name.strip() for name in selection.split(","))

    results = {}
    for channel in targets:
        if channel not in urls:
            results["invalid"] = {"ok": False, "status": "invalid_channel"}
            continue
        url = urls[channel]
        if not url or (channel == "telegram" and not (token and chat.strip())):
            results[channel] = {"ok": False, "status": "unconfigured"}
            continue
        try:
            parts, path = _endpoint(channel, url, token, chat)
        except ValueError:
            results[channel] = {"ok": False, "status": "invalid_endpoint"}
            continue
        try:
            if not dry_run:
                message = html.escape(text, quote=False) if channel == "slack" else text
                for chunk in _chunks(message, LIMITS[channel]):
                    _post(channel, parts, path, chunk, chat)
            status = "dry_run" if dry_run else "sent" if text else "no_alerts"
            results[channel] = {"ok": True, "status": status}
        except Exception:
            # Transport exceptions can contain the request path, including credentials.
            results[channel] = {"ok": False, "status": "send_failed"}
    return results
