import re
from bisect import bisect_left
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    field_validator,
    model_validator,
)

KST = ZoneInfo("Asia/Seoul")
CURRENCY = r"([0-9,]+)원"
# ASCII digits only ([0-9], never \d) so non-ASCII digits such as ١٦A stay rejected.
HOUSING_TYPE_CODE_PATTERN = r"[0-9]{1,3}[A-Z](?:[0-9]{1,2}|-[0-9]{1,2})?"
RENT_ROW = rf"(?m)^({HOUSING_TYPE_CODE_PATTERN}) \| 보증금 {CURRENCY} \| 월세 {CURRENCY}$"

CHECK_LABELS = {
    "birth_date": "청년 출생일",
    "owns_home": "무주택 여부",
    "married": "미혼 여부",
    "has_children": "출생자녀 가산 적용 여부",
    "household_size": "가구원 수",
    "monthly_income_won": "월평균소득",
    "total_assets_won": "총자산가액",
    "vehicle_won": "자동차가액",
    "savings_proof_available": "입주 전 청약저축 가입 증명 가능 여부",
}


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applicant_alias: str = Field(min_length=1)
    preferred_region: str | None = None
    preferred_regions: list[str] | None = None
    preference_priority: Literal["min_deposit", "min_rent", "max_area"] = "min_deposit"
    max_deposit_won: NonNegativeInt
    max_rent_won: NonNegativeInt
    minimum_area_type: PositiveInt = 16
    birth_date: date | None = None
    owns_home: bool | None = None
    married: bool | None = None
    has_children: bool | None = None
    household_size: PositiveInt | None = None
    monthly_income_won: NonNegativeInt | None = None
    total_assets_won: NonNegativeInt | None = None
    vehicle_won: NonNegativeInt | None = None
    savings_proof_available: bool | None = None

    @field_validator("preferred_region")
    @classmethod
    def _strip_region(cls, value):
        if value is not None and not (value := value.strip()):
            raise ValueError("희망 지역은 비어 있을 수 없습니다.")
        return value

    @field_validator("preferred_regions")
    @classmethod
    def _clean_regions(cls, values):
        if values is None:
            return None
        cleaned = [value.strip() for value in values]
        if not cleaned or not all(cleaned):
            raise ValueError("희망 지역 목록에 빈 항목이 있습니다.")
        return list(dict.fromkeys(cleaned))

    @model_validator(mode="after")
    def _require_region(self):
        if not self.target_regions:
            raise ValueError("희망 지역(preferred_region 또는 preferred_regions)이 하나 이상 필요합니다.")
        return self

    @property
    def target_regions(self) -> list[str]:
        regions = [self.preferred_region] if self.preferred_region else []
        return list(dict.fromkeys([*regions, *(self.preferred_regions or [])]))


class Notice(BaseModel):
    notice_id: str
    version: PositiveInt
    source_url: str
    simulated_revision: bool
    pages: dict[int, str]

    @field_validator("notice_id")
    @classmethod
    def _valid_notice_id(cls, value: str) -> str:
        if "\r" in value or "\n" in value or not (cleaned := value.strip()):
            raise ValueError("공고 ID는 줄바꿈 없는 비어 있지 않은 문자열이어야 합니다.")
        return cleaned


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["notice.published", "notice.corrected", "profile.updated"]
    at: AwareDatetime
    notice: str | None = None
    changes: dict | None = None


class HousingType(BaseModel):
    code: str
    deposit_won: int
    rent_won: int

    @field_validator("code")
    @classmethod
    def _normalize_code(cls, value):
        value = value.strip().upper()
        if not re.fullmatch(HOUSING_TYPE_CODE_PATTERN, value):
            raise ValueError(f"지원하지 않는 주택형 코드입니다: {value}")
        return value

    @property
    def area(self) -> int:
        return int(re.match(r"^([0-9]{1,3})[A-Z]", self.code)[1])


# Deterministic option ranking shared by reviewers; ties fall through to the next key.
PRIORITY_SORT_KEYS = {
    "min_deposit": lambda o: (o.deposit_won, o.rent_won, -o.area),
    "min_rent": lambda o: (o.rent_won, o.deposit_won, -o.area),
    "max_area": lambda o: (-o.area, o.rent_won, o.deposit_won),
}


def sort_options(options: list[HousingType], priority: str) -> list[HousingType]:
    return sorted(options, key=PRIORITY_SORT_KEYS[priority])


class ConversionTerms(BaseModel):
    """Deposit<->rent conversion terms from the notice; rates in per-mille (6.0% = 60)."""

    unit_won: PositiveInt
    increase_permille: PositiveInt
    decrease_permille: PositiveInt
    max_rent_cut_pct: NonNegativeInt
    max_deposit_cut_pct: NonNegativeInt


class Milestone(BaseModel):
    name: str
    start: AwareDatetime
    end: AwareDatetime | None = None
    all_day: bool = False
    evidence_page: int | None = None


TIMESTAMP = r"\d{4}-\d\d-\d\d(?: \d\d:\d\d)?"
MILESTONE_NAMES = ("서류제출대상자 발표", "서류접수기간", "당첨자 발표")
CONVERSION_PATTERNS = (
    r"전환 단위 ([\d,]+)원",
    r"보증금 증액[^\n]*?연 (\d+\.\d)%",
    r"보증금 감액[^\n]*?연 (\d+\.\d)%",
    r"월 임대료 최대 (\d+)% 감액",
    r"기본 보증금 최대 (\d+)% 감액",
)


def parse_conversion(text: str) -> ConversionTerms | None:
    found = [re.search(pattern, text) for pattern in CONVERSION_PATTERNS]
    if not all(found):
        return None
    unit, up, down, rent_cut, deposit_cut = (match[1] for match in found)
    try:
        return ConversionTerms(
            unit_won=won(unit),
            increase_permille=round(float(up) * 10),
            decrease_permille=round(float(down) * 10),
            max_rent_cut_pct=int(rent_cut),
            max_deposit_cut_pct=int(deposit_cut),
        )
    except ValueError:  # zero unit/rate: treat as unavailable, never invent terms
        return None


# Roles whose pages ground every proposal; optional roles are skipped when absent.
REQUIRED_EVIDENCE_ROLES = (
    "complex", "base_rent", "student_rent", "birth", "income", "assets", "schedule",
)  # fmt: skip


def _header(text: str) -> tuple[str, str] | None:
    """First non-rent `name | address` line."""
    for match in re.finditer(r"(?m)^(.+?) \| (.+)$", text):
        left, right = match[1].strip(), match[2].strip()
        if left in {"주택형", "구분"} or ("보증금" in match[0] and "월세" in match[0]):
            continue
        if left and right:
            return left, right
    return None


class NoticeFacts(BaseModel):
    complex_name: str
    address: str
    options: list[HousingType]
    student_options: list[HousingType] = []  # 대학생 계층 rows; empty when absent
    birth_dates: tuple[date, date]
    income_ceiling_won: int
    assets_ceiling_won: int
    vehicle_ceiling_won: int
    opens_at: AwareDatetime
    closes_at: AwareDatetime
    # Optional, notice-grounded extras (conversion/schedule/documents); absent pages stay empty.
    conversion: ConversionTerms | None = None
    document_note: str | None = None
    documents: list[str] = []
    milestones: list[Milestone] = []
    # role -> page number, detected from page content (no fixed page layout).
    page_roles: dict[str, int] = Field(default_factory=dict)

    def evidence_pages_for(self, *roles: str) -> list[int]:
        return sorted({self.page_roles[role] for role in roles if role in self.page_roles})

    def required_evidence_pages(self) -> set[int]:
        return set(self.evidence_pages_for(*REQUIRED_EVIDENCE_ROLES))

    @classmethod
    def from_pages(cls, pages: dict[int, str]):
        pages = {p: text.replace("\r\n", "\n").replace("\r", "\n") for p, text in pages.items()}
        ordered = sorted(pages.items())
        roles: dict[str, int] = {}

        def extract(role, label, pattern):
            for page, text in ordered:
                if match := re.search(pattern, text):
                    roles[role] = page
                    return match.groups()
            raise ValueError(f"지원하는 공고 형식의 {label} 항목을 찾을 수 없습니다.")

        def first(candidates):
            return candidates[0] if candidates else None

        student = [
            page
            for page, text in ordered
            if "대학생 계층" in text
            and "기본 임대조건" not in text
            and ("임대조건" in text or re.search(RENT_ROW, text))
        ]
        student_page = first([p for p in student if re.search(RENT_ROW, pages[p])] or student)
        rented = [p for p, text in ordered if p != student_page and re.search(RENT_ROW, text)]
        base_page = first(
            [p for p in rented if "기본 임대조건" in pages[p] or _header(pages[p])] or rented
        )
        if base_page is None:
            raise ValueError("공고에서 청년 기본 임대조건을 찾을 수 없습니다.")
        roles["base_rent"] = base_page
        if student_page is not None:
            roles["student_rent"] = student_page
        complex_page = first(
            [p for p, text in [(base_page, pages[base_page]), *ordered] if _header(text)]
        )
        if complex_page is None:
            raise ValueError("지원하는 공고 형식의 단지명·주소 항목을 찾을 수 없습니다.")
        roles["complex"] = complex_page
        name, address = _header(pages[complex_page])
        rows = re.findall(RENT_ROW, pages[base_page])
        student_rows = (
            re.findall(RENT_ROW, pages[student_page]) if student_page is not None else []
        )

        first_birth, last_birth = extract(
            "birth", "청년 출생일", r"청년 출생일 (\d{4}-\d\d-\d\d) ~ (\d{4}-\d\d-\d\d)"
        )
        (income,) = extract("income", "월평균소득", rf"1인 가구 월평균소득 {CURRENCY} 이하")
        assets, vehicle = extract(
            "assets", "총자산", rf"기본 총자산 {CURRENCY} 이하, 자동차가액 {CURRENCY} 이하"
        )
        opens, closes = extract(
            "schedule", "접수기간", r"접수기간: ([\d-]+ \d\d:\d\d) ~ ([\d-]+ \d\d:\d\d)"
        )

        milestones = []
        # schedule page first; other pages only when the schedule is split.
        schedule_first = sorted(ordered, key=lambda item: item[0] != roles["schedule"])
        for label in MILESTONE_NAMES:
            for page, text in schedule_first:
                match = re.search(rf"{label}: ({TIMESTAMP})(?: ~ ({TIMESTAMP}))?", text)
                if match:
                    start, end = match.groups()
                    milestones.append(
                        Milestone(
                            name=label,
                            start=datetime.fromisoformat(start).replace(tzinfo=KST),
                            end=end and datetime.fromisoformat(end).replace(tzinfo=KST),
                            all_day=" " not in start,
                            evidence_page=page,
                        )
                    )
                    break

        conversion = None
        for page, text in ordered:
            if conversion := parse_conversion(text):
                roles["conversion"] = page
                break
        bulleted = [p for p, text in ordered if re.search(r"(?m)^- ", text)]
        taken = set(roles.values())
        documents_page = first(
            [p for p in bulleted if "발급·제출" in pages[p] or "제출서류" in pages[p]]
            or [p for p in bulleted if p not in taken]
        )
        if documents_page is not None:
            roles["documents"] = documents_page
        lines = [
            line.strip()
            for line in pages.get(documents_page, "").splitlines()
            if line.strip()
        ]

        return cls(
            page_roles=roles,
            conversion=conversion,
            document_note=" / ".join(x for x in lines if not x.startswith("- ")) or None,
            documents=[x.removeprefix("- ") for x in lines if x.startswith("- ")],
            milestones=milestones,
            complex_name=name,
            address=address,
            options=[
                HousingType(code=code, deposit_won=won(deposit), rent_won=won(rent))
                for code, deposit, rent in rows
            ],
            student_options=[
                HousingType(code=code, deposit_won=won(deposit), rent_won=won(rent))
                for code, deposit, rent in student_rows
            ],
            birth_dates=(
                date.fromisoformat(first_birth),
                date.fromisoformat(last_birth),
            ),
            income_ceiling_won=won(income),
            assets_ceiling_won=won(assets),
            vehicle_ceiling_won=won(vehicle),
            opens_at=datetime.fromisoformat(opens).replace(tzinfo=KST),
            closes_at=datetime.fromisoformat(closes).replace(tzinfo=KST),
        )

    def application_window(
        self, at: datetime
    ) -> Literal["before_open", "open", "closed"]:
        if at < self.opens_at:
            return "before_open"
        if at > self.closes_at:
            return "closed"
        return "open"


def won(value: str) -> int:
    return int(value.replace(",", ""))



def conversion_bounds(terms: ConversionTerms, option: HousingType) -> tuple[int, int]:
    max_cut = option.rent_won * terms.max_rent_cut_pct // 100
    up = ((max_cut + 1) * 12000 - 1) // (terms.unit_won * terms.increase_permille)
    down = option.deposit_won * terms.max_deposit_cut_pct // 100 // terms.unit_won
    return -down, up


def conversion_amounts(terms: ConversionTerms, option: HousingType, step: int) -> dict:
    # The notice gives no rounding rule. Floor the absolute rent adjustment to won.
    delta = step * terms.unit_won
    if delta >= 0:
        rent_delta = -(delta * terms.increase_permille // 12000)
    else:
        rent_delta = -delta * terms.decrease_permille // 12000
    return {
        "deposit_won": option.deposit_won + delta,
        "rent_won": option.rent_won + rent_delta,
        "deposit_delta_won": delta,
        "rent_delta_won": rent_delta,
    }


def quote_conversion(
    facts: NoticeFacts,
    option: HousingType,
    profile: Profile,
    *,
    target_deposit_won: int | None = None,
    target_rent_won: int | None = None,
) -> dict:
    if (target_deposit_won is None) == (target_rent_won is None):
        raise ValueError("목표 보증금과 목표 월세 중 하나를 입력하세요.")
    target = target_deposit_won if target_deposit_won is not None else target_rent_won
    if type(target) is not int or target < 0:
        raise ValueError("목표 금액은 0원 이상 정수여야 합니다.")
    terms = facts.conversion
    student = profile.monthly_income_won == 0
    tier = facts.student_options if student else facts.options
    option = next((item for item in tier if item.code == option.code), None)
    if terms is None or option is None:
        return {"available": False, "evidence_pages": []}
    low, high = conversion_bounds(terms, option)

    def amounts(step):
        return conversion_amounts(terms, option, step)

    lower, upper = amounts(low), amounts(high)
    if target_deposit_won is not None:
        step = (target - option.deposit_won) // terms.unit_won
        clamped = not lower["deposit_won"] <= target <= upper["deposit_won"]
    else:
        step = low + bisect_left(
            range(low, high + 1), -target, key=lambda i: -amounts(i)["rent_won"]
        )
        clamped = not upper["rent_won"] <= target <= lower["rent_won"]
    step = max(low, min(high, step))
    return {
        "available": True,
        "housing_type": option.code,
        "unit_won": terms.unit_won,
        "target_deposit_won": target_deposit_won,
        "target_rent_won": target_rent_won,
        "step": step,
        "clamped": clamped,
        "bounds": {"min_step": low, "max_step": high, "minimum_deposit": lower, "maximum_deposit": upper},
        **amounts(step),
        "evidence_pages": facts.evidence_pages_for(
            "student_rent" if student else "base_rent", "conversion"
        ),
    }


def matching_options(facts: NoticeFacts, profile: Profile) -> list[HousingType]:
    if not any(region in facts.address for region in profile.target_regions):
        return []
    # zero-income youth rent comes from the 대학생 계층 table, never the base table.
    candidates = facts.student_options if profile.monthly_income_won == 0 else facts.options
    return [
        option
        for option in candidates
        if (
            option.area >= profile.minimum_area_type
            and option.deposit_won <= profile.max_deposit_won
            and option.rent_won <= profile.max_rent_won
        )
    ]


def qualification(facts: NoticeFacts, profile: Profile) -> tuple[list[str], list[str]]:
    missing = [key for key in CHECK_LABELS if getattr(profile, key) is None]
    breaches = []
    if (
        profile.birth_date
        and not facts.birth_dates[0] <= profile.birth_date <= facts.birth_dates[1]
    ):
        breaches.append("birth_date")
    for name, ceiling in (
        ("monthly_income_won", facts.income_ceiling_won),
        ("total_assets_won", facts.assets_ceiling_won),
        ("vehicle_won", facts.vehicle_ceiling_won),
    ):
        value = getattr(profile, name)
        if value is not None and value > ceiling:
            breaches.append(name)
    if profile.owns_home:
        breaches.append("owns_home")
    if profile.married:
        breaches.append("married")
    if profile.savings_proof_available is False:
        breaches.append("savings_proof_available")
    return missing, breaches
