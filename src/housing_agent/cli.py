import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from housing_agent.assistant import Assistant
from housing_agent.channels import format_alerts, notify
from housing_agent.mock_server import serve
from housing_agent.notices import fetch_and_match_notices, load_effective_profile
from housing_agent.review import DeepAgentsReviewer, ReplayReviewer
from housing_agent.workflow import Workflow, format_history_text, format_status_text


def parser():
    root = argparse.ArgumentParser(
        description="LH 행복주택 청년 신청 도우미 · 모의 접수"
    )
    root.add_argument("--db", type=Path, default=Path(".housing-agent.sqlite"))
    root.add_argument("--port", type=int, default=8765)
    commands = root.add_subparsers(dest="command", required=True)
    replay = commands.add_parser(
        "replay", help="신규·정정 공고 또는 프로필 변경 이벤트 재생"
    )
    replay.add_argument("event", type=Path)
    replay.add_argument("--profile", type=Path, default=Path("examples/profile.json"))
    replay.add_argument(
        "--model", default=os.getenv("HOUSING_AGENT_MODEL", "openai:gpt-4.1-mini")
    )
    replay.add_argument(
        "--offline", action="store_true", help="모델 호출 없이 예제 흐름 검증"
    )
    for cmd, help_text in (
        ("apply", "신청 의사를 전달하고 검토용 신청서 생성"),
        ("approve", "신청서를 승인하고 모의 접수"),
        ("reject", "신청서 거절"),
        ("trace", "실행 기록 보기"),
    ):
        child = commands.add_parser(cmd, help=help_text)
        child.add_argument("id")
        if cmd == "reject":
            child.add_argument("--reason", required=True)
        if cmd == "apply":
            child.add_argument(
                "--notice",
                default=None,
                help="다중 공고 제안 이벤트에서 신청서를 생성할 공고 ID",
            )
            child.add_argument(
                "--out",
                type=Path,
                default=None,
                help="briefing.md와 schedule.ics를 저장할 디렉터리",
            )
    export_cmd = commands.add_parser(
        "export-traces", help="저장된 실행 기록을 제출용 JSON·Markdown으로 내보내기"
    )
    status_cmd = commands.add_parser("status", help="프로필 요약, 공고 및 신청서 상태 보기")
    history_cmd = commands.add_parser("history", help="이벤트와 신청서 기록 보기")
    for command in (status_cmd, history_cmd):
        command.add_argument("--json", action="store_true", help="JSON 형식으로 출력")
    history_cmd.add_argument("--limit", type=int, help="목록별 최근 N건 표시")
    export_cmd.add_argument(
        "--out",
        type=Path,
        default=None,
        help="traces.json과 traces.md를 저장할 디렉터리 (미지정 시 JSON 출력)",
    )
    fetch_cmd = argparse.ArgumentParser(add_help=False)
    fetch_cmd.add_argument("--notify", nargs="?", const="all", metavar="CHANNELS")
    fetch_cmd.add_argument("--dry-run", action="store_true")
    fetch_cmd.add_argument("--db", type=Path, default=argparse.SUPPRESS)
    fetch_cmd.add_argument(
        "--profile", type=Path, default=Path("examples/profile.json")
    )
    fetch_cmd.add_argument(
        "--region",
        default=None,
        help="희망 지역 필터 (미지정 시 프로필 preferred_region/preferred_regions 사용)",
    )
    fetch_cmd.add_argument(
        "--supply-type",
        default="행복주택",
        help="공급 유형 필터 (전체 유형 조회는 all)",
    )
    fetch_cmd.add_argument(
        "--as-of",
        default=None,
        help="접수기간 판정 기준일 YYYY-MM-DD (미지정 시 오늘 KST)",
    )
    fetch_cmd.add_argument(
        "--max-pages", type=int, default=5, help="최대 조회 페이지 수"
    )
    fetch_cmd.add_argument(
        "--fixture",
        type=Path,
        default=None,
        help="실호출 대신 사용할 HWSPR02 JSON 스냅샷 파일",
    )
    fetch_cmd.add_argument(
        "--offline",
        action="store_true",
        help="API 키 없이 examples/api/myhome_notices.json 스냅샷으로 조회",
    )
    commands.add_parser("fetch-notices", parents=[fetch_cmd], help="조건에 맞는 공고 조회 및 알림")
    watch = commands.add_parser("watch", parents=[fetch_cmd], help="주기적으로 공고 조회")
    watch.add_argument("--interval-seconds", type=int, default=3600)
    watch.add_argument("--once", action="store_true")
    test = commands.add_parser("notify-test", help="메신저 설정 및 발송 확인")
    test.add_argument("--channel", default="all")
    test.add_argument("--dry-run", action="store_true")
    test.add_argument("--db", type=Path, default=argparse.SUPPRESS)
    for mode in ("ask", "chat"):
        command = commands.add_parser(mode, help="저장된 공고와 신청 상태를 자연어로 확인")
        command.add_argument("--profile", type=Path, default=Path("examples/profile.json"))
        command.add_argument("--model", default=os.getenv("HOUSING_AGENT_MODEL", "openai:gpt-4.1-mini"))
        command.add_argument("--offline", action="store_true")
        command.add_argument("--out", type=Path)
        if mode == "ask":
            command.add_argument("query")
            command.add_argument("--json", action="store_true")
    bot = commands.add_parser("bot", help="메신저에서 상담 및 모의 접수")
    bot.add_argument("transport", choices=("telegram", "webhooks"))
    bot.add_argument("--profile", type=Path, default=Path("examples/profile.json"))
    bot.add_argument("--online", action="store_true", help="LLM 주제 분류와 실시간 공고 조회 사용")
    bot.add_argument("--model", default=os.getenv("HOUSING_AGENT_MODEL", "openai:gpt-4.1-mini"))
    bot.add_argument("--listen-port", type=int, default=8080)
    server = commands.add_parser("serve-mock", help="루프백에서만 모의 접수 서버 실행")
    server.add_argument(
        "--receipts", type=Path, default=Path(".housing-receipts.sqlite")
    )
    return root


def _notice_cycle(args):
    if args.command == "notify-test":
        results = notify(args.channel, "housing-agent 알림 테스트", dry_run=args.dry_run)
        result = {"notifications": results}
    else:
        def deliver(alerts):
            return notify(args.notify, format_alerts(alerts), dry_run=args.dry_run)

        result = fetch_and_match_notices(
            args.db,
            args.profile,
            region=args.region,
            supply_type=args.supply_type,
            as_of=date.fromisoformat(args.as_of) if args.as_of else None,
            max_pages=args.max_pages,
            offline=args.offline,
            fixture_path=args.fixture,
            dry_run=args.dry_run,
            deliver=deliver if args.notify is not None else None,
        )
    print(json.dumps(result, indent=2, ensure_ascii=False), flush=True)
    return int(any(not item["ok"] for item in result.get("notifications", {}).values()))


def _watch(args):
    if args.interval_seconds <= 0:
        raise ValueError("조회 간격은 양수여야 합니다.")
    if args.once:
        return _notice_cycle(args)
    if args.max_pages < 1:
        raise ValueError("최대 페이지 수는 양수여야 합니다.")
    if args.as_of:
        date.fromisoformat(args.as_of)
    if args.fixture is not None and not args.fixture.is_file():
        raise ValueError("공고 스냅샷 파일을 찾을 수 없습니다.")
    load_effective_profile(args.db, args.profile)
    while True:
        try:
            if _notice_cycle(args):
                print("일부 알림 전송 실패", file=sys.stderr)
        except Exception:
            print("공고 조회 또는 알림 처리 실패", file=sys.stderr)
        time.sleep(args.interval_seconds)


def main():
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    args = parser().parse_args()
    try:
        if args.command == "watch":
            return _watch(args)
        if args.command in {"fetch-notices", "notify-test"}:
            return _notice_cycle(args)
        workflow = Workflow(args.db, args.port)
        if args.command == "bot":
            from housing_agent.bots import run

            return run(workflow, args)
        if args.command == "serve-mock":
            serve(args.port, args.receipts)
            return 0
        if args.command in {"ask", "chat"}:
            assistant = Assistant(
                workflow, args.profile, offline=args.offline, model=args.model, output_dir=args.out
            )
            if args.command == "ask":
                response = assistant.respond(args.query)
                print(json.dumps(response, ensure_ascii=False, indent=2) if args.json else response["text"])
            else:
                while True:
                    try:
                        query = input("질문> " if sys.stdin.isatty() else "").strip()
                    except EOFError:
                        break
                    if not query:
                        continue
                    if query.lower() in {"exit", "quit", "/exit", "/quit", "종료"}:
                        break
                    print(assistant.respond(query, chat=True)["text"])
            return 0
        if args.command == "replay":
            reviewer = (
                ReplayReviewer() if args.offline else DeepAgentsReviewer(args.model)
            )
            result = workflow.replay(args.event, args.profile, reviewer)
        elif args.command == "apply":
            result = workflow.want_to_apply(
                args.id, output_dir=args.out, notice_id=args.notice
            )
        elif args.command == "approve":
            result = workflow.approve(args.id)
        elif args.command == "reject":
            result = workflow.reject(args.id, args.reason)
        elif args.command == "export-traces":
            result = workflow.export_traces(args.out)
        elif args.command in {"status", "history"}:
            if args.command == "status":
                result, formatter = workflow.status(), format_status_text
            else:
                result, formatter = workflow.history(args.limit), format_history_text
            if not args.json:
                print(formatter(result))
                return 0
        else:
            result = workflow.trace(args.id)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError, sqlite3.Error) as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
