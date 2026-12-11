import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from threading import Thread

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from housing_agent import cli, workflow
from housing_agent.mock_server import make_server
from housing_agent.review import DeepAgentsReviewer, ReplayReviewer

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def submission_server(tmp_path):
    receipts = tmp_path / "receipts.sqlite"
    with make_server(0, receipts) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, receipts
        finally:
            server.shutdown()
            thread.join()


def replay(agent, filename, reviewer=None):
    return agent.replay(
        EXAMPLES / "events" / filename,
        EXAMPLES / "profile.json",
        reviewer or ReplayReviewer(),
    )


def propose(agent, reviewer=None):
    assert replay(agent, "01-published.json")["outcome"] == "silent"
    result = replay(agent, "02-budget.json", reviewer)
    assert result["outcome"] == "propose"
    assert result["application"]["code"] == "16A"
    return result


def test_profile_change_and_duplicate_event(tmp_path):
    agent = workflow.Workflow(tmp_path / "state.sqlite")
    proposal = propose(agent)
    assert proposal["application"]["deposit_won"] == 43_844_000
    assert replay(agent, "02-budget.json")["outcome"] == "duplicate"
    assert agent.trace(proposal["event_id"])["duplicate_count"] == 1
    draft = agent.want_to_apply(proposal["event_id"])
    assert agent.want_to_apply(proposal["event_id"])["id"] == draft["id"]


def test_approval_retry_after_receipt_response_is_lost(
    tmp_path, submission_server, monkeypatch
):
    port, receipts = submission_server
    agent = workflow.Workflow(tmp_path / "state.sqlite", port)
    draft = agent.want_to_apply(propose(agent)["event_id"])
    original_submit = workflow.submit

    def lose_response(*args):
        original_submit(*args)
        raise ValueError("simulated lost receipt response")

    monkeypatch.setattr(workflow, "submit", lose_response)
    with pytest.raises(ValueError, match="lost receipt"):
        agent.approve(draft["id"])
    assert agent.trace(draft["event_id"])["draft"]["status"] == "submission_pending"
    monkeypatch.setattr(workflow, "submit", original_submit)
    final = agent.approve(draft["id"])
    assert final["receipt"].startswith("MOCK-")
    assert agent.approve(draft["id"]) == final
    with closing(sqlite3.connect(receipts)) as db:
        assert db.execute("SELECT receipt FROM receipts").fetchall() == [
            (final["receipt"],)
        ]


def test_correction_supersedes_pending_review_and_rejection_has_no_receipt(
    tmp_path, submission_server
):
    port, receipts = submission_server
    agent = workflow.Workflow(tmp_path / "state.sqlite", port)
    draft = agent.want_to_apply(propose(agent)["event_id"])
    corrected = replay(agent, "03-correction.json")
    assert corrected["application"]["simulated_revision"]
    with pytest.raises(ValueError, match="이전 버전"):
        agent.approve(draft["id"])
    revised = agent.want_to_apply(corrected["event_id"])
    assert revised["application"]["closes_at"] < draft["application"]["closes_at"]
    assert agent.reject(revised["id"], "일정이 안 맞음")["status"] == "rejected"
    with pytest.raises(ValueError, match="거절"):
        agent.approve(revised["id"])
    with closing(sqlite3.connect(receipts)) as db:
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone() == (0,)


def test_missing_income_invalidates_unapproved_draft(tmp_path):
    agent = workflow.Workflow(tmp_path / "state.sqlite")
    draft = agent.want_to_apply(propose(agent)["event_id"])
    missing = replay(agent, "04-missing.json")
    assert missing["outcome"] == "clarify"
    assert missing["checks"]["missing"] == ["월평균소득"]
    with pytest.raises(ValueError, match="이전 버전"):
        agent.approve(draft["id"])


def update_profile(agent, path, event_id, changes):
    path.write_text(
        json.dumps(
            {
                "id": event_id,
                "type": "profile.updated",
                "at": "2026-12-21T11:03:00+09:00",
                "changes": changes,
            }
        )
    )
    return agent.replay(path, EXAMPLES / "profile.json", ReplayReviewer())


def test_unavailable_savings_proof_is_silent_and_supersedes_draft(tmp_path):
    agent = workflow.Workflow(tmp_path / "state.sqlite")
    draft = agent.want_to_apply(propose(agent)["event_id"])
    result = update_profile(
        agent,
        tmp_path / "savings-false.json",
        "savings-proof-false",
        {"savings_proof_available": False},
    )
    assert result["outcome"] == "silent"
    assert result["agent_invoked"] is False
    assert result["checks"]["incompatible"] == ["입주 전 청약저축 가입 증명 가능 여부"]
    assert result["checks"]["missing"] == []
    with pytest.raises(ValueError, match="이전 버전"):
        agent.approve(draft["id"])


def test_unknown_savings_proof_requires_clarification(tmp_path):
    agent = workflow.Workflow(tmp_path / "state.sqlite")
    propose(agent)
    result = update_profile(
        agent,
        tmp_path / "savings-none.json",
        "savings-proof-none",
        {"savings_proof_available": None},
    )
    assert result["outcome"] == "clarify"
    assert result["agent_invoked"] is False
    assert result["checks"]["missing"] == ["입주 전 청약저축 가입 증명 가능 여부"]
    assert result["checks"]["incompatible"] == []


@pytest.mark.parametrize("explicit_model", [None, "cli-model"])
def test_cli_loads_dotenv_before_selecting_model(tmp_path, monkeypatch, explicit_model):
    monkeypatch.chdir(tmp_path)
    for variable in ("HOUSING_AGENT_MODEL", "OPENAI_API_KEY"):
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)
    monkeypatch.setenv("OPENROUTER_API_KEY", "shell-test-key")
    (tmp_path / ".env").write_text(
        "HOUSING_AGENT_MODEL=dotenv-model\n"
        "OPENROUTER_API_KEY=dotenv-test-key\n"
        "OPENAI_API_KEY=dotenv-openai-test-key\n"
    )
    argv = ["housing-agent", "replay", "event.json"]
    if explicit_model:
        argv.extend(["--model", explicit_model])
    monkeypatch.setattr(sys, "argv", argv)

    def replay(self, event, profile, reviewer):
        assert reviewer.model == (explicit_model or "dotenv-model")
        assert os.environ["OPENROUTER_API_KEY"] == "shell-test-key"
        assert os.environ["OPENAI_API_KEY"] == "dotenv-openai-test-key"
        return {"outcome": "silent"}

    monkeypatch.setattr(workflow.Workflow, "replay", replay)
    assert cli.main() == 0


@pytest.mark.parametrize("use_openrouter", [False, True])
def test_deepagents_graph_calls_real_read_tools_with_scripted_model(
    tmp_path, monkeypatch, use_openrouter
):
    class ScriptedToolModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, *, tool_choice=None, **kwargs):
            return self

    pages = [3, 4, 8, 9, 15]
    tools = [
        {"name": "read_profile", "args": {}, "id": "profile"},
        {"name": "search_notice", "args": {"keyword": "임대조건"}, "id": "search"},
        *[
            {"name": "read_notice_page", "args": {"page": page}, "id": f"page-{page}"}
            for page in pages
        ],
    ]
    response = {
        "outcome": "propose",
        "housing_type": "16A형",
        "reason": "월평균소득 310만원을 확인했습니다.",
        "evidence_pages": [3, 8, 9, 15],
    }
    model = ScriptedToolModel(
        responses=[
            AIMessage(content="", tool_calls=tools),
            AIMessage(
                content="",
                tool_calls=[{"name": "AgentReview", "args": response, "id": "review"}],
            ),
        ]
    )
    configured_model = model
    if use_openrouter:
        import langchain_openrouter

        def openrouter_model(**kwargs):
            assert kwargs == {
                "model": "nvidia/nemotron-3.5-lightning:free",
                "openrouter_provider": {"require_parameters": True},
            }
            return model

        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        monkeypatch.setattr(langchain_openrouter, "ChatOpenRouter", openrouter_model)
        configured_model = "openrouter:nvidia/nemotron-3.5-lightning:free"

    agent = workflow.Workflow(tmp_path / "state.sqlite")
    report = propose(agent, DeepAgentsReviewer(configured_model))
    assert report["agent_invoked"]
    assert "310만원" not in json.dumps(report, ensure_ascii=False)
    assert "43,844,000원" in report["reason"]
    assert report["evidence_pages"] == pages
    assert report["agent_review"]["evidence_pages"] == [3, 8, 9, 15]
    assert (
        sorted(
            call["page"]
            for call in report["trace"]
            if call["tool"] == "read_notice_page"
        )
        == pages
    )
    assert "applicant_alias" not in json.dumps(report["trace"])


OPENS_AT = "2026-12-21T10:00:00+09:00"
CLOSES_AT = "2026-12-23T16:00:00+09:00"
AFTER_CLOSE = "2026-12-23T16:01:00+09:00"


def replay_event(agent, tmp_path, event):
    if event.get("notice"):
        event["notice"] = str(EXAMPLES / "notice" / event["notice"])
    path = tmp_path / f"{event['id']}.json"
    path.write_text(json.dumps(event))
    return agent.replay(path, EXAMPLES / "profile.json", ReplayReviewer())


def publish(agent, tmp_path, event_id, at):
    return replay_event(
        agent,
        tmp_path,
        {"id": event_id, "type": "notice.published", "at": at, "notice": "original.json"},
    )


def raise_budget(agent, tmp_path, event_id, at):
    return replay_event(
        agent,
        tmp_path,
        {
            "id": event_id,
            "type": "profile.updated",
            "at": at,
            "changes": {"max_deposit_won": 50_000_000},
        },
    )


def propose_before_open(agent, tmp_path):
    assert publish(agent, tmp_path, "pre-published", "2026-12-20T09:00:00+09:00")[
        "application_window"
    ] == "before_open"
    proposal = raise_budget(agent, tmp_path, "pre-budget", "2026-12-20T09:01:00+09:00")
    assert proposal["outcome"] == "propose"
    assert proposal["application_window"] == "before_open"
    assert proposal["can_approve_now"] is False
    assert "2026-12-21 10:00 (KST)" in proposal["reason"]
    return proposal


def test_pre_open_draft_is_preserved_and_approvable_from_opens_at(
    tmp_path, submission_server
):
    port, receipts = submission_server
    agent = workflow.Workflow(tmp_path / "state.sqlite", port)
    proposal = propose_before_open(agent, tmp_path)
    draft = agent.want_to_apply(proposal["event_id"])
    with pytest.raises(ValueError, match=r"접수 시작 전.*2026-12-21 10:00"):
        agent.approve(draft["id"])
    assert agent.trace(draft["event_id"])["draft"]["status"] == "awaiting_approval"
    with closing(sqlite3.connect(receipts)) as db:
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone() == (0,)

    opened = publish(agent, tmp_path, "republished-at-open", OPENS_AT)
    assert opened["outcome"] == "unchanged"
    assert opened["previous_event_id"] == proposal["event_id"]
    assert opened["application_window"] == "open"
    assert opened["can_approve_now"] is True

    still_open = raise_budget(agent, tmp_path, "budget-at-close", CLOSES_AT)
    assert still_open["outcome"] == "unchanged"
    assert still_open["application_window"] == "open"

    final = agent.approve(draft["id"])
    assert final["receipt"].startswith("MOCK-")


def test_open_to_closed_without_change_supersedes_draft(tmp_path):
    agent = workflow.Workflow(tmp_path / "state.sqlite")
    draft = agent.want_to_apply(propose(agent)["event_id"])
    closed = publish(agent, tmp_path, "republished-after-close", AFTER_CLOSE)
    assert closed["outcome"] == "silent"
    assert closed["application_window"] == "closed"
    assert closed["agent_invoked"] is False
    assert closed["evidence_pages"] == [15]
    with pytest.raises(ValueError, match="이전 버전"):
        agent.approve(draft["id"])


def test_before_open_to_closed_without_change_blocks_old_proposal(tmp_path):
    agent = workflow.Workflow(tmp_path / "state.sqlite")
    proposal = propose_before_open(agent, tmp_path)
    closed = raise_budget(agent, tmp_path, "budget-after-close", AFTER_CLOSE)
    assert closed["outcome"] == "silent"
    assert closed["application_window"] == "closed"
    assert closed["agent_invoked"] is False
    assert closed["evidence_pages"] == [15]
    with pytest.raises(ValueError, match="현재 유효한"):
        agent.want_to_apply(proposal["event_id"])
