"""Validate API payloads and describe the drill and practice plan data structures."""

from datetime import date
from typing import Annotated, Literal, Self
from unicodedata import category
from uuid import UUID

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    FiniteFloat,
    StringConstraints,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from .drill_languages import upgrade_drill

AccountRole = Literal["user", "poweruser"]
AccountTier = Literal["pending", "free", "full"]
Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]


PASSWORD_REQUIREMENTS = (
    "Use 12–128 characters, including at least one uppercase letter and one special character."
)


def require_strong_password(value: str) -> str:
    categories = {category(character) for character in value}
    if not (
        12 <= len(value) <= 128 and "Lu" in categories and any(c[0] in "PS" for c in categories)
    ):
        raise PydanticCustomError("password_policy", PASSWORD_REQUIREMENTS)
    return value


StrongPassword = Annotated[str, AfterValidator(require_strong_password)]


Username = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-zA-Z0-9_.-]{3,32}$")
]


class PlanShareRequest(BaseModel):
    username: Username


class PlanLinkClaim(BaseModel):
    token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]


class PlanLinkPreview(PlanLinkClaim):
    drill_id: UUID | None = None
    include_plan: bool = False


class PlanCopyRequest(BaseModel):
    id: UUID


class Credentials(BaseModel):
    username: Username
    password: Password


class Registration(Credentials):
    email: EmailStr
    password: StrongPassword
    return_to: Annotated[
        str,
        StringConstraints(
            pattern=r"^(/share/[A-Za-z0-9_-]{43}|/editor/demo-draft|/membership\?plan=(free|full))?$"
        ),
    ] = ""


class AdminRecovery(BaseModel):
    email: EmailStr
    password: StrongPassword


class ConfirmEmail(BaseModel):
    token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]
    code: Annotated[str, StringConstraints(pattern=r"^[0-9]{6}$")]


PromoCodeValue = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        to_upper=True,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{5,31}$",
    ),
]


class TierSelection(BaseModel):
    tier: Literal["free", "full"]
    confirm_downgrade: bool = False
    promo_code: PromoCodeValue | None = None


class PromotionPreview(BaseModel):
    code: PromoCodeValue


class PromotionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    redeem_until: date
    duration_days: Annotated[int, Field(strict=True, ge=1, le=36500)]
    max_uses: Annotated[int, Field(strict=True, ge=1, le=2_147_483_647)] | None = None
    enabled: bool = True


class PromotionCreate(PromotionSettings):
    code: PromoCodeValue | None = None


email_type = TypeAdapter(EmailStr)
username_type = TypeAdapter(Username)


class Login(BaseModel):
    identifier: str = Field(
        validation_alias=AliasChoices("identifier", "username", "email"), max_length=320
    )
    password: Password

    @field_validator("identifier")
    @classmethod
    def normalize_identifier(cls, identifier: str) -> str:
        identifier = identifier.strip()
        if "@" in identifier:
            return email_type.validate_python(identifier).casefold()
        return username_type.validate_python(identifier)


class AccountDeletion(BaseModel):
    password: Password


class EmailUpdate(BaseModel):
    email: EmailStr
    password: Password


class ForgotPassword(BaseModel):
    email: EmailStr


class ResetPassword(BaseModel):
    token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]
    new_password: StrongPassword


class PasswordChange(BaseModel):
    current_password: Password
    new_password: StrongPassword


class UserProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    public_id: UUID
    username: str
    role: AccountRole = "user"
    enabled: bool = True


class AccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: AccountRole
    enabled: bool
    revoke_public_links: bool = False
    revoke_shares: bool = False
    tier: Literal["free", "full"] | None = None
    expires_on: Annotated[date, Field(strict=False)] | None = None

    @model_validator(mode="after")
    def validate_suspension(self) -> Self:
        if self.enabled and (self.revoke_public_links or self.revoke_shares):
            raise ValueError("Revocation requires suspension.")
        return self


class SubscriptionExpiration(BaseModel):
    expires_on: date


class PlatformDrillReview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    revision: Annotated[int, Field(gt=0)]
    approve: bool


class FreePlanLimitUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    drills: Annotated[int, Field(ge=1, le=2_147_483_647)]
    plans: Annotated[int, Field(ge=1, le=2_147_483_647)]


class AccountProfile(UserProfile):
    tier: AccountTier = "free"
    email: str | None = None
    expires_on: date | None = None
    lifetime_access: bool = False

    @property
    def can_generate_drills(self) -> bool:
        return self.role == "poweruser" or self.tier == "full"

    def public_payload(self) -> dict:
        return {
            **self.model_dump(mode="json", exclude={"id", "public_id"}),
            "id": str(self.public_id),
        }


class Point(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    x: FiniteFloat
    y: FiniteFloat


class Marker(Point):
    type: Literal[
        "player",
        "cone",
        "coach",
        "goal",
        "goalie",
        "puck",
        "pucks",
        "shot",
        "order",
        "referee",
        "pivot",
        "start",
        "end",
        "jumpBar",
        "stick",
        "dive",
    ]
    team: Literal["A", "B"] | None = None
    number: Annotated[int, Field(ge=1, le=9)] | None = None
    rotation: FiniteFloat | None = None
    mirrored: bool | None = None

    @model_validator(mode="after")
    def require_step_number(self) -> Self:
        if self.type == "order" and self.number is None:
            raise ValueError("Step markers require a number.")
        return self


class Movement(Point):
    type: Literal[
        "forward",
        "carry",
        "stop",
        "carryStop",
        "backward",
        "backwardPuck",
        "backwardStop",
        "backwardPuckStop",
        "pass",
        "puckDirection",
    ]
    endX: FiniteFloat
    endY: FiniteFloat
    bendX: FiniteFloat | None = None
    bendY: FiniteFloat | None = None
    pathStyle: Literal["straight"] | None = None
    path: Annotated[list[Point], Field(min_length=2)] | None = None
    waypoints: list[Point] | None = None

    @model_validator(mode="after")
    def require_bend_pair(self) -> Self:
        if (self.bendX is None) != (self.bendY is None):
            raise ValueError("A curved movement requires both bend coordinates.")
        if self.waypoints is not None and self.path is None:
            raise ValueError("Control points require a sampled path.")
        return self


class IceDivider(Point):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["iceDivider"]
    endX: FiniteFloat
    endY: FiniteFloat

    @model_validator(mode="after")
    def require_axis_aligned_segment(self) -> Self:
        if self.x == self.endX and self.y == self.endY:
            raise ValueError("An ice divider requires two distinct endpoints.")
        if self.x != self.endX and self.y != self.endY:
            raise ValueError("An ice divider must be horizontal or vertical.")
        return self


class Station(Point):
    type: Literal["station"]
    width: Annotated[FiniteFloat, Field(gt=0)]
    height: Annotated[FiniteFloat, Field(gt=0)]
    hue: Annotated[int, Field(ge=0, lt=360)]


def overlapping_stations(items) -> bool:
    stations = [item for item in items if isinstance(item, Station)]
    return any(
        min(a.x + a.width, b.x + b.width) - max(a.x, b.x) > 1e-7
        and min(a.y + a.height, b.y + b.height) - max(a.y, b.y) > 1e-7
        for index, a in enumerate(stations)
        for b in stations[index + 1 :]
    )


RinkItem = Annotated[Marker | Movement | Station | IceDivider, Field(discriminator="type")]
DrillLevel = Literal[7, 9, 11, 13, 15, 18]


class DrillDiagram(BaseModel):
    model_config = ConfigDict(extra="allow")

    layout: Literal["full", "half", "quarter"] = "full"
    items: list[RinkItem]
    min_level: DrillLevel | None = None
    max_level: DrillLevel | None = None

    @model_validator(mode="after")
    def validate_level_range(self) -> Self:
        low, high = self.min_level, self.max_level
        if (low is None) != (high is None) or (low is not None and high is not None and low > high):
            raise ValueError("Select both levels, with the minimum at or below the maximum.")
        return self


class DrillDraft(DrillDiagram):
    title: str
    description: str


DrillLanguage = Literal["en", "fr"]


class DrillText(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    description: str = ""


class Drill(DrillDiagram):
    id: UUID
    original_language: DrillLanguage
    translations: dict[DrillLanguage, DrillText]

    @model_validator(mode="before")
    @classmethod
    def normalize_text(cls, value):
        if not isinstance(value, dict):
            return value
        data = upgrade_drill(value)
        return {k: v for k, v in data.items() if k not in ("title", "description")}

    @model_validator(mode="after")
    def require_original(self) -> Self:
        if self.original_language not in self.translations:
            raise ValueError("The original language requires a translation.")
        return self


class PlatformDrillEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    revision: Annotated[int, Field(gt=0)]
    drill: Drill


class PublishedDrillEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    revision: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    drill: Drill


class DrillGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2500)] = ""
    language: DrillLanguage | None = None
    draft: DrillDraft | None = None
    scope: Literal["all", "description", "translate"] = "all"
    bilingual: bool = False

    @model_validator(mode="after")
    def validate_generation_mode(self) -> Self:
        if self.bilingual and not self.language:
            raise ValueError("Bilingual generation requires a primary language.")
        if self.scope == "translate" and (
            not self.language
            or not self.draft
            or not self.draft.description.strip()
            or self.bilingual
            or self.prompt
        ):
            raise ValueError("Translation requires a source language and description.")
        if self.scope == "description" and self.draft is None:
            raise ValueError("Description-only revisions require a draft.")
        return self


class PlanDrill(Drill):
    duration_minutes: Annotated[int, Field(strict=True, ge=1, le=9_007_199_254_740_991)] | None = (
        None
    )


class PracticePlan(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: UUID
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    activities: Annotated[list[PlanDrill], Field(min_length=1)]
    revision: Annotated[int, Field(strict=True, ge=1)] | None = None


class GroupName(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class GroupPlanEdit(BaseModel):
    revision: Annotated[int, Field(strict=True, ge=1)]
    plan: PracticePlan


class LibraryImport(BaseModel):
    drills: list[object]
    plans: list[object]
