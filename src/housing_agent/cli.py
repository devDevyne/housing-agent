import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

from dotenv import load_dotenv

from housing_agent.mock_server import serve
from housing_agent.review import DeepAgentsReviewer, ReplayReviewer
from housing_agent.workflow import Workflow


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
    export_cmd = commands.add_parser(
        "export-traces", help="저장된 실행 기록을 제출용 JSON·Markdown으로 내보내기"
    )
    export_cmd.add_argument(
        "--out",
        type=Path,
        default=None,
        help="traces.json과 traces.md를 저장할 디렉터리 (미지정 시 JSON 출력)",
    )
    server = commands.add_parser("serve-mock", help="루프백에서만 모의 접수 서버 실행")
    server.add_argument(
        "--receipts", type=Path, default=Path(".housing-receipts.sqlite")
    )
    return root


def main():
    load_dotenv(Path.cwd() / ".env", override=False, interpolate=False)
    args = parser().parse_args()
    workflow = Workflow(args.db, args.port)
    try:
        if args.command == "serve-mock":
            serve(args.port, args.receipts)
            return 0
        if args.command == "replay":
            reviewer = (
                ReplayReviewer() if args.offline else DeepAgentsReviewer(args.model)
            )
            result = workflow.replay(args.event, args.profile, reviewer)
        elif args.command == "apply":
            result = workflow.want_to_apply(args.id)
        elif args.command == "approve":
            result = workflow.approve(args.id)
        elif args.command == "reject":
            result = workflow.reject(args.id, args.reason)
        elif args.command == "export-traces":
            result = workflow.export_traces(args.out)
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
