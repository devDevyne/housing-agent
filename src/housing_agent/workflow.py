import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from housing_agent.domain import KST, Event, Notice, NoticeFacts, Profile
from housing_agent.mock_server import submit
from housing_agent.review import decide

SCHEMA = """
CREATE TABLE IF NOT EXISTS state (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    profile TEXT NOT NULL, notice TEXT, latest_event TEXT, event_time TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, input TEXT NOT NULL, result TEXT NOT NULL,
    duplicate_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
    application TEXT NOT NULL, approved_at TEXT, receipt TEXT, rejection TEXT
);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


@contextmanager
def transaction(path):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(SCHEMA)
        with db:
            db.execute("BEGIN IMMEDIATE")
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
            notice = (
                Notice.model_validate_json(state["notice"])
                if state and state["notice"]
                else None
            )
            previous_time = (
                datetime.fromisoformat(state["event_time"])
                if state and state["event_time"]
                else None
            )
            if previous_time and event.at < previous_time:
                raise ValueError("이벤트 시각이 마지막으로 처리한 시각보다 이전입니다.")

            changed = True
            if incoming:
                if notice and notice.notice_id != incoming.notice_id:
                    raise ValueError("이 MVP는 공고 한 건의 이력만 처리합니다.")
                if event.type == "notice.corrected" and not notice:
                    raise ValueError("원본 공고를 먼저 처리하세요.")
                if notice and incoming.version == notice.version and incoming != notice:
                    raise ValueError("동일 공고 버전에 내용 변경이 있습니다.")
                changed = not notice or incoming.version > notice.version
                if changed:
                    notice = incoming
            else:
                updated = Profile.model_validate(
                    {**profile.model_dump(), **event.changes}
                )
                changed = updated != profile
                profile = updated

            window_changed = False
            if notice:
                facts = NoticeFacts.from_pages(notice.pages)
                current_window = facts.application_window(event.at)
                window_changed = (
                    previous_time is not None
                    and facts.application_window(previous_time) != current_window
                )

            latest_event = state["latest_event"] if state else None
            if (changed or window_changed) and notice:
                report = decide(notice, profile, event.at, reviewer)
                current_draft = db.execute(
                    "SELECT * FROM drafts WHERE event_id = ? AND status = 'awaiting_approval'",
                    (latest_event,),
                ).fetchone()
                current_result = db.execute(
                    "SELECT result FROM events WHERE id = ?",
                    (latest_event,),
                ).fetchone()
                previous = (
                    json.loads(current_result["result"]) if current_result else {}
                )
                same_proposal = report.get("application") is not None and report.get(
                    "application"
                ) == previous.get("application")
                if current_draft and not same_proposal:
                    db.execute(
                        "UPDATE drafts SET status = 'superseded' WHERE id = ?",
                        (current_draft["id"],),
                    )
                if same_proposal:
                    report = dict(
                        report, outcome="unchanged", previous_event_id=latest_event
                    )
                else:
                    latest_event = event.id
            else:
                report = {"outcome": "unchanged" if notice else "waiting_for_notice"}
                if notice:
                    report["application_window"] = current_window

            report["event_id"] = event.id
            report["notice_version"] = notice.version if notice else None
            report["event_time"] = event.at.isoformat()
            if notice:
                report["source_url"] = notice.source_url
                report["simulated_revision"] = notice.simulated_revision
            event_input["effective_profile"] = profile.model_dump(
                mode="json", exclude={"applicant_alias"}
            )
            db.execute(
                "INSERT INTO events (id, input, result) VALUES (?, ?, ?)",
                (event.id, encode(event_input), encode(report)),
            )
            db.execute(
                """INSERT INTO state VALUES (1, ?, ?, ?, ?)
                   ON CONFLICT(singleton) DO UPDATE SET profile=excluded.profile, notice=excluded.notice,
                   latest_event=excluded.latest_event, event_time=excluded.event_time""",
                (
                    profile.model_dump_json(),
                    notice.model_dump_json() if notice else None,
                    latest_event,
                    event.at.isoformat(),
                ),
            )
            return report

    def want_to_apply(self, event_id):
        with transaction(self.path) as db:
            previous = db.execute(
                "SELECT * FROM drafts WHERE event_id = ?", (event_id,)
            ).fetchone()
            if previous:
                return public_draft(previous)
            state = db.execute("SELECT latest_event FROM state").fetchone()
            if not state or event_id != state["latest_event"]:
                raise ValueError("현재 유효한 신청 제안 ID를 사용하세요.")
            event = db.execute(
                "SELECT result FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            result = json.loads(event["result"])
            if result["outcome"] != "propose":
                raise ValueError(
                    "신청 제안이 있는 이벤트에서만 신청서를 만들 수 있습니다."
                )
            finalized = db.execute(
                "SELECT 1 FROM drafts WHERE status IN ('submission_pending', 'submitted')"
            ).fetchone()
            if finalized:
                raise ValueError("이 공고에 이미 접수 중이거나 접수된 신청이 있습니다.")
            draft_id = str(uuid.uuid4())
            db.execute(
                "INSERT INTO drafts (id, event_id, status, application) VALUES (?, ?, 'awaiting_approval', ?)",
                (draft_id, event_id, encode(result["application"])),
            )
            return public_draft(get_draft(db, draft_id))

    def reject(self, draft_id, reason):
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

    def approve(self, draft_id):
        with transaction(self.path) as db:
            draft = get_draft(db, draft_id)
            app = json.loads(draft["application"])
            if draft["status"] == "submitted":
                return public_draft(draft)
            if draft["status"] == "awaiting_approval":
                state = db.execute("SELECT * FROM state").fetchone()
                if state["latest_event"] != draft["event_id"]:
                    raise ValueError("최신 신청서를 확인하고 다시 승인하세요.")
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

    def trace(self, event_id):
        with transaction(self.path) as db:
            event = db.execute(
                "SELECT * FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            if not event:
                raise ValueError("실행 기록을 찾을 수 없습니다.")
            report = json.loads(event["result"])
            if report.get("previous_event_id"):
                event_id = report["previous_event_id"]
            draft = db.execute(
                "SELECT * FROM drafts WHERE event_id = ?", (event_id,)
            ).fetchone()
            return {
                "input": json.loads(event["input"]),
                "result": report,
                "duplicate_count": event["duplicate_count"],
                "draft": public_draft(draft) if draft else None,
            }


def get_draft(db, draft_id):
    draft = db.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if draft is None:
        raise ValueError("신청서를 찾을 수 없습니다.")
    return draft


def public_draft(row):
    return {
        **dict(row),
        "application": json.loads(row["application"]),
        "simulated_submission": True,
    }
