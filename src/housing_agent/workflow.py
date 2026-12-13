import json
import sqlite3
import uuid
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from housing_agent.artifacts import write_artifacts
from housing_agent.domain import KST, Event, Notice, NoticeFacts, Profile
from housing_agent.mock_server import submit
from housing_agent.review import (
    decide,
    sanitize_rejection_history,
    strip_unsafe_chars,
)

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
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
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
                report = decide(
                    notice,
                    profile,
                    event.at,
                    reviewer,
                    rejection_history(db, profile),
                )
                latest_draft = db.execute(
                    "SELECT id, status FROM drafts WHERE event_id = ?",
                    (latest_event,),
                ).fetchone()
                current_result = db.execute(
                    "SELECT result FROM events WHERE id = ?",
                    (latest_event,),
                ).fetchone()
                previous = (
                    json.loads(current_result["result"]) if current_result else {}
                )
                same_proposal = (
                    report.get("application") is not None
                    and report.get("application") == previous.get("application")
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

    def want_to_apply(self, event_id, output_dir: Path | None = None):
        with transaction(self.path) as db:
            previous = db.execute(
                "SELECT * FROM drafts WHERE event_id = ?", (event_id,)
            ).fetchone()
            if previous:
                return draft_with_artifacts(db, previous, output_dir)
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
            return draft_with_artifacts(db, get_draft(db, draft_id), output_dir)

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
            1 for entry in traces if entry["result"].get("agent_invoked") is True
        )
        unique_drafts = {
            entry["draft"]["id"]: entry["draft"]["status"]
            for entry in traces
            if entry["draft"] is not None
        }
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


def _build_trace(db, row):
    report = json.loads(row["result"])
    draft_event_id = report.get("previous_event_id") or row["id"]
    draft = db.execute(
        "SELECT * FROM drafts WHERE event_id = ?", (draft_event_id,)
    ).fetchone()
    return {
        "input": json.loads(row["input"]),
        "result": report,
        "duplicate_count": row["duplicate_count"],
        "draft": public_draft(draft) if draft else None,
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

    lines.extend(
        [
            "| # | event_id | event_time | outcome | window | agent_invoked | draft_status | evidence_pages | reason |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
    )
    details = []
    for idx, entry in enumerate(payload["traces"], 1):
        result = entry["result"]
        draft = entry["draft"]
        pages = ",".join(str(p) for p in result.get("evidence_pages", [])) or "-"
        lines.append(
            "| "
            + " | ".join(
                [
                    str(idx),
                    _md_cell(entry["event_id"]),
                    _md_cell(result.get("event_time", "-")),
                    _md_cell(result.get("outcome", "-")),
                    _md_cell(result.get("application_window", "-")),
                    _md_cell(bool(result.get("agent_invoked", False))),
                    _md_cell(draft["status"] if draft else "-"),
                    _md_cell(pages),
                    _md_cell(result.get("reason", "-")),
                ]
            )
            + " |"
        )
        notes = []
        if entry["duplicate_count"]:
            notes.append(f"중복 재생 {entry['duplicate_count']}회")
        tool_calls = result.get("trace") or []
        if tool_calls:
            notes.append(f"도구 호출 {len(tool_calls)}회")
        if draft and draft.get("receipt"):
            notes.append(f"모의 접수번호 `{_md_cell(draft['receipt'])}`")
        if draft and draft.get("rejection"):
            notes.append(f"거절 사유: {_md_cell(draft['rejection'])}")
        review = result.get("agent_review") or {}
        if review.get("reason"):
            label = "판단 근거(필터링됨)" if review.get("reason_filtered") else "판단 근거"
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


def draft_with_artifacts(db, row, output_dir):
    """Public draft plus artifacts derived from the proposing event's stored result."""
    draft = public_draft(row)
    saved = db.execute(
        "SELECT result FROM events WHERE id = ?", (row["event_id"],)
    ).fetchone()
    result = json.loads(saved["result"])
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
    return draft


def public_draft(row):
    return {
        **dict(row),
        "application": json.loads(row["application"]),
        "simulated_submission": True,
    }
