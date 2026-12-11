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
    preferred_region: str = Field(min_length=1)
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


class NoticeFacts(BaseModel):
    complex_name: str
    address: str
    options: list[HousingType]
    birth_dates: tuple[date, date]
    income_ceiling_won: int
    assets_ceiling_won: int
    vehicle_ceiling_won: int
    opens_at: AwareDatetime
    closes_at: AwareDatetime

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

        return cls(
            complex_name=name,
            address=address,
            options=[
                HousingType(code=code, deposit_won=won(deposit), rent_won=won(rent))
                for code, deposit, rent in rows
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
    if profile.preferred_region not in facts.address:
        return []
    return [
        option
        for option in facts.options
        if (
            int(option.code[:-1]) >= profile.minimum_area_type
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
