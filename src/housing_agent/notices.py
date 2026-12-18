import hashlib
import http.client
import json
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import closing, contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from housing_agent.domain import KST, Profile

DEFAULT_HWSPR02_URL = (
    "https://apis.data.go.kr/1613000/HWSPR02/rsdtRcritNtcList"
)
HWSPR02_URL_ENV = "DATA_GO_KR_HWSPR02_URL"
SERVICE_KEY_ENV = "DATA_GO_KR_SERVICE_KEY"
DEFAULT_OFFLINE_FIXTURE = Path("examples/api/myhome_notices.json")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

SEEN_NOTICES_SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_notices (
    notice_key TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    opens_on TEXT,
    closes_on TEXT,
    schedule_status TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
"""


class PublicNoticeSummary(BaseModel):
    notice_key: str
    pblanc_id: str
    house_sn: str
    before_pblanc_id: str | None = None
    status: str
    title: str
    agency: str
    supply_type: str
    complex_name: str
    region: str
    district: str
    address: str
    min_deposit_won: int | None = None
    min_rent_won: int | None = None
    supply_count: int | None = None
    announced_on: date | None = None
    opens_on: date | None = None
    closes_on: date | None = None
    detail_url: str
    myhome_url: str

    def schedule_status(
        self, as_of: date
    ) -> Literal["before_open", "open", "closed", "unknown"]:
        if self.closes_on is not None and as_of > self.closes_on:
            return "closed"
        if self.opens_on is not None and as_of < self.opens_on:
            return "before_open"
        if self.opens_on is not None or self.closes_on is not None:
            return "open"
        return "unknown"


def _clean_text(value) -> str:
    return "" if value is None else str(value).strip()


def _has_control_or_space(value: str) -> bool:
    return any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _parse_int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    text = str(value).replace(",", "").strip()
    return int(text) if text.isascii() and text.isdigit() else None


def _parse_yyyymmdd(value) -> date | None:
    text = _clean_text(value)
    if not text:
        return None
    try:
        if len(text) == 8 and text.isascii() and text.isdigit():
            return datetime.strptime(text, "%Y%m%d").date()
        return date.fromisoformat(text)
    except ValueError:
        return None


def parse_hwspr02_response(data: dict) -> tuple[list[PublicNoticeSummary], int]:
    """Parse one page of the MyHome HWSPR02 recruitment notice list JSON."""
    if not isinstance(data, dict) or not isinstance(data.get("response"), dict):
        raise ValueError("공공주택 공고 API 응답 형식이 올바르지 않습니다.")
    response = data["response"]
    header = response.get("header") or {}
    code = _clean_text(header.get("resultCode"))
    if code != "00":
        msg = _clean_text(header.get("resultMsg")) or "알 수 없는 오류"
        raise ValueError(f"공공주택 공고 API 오류 ({code or 'UNKNOWN'}): {msg}")

    body = response.get("body") or {}
    total_count = _parse_int(body.get("totalCount")) or 0
    raw_items = body.get("item")
    if not raw_items:
        items = []
    elif isinstance(raw_items, dict):
        items = [raw_items]
    elif isinstance(raw_items, list):
        items = raw_items
    else:
        raise ValueError("공공주택 공고 API item 형식이 올바르지 않습니다.")

    notices = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        pblanc_id = _clean_text(raw.get("pblancId"))
        house_sn = _clean_text(raw.get("houseSn")) or "1"
        if not pblanc_id:
            continue
        url = _clean_text(raw.get("url"))
        pc_url = _clean_text(raw.get("pcUrl"))
        complex_name = _clean_text(raw.get("hsmpNm"))
        region = _clean_text(raw.get("brtcNm"))
        district = _clean_text(raw.get("signguNm"))
        address = _clean_text(raw.get("fullAdres"))
        min_deposit_won = _parse_int(raw.get("rentGtn"))
        min_rent_won = _parse_int(raw.get("mtRntchrg"))
        supply_count = _parse_int(raw.get("sumSuplyCo"))
        if house_sn == "0":
            sig = "|".join(
                [
                    region,
                    district,
                    complex_name,
                    address,
                    "" if min_deposit_won is None else str(min_deposit_won),
                    "" if min_rent_won is None else str(min_rent_won),
                    "" if supply_count is None else str(supply_count),
                ]
            )
            notice_key = (
                f"{pblanc_id}:0:{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:8]}"
            )
        else:
            notice_key = f"{pblanc_id}:{house_sn}"
        notices.append(
            PublicNoticeSummary(
                notice_key=notice_key,
                pblanc_id=pblanc_id,
                house_sn=house_sn,
                before_pblanc_id=_clean_text(raw.get("beforePblancId")) or None,
                status=_clean_text(raw.get("sttusNm")),
                title=_clean_text(raw.get("pblancNm")),
                agency=_clean_text(raw.get("suplyInsttNm")),
                supply_type=_clean_text(raw.get("suplyTyNm")),
                complex_name=complex_name,
                region=region,
                district=district,
                address=address,
                min_deposit_won=min_deposit_won,
                min_rent_won=min_rent_won,
                supply_count=supply_count,
                announced_on=_parse_yyyymmdd(raw.get("rcritPblancDe")),
                opens_on=_parse_yyyymmdd(raw.get("beginDe")),
                closes_on=_parse_yyyymmdd(raw.get("endDe")),
                detail_url=url or pc_url,
                myhome_url=pc_url,
            )
        )
    return notices, total_count


def _validate_endpoint(url: str) -> str:
    if _has_control_or_space(url):
        raise ValueError("공공주택 공고 API 엔드포인트 URL 형식이 올바르지 않습니다.")
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return url
    if parsed.scheme == "http" and host in LOOPBACK_HOSTS:
        return url
    raise ValueError(
        "공공주택 공고 API 엔드포인트는 https 또는 로컬 루프백(http://127.0.0.1/localhost)만 허용합니다."
    )


def fetch_hwspr02_notices(
    *,
    service_key: str | None = None,
    endpoint_url: str | None = None,
    num_of_rows: int = 100,
    max_pages: int = 5,
    timeout: float = 15.0,
) -> list[PublicNoticeSummary]:
    """Fetch public housing notices across pages from data.go.kr HWSPR02."""
    if max_pages < 1 or num_of_rows < 1:
        raise ValueError("max_pages와 num_of_rows는 1 이상이어야 합니다.")

    key = (
        service_key
        if service_key is not None
        else os.getenv(SERVICE_KEY_ENV, "")
    ).strip()
    if not key:
        raise ValueError(
            "DATA_GO_KR_SERVICE_KEY를 .env 또는 환경 변수에 설정하거나 --offline으로 실행하세요."
        )
    if _has_control_or_space(key):
        raise ValueError("DATA_GO_KR_SERVICE_KEY 형식이 올바르지 않습니다.")

    base = _validate_endpoint(
        (endpoint_url or os.getenv(HWSPR02_URL_ENV, "")).strip() or DEFAULT_HWSPR02_URL
    )
    encoded_key = key if "%" in key else urllib.parse.quote(key, safe="")
    sep = "&" if "?" in base else "?"

    notices: list[PublicNoticeSummary] = []
    seen_keys: set[str] = set()
    raw_fetched = 0
    for page_no in range(1, max_pages + 1):
        request_url = (
            f"{base}{sep}serviceKey={encoded_key}"
            f"&pageNo={page_no}&numOfRows={num_of_rows}"
        )
        request = urllib.request.Request(
            request_url, headers={"Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw_body = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            raise ValueError(
                f"공공주택 공고 API 호출 실패 (HTTP {err.code})"
            ) from None
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            OSError,
        ) as err:
            raise ValueError(
                f"공공주택 공고 API 연결 실패: {type(err).__name__}"
            ) from None

        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError:
            raise ValueError(
                "공공주택 공고 API 응답이 올바른 JSON 형식이 아닙니다."
            ) from None

        page_items, total_count = parse_hwspr02_response(payload)
        if not page_items:
            break
        raw_fetched += len(page_items)
        for item in page_items:
            if item.notice_key not in seen_keys:
                seen_keys.add(item.notice_key)
                notices.append(item)
        if (total_count > 0 and raw_fetched >= total_count) or len(
            page_items
        ) < num_of_rows:
            break
    return notices


def load_effective_profile(db_path: Path, fallback_profile: Path) -> Profile:
    """Load saved workflow profile from SQLite state when available."""
    if db_path.exists():
        with closing(sqlite3.connect(db_path, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            has_state = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'state'"
            ).fetchone()
            if has_state:
                row = db.execute(
                    "SELECT profile FROM state WHERE singleton = 1"
                ).fetchone()
                if row:
                    return Profile.model_validate_json(row["profile"])
    return Profile.model_validate_json(fallback_profile.read_text(encoding="utf-8"))


def _matches_filters(
    notice: PublicNoticeSummary,
    profile: Profile,
    target_regions: list[str],
    target_supply: str,
    as_of: date,
) -> bool:
    if target_regions and not any(
        region in field
        for region in target_regions
        for field in (notice.address, notice.district, notice.region, notice.title)
    ):
        return False
    if target_supply and target_supply.lower() != "all":
        if target_supply not in notice.supply_type and target_supply not in notice.title:
            return False
    if (
        notice.min_deposit_won is not None
        and notice.min_deposit_won > profile.max_deposit_won
    ):
        return False
    if (
        notice.min_rent_won is not None
        and notice.min_rent_won > profile.max_rent_won
    ):
        return False
    return notice.schedule_status(as_of) != "closed"


@contextmanager
def _seen_db(path: Path, *, write: bool):
    if str(path) != ":memory:":
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
        elif not path.exists():
            yield None
            return
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.execute("BEGIN IMMEDIATE")
            db.execute(SEEN_NOTICES_SCHEMA)
        elif not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seen_notices'"
        ).fetchone():
            yield None
            return
        columns = {row["name"] for row in db.execute("PRAGMA table_info(seen_notices)")}
        if write and "schedule_status" not in columns:
            db.execute("ALTER TABLE seen_notices ADD COLUMN schedule_status TEXT")
        yield db


def _save_seen(db, entries):
    now = datetime.now(KST).isoformat()
    db.executemany(
        """INSERT INTO seen_notices
           (notice_key, status, opens_on, closes_on, schedule_status, first_seen_at, last_seen_at)
           VALUES (:notice_key, :status, :opens_on, :closes_on, :schedule_status, :now, :now)
           ON CONFLICT(notice_key) DO UPDATE SET
               status=excluded.status, opens_on=excluded.opens_on, closes_on=excluded.closes_on,
               schedule_status=excluded.schedule_status, last_seen_at=excluded.last_seen_at""",
        (dict(entry, now=now) for entry in entries),
    )


def fetch_and_match_notices(
    db_path: Path,
    profile_path: Path,
    *,
    region: str | None = None,
    supply_type: str | None = "행복주택",
    as_of: date | None = None,
    max_pages: int = 5,
    offline: bool = False,
    fixture_path: Path | None = None,
    service_key: str | None = None,
    endpoint_url: str | None = None,
    dry_run: bool = False,
    deliver: Callable[[list[dict]], dict] | None = None,
) -> dict:
    """Fetch public notices (live or offline fixture), match user filters, and track alerts.

    A deliver callback is invoked even for dry_run=True and must itself honor
    dry-run mode by skipping external sends.
    """
    effective_as_of = as_of or datetime.now(KST).date()
    profile = load_effective_profile(db_path, profile_path)
    if region is not None:
        cleaned = region.strip()
        target_regions = [cleaned] if cleaned else []
    else:
        target_regions = list(profile.target_regions)
    target_supply = (supply_type or "").strip()
    use_offline = offline or fixture_path is not None

    if use_offline:
        source_file = fixture_path or DEFAULT_OFFLINE_FIXTURE
        raw_payload = json.loads(source_file.read_text(encoding="utf-8"))
        all_notices, _ = parse_hwspr02_response(raw_payload)
    else:
        all_notices = fetch_hwspr02_notices(
            service_key=service_key,
            endpoint_url=endpoint_url,
            max_pages=max_pages,
        )

    superseded_ids = {
        notice.before_pblanc_id
        for notice in all_notices
        if notice.before_pblanc_id
    }
    matched = [
        notice
        for notice in all_notices
        if notice.pblanc_id not in superseded_ids
        and _matches_filters(
            notice, profile, target_regions, target_supply, effective_as_of
        )
    ]

    matched_entries = []
    new_alerts = []
    immediate = not dry_run and deliver is None
    with _seen_db(db_path, write=immediate) as db:
        for notice in matched:
            entry = notice.model_dump(mode="json")
            entry["schedule_status"] = notice.schedule_status(effective_as_of)
            saved = None
            if db is not None:
                saved = db.execute(
                    "SELECT * FROM seen_notices WHERE notice_key = ?", (notice.notice_key,)
                ).fetchone()
            if saved is None:
                correction = notice.before_pblanc_id or notice.status == "정정공고"
                alert_type = "correction" if correction else "new"
            elif any(saved[key] != entry[key] for key in ("status", "opens_on", "closes_on")):
                alert_type = "updated"
            elif dict(saved).get("schedule_status") == "before_open" and entry["schedule_status"] == "open":
                alert_type = "opened"
            else:
                alert_type = "seen"
            entry["alert_type"] = alert_type
            matched_entries.append(entry)
            if alert_type != "seen":
                new_alerts.append(entry)
        if immediate:
            _save_seen(db, matched_entries)

    notifications = None
    if deliver is not None:
        notifications = deliver(new_alerts)
        if not dry_run and (not new_alerts or any(item.get("ok") for item in notifications.values())):
            with _seen_db(db_path, write=True) as db:
                _save_seen(db, matched_entries)

    return {
        **({"notifications": notifications} if notifications is not None else {}),
        "source": "offline-fixture" if use_offline else "hwspr02-live",
        "as_of": effective_as_of.isoformat(),
        "filters": {
            "region": (
                None
                if not target_regions
                else (
                    target_regions[0]
                    if len(target_regions) == 1
                    else ", ".join(target_regions)
                )
            ),
            "regions": target_regions,
            "supply_type": (
                None
                if (not target_supply or target_supply.lower() == "all")
                else target_supply
            ),
            "max_deposit_won": profile.max_deposit_won,
            "max_rent_won": profile.max_rent_won,
        },
        "total_fetched": len(all_notices),
        "matched_count": len(matched_entries),
        "new_alert_count": len(new_alerts),
        "new_alerts": new_alerts,
        "matched_notices": matched_entries,
        "note": (
            "API 목록은 단지별 최소 보증금·월세 기준 1차 탐색 결과입니다. "
            "세부 주택형·자격 검토는 공식 공고 URL 확인 후 replay 워크플로로 진행하세요."
        ),
    }
