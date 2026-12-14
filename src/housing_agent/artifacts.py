"""Notice-grounded practical artifacts: checklist, rent conversion, schedule, briefing, ICS.

Only notice facts, budget limits, priority and the zero-income flag feed these; no profile PII is emitted.
"""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from housing_agent.domain import KST, HousingType, NoticeFacts, Profile

ROUNDING = "월세 환산액은 원 미만 절사(보증금 변동액 x 연 이율 / 12)"
CONVERSION_NOTE = "실제 계약 전환이율·금액은 계약 시점의 LH 공고를 따릅니다. 참고용 모의 계산입니다."


def _rent_change(terms, delta: int) -> int:
    # shortcut: floor to whole won; the notice states no rounding rule, pin it here.
    if delta >= 0:
        return -(delta * terms.increase_permille // 12000)
    return -delta * terms.decrease_permille // 12000


def build_conversion(facts: NoticeFacts, option: HousingType, profile: Profile):
    terms = facts.conversion
    if terms is None:
        return {"available": False, "scenarios": [], "evidence_pages": []}
    unit = terms.unit_won
    max_cut = option.rent_won * terms.max_rent_cut_pct // 100
    up = 0
    while -_rent_change(terms, (up + 1) * unit) <= max_cut:
        up += 1
    down = option.deposit_won * terms.max_deposit_cut_pct // 100 // unit

    def scenario(name, step):
        delta = step * unit
        rent_delta = _rent_change(terms, delta)
        return {
            "name": name,
            "deposit_won": option.deposit_won + delta,
            "rent_won": option.rent_won + rent_delta,
            "deposit_delta_won": delta,
            "rent_delta_won": rent_delta,
        }

    steps = [scenario("candidate", step) for step in range(-down, up + 1)]
    fits = [
        item
        for item in steps
        if item["deposit_won"] <= profile.max_deposit_won
        and item["rent_won"] <= profile.max_rent_won
    ]
    by_deposit = profile.preference_priority == "min_deposit"
    best = min(
        fits,
        key=lambda item: (
            (item["deposit_won"], item["rent_won"])
            if by_deposit
            else (item["rent_won"], item["deposit_won"])
        ),
        default=None,
    )
    scenarios = [
        scenario("base", 0),
        scenario("max_deposit_increase", up),
        scenario("max_deposit_decrease", -down),
        *([dict(best, name="budget_recommended")] if best else []),
    ]
    rent_role = (
        "student_rent"
        if profile.monthly_income_won == 0 and "student_rent" in facts.page_roles
        else "base_rent"
    )
    return {
        "available": True,
        "housing_type": option.code,
        "unit_won": unit,
        "deposit_increase_rate_pct": terms.increase_permille / 10,
        "deposit_decrease_rate_pct": terms.decrease_permille / 10,
        "max_rent_cut_pct": terms.max_rent_cut_pct,
        "max_deposit_cut_pct": terms.max_deposit_cut_pct,
        "rounding": ROUNDING,
        "note": CONVERSION_NOTE,
        "scenarios": scenarios,
        # [rent page, conversion page] order is relied on by render_briefing.
        "evidence_pages": list(
            dict.fromkeys([facts.page_roles[rent_role], facts.page_roles["conversion"]])
        ),
    }


def build_schedule(facts: NoticeFacts):
    schedule = [
        {
            "title": "인터넷 접수기간",
            "start": facts.opens_at.isoformat(),
            "end": facts.closes_at.isoformat(),
            "all_day": False,
            "evidence_page": facts.page_roles["schedule"],
        }
    ]
    for item in facts.milestones:
        if item.all_day:
            start, end = item.start.date(), item.end and item.end.date()
        else:
            start, end = item.start, item.end
        schedule.append(
            {
                "title": item.name,
                "start": start.isoformat(),
                "end": end.isoformat() if end else None,
                "all_day": item.all_day,
                "evidence_page": item.evidence_page or facts.page_roles["schedule"],
            }
        )
    return schedule


def build_artifacts(facts: NoticeFacts, option: HousingType, profile: Profile):
    zero_income = profile.monthly_income_won == 0
    notes = [facts.document_note] if facts.document_note else []
    checklist = [
        {"item": item, "evidence_page": facts.page_roles["documents"]}
        for item in [*notes, *facts.documents]
        if not (zero_income and "소득 있는 청년" in item)
    ]
    conversion = build_conversion(facts, option, profile)
    schedule = build_schedule(facts)
    pages = {
        facts.page_roles["base_rent"],
        *conversion["evidence_pages"],
        *(entry["evidence_page"] for entry in [*schedule, *checklist]),
    }
    if zero_income and "student_rent" in facts.page_roles:
        pages.add(facts.page_roles["student_rent"])
    return {
        "checklist": checklist,
        "conversion": conversion,
        "schedule": schedule,
        "evidence_pages": sorted(pages),
    }


def _when(value: str, all_day: bool) -> str:
    if all_day:
        return value
    return datetime.fromisoformat(value).astimezone(KST).strftime("%Y-%m-%d %H:%M (KST)")


def _span(entry) -> str:
    text = _when(entry["start"], entry["all_day"])
    if entry["end"]:
        text += " ~ " + _when(entry["end"], entry["all_day"])
    return text


def _rent_page(artifacts: dict, student: bool) -> int | None:
    conversion = artifacts["conversion"]
    if conversion["available"]:
        return conversion["evidence_pages"][0]
    if student:
        return None
    # shortcut: unavailable conversion stores no rent page; infer by elimination, omit when ambiguous.
    others = {e["evidence_page"] for e in [*artifacts["schedule"], *artifacts["checklist"]]}
    left = set(artifacts["evidence_pages"]) - others
    return left.pop() if len(left) == 1 else None


def render_briefing(application: dict, artifacts: dict) -> str:
    base = f"보증금 {application['deposit_won']:,}원 / 월세 {application['rent_won']:,}원"
    student = "대학생 계층" in application["category"]
    rent_page = _rent_page(artifacts, student)
    lines = [
        f"# {application['complex_name']} {application['code']}형 신청 브리핑",
        "",
        f"- 공고: {application['notice_id']} v{application['notice_version']}",
        f"- {'대학생 계층 임대조건' if student else '기본 임대조건'}: {base}"
        + (f" ({rent_page}쪽)" if rent_page is not None else ""),
        f"- 출처: {application['source_url']}",
        "- 모의 접수 도우미의 참고 자료이며 공식 자격 심사 결과가 아닙니다.",
        "",
        "## 제출서류 체크리스트",
        "",
    ]
    lines += [
        f"- [ ] {entry['item']} ({entry['evidence_page']}쪽)"
        for entry in artifacts["checklist"]
    ] or ["- 공고에서 제출서류 정보를 찾지 못했습니다."]
    lines += ["", "## 보증금·월세 전환 비교", ""]
    conversion = artifacts["conversion"]
    if conversion["available"]:
        lines += [
            "| 시나리오 | 보증금 | 월세 | 보증금 변동 | 월세 변동 |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {s['name']} | {s['deposit_won']:,}원 | {s['rent_won']:,}원 "
            f"| {s['deposit_delta_won']:+,}원 | {s['rent_delta_won']:+,}원 |"
            for s in conversion["scenarios"]
        ]
        lines += [
            "",
            f"- 전환 단위 {conversion['unit_won']:,}원, 증액 연 "
            f"{conversion['deposit_increase_rate_pct']}% / 감액 연 "
            f"{conversion['deposit_decrease_rate_pct']}% ({conversion['evidence_pages'][-1]}쪽)",
            f"- {conversion['rounding']}",
            f"- {conversion['note']}",
        ]
    else:
        lines.append("공고에서 전환 조건을 찾지 못해 계산하지 않았습니다.")
    lines += ["", "## 일정", ""]
    lines += [
        f"- {entry['title']}: {_span(entry)} ({entry['evidence_page']}쪽)"
        for entry in artifacts["schedule"]
    ]
    return "\n".join(lines) + "\n"


def _escape(text: str) -> str:
    return (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> list[bytes]:
    """RFC 5545 3.1: fold at 75 octets without splitting a UTF-8 character."""
    data, out = line.encode(), []
    while len(data) > 75:
        cut = 75
        while data[cut] & 0xC0 == 0x80:
            cut -= 1
        out.append(data[:cut])
        data = b" " + data[cut:]
    return [*out, data]


def _utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def render_ics(application: dict, artifacts: dict, stamp: datetime) -> bytes:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//housing-agent//apply-briefing//KO",
        "CALSCALE:GREGORIAN",
    ]
    for index, entry in enumerate(artifacts["schedule"], 1):
        if entry["all_day"]:
            first = date.fromisoformat(entry["start"])
            last = date.fromisoformat(entry["end"] or entry["start"])
            times = [
                f"DTSTART;VALUE=DATE:{first:%Y%m%d}",
                f"DTEND;VALUE=DATE:{last + timedelta(days=1):%Y%m%d}",
            ]
        else:
            first = datetime.fromisoformat(entry["start"])
            last = (
                datetime.fromisoformat(entry["end"])
                if entry["end"]
                else first + timedelta(hours=1)
            )
            times = [f"DTSTART:{_utc(first)}", f"DTEND:{_utc(last)}"]
        description = (
            f"{application['complex_name']} {application['code']}형 · "
            f"공고 {application['notice_id']} v{application['notice_version']} · "
            f"{_span(entry)} · 근거 {entry['evidence_page']}쪽 · "
            f"출처 {application['source_url']}"
        )
        if application["simulated_revision"]:
            description += " · 데모용 정정 공고(실제 LH 일정 아님)"
        safe_notice_id = str(application["notice_id"]).replace("\r", "").replace("\n", "")
        lines += [
            "BEGIN:VEVENT",
            f"UID:{safe_notice_id}-v{application['notice_version']}-{index}@housing-agent",
            f"DTSTAMP:{_utc(stamp)}",
            *times,
            f"SUMMARY:{_escape(application['complex_name'] + ' ' + entry['title'])}",
            f"DESCRIPTION:{_escape(description)}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return b"".join(part + b"\r\n" for line in lines for part in _fold(line))


def write_artifacts(
    output_dir: Path, application: dict, artifacts: dict, stamp: datetime
) -> dict:
    """Write briefing.md and schedule.ics; rewriting identical content is idempotent."""
    output_dir.mkdir(parents=True, exist_ok=True)
    briefing, ics = output_dir / "briefing.md", output_dir / "schedule.ics"
    briefing.write_text(render_briefing(application, artifacts), encoding="utf-8")
    ics.write_bytes(render_ics(application, artifacts, stamp))
    return {"briefing_path": str(briefing), "ics_path": str(ics)}
