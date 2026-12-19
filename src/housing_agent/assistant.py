"""Natural-language entry points to the deterministic housing workflow."""

import os
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from housing_agent.artifacts import CONVERSION_NOTE, build_schedule, render_briefing, write_artifacts
from housing_agent.domain import HOUSING_TYPE_CODE_PATTERN, NoticeFacts, quote_conversion, sort_options
from housing_agent.notices import fetch_and_match_notices, load_effective_profile
from housing_agent.review import (
    ASSISTANT_BLOCKED_TEXT,
    MASK,
    ReplayReviewer,
    is_allowed_notice_url,
    normalize_multiline_text,
    sanitize_assistant_text,
)
from housing_agent.workflow import OUTCOME_LABELS, Workflow

TOPICS = {
    "documents": ("제출서류", "서류", "준비물", "등본", "documents"),
    "savings": ("청약", "저축", "통장", "savings"),
    "income": ("소득", "income"),
    "assets": ("자산", "자동차", "차량", "assets"),
    "birth": ("출생", "생년월일", "나이", "연령", "birth", "age"),
    "schedule": ("일정", "언제", "접수기간", "마감", "발표", "schedule"),
    "student_rent": ("대학생", "무소득", "student"),
    "base_rent": ("임대조건", "보증금", "월세", "임대료", "rent"),
    "conversion": ("전환", "증액", "감액", "이율", "conversion"),
}
NUMBER = r"[0-9][0-9,]*(?:\.[0-9]+)?"
ANY_UNIT = r"억|만|천|백|십"
EDIT = r"변경|수정|업데이트|바꿔|설정|올려|낮춰|\b(?:update|change|set)\b"
PRIVATE_FIELDS = (
    r"출생일|생년월일|소득|총자산|자동차|차량|무주택|주택소유|결혼|미혼|자녀|가구원|"
    r"저축.*증명|별칭|이름|birth_date|monthly_income_won|total_assets_won|vehicle_won|"
    r"owns_home|married|has_children|household_size|savings_proof_available|applicant_alias"
)
CONFIRM = re.compile(
    r"(?:네[,. ]*)?(?:승인 확인|승인 확정|[네예] 승인(?:합니다|해줘)|승인합니다|confirm approval|yes,? approve)"
    r"(?:\s+([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}))?[.!]?",
    re.I,
)
CANCEL = re.compile(r"취소|중단|하지\s*마|하지\s*말|하지\s*않|\b(?:cancel|never mind|do not|don't)\b", re.I)
QUESTION = re.compile(
    r"[?]|하면|한다면|해도|바꿔도|(?:까(?:요)?|나요|인가요)[.!]?$|가능한지|가능(?:해|할)"
    r"|알려\s*줘|뭐야|뭐예요|뭔가요|뭔지|무엇|어떻게|왜"
)
APPLY_COMMAND = (
    r"신청\s*(?:할래|할게|하겠어|하고\s*싶어|해\s*줘|의사|브리핑)"
    r"|신청서\s*(?:만들어\s*줘|생성(?:해\s*줘)?)|브리핑(?:\s*만들어\s*줘)?|want_to_apply"
)
CONVERSION_CUE = re.compile(r"전환|환산|목표|target_|견적|맞추|이면|하면|낮추면|올리면|줄이면|얼마", re.I)
REGION_STOPWORDS = frozenset({
    "새", "신규", "맞는", "조건에", "전체", "최근", "최신", "실시간", "지금", "다시", "행복주택", "공공주택", "청년", "저장된", "현재",
})


def _parse_sub_amount(segment: str) -> Decimal:
    if not segment:
        return Decimal(0)
    total = Decimal(0)
    pos = 0
    order = -1
    for match in re.finditer(rf"({NUMBER})([천백십]?)", segment):
        if match.start() != pos:
            raise ValueError("금액 형식을 확인하세요.")
        pos = match.end()
        num = Decimal(match[1].replace(",", ""))
        unit = match[2]
        rank = 0 if unit == "천" else 1 if unit == "백" else 2 if unit == "십" else 3
        if rank <= order:
            raise ValueError("금액 단위를 순서대로 입력하세요.")
        order = rank
        mult = 1_000 if unit == "천" else 100 if unit == "백" else 10 if unit == "십" else 1
        total += num * mult
    if pos != len(segment):
        raise ValueError("금액 형식을 확인하세요.")
    return total


def _parse_korean_amount(raw: str) -> int:
    text = re.sub(r"\s+", "", raw).removesuffix("원")
    if not text:
        raise ValueError("금액을 입력하세요.")
    total = Decimal(0)
    if "억" in text:
        head, tail = text.split("억", 1)
        if not head or "억" in tail:
            raise ValueError("금액의 '억' 단위를 확인하세요.")
        total += _parse_sub_amount(head) * 100_000_000
        text = tail
    if "만" in text:
        head, tail = text.split("만", 1)
        if not head or "만" in tail:
            raise ValueError("금액의 '만' 단위를 확인하세요.")
        total += _parse_sub_amount(head) * 10_000
        text = tail
    if text:
        total += _parse_sub_amount(text)
    if total != int(total):
        raise ValueError("금액은 원 단위 정수로 입력하세요.")
    return int(total)


def _amount_after(query, label):
    pattern = (
        rf"(?:{label})\s*(?:(?:예산|상한|목표)\s*)?(?:(?:을|를|은|는|이|가|[:=])\s*)?"
        rf"({NUMBER}(?:\s*(?:{NUMBER}\s*)?(?:{ANY_UNIT}))*(?:\s*{NUMBER})?\s*원?)"
        rf"(?![0-9.,A-Za-z%억만천백십])"
    )
    match = re.search(pattern, query, re.I)
    if match is None:
        return None
    tail = query[match.end():]
    if re.match(r"^\s*(?:%|퍼센트|프로)", tail):
        return None
    return _parse_korean_amount(match[1])


def _preference_changes(query, safe_query=None):
    changes = {}
    for field, label in (
        ("max_deposit_won", "max_deposit_won|보증금"),
        ("max_rent_won", "max_rent_won|월세|월 임대료"),
        ("minimum_area_type", "minimum_area_type|최소 면적|최소 주택형|최소 평형"),
    ):
        if (amount := _amount_after(query, label)) is not None:
            changes[field] = amount
    region_source = query if safe_query is None else safe_query
    if region := re.search(
        r"\bpreferred_regions?\s*[:=]\s*([가-힣]+(?:\s*[,/]\s*[가-힣]+)*)(?=\s|$)",
        region_source, re.I,
    ):
        values = [val.strip() for val in re.split(r"\s*[,/]\s*", region[1]) if val.strip()]
    elif region := re.search(
        r"(?:희망\s*지역|선호\s*지역|지역)(?:을|를|은|는)?\s*[:=]?\s*"
        r"([가-힣]+(?:\s*[,/]\s*[가-힣]+)*)(?=\s+(?:변경|수정|업데이트|바꿔|바꾸|설정|해줘|으로|로)|\s*$)",
        region_source, re.I,
    ):
        values = [val.strip() for val in re.split(r"\s*[,/]\s*", region[1]) if val.strip()]
        if values:
            last = values[-1]
            if last.endswith("으로") and len(last) >= 4:
                values[-1] = last[:-2]
            elif last.endswith("로") and len(last) >= 3:
                values[-1] = last[:-1]
    else:
        values = []
    if values and all(len(val) >= 2 and MASK not in val for val in values):
        changes["preferred_regions" if len(values) > 1 else "preferred_region"] = (
            values if len(values) > 1 else values[0]
        )
    for priority, words in (
        ("min_deposit", r"min_deposit|보증금\s*(?:최소|우선)"),
        ("min_rent", r"min_rent|월세\s*(?:최소|우선)"),
        ("max_area", r"max_area|(?:면적|넓이)\s*(?:최대|우선)"),
    ):
        if re.search(words, query, re.I):
            changes["preference_priority"] = priority
            break
    return changes


def _is_conversion_query(query: str) -> bool:
    if not CONVERSION_CUE.search(query):
        return False
    return (
        _amount_after(query, "target_deposit_won|보증금") is not None
        or _amount_after(query, "target_rent_won|월세|월 임대료") is not None
    )


def _extract_fetch_region(query: str) -> str | None:
    match = re.search(r"([가-힣]{2,10})\s+(?:다시\s+)?(?:모집)?공고", query)
    if not match:
        return None
    region = match[1].strip()
    return None if region in REGION_STOPWORDS else region


def _pick(records, query, key):
    explicit = [row for row in records if _mentions(query, row[key])]
    matches = explicit or records
    return matches[0] if len(matches) == 1 else None


def _mentions(query: str, value: str) -> bool:
    return bool(value and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(value)}(?![A-Za-z0-9_-])", query))


def _without_target(query: str, value: str, label: str) -> str:
    return re.sub(
        rf"(?<![A-Za-z0-9_-])(?:(?:{label})(?:\s*ID)?\s+)?{re.escape(value)}"
        r"(?:[을를])?(?![A-Za-z0-9_-])",
        "", query, count=1, flags=re.I,
    ).strip()


def _topic_answer(notice, facts, topic, code):
    pages = facts.page_roles

    def cite(text, page):
        return f"{text} ({page}쪽)"

    if topic == "savings":
        return [
            cite(line.strip(), page)
            for page, text in sorted(notice.pages.items())
            for line in text.splitlines()
            if "청약" in line and re.search(r"가입|증명", line)
        ]
    if topic not in pages:
        return []
    page = pages[topic]
    if topic == "documents":
        return [cite(item, page) for item in [facts.document_note, *facts.documents] if item]
    if topic == "birth":
        return [cite(f"청년 출생일 {facts.birth_dates[0]} ~ {facts.birth_dates[1]}", page)]
    if topic == "income":
        return [cite(f"1인 가구 월평균소득 {facts.income_ceiling_won:,}원 이하", page)]
    if topic == "assets":
        return [cite(f"기본 총자산 {facts.assets_ceiling_won:,}원 이하, 자동차가액 {facts.vehicle_ceiling_won:,}원 이하", page)]
    if topic == "schedule":
        return [
            cite(f"{entry['title']} {entry['start']}" + (f" ~ {entry['end']}" if entry.get("end") else ""), entry["evidence_page"])
            for entry in build_schedule(facts)
        ]
    if topic == "conversion":
        terms = facts.conversion
        return [cite(
            f"전환 단위 {terms.unit_won:,}원, 보증금 증액 연 {terms.increase_permille / 10:g}%, "
            f"감액 연 {terms.decrease_permille / 10:g}%, 월 임대료 최대 {terms.max_rent_cut_pct}% 감액, "
            f"기본 보증금 최대 {terms.max_deposit_cut_pct}% 감액", page
        )]
    student = topic == "student_rent"
    options = facts.student_options if student else facts.options
    label = "대학생 계층" if student else "기본 임대조건"
    return [
        cite(f"{label} {option.code}형 보증금 {option.deposit_won:,}원 / 월세 {option.rent_won:,}원", page)
        for option in options if not code or option.code == code
    ]


class UnsafeBriefing(ValueError):
    """Abort draft creation when its briefing cannot be displayed safely."""


class Assistant:
    def __init__(
        self, workflow: Workflow, profile_path: Path, *, offline: bool = False,
        model="openai:gpt-4.1-mini", output_dir: Path | None = None,
    ):
        self.workflow = workflow
        self.profile_path = profile_path
        self.offline = offline
        self.model = model
        self.output_dir = output_dir
        self.pending: tuple[str, str, str] | None = None

    def _topics(self, query):
        # Send only a fixed public vocabulary. Never transmit the query, profile, or page text.
        words = {word for aliases in TOPICS.values() for word in aliases if word in query.lower()}
        topics = [topic for topic, aliases in TOPICS.items() if words.intersection(aliases)]
        if self.offline or not topics:
            return topics
        model = self.model
        if isinstance(model, str):
            provider, _, name = model.partition(":")
            if provider not in {"openai", "openrouter"} or not name:
                raise ValueError("--model은 openai: 또는 openrouter: 모델을 지정하세요.")
            if not os.getenv(f"{provider.upper()}_API_KEY"):
                raise ValueError(f"{provider.upper()}_API_KEY를 설정하거나 --offline을 사용하세요.")
            if provider == "openrouter":
                from langchain_openrouter import ChatOpenRouter

                model = ChatOpenRouter(model=name)
            else:
                from langchain.chat_models import init_chat_model

                model = init_chat_model(model)
        try:
            result = model.invoke([
                ("system", "공고 질문의 주제를 골라 주제 ID 하나만 반환하세요. 후보 " + ", ".join(topics)),
                ("human", "공개 주제 키워드 " + ", ".join(sorted(words))),
            ]).content
        except Exception:
            return topics
        if isinstance(result, str) and result.strip() in topics:
            selected = result.strip()
            return [selected, *(topic for topic in topics if topic != selected)]
        return topics

    def respond(self, query: str, *, chat: bool = False) -> dict:
        pending, self.pending = self.pending, None
        clean_query = normalize_multiline_text(query)
        profile = None

        def reply(intent, text, *, urls=(), approve_id=None, **data):
            if profile is None:
                return {"intent": intent, "text": text, "filter_reasons": []}

            def clean(value):
                if isinstance(value, str):
                    return sanitize_assistant_text(value, profile, notice_urls=urls, approve_id=approve_id)[0]
                if isinstance(value, dict):
                    return {key: clean(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [clean(item) for item in value]
                return value

            safe_text, tags = sanitize_assistant_text(text, profile, notice_urls=urls, approve_id=approve_id)
            return {"intent": intent, "text": safe_text, "filter_reasons": tags, **clean(data)}

        try:
            profile = load_effective_profile(Path(self.workflow.path), self.profile_path)
            if CANCEL.fullmatch(clean_query) or (pending and CANCEL.search(clean_query)):
                return reply("cancel", "승인 확인을 취소했습니다.")
            if confirm := CONFIRM.fullmatch(clean_query):
                if chat and pending:
                    draft_id, event_id, application_digest = pending
                    supplied_id = confirm[1]
                    if supplied_id and supplied_id.lower() != draft_id.lower():
                        return reply("error", "승인 요약의 신청서 ID와 일치하지 않습니다.")
                    draft = self.workflow.approve(draft_id, expected=(event_id, application_digest))
                    receipt = draft["receipt"]
                    return reply("approve", f"모의 접수번호 {receipt}", draft_id=draft_id, receipt=receipt)
                return reply("approve", "먼저 신청서 승인 요약을 요청하세요.")
            safe_query, tags = sanitize_assistant_text(clean_query, profile)
            if set(tags) - {"pii_masked"} or safe_query == ASSISTANT_BLOCKED_TEXT:
                return reply("refused", safe_query)
            return self._route(clean_query, safe_query, tags, profile, chat, reply)
        except (ValidationError, OSError):
            return reply("error", "입력값 또는 로컬 자료를 확인하세요.")
        except ValueError as error:
            return reply("error", str(error))

    def _route(self, query, safe_query, tags, profile, chat, reply):
        is_quote = _is_conversion_query(query)
        if is_quote:
            if "pii_masked" in tags:
                return reply("refused", "개인정보를 제외하고 목표 금액을 입력하세요.")
            if re.search(r"에서\s*[0-9]", query):
                return reply("clarify", "현재 금액은 공고에서 확인합니다. 목표 금액만 입력하세요.")
        if is_quote and not re.search(r"예산|한도|최대|minimum_area_type|max_deposit_won|max_rent_won", query, re.I):
            return self._notice_answer(safe_query, profile, reply)
        assignment = re.match(
            r"\b(?:(?:max_deposit|max_rent|monthly_income|total_assets|vehicle)_won|"
            r"minimum_area_type|preferred_regions?|preference_priority|"
            r"birth_date|owns_home|married|has_children|household_size|"
            r"savings_proof_available|applicant_alias)\s*=", query, re.I,
        )
        if re.search(EDIT, query, re.I) or assignment:
            if CANCEL.search(query):
                return reply("cancel", "희망 조건 변경을 취소했습니다.")
            if QUESTION.search(query) or re.search(r"에서\s*[0-9]", query):
                return reply("clarify", "변경할 희망 조건과 새 값을 명령으로 입력하세요.")
            if (
                re.search(PRIVATE_FIELDS, query, re.I)
                or re.search(PRIVATE_FIELDS, re.sub(r"\s+", "", query), re.I)
                or MASK in safe_query
                or "pii_masked" in tags
            ):
                return reply("refused", "예산과 희망 조건만 변경할 수 있습니다.")
            if not assignment and not (
                re.search(rf"(?:{EDIT})(?:해)?(?:\s*줘|\s*주세요|합니다)?[.!]?$", query, re.I)
                or re.match(r"^(?:update|change|set)\s+", query, re.I)
            ):
                return reply("clarify", "변경할 희망 조건과 새 값을 명령으로 입력하세요.")
            changes = _preference_changes(query, safe_query)
            if not changes:
                return reply("refused", "변경할 예산 또는 희망 조건을 입력하세요.")
            result = self.workflow.update_preferences(changes, self.profile_path, ReplayReviewer())
            outcome = result["outcome"]
            label = OUTCOME_LABELS.get(outcome, "공고 대기" if outcome == "waiting_for_notice" else "검토 완료")
            return reply(
                "profile.updated", f"희망 조건을 저장하고 공고를 다시 검토했습니다.\n{label}",
                event_id=result["event_id"], event_time=result["event_time"], outcome=outcome,
            )
        if re.search(
            r"공고(?:를|들)?\s*(?:목록|리스트|보여)|(?:최신|실시간)\s*(?:모집)?공고|list notices|"
            r"공고.*(?:찾아|검색|조회|추천)|새\s*공고|fetch(?:_and_match_notices)?|(?:새|신규|맞는|추가)\s*(?:모집)?공고.*(?:있|알려|보여)",
            query,
            re.I,
        ):
            supply_type = re.search(r"행복주택|매입임대|전세임대|국민임대|영구임대|통합공공임대", safe_query)
            region_query = safe_query.replace(supply_type[0], "") if supply_type else safe_query
            region = _extract_fetch_region(region_query)
            result = fetch_and_match_notices(
                Path(self.workflow.path), self.profile_path, region=region,
                supply_type=supply_type[0] if supply_type else "all", offline=self.offline, dry_run=True,
            )
            notices = [
                {key: row[key] for key in ("pblanc_id", "title", "detail_url", "myhome_url", "schedule_status")}
                for row in result["matched_notices"]
            ]
            urls = tuple(
                row[key]
                for row in notices
                for key in ("detail_url", "myhome_url")
                if row[key] and is_allowed_notice_url(row[key], profile)
            )
            grouped = {}
            for row in result["matched_notices"]:
                notice = grouped.setdefault(
                    row["pblanc_id"], {"title": row["title"], "details": {}, "links": {}},
                )
                for key in ("district", "schedule_status"):
                    if value := row.get(key):
                        notice["details"][value] = None
                for key in ("detail_url", "myhome_url"):
                    if (url := row[key]) and is_allowed_notice_url(url, profile):
                        notice["links"][url] = None

            text = [f"조건에 맞는 공고 {len(grouped)}건"]
            for notice in list(grouped.values())[:5]:
                details = ", ".join(notice["details"])
                title = notice["title"]
                text += [f"{title} ({details})" if details else title, *notice["links"]]
            if len(grouped) > 5:
                text.append(f"외 {len(grouped) - 5}건")
            return reply("fetch_and_match_notices", "\n".join(text), urls=urls, notices=notices,
                         matched_count=result["matched_count"])
        status = self.workflow.status()
        if re.search(r"승인|거절|approve|reject", query, re.I):
            if CANCEL.search(query):
                return reply("cancel", "신청서 승인 또는 거절 요청을 취소했습니다.")
            drafts = status["drafts"]
            explicit = [row for row in drafts if _mentions(query.lower(), row["draft_id"].lower())]
            if not explicit and re.search(
                r"(?<![A-Za-z0-9_-])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![A-Za-z0-9_-])",
                query, re.I,
            ):
                return reply("clarify", "저장된 신청서 ID를 지정하세요.")
            if not explicit:
                drafts = [row for row in drafts if row["status"] in {"awaiting_approval", "submission_pending"}]
            draft = _pick(explicit or drafts, query, "draft_id")
            if draft is None:
                return reply("clarify", "검토할 신청서 ID를 지정하세요.")
            draft_id = draft["draft_id"]
            if re.search(r"거절|reject", query, re.I):
                reason = re.search(
                    r"(?:(?:사유|이유)(?:\s*:\s*|\s+)|--reason(?:\s*=|\s+))(.+)",
                    safe_query, re.I,
                )
                command = _without_target(safe_query[:reason.start()], draft_id, "신청서") if reason else ""
                if (
                    not reason or QUESTION.search(safe_query)
                    or not re.fullmatch(r"(?:신청서\s+)?(?:거절(?:해\s*줘|합니다)?|reject)", command, re.I)
                    or re.fullmatch(r"(?:기록|입력)해\s*줘[.!]?", reason[1].strip())
                ):
                    return reply("clarify", "거절 사유를 입력하세요. 예) 거절 사유 월세 부담")
                cleaned, rtags = sanitize_assistant_text(reason[1], profile)
                if set(rtags) - {"pii_masked"} or cleaned == ASSISTANT_BLOCKED_TEXT:
                    return reply("refused", cleaned)
                self.workflow.reject(draft_id, cleaned)
                return reply("reject", f"신청서 {draft_id} 거절을 기록했습니다.", draft_id=draft_id)
            command = _without_target(safe_query, draft_id, "신청서")
            if not re.fullmatch(r"(?:신청서\s+)?(?:승인(?:해\s*줘|해\s*주세요|해| 요청)?|approve)[.!]?", command, re.I):
                return reply("clarify", "승인 요약을 보려면 '승인해줘'와 필요한 경우 신청서 ID를 입력하세요.")
            summary = self.workflow.approval_summary(draft_id)
            application_digest = summary.pop("application_digest")
            text = (
                f"공고 {summary['notice_id']} v{summary['notice_version']}\n"
                f"{summary['complex_name']} {summary['housing_type']}형\n"
                f"보증금 {summary['deposit_won']:,}원 / 월세 {summary['rent_won']:,}원\n"
                f"신청서 {draft_id}\n"
                f"접수 기간 확인 {summary['application_window']}"
            )
            if not summary["can_approve"]:
                return reply("approve", text + "\n현재 이 신청서는 승인할 수 없습니다.", summary=summary)
            if chat:
                result = reply("approve", text + '\n다음 메시지에 "승인 확인"을 입력하세요.', summary=summary)
                if not result["filter_reasons"]:
                    self.pending = (draft_id, summary["event_id"], application_digest)
                return result
            command = f"housing-agent approve {draft_id}"
            result = reply("approve", text + "\n" + command, approve_id=draft_id, summary=summary)
            if not result["filter_reasons"]:
                result["command"] = command
            return result
        if re.search(r"이력|기록|history", query, re.I):
            history = self.workflow.history(limit=10)
            lines = [f"{row['event_id']} · {row['event_type']} · {row['outcome']}" for row in history["events"]]
            lines += [f"{row['draft_id']} · {row['status']}" for row in history["drafts"]]
            return reply("history", "\n".join(["최근 기록", *lines]))
        if re.search(r"현황|상태|status", query, re.I):
            lines = [f"{row['notice_id']} · {row['complex_name']} · {row['application_window']}" for row in status["notices"]]
            lines += [f"{row['draft_id']} · {row['status']}" for row in status["drafts"]]
            return reply("status", "\n".join([f"저장된 공고 {len(status['notices'])}건", *lines]))
        if re.search(APPLY_COMMAND, query, re.I):
            if CANCEL.search(query):
                return reply("cancel", "신청서 생성을 취소했습니다.")
            explicit = [
                row for row in status["notices"]
                if _mentions(query, row["notice_id"]) or _mentions(query, row["latest_event"])
            ]
            candidates = explicit or [row for row in status["notices"] if row["latest_outcome"] == "propose"]
            if len(candidates) != 1 or candidates[0]["latest_outcome"] != "propose":
                return reply("clarify", "신청 제안이 있는 공고 ID를 지정하세요.")
            selected = candidates[0]
            command = query
            if explicit:
                target = next(
                    selected[key] for key in ("notice_id", "latest_event") if _mentions(query, selected[key])
                )
                command = _without_target(query, target, "공고|제안")
            if not re.fullmatch(rf"(?:{APPLY_COMMAND})[.!]?", command, re.I):
                return reply("clarify", "신청하려는 공고 ID와 '신청할래'를 입력하세요.")
            def prepare(draft, event_time):
                app = draft["application"]
                artifacts = draft.get("artifacts")
                if self.output_dir is not None and not artifacts:
                    raise ValueError("이 신청서에는 저장된 안내 자료가 없습니다. 이벤트를 다시 재생하세요.")
                if artifacts:
                    checklist = "\n".join(entry["item"] for entry in artifacts["checklist"])
                    if sanitize_assistant_text(checklist, profile)[0] == ASSISTANT_BLOCKED_TEXT:
                        raise UnsafeBriefing
                url_ok = is_allowed_notice_url(app["source_url"], profile)
                safe_app = app if url_ok else {**app, "source_url": "[출처 비공개]"}
                text = (
                    render_briefing(safe_app, artifacts)
                    if artifacts
                    else f"{safe_app['complex_name']} {safe_app['code']}형"
                )
                safe_urls = (app["source_url"],) if url_ok else ()
                result = reply("want_to_apply", f"신청서 {draft['id']}\n{text}", urls=safe_urls,
                               draft_id=draft["id"], status=draft["status"])
                if result["text"] == ASSISTANT_BLOCKED_TEXT:
                    raise UnsafeBriefing
                if self.output_dir is not None:
                    stamp = datetime.fromisoformat(event_time)
                    safe_app = {**safe_app, **{
                        field: sanitize_assistant_text(safe_app[field], profile)[0]
                        for field in ("complex_name", "notice_id", "code")
                    }}
                    schedule = [
                        {**entry, "title": sanitize_assistant_text(entry["title"], profile)[0]}
                        for entry in artifacts["schedule"]
                    ]
                    write_artifacts(
                        self.output_dir, safe_app, {**artifacts, "schedule": schedule},
                        stamp, briefing_text=result["text"].split("\n", 1)[1] + "\n",
                    )
                return result

            try:
                return self.workflow.want_to_apply(
                    selected["latest_event"], notice_id=selected["notice_id"], prepare=prepare,
                )
            except UnsafeBriefing:
                return reply("refused", ASSISTANT_BLOCKED_TEXT)
        return self._notice_answer(safe_query, profile, reply)

    def _notice_answer(self, query, profile, reply):
        notices = self.workflow.saved_notices()
        matches = [notice for notice in notices if _mentions(query, notice.notice_id)]
        requested = re.search(r"(?:공고\s*ID|notice_id)(?:\s*[:=]\s*|\s+)(\S+)", query, re.I)
        if requested:
            matches = [notice for notice in notices if notice.notice_id == requested[1]]
        else:
            matches = matches or notices
        if len(matches) != 1:
            return reply("clarify", "먼저 공고를 재생하거나 질문할 공고 ID를 지정하세요.")
        notice = matches[0]
        facts = NoticeFacts.from_pages(notice.pages)
        code = re.search(rf"(?<![A-Z0-9])({HOUSING_TYPE_CODE_PATTERN})(?![A-Z0-9])", query.upper())
        code = code[1] if code else None
        deposit = _amount_after(query, "target_deposit_won|보증금")
        rent = _amount_after(query, "target_rent_won|월세|월 임대료")
        if _is_conversion_query(query):
            options = facts.student_options if profile.monthly_income_won == 0 else facts.options
            options = sort_options([option for option in options if not code or option.code == code], profile.preference_priority)
            if not options:
                return reply("conversion_quote", "공고에서 해당 계층·주택형의 임대조건을 확인할 수 없습니다.",
                             quote={"available": False})
            if deposit is not None and rent is not None:
                return reply("clarify", "목표 보증금과 목표 월세 중 하나만 입력하세요.")
            quote = quote_conversion(facts, options[0], profile, target_deposit_won=deposit, target_rent_won=rent)
            if not quote["available"]:
                return reply("conversion_quote", "공고에서 전환 조건을 확인할 수 없습니다.", quote=quote)
            pages = ", ".join(f"{page}쪽" for page in quote["evidence_pages"])
            text = f"{quote['housing_type']}형 보증금 {quote['deposit_won']:,}원 / 월세 {quote['rent_won']:,}원 ({pages})"
            if quote["clamped"]:
                text += "\n목표 금액이 전환 범위를 벗어나 공고의 한도를 적용했습니다."
            return reply("conversion_quote", text + "\n" + CONVERSION_NOTE, quote=quote)
        topics = self._topics(query)
        if "student_rent" in topics and "기본" not in query:
            topics = [topic for topic in topics if topic != "base_rent"]
        lines = [line for topic in topics for line in _topic_answer(notice, facts, topic, code)]
        if not lines:
            return reply("notice_qa", "저장된 공고에서 질문에 대한 근거를 확인할 수 없습니다.")
        source_lines = "\n".join(re.sub(r" \([0-9]+쪽\)$", "", line) for line in lines)
        if sanitize_assistant_text(source_lines, profile)[0] == ASSISTANT_BLOCKED_TEXT:
            return reply("refused", ASSISTANT_BLOCKED_TEXT)
        evidence_pages = sorted({int(re.search(r"\(([0-9]+)쪽\)$", line)[1]) for line in lines})
        safe_url = notice.source_url if is_allowed_notice_url(notice.source_url, profile) else None
        out_lines = [*dict.fromkeys(lines), *([safe_url] if safe_url else [])]
        return reply(
            "notice_qa", "\n".join(out_lines),
            urls=(safe_url,) if safe_url else (), notice_id=notice.notice_id, evidence_pages=evidence_pages,
        )
