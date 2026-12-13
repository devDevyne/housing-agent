import re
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
CURRENCY = r"([\d,]+)원"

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

    @property
    def area(self) -> int:
        return int(self.code[:-1])


# Deterministic option ranking shared by reviewers; ties fall through to the next key.
PRIORITY_SORT_KEYS = {
    "min_deposit": lambda o: (o.deposit_won, o.rent_won, -o.area),
    "min_rent": lambda o: (o.rent_won, o.deposit_won, -o.area),
    "max_area": lambda o: (-o.area, o.rent_won, o.deposit_won),
}


def sort_options(options: list[HousingType], priority: str) -> list[HousingType]:
    return sorted(options, key=PRIORITY_SORT_KEYS[priority])


class ConversionTerms(BaseModel):
    """Deposit<->rent conversion terms from notice page 5; rates in per-mille (6.0% = 60)."""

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


class NoticeFacts(BaseModel):
    complex_name: str
    address: str
    options: list[HousingType]
    student_options: list[HousingType] = []  # page 4 대학생 계층 rows; empty when absent
    birth_dates: tuple[date, date]
    income_ceiling_won: int
    assets_ceiling_won: int
    vehicle_ceiling_won: int
    opens_at: AwareDatetime
    closes_at: AwareDatetime
    # Optional, notice-grounded extras (pages 5, 15, 16); absent pages stay empty.
    conversion: ConversionTerms | None = None
    document_note: str | None = None
    documents: list[str] = []
    milestones: list[Milestone] = []

    @classmethod
    def from_pages(cls, pages: dict[int, str]):
        def extract(page, pattern):
            match = re.search(pattern, pages.get(page, ""))
            if match is None:
                raise ValueError(
                    f"지원하는 공고 형식의 {page}쪽 항목을 찾을 수 없습니다."
                )
            return match.groups()

        name, address = extract(3, r"^(.+) \| (.+)")
        rows = re.findall(
            rf"(?m)^(\d+A) \| 보증금 {CURRENCY} \| 월세 {CURRENCY}$", pages[3]
        )
        if not rows:
            raise ValueError("3쪽에서 청년 기본 임대조건을 찾을 수 없습니다.")
        student_rows = re.findall(
            rf"(?m)^(\d+A) \| 보증금 {CURRENCY} \| 월세 {CURRENCY}$", pages.get(4, "")
        )
        first_birth, last_birth = extract(
            8, r"청년 출생일 (\d{4}-\d\d-\d\d) ~ (\d{4}-\d\d-\d\d)"
        )
        (income,) = extract(8, rf"1인 가구 월평균소득 {CURRENCY} 이하")
        assets, vehicle = extract(
            9, rf"기본 총자산 {CURRENCY} 이하, 자동차가액 {CURRENCY} 이하"
        )
        opens, closes = extract(
            15, r"접수기간: ([\d-]+ \d\d:\d\d) ~ ([\d-]+ \d\d:\d\d)"
        )

        milestones = []
        for label in MILESTONE_NAMES:
            match = re.search(rf"{label}: ({TIMESTAMP})(?: ~ ({TIMESTAMP}))?", pages.get(15, ""))
            if match:
                start, end = match.groups()
                milestones.append(
                    Milestone(
                        name=label,
                        start=datetime.fromisoformat(start).replace(tzinfo=KST),
                        end=end and datetime.fromisoformat(end).replace(tzinfo=KST),
                        all_day=" " not in start,
                    )
                )
        lines = [line.strip() for line in pages.get(16, "").splitlines() if line.strip()]

        return cls(
            conversion=parse_conversion(pages.get(5, "")),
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


def matching_options(facts: NoticeFacts, profile: Profile) -> list[HousingType]:
    if not any(region in facts.address for region in profile.target_regions):
        return []
    # zero-income youth rent comes from the page-4 대학생 계층 table, never page 3.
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
