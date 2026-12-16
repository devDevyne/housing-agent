import json
import shlex
import sqlite3
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from housing_agent.artifacts import write_artifacts
from housing_agent.domain import CHECK_LABELS, KST, Event, Notice, NoticeFacts, Profile
from housing_agent.mock_server import submit
from housing_agent.review import (
    decide,
    sanitize_rejection_history,
    strip_unsafe_chars,
)

DRAFTS_TABLE = """
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY, event_id TEXT NOT NULL, notice_id TEXT NOT NULL, status TEXT NOT NULL,
    application TEXT NOT NULL, approved_at TEXT, receipt TEXT, rejection TEXT,
    UNIQUE(event_id, notice_id)
);
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS state (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    profile TEXT NOT NULL, notice TEXT, latest_event TEXT, event_time TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, input TEXT NOT NULL, result TEXT NOT NULL,
    duplicate_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS notices (
    notice_id TEXT PRIMARY KEY, notice TEXT NOT NULL, latest_event TEXT,
    latest_result TEXT, updated_at TEXT NOT NULL
);
""" + DRAFTS_TABLE
DRAFT_COLUMNS = "id, event_id, notice_id, status, application, approved_at, receipt, rejection"
ASSISTANT_PROFILE_FIELDS = frozenset({
    "max_deposit_won", "max_rent_won", "minimum_area_type",
    "preferred_region", "preferred_regions", "preference_priority",
})
FINALIZED = "status IN ('submission_pending', 'submitted')"
OUTCOME_LABELS = {
    "propose": "신청 제안",
    "clarify": "확인 필요",
    "silent": "제안 없음",
    "unchanged": "변경 없음",
}


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def migrate(db):
    """In-transaction upgrade of single-notice DBs: drafts.notice_id and notices backfill."""
    columns = {row["name"] for row in db.execute("PRAGMA table_info(drafts)")}
    if "notice_id" not in columns:
        legacy = db.execute("SELECT * FROM drafts ORDER BY rowid ASC").fetchall()
        rows = []
        for row in legacy:
            try:
                app = json.loads(row["application"])
            except json.JSONDecodeError as error:
                raise ValueError(
                    "기존 신청서 데이터의 JSON 형식이 올바르지 않습니다."
                ) from error
            nid = app.get("notice_id") if isinstance(app, dict) else None
            if not isinstance(nid, str) or not nid.strip():
                raise ValueError("기존 신청서 데이터의 공고 ID가 올바르지 않습니다.")
            rows.append(
                (
                    row["id"],
                    row["event_id"],
                    nid,
                    row["status"],
                    row["application"],
                    row["approved_at"],
                    row["receipt"],
                    row["rejection"],
                )
            )
        db.execute("DROP TABLE drafts")
        db.execute(DRAFTS_TABLE)
        db.executemany(
            f"INSERT INTO drafts ({DRAFT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
    if db.execute("SELECT 1 FROM notices").fetchone():
        return
    state = db.execute(
        "SELECT notice, latest_event, event_time FROM state WHERE singleton = 1 AND notice IS NOT NULL"
    ).fetchone()
    if state:
        if not isinstance(state["event_time"], str) or not state["event_time"].strip():
            raise ValueError("기존 상태 데이터의 이벤트 시각이 비어 있습니다.")
        latest = db.execute(
            "SELECT result FROM events WHERE id = ?", (state["latest_event"],)
        ).fetchone()
        db.execute(
            "INSERT INTO notices VALUES (?, ?, ?, ?, ?)",
            (
                Notice.model_validate_json(state["notice"]).notice_id,
                state["notice"],
                state["latest_event"],
                latest["result"] if latest else None,
                state["event_time"],
            ),
        )


@contextmanager
def transaction(path):
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
            migrate(db)
            yield db
    finally:
        db.close()


class Workflow:
    def __init__(self, path, port=8765):
        self.path = path
        self.port = port

    def replay(self, source: Path, initial_profile: Path, reviewer):
        event = Event.model_validate_json(source.read_text())
        incoming = None
        if event.type == "profile.updated":
            if event.notice is not None or not event.changes:
                raise ValueError("프로필 변경 이벤트에는 changes만 필요합니다.")
        else:
            if not event.notice or event.changes is not None:
                raise ValueError("공고 이벤트에는 notice 파일만 필요합니다.")
            incoming = Notice.model_validate_json(
                (source.parent / event.notice).read_text()
            )

        return self._replay(event, incoming, initial_profile, reviewer)

    def update_preferences(self, changes: dict, initial_profile: Path, reviewer):
        if not changes or not changes.keys() <= ASSISTANT_PROFILE_FIELDS:
            raise ValueError("예산과 희망 조건만 변경할 수 있습니다.")
        event = Event(id=str(uuid.uuid4()), type="profile.updated", at=datetime.now(KST), changes=changes)
        return self._replay(event, None, initial_profile, reviewer, clamp_time=True)

    def _replay(self, event, incoming, initial_profile, reviewer, *, clamp_time=False):
        event_input = {
            **event.model_dump(mode="json"),
            "notice_snapshot": incoming.model_dump(mode="json") if incoming else None,
        }
        with transaction(self.path) as db:
            saved = db.execute(
                "SELECT input, result FROM events WHERE id = ?", (event.id,)
            ).fetchone()
            if saved:
                previous_input = json.loads(saved["input"])
                previous_input.pop("effective_profile", None)
                if previous_input != event_input:
                    raise ValueError(
                        "이미 처리된 이벤트 ID에 다른 내용이 들어왔습니다."
                    )
                db.execute(
                    "UPDATE events SET duplicate_count = duplicate_count + 1 WHERE id = ?",
                    (event.id,),
                )
                return {
                    "event_id": event.id,
                    "outcome": "duplicate",
                    "original_outcome": json.loads(saved["result"])["outcome"],
                }

            state = db.execute("SELECT * FROM state WHERE singleton = 1").fetchone()
            profile = Profile.model_validate_json(
                state["profile"] if state else initial_profile.read_text()
            )
            previous_time = (
                datetime.fromisoformat(state["event_time"])
                if state and state["event_time"]
                else None
            )
            if clamp_time and previous_time:
                event = event.model_copy(update={"at": max(event.at, previous_time)})
                event_input["at"] = event.model_dump(mode="json")["at"]
            if previous_time and event.at < previous_time:
                raise ValueError("이벤트 시각이 마지막으로 처리한 시각보다 이전입니다.")

            stored = db.execute("SELECT * FROM notices ORDER BY rowid ASC").fetchall()
            if incoming:
                row = next(
                    (r for r in stored if r["notice_id"] == incoming.notice_id), None
                )
                notice = Notice.model_validate_json(row["notice"]) if row else None
                if event.type == "notice.corrected" and not notice:
                    raise ValueError("원본 공고를 먼저 처리하세요.")
                if notice and incoming.version == notice.version and incoming != notice:
                    raise ValueError("동일 공고 버전에 내용 변경이 있습니다.")
                changed = not notice or incoming.version > notice.version
                targets = [(incoming if changed else notice, row)]
            else:
                merged = {**profile.model_dump(), **event.changes}
                # Setting one region field replaces the other instead of keeping a ghost region.
                for new, old in (
                    ("preferred_regions", "preferred_region"),
                    ("preferred_region", "preferred_regions"),
                ):
                    if event.changes.get(new) is not None and old not in event.changes:
                        merged[old] = None
                updated = Profile.model_validate(merged)
                changed = updated != profile
                profile = updated
                targets = [(Notice.model_validate_json(r["notice"]), r) for r in stored]

            history = rejection_history(db, profile)
            results = [
                evaluate(db, event, notice, row, profile, changed, reviewer, history)
                for notice, row in targets
            ]
            if len(results) == 1:
                report = results[0]
            elif results:
                report = summarize(results)
            else:
                report = {"outcome": "waiting_for_notice", "notice_version": None}
            report["event_id"] = event.id
            report["event_time"] = event.at.isoformat()
            event_input["effective_profile"] = profile.model_dump(
                mode="json", exclude={"applicant_alias"}
            )
            db.execute(
                "INSERT INTO events (id, input, result) VALUES (?, ?, ?)",
                (event.id, encode(event_input), encode(report)),
            )
            # state keeps the singleton profile; notice/latest_event are informational only.
            adopted = db.execute(
                "SELECT 1 FROM notices WHERE latest_event = ?", (event.id,)
            ).fetchone()
            db.execute(
                """INSERT INTO state VALUES (1, ?, ?, ?, ?)
                   ON CONFLICT(singleton) DO UPDATE SET profile=excluded.profile, notice=excluded.notice,
                   latest_event=excluded.latest_event, event_time=excluded.event_time""",
                (
                    profile.model_dump_json(),
                    targets[0][0].model_dump_json()
                    if incoming
                    else (state["notice"] if state else None),
                    event.id if adopted else (state["latest_event"] if state else None),
                    event.at.isoformat(),
                ),
            )
            return report

    def want_to_apply(
        self, event_id, output_dir: Path | None = None, notice_id: str | None = None, *, prepare=None
    ):
        with transaction(self.path) as db:
            saved = db.execute(
                "SELECT result FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            if not saved:
                raise ValueError("현재 유효한 신청 제안 ID를 사용하세요.")
            result = json.loads(saved["result"])
            if "notice_results" in result:
                proposed = result["proposed_notice_ids"]
                if notice_id is None and len(proposed) > 1:
                    raise ValueError(
                        "신청 제안이 여러 공고에 있습니다. --notice <notice_id>로 공고를 지정하세요: "
                        + ", ".join(proposed)
                    )
                target = (
                    notice_id
                    if notice_id is not None
                    else (proposed[0] if proposed else None)
                )
                result = next(
                    (r for r in result["notice_results"] if r["notice_id"] == target),
                    None,
                )
                if result is None:
                    raise ValueError(
                        "신청 제안이 있는 이벤트에서만 신청서를 만들 수 있습니다."
                    )
            else:
                # legacy reports lack notice_id; the proposed application still carries it.
                target = result.get("notice_id") or (
                    result.get("application") or {}
                ).get("notice_id")
                if notice_id is not None and notice_id != target:
                    raise ValueError("이 이벤트에서 검토한 공고 ID와 다릅니다.")
            previous = db.execute(
                "SELECT * FROM drafts WHERE event_id = ? AND notice_id = ?",
                (event_id, target),
            ).fetchone()
            if previous:
                return draft_with_artifacts(db, previous, output_dir, prepare=prepare)
            stored = db.execute(
                "SELECT latest_event FROM notices WHERE notice_id = ?", (target,)
            ).fetchone()
            if not stored or event_id != stored["latest_event"]:
                raise ValueError("현재 유효한 신청 제안 ID를 사용하세요.")
            if result["outcome"] != "propose":
                raise ValueError(
                    "신청 제안이 있는 이벤트에서만 신청서를 만들 수 있습니다."
                )
            finalized = db.execute(
                f"SELECT 1 FROM drafts WHERE notice_id = ? AND {FINALIZED}", (target,)
            ).fetchone()
            if finalized:
                raise ValueError("이 공고에 이미 접수 중이거나 접수된 신청이 있습니다.")
            draft_id = str(uuid.uuid4())
            db.execute(
                "INSERT INTO drafts (id, event_id, notice_id, status, application) VALUES (?, ?, ?, 'awaiting_approval', ?)",
                (draft_id, event_id, target, encode(result["application"])),
            )
            return draft_with_artifacts(db, get_draft(db, draft_id), output_dir, prepare=prepare)

    def reject(self, draft_id, reason):
        if len(reason) > 1000:
            raise ValueError("거절 사유는 1,000자 이하로 입력하세요.")
        with transaction(self.path) as db:
            draft = get_draft(db, draft_id)
            if draft["status"] == "rejected":
                return public_draft(draft)
            if draft["status"] != "awaiting_approval":
                raise ValueError("검토 중인 신청서만 거절할 수 있습니다.")
            db.execute(
                "UPDATE drafts SET status = 'rejected', rejection = ? WHERE id = ?",
                (reason, draft_id),
            )
            return public_draft(get_draft(db, draft_id))

    def saved_notices(self) -> list[Notice]:
        with transaction(self.path) as db:
            return [
                Notice.model_validate_json(row["notice"])
                for row in db.execute("SELECT notice FROM notices ORDER BY rowid")
            ]

    def approval_summary(self, draft_id) -> dict:
        with transaction(self.path) as db:
            draft = get_draft(db, draft_id)
            app = json.loads(draft["application"])
            state = db.execute("SELECT event_time FROM state WHERE singleton = 1").fetchone()
            current = db.execute(
                "SELECT latest_event FROM notices WHERE notice_id = ?", (draft["notice_id"],)
            ).fetchone()
            if not state or not state["event_time"]:
                raise ValueError("최신 신청서를 확인하고 다시 승인하세요.")
            at = datetime.fromisoformat(state["event_time"])
            opens = datetime.fromisoformat(app["opens_at"])
            closes = datetime.fromisoformat(app["closes_at"])
            window = "before_open" if at < opens else "closed" if at > closes else "open"
            finalized = db.execute(
                f"SELECT 1 FROM drafts WHERE notice_id = ? AND id != ? AND {FINALIZED}",
                (draft["notice_id"], draft_id),
            ).fetchone()
            return {
                "draft_id": draft_id,
                "event_id": draft["event_id"],
                "application_digest": sha256(draft["application"].encode()).hexdigest(),
                "notice_id": draft["notice_id"],
                "notice_version": app["notice_version"],
                "complex_name": app["complex_name"],
                "housing_type": app["code"],
                "deposit_won": app["deposit_won"],
                "rent_won": app["rent_won"],
                "application_window": window,
                "can_approve": draft["status"] == "submission_pending" or (
                    draft["status"] == "awaiting_approval" and window == "open"
                    and current is not None and current["latest_event"] == draft["event_id"]
                    and not finalized
                ),
            }

    def approve(self, draft_id, *, expected: tuple[str, str] | None = None):
        with transaction(self.path) as db:
            draft = get_draft(db, draft_id)
            app = json.loads(draft["application"])
            if expected is not None and expected != (
                draft["event_id"], sha256(draft["application"].encode()).hexdigest(),
            ):
                raise ValueError("신청서가 변경되었습니다. 승인 요약을 다시 확인하세요.")
            if draft["status"] == "submitted":
                return public_draft(draft)
            if draft["status"] == "awaiting_approval":
                state = db.execute(
                    "SELECT event_time FROM state WHERE singleton = 1"
                ).fetchone()
                notice_row = db.execute(
                    "SELECT latest_event FROM notices WHERE notice_id = ?",
                    (draft["notice_id"],),
                ).fetchone()
                if (
                    not state
                    or not notice_row
                    or notice_row["latest_event"] != draft["event_id"]
                ):
                    raise ValueError("최신 신청서를 확인하고 다시 승인하세요.")
                if db.execute(
                    f"SELECT 1 FROM drafts WHERE notice_id = ? AND id != ? AND {FINALIZED}",
                    (draft["notice_id"], draft_id),
                ).fetchone():
                    raise ValueError("이 공고에 이미 접수 중이거나 접수된 신청이 있습니다.")
                at = datetime.fromisoformat(state["event_time"])
                opens_at = datetime.fromisoformat(app["opens_at"])
                if at < opens_at:
                    opens_label = opens_at.astimezone(KST).strftime("%Y-%m-%d %H:%M")
                    raise ValueError(
                        f"접수 시작 전입니다. {opens_label} (KST) 이후 승인할 수 있습니다."
                    )
                if at > datetime.fromisoformat(app["closes_at"]):
                    raise ValueError("접수 기간이 마감되어 승인할 수 없습니다.")
                db.execute(
                    "UPDATE drafts SET status = 'submission_pending', approved_at = ? WHERE id = ?",
                    (at.isoformat(), draft_id),
                )
            elif draft["status"] != "submission_pending":
                raise ValueError(
                    "거절되었거나 이전 버전인 신청서는 승인할 수 없습니다."
                )

        receipt = submit(self.port, draft_id, app)
        with transaction(self.path) as db:
            db.execute(
                "UPDATE drafts SET status = 'submitted', receipt = ? WHERE id = ?",
                (receipt, draft_id),
            )
            return public_draft(get_draft(db, draft_id))

    def status(self):
        """Show current operational state using only public summary fields."""
        with transaction(self.path) as db:
            state = db.execute("SELECT profile, event_time FROM state").fetchone()
            profile_summary = None
            if state:
                profile = Profile.model_validate_json(state["profile"])
                profile_summary = {
                    "target_regions": profile.target_regions,
                    "preference_priority": profile.preference_priority,
                    "max_deposit_won": profile.max_deposit_won,
                    "max_rent_won": profile.max_rent_won,
                    "minimum_area_type": profile.minimum_area_type,
                    "missing_checks": [
                        label for key, label in CHECK_LABELS.items()
                        if getattr(profile, key) is None
                    ],
                }
            drafts = [
                _operation_draft(row)
                for row in db.execute("SELECT * FROM drafts ORDER BY rowid")
            ]
            latest_drafts = {draft["notice_id"]: draft for draft in drafts}
            notices = []
            for row in db.execute("SELECT * FROM notices ORDER BY rowid"):
                notice = Notice.model_validate_json(row["notice"])
                facts = NoticeFacts.from_pages(notice.pages)
                at = datetime.fromisoformat(
                    (state["event_time"] if state else None) or row["updated_at"]
                )
                window = facts.application_window(at)
                latest_event = row["latest_event"]
                outcome = json.loads(row["latest_result"] or "{}").get("outcome")
                next_command = _command_hint("trace", latest_event) if latest_event else None
                draft = latest_drafts.get(notice.notice_id)
                if draft and (
                    draft["status"] in {"submission_pending", "submitted"}
                    or draft["event_id"] == latest_event
                ):
                    if draft["status"] == "awaiting_approval" and window != "open":
                        draft["next_command"] = _command_hint("trace", draft["event_id"])
                    next_command = draft["next_command"]
                elif latest_event and outcome == "propose" and window != "closed":
                    target = shlex.quote(_text_cell(notice.notice_id))
                    next_command = _command_hint(f"apply --notice={target}", latest_event)
                notices.append({
                    "notice_id": notice.notice_id,
                    "version": notice.version,
                    "complex_name": facts.complex_name,
                    "latest_event": latest_event,
                    "latest_outcome": outcome,
                    "application_window": window,
                    "updated_at": row["updated_at"],
                    "next_command": next_command,
                })
            seen_count = 0
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'seen_notices'"
            ).fetchone():
                seen_count = db.execute("SELECT count(*) FROM seen_notices").fetchone()[0]
            return {
                "profile": profile_summary,
                "notices": notices,
                "drafts": drafts,
                "draft_statuses": dict(sorted(Counter(d["status"] for d in drafts).items())),
                "seen_notices_count": seen_count,
            }

    def history(self, limit: int | None = None):
        """Return chronological summaries of the most recent events and drafts."""
        if limit is not None and limit <= 0:
            raise ValueError("--limit은 1 이상이어야 합니다.")
        sql_limit = -1 if limit is None else min(limit, 2**63 - 1)
        with transaction(self.path) as db:
            state = db.execute("SELECT event_time FROM state WHERE singleton = 1").fetchone()
            at = (
                datetime.fromisoformat(state["event_time"])
                if state and state["event_time"]
                else None
            )
            events = []
            for row in reversed(db.execute(
                "SELECT * FROM events ORDER BY rowid DESC LIMIT ?",
                (sql_limit,),
            ).fetchall()):
                report = json.loads(row["result"])
                event = json.loads(row["input"])
                notice_ids = []
                for sub in report.get("notice_results", [report]):
                    notice_id = sub.get("notice_id") or (sub.get("application") or {}).get("notice_id")
                    if notice_id:
                        notice_ids.append(notice_id)
                events.append({
                    "event_id": row["id"],
                    "event_type": event.get("type"),
                    "event_time": report.get("event_time", event.get("at")),
                    "outcome": report.get("outcome"),
                    "duplicate_count": row["duplicate_count"],
                    "notice_ids": notice_ids,
                })
            drafts = [
                _operation_draft(row, at)
                for row in reversed(db.execute(
                    "SELECT * FROM drafts ORDER BY rowid DESC LIMIT ?",
                    (sql_limit,),
                ).fetchall())
            ]
            return {"events": events, "drafts": drafts}

    def trace(self, event_id):
        with transaction(self.path) as db:
            event = db.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            if not event:
                raise ValueError("실행 기록을 찾을 수 없습니다.")
            return _build_trace(db, event)

    def export_traces(self, output_dir: Path | None = None) -> dict:
        """Export ordered event traces and optionally write JSON/Markdown artifacts."""
        with transaction(self.path) as db:
            rows = db.execute("SELECT * FROM events ORDER BY rowid ASC").fetchall()
            traces = [
                {"event_id": row["id"], **_build_trace(db, row)} for row in rows
            ]

        outcomes = Counter(entry["result"]["outcome"] for entry in traces)
        agent_invoked_count = sum(
            sum(
                1
                for sub in entry["result"]["notice_results"]
                if sub.get("agent_invoked") is True
            )
            if "notice_results" in entry["result"]
            else int(entry["result"].get("agent_invoked") is True)
            for entry in traces
        )
        unique_drafts = {}
        for entry in traces:
            items = (
                entry["drafts"]
                if "drafts" in entry
                else ([entry["draft"]] if entry["draft"] is not None else [])
            )
            for item in items:
                unique_drafts[item["id"]] = item["status"]
        draft_statuses = Counter(unique_drafts.values())
        summary = {
            "outcomes": dict(sorted(outcomes.items())),
            "agent_invoked_count": agent_invoked_count,
            "draft_statuses": dict(sorted(draft_statuses.items())),
        }
        payload = {"trace_count": len(traces), "summary": summary, "traces": traces}
        if output_dir is None:
            return payload

        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = output_dir / "traces.json"
        md_path = output_dir / "traces.md"
        json_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        md_path.write_text(format_traces_markdown(payload), encoding="utf-8")
        return {
            "trace_count": len(traces),
            "summary": summary,
            "json_path": str(json_path),
            "markdown_path": str(md_path),
        }


def _operation_draft(row, at: datetime | None = None):
    status = row["status"]
    app = json.loads(row["application"])
    can_approve = status in {"awaiting_approval", "submission_pending"}
    if status == "awaiting_approval" and at is not None:
        opens_raw, closes_raw = app.get("opens_at"), app.get("closes_at")
        if opens_raw and closes_raw:
            if at < datetime.fromisoformat(opens_raw) or at > datetime.fromisoformat(closes_raw):
                can_approve = False
    if can_approve:
        next_command = _command_hint("approve", row["id"])
    else:
        next_command = _command_hint("trace", row["event_id"])
    return {
        "draft_id": row["id"],
        "event_id": row["event_id"],
        "notice_id": row["notice_id"],
        "housing_type": app.get("code"),
        "status": status,
        "receipt": row["receipt"],
        "next_command": next_command,
    }


def _text_cell(value):
    return "-" if value is None else strip_unsafe_chars(" ".join(str(value).splitlines()))


def _command_hint(command, identifier):
    identifier = _text_cell(identifier)
    separator = " -- " if identifier.startswith("-") else " "
    return f"housing-agent {command}{separator}{shlex.quote(identifier)}"


def _text_section(title, records):
    lines = [title]
    for record in records:
        first, *rest = (
            f"{key}={_text_cell(value)}" for key, value in record.items()
        )
        lines.append(f"  {first}")
        for start in range(0, len(rest), 2):
            lines.append("    " + "  |  ".join(rest[start:start + 2]))
    return lines if records else [title, "  없음"]


def format_status_text(payload):
    profile = payload["profile"]
    lines = _text_section("프로필", [profile] if profile else [])
    lines.extend(_text_section("공고", payload["notices"]))
    lines.extend(_text_section("신청서", payload["drafts"]))
    counts = payload["draft_statuses"]
    lines.extend(_text_section("신청서 상태 집계", [counts] if counts else []))
    if payload["seen_notices_count"]:
        lines.append(f"조회한 공고 수 {payload['seen_notices_count']}건")
    return "\n".join(lines)


def format_history_text(payload):
    return "\n".join([
        *_text_section("이벤트", payload["events"]),
        *_text_section("신청서", payload["drafts"]),
    ])


def evaluate(db, event, notice, row, profile, changed, reviewer, history):
    """Evaluate one notice for an event and update its per-notice state and draft status."""
    facts = NoticeFacts.from_pages(notice.pages)
    current_window = facts.application_window(event.at)
    previous_time = datetime.fromisoformat(row["updated_at"]) if row else None
    window_changed = (
        previous_time is not None
        and facts.application_window(previous_time) != current_window
    )
    latest_event = row["latest_event"] if row else None
    latest_result = json.loads(row["latest_result"]) if row and row["latest_result"] else {}

    if changed or window_changed:
        report = decide(notice, profile, event.at, reviewer, history)
        latest_draft = (
            db.execute(
                "SELECT id, status FROM drafts WHERE event_id = ? AND notice_id = ?",
                (latest_event, notice.notice_id),
            ).fetchone()
            if latest_event
            else None
        )
        same_proposal = (
            report.get("application") is not None
            and report.get("application") == latest_result.get("application")
            and not (latest_draft and latest_draft["status"] == "rejected")
        )
        if (
            latest_draft
            and latest_draft["status"] == "awaiting_approval"
            and not same_proposal
        ):
            db.execute(
                "UPDATE drafts SET status = 'superseded' WHERE id = ?",
                (latest_draft["id"],),
            )
        if same_proposal:
            report = dict(report, outcome="unchanged", previous_event_id=latest_event)
        else:
            latest_event = event.id
    else:
        report = {"outcome": "unchanged", "application_window": current_window}

    report["notice_id"] = notice.notice_id
    report["notice_version"] = notice.version
    report["source_url"] = notice.source_url
    report["simulated_revision"] = notice.simulated_revision
    if latest_event == event.id:
        latest_result = report
    db.execute(
        """INSERT INTO notices (notice_id, notice, latest_event, latest_result, updated_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(notice_id) DO UPDATE SET
               notice=excluded.notice,
               latest_event=excluded.latest_event,
               latest_result=excluded.latest_result,
               updated_at=excluded.updated_at""",
        (
            notice.notice_id,
            notice.model_dump_json(),
            latest_event,
            encode(latest_result) if latest_result else None,
            event.at.isoformat(),
        ),
    )
    return report


def summarize(results: list[dict]) -> dict:
    """Aggregate multiple per-notice results into a single profile.updated event summary."""
    outcomes = {r["outcome"] for r in results}
    if "propose" in outcomes:
        outcome = "propose"
    elif "clarify" in outcomes:
        outcome = "clarify"
    elif outcomes == {"unchanged"}:
        outcome = "unchanged"
    else:
        outcome = "silent"
    proposed = [r["notice_id"] for r in results if r["outcome"] == "propose"]
    parts = [
        f"{r['notice_id']}({OUTCOME_LABELS.get(r['outcome'], r['outcome'])})"
        for r in results
    ]
    return {
        "outcome": outcome,
        "notice_version": None,
        "notice_count": len(results),
        "proposed_notice_ids": proposed,
        "notice_results": results,
        "agent_invoked": any(r.get("agent_invoked") is True for r in results),
        "metadata": _rollup_metadata(r.get("metadata") for r in results),
        "reason": f"총 {len(results)}건 공고 검토: " + ", ".join(parts),
    }


def _rollup_metadata(items):
    rollup = {
        "model_id": [],
        "duration_ms": 0,
        "token_usage": None,
        "run_id": [],
        "external_trace": [],
    }
    for item in items:
        if not item:
            continue
        rollup["duration_ms"] += item.get("duration_ms") or 0
        if usage := item.get("token_usage"):
            if rollup["token_usage"] is None:
                rollup["token_usage"] = dict(input_tokens=0, output_tokens=0, total_tokens=0)
            for key in rollup["token_usage"]:
                rollup["token_usage"][key] += usage.get(key, 0)
        for key in ("model_id", "run_id", "external_trace"):
            value = item.get(key)
            if value:
                for entry in value if isinstance(value, list) else [value]:
                    if entry not in rollup[key]:
                        rollup[key].append(entry)
    return rollup


def _build_trace(db, row):
    report = json.loads(row["result"])
    metadata = report.get("metadata")
    if "notice_results" not in report:
        draft_event_id = report.get("previous_event_id") or row["id"]
        target = report.get("notice_id") or (report.get("application") or {}).get(
            "notice_id"
        )
        if target:
            draft = db.execute(
                "SELECT * FROM drafts WHERE event_id = ? AND notice_id = ?",
                (draft_event_id, target),
            ).fetchone()
        else:
            draft = db.execute(
                "SELECT * FROM drafts WHERE event_id = ?", (draft_event_id,)
            ).fetchone()
        return {
            "input": json.loads(row["input"]),
            "result": report,
            "metadata": metadata,
            "duplicate_count": row["duplicate_count"],
            "draft": public_draft(draft) if draft else None,
        }

    drafts = []
    seen_ids = set()
    for sub in report["notice_results"]:
        draft_event_id = sub.get("previous_event_id") or row["id"]
        draft = db.execute(
            "SELECT * FROM drafts WHERE event_id = ? AND notice_id = ?",
            (draft_event_id, sub["notice_id"]),
        ).fetchone()
        if draft and draft["id"] not in seen_ids:
            seen_ids.add(draft["id"])
            drafts.append(public_draft(draft))
    return {
        "input": json.loads(row["input"]),
        "result": report,
        "metadata": metadata,
        "duplicate_count": row["duplicate_count"],
        "draft": drafts[0] if len(drafts) == 1 else None,
        "drafts": drafts,
    }


def _md_cell(value) -> str:
    text = (
        str(value)
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\u2028", " ")
        .replace("\u2029", " ")
    )
    return (
        strip_unsafe_chars(text)
        .replace("\\", "\\\\")
        .replace("|", "\\|")
        .replace("<", "&lt;")
        .replace("`", "\\`")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def _metadata_details(metadata):
    details = []
    for key in ("model_id", "duration_ms", "token_usage", "run_id", "external_trace"):
        value = metadata.get(key)
        if value is None or value == []:
            continue
        values = value if isinstance(value, list) else [value]
        cells = [
            _md_cell(", ".join(f"{name}={field}" for name, field in entry.items()))
            if isinstance(entry, dict) else _md_cell(entry)
            for entry in values
        ]
        details.append(f"{key}: " + "; ".join(cells))
    return details


def format_traces_markdown(payload: dict) -> str:
    """Format exported traces and summary counts into concise Markdown."""
    summary = payload["summary"]
    outcomes = (
        ", ".join(f"`{_md_cell(k)}` {v}건" for k, v in summary["outcomes"].items())
        or "없음"
    )
    draft_statuses = (
        ", ".join(
            f"`{_md_cell(k)}` {v}건" for k, v in summary["draft_statuses"].items()
        )
        or "없음"
    )
    lines = [
        "# 실행 기록 요약 (housing-agent)",
        "",
        f"- 총 실행 기록: {payload['trace_count']}건",
        f"- 모델 호출 건수: {summary['agent_invoked_count']}건",
        f"- 판단 결과 분포: {outcomes}",
        f"- 초안 상태 분포: {draft_statuses}",
        "",
    ]
    if payload["trace_count"] == 0:
        lines.append("저장된 실행 기록이 없습니다.")
        return "\n".join(lines) + "\n"

    metadata = [
        entry.get("metadata") or entry["result"].get("metadata")
        for entry in payload["traces"]
    ]
    if any(metadata):
        lines.extend(["## 모델 실행 메타데이터", ""])
        lines.extend(f"- {detail}" for detail in _metadata_details(_rollup_metadata(metadata)))
        lines.append("")

    lines.extend(
        [
            "| # | event_id | event_time | outcome | window | agent_invoked | draft_status | evidence_pages | reason |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    details = []
    for idx, (entry, event_metadata) in enumerate(zip(payload["traces"], metadata), 1):
        result = entry["result"]
        sub_results = result.get("notice_results")
        entry_drafts = (
            entry["drafts"]
            if "drafts" in entry
            else ([entry["draft"]] if entry.get("draft") is not None else [])
        )
        if sub_results:
            pages = (
                ",".join(
                    str(p)
                    for p in sorted(
                        {
                            page
                            for sub in sub_results
                            for page in sub.get("evidence_pages", [])
                        }
                    )
                )
                or "-"
            )
            windows = list(
                dict.fromkeys(
                    sub.get("application_window", "-") for sub in sub_results
                )
            )
            window_cell = ", ".join(windows)
            draft_cell = (
                ", ".join(f"{d['notice_id']}:{d['status']}" for d in entry_drafts)
                or "-"
            )
        else:
            draft = entry.get("draft")
            pages = ",".join(str(p) for p in result.get("evidence_pages", [])) or "-"
            window_cell = result.get("application_window", "-")
            draft_cell = draft["status"] if draft else "-"

        lines.append(
            "| "
            + " | ".join(
                [
                    str(idx),
                    _md_cell(entry["event_id"]),
                    _md_cell(result.get("event_time", "-")),
                    _md_cell(result.get("outcome", "-")),
                    _md_cell(window_cell),
                    _md_cell(bool(result.get("agent_invoked", False))),
                    _md_cell(draft_cell),
                    _md_cell(pages),
                    _md_cell(result.get("reason", "-")),
                ]
            )
            + " |"
        )
        notes = _metadata_details(event_metadata or {})
        if entry.get("duplicate_count"):
            notes.append(f"중복 재생 {entry['duplicate_count']}회")
        if sub_results:
            for sub in sub_results:
                sub_parts = [f"{_md_cell(sub['notice_id'])}({_md_cell(sub.get('outcome', '-'))})"]
                sub_parts.extend(_metadata_details(sub.get("metadata") or {}))
                sub_calls = sub.get("trace") or []
                if sub_calls:
                    sub_parts.append(f"도구 {len(sub_calls)}회")
                sub_review = sub.get("agent_review") or {}
                if sub_review.get("reason"):
                    label = (
                        "근거(필터링됨)"
                        if sub_review.get("reason_filtered")
                        else "근거"
                    )
                    sub_parts.append(f"{label}: {_md_cell(sub_review['reason'])}")
                notes.append(" ".join(sub_parts))
            for d in entry_drafts:
                if d.get("receipt"):
                    notes.append(
                        f"{_md_cell(d['notice_id'])} 모의 접수번호 `{_md_cell(d['receipt'])}`"
                    )
                if d.get("rejection"):
                    notes.append(
                        f"{_md_cell(d['notice_id'])} 거절 사유: {_md_cell(d['rejection'])}"
                    )
        else:
            draft = entry.get("draft")
            tool_calls = result.get("trace") or []
            if tool_calls:
                notes.append(f"도구 호출 {len(tool_calls)}회")
            if draft and draft.get("receipt"):
                notes.append(f"모의 접수번호 `{_md_cell(draft['receipt'])}`")
            if draft and draft.get("rejection"):
                notes.append(f"거절 사유: {_md_cell(draft['rejection'])}")
            review = result.get("agent_review") or {}
            if review.get("reason"):
                label = (
                    "판단 근거(필터링됨)"
                    if review.get("reason_filtered")
                    else "판단 근거"
                )
                notes.append(f"{label}: {_md_cell(review['reason'])}")
        if notes:
            details.append(f"- `{_md_cell(entry['event_id'])}`: " + " · ".join(notes))

    if details:
        lines.extend(["", "## 상세 내역", "", *details])
    return "\n".join(lines) + "\n"


def rejection_history(db, profile):
    """PII-free rejected-draft records for the reviewer; reasons are untrusted user text."""
    rows = []
    for row in db.execute(
        "SELECT application, rejection FROM drafts WHERE status = 'rejected' ORDER BY rowid ASC"
    ):
        app = json.loads(row["application"])
        rows.append(
            {
                "notice_id": app["notice_id"],
                "notice_version": app["notice_version"],
                "housing_type": app["code"],
                "deposit_won": app["deposit_won"],
                "rent_won": app["rent_won"],
                "applicant_alias": app.get("applicant_alias"),
                "reason": row["rejection"] or "",
            }
        )
    return sanitize_rejection_history(rows, profile)


def get_draft(db, draft_id):
    draft = db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if draft is None:
        raise ValueError("신청서를 찾을 수 없습니다.")
    return draft


def draft_with_artifacts(db, row, output_dir, *, prepare=None):
    """Public draft plus artifacts derived from the proposing event's stored result."""
    draft = public_draft(row)
    saved = db.execute(
        "SELECT result FROM events WHERE id = ?", (row["event_id"],)
    ).fetchone()
    result = json.loads(saved["result"])
    if "notice_results" in result:
        matched = next(
            (r for r in result["notice_results"] if r["notice_id"] == row["notice_id"]),
            {},
        )
        artifacts = matched.get("artifacts")
    else:
        artifacts = result.get("artifacts")
    if artifacts:
        draft["artifacts"] = artifacts
    if output_dir is not None:
        if not artifacts:
            raise ValueError("이 신청서에는 저장된 안내 자료가 없습니다. 이벤트를 다시 재생하세요.")
        stamp = datetime.fromisoformat(result["event_time"])
        draft.update(
            write_artifacts(Path(output_dir), draft["application"], artifacts, stamp)
        )
    if prepare is not None:
        return prepare(draft, result.get("event_time"))
    return draft


def public_draft(row):
    return {
        **dict(row),
        "application": json.loads(row["application"]),
        "simulated_submission": True,
    }
