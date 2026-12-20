"""Define persistent records and initialize or upgrade the database schema."""

import json
from datetime import UTC, date, datetime, timedelta
from os import getenv
from pathlib import Path
from time import sleep
from uuid import UUID, uuid4

from sqlalchemy import (
    ForeignKey,
    Index,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    delete,
    func,
    insert,
    inspect,
    literal,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import URL, Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)


class Base(DeclarativeBase):
    pass


class ReviewSchedule(Base):
    __tablename__ = "ai_review_schedule"
    id: Mapped[int] = mapped_column(primary_key=True)
    minutes: Mapped[int] = mapped_column(default=60)
    enabled: Mapped[bool] = mapped_column(default=True)
    next_run: Mapped[int] = mapped_column(default=0)
    lease_until: Mapped[int] = mapped_column(default=0)
    run_id: Mapped[UUID | None]
    last_run: Mapped[int | None]
    checked: Mapped[int] = mapped_column(default=0)
    failed: Mapped[int] = mapped_column(default=0)


class ManualReview(Base):
    """A single durable request, consumed after the worker completes the scan."""

    __tablename__ = "manual_ai_review"
    id: Mapped[int] = mapped_column(primary_key=True)


class ReviewJob(Base):
    """Persistent work queue. No user text or raw provider errors."""

    __tablename__ = "ai_review_jobs"
    kind: Mapped[str] = mapped_column(primary_key=True)
    owner: Mapped[UUID] = mapped_column(primary_key=True)
    item: Mapped[str] = mapped_column(primary_key=True)
    drill: Mapped[str] = mapped_column(primary_key=True)
    automatic: Mapped[bool] = mapped_column(default=False)
    due: Mapped[int] = mapped_column(default=0, index=True)
    failures: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None]
    failed_at: Mapped[int | None]


class ReviewIncident(Base):
    __tablename__ = "ai_review_incident"
    id: Mapped[int] = mapped_column(primary_key=True)
    error: Mapped[str]
    failed_at: Mapped[int]
    attempts: Mapped[int]


class DrillReview(Base):
    """One current result per drill and public or editorial context. Never store excerpts."""

    __tablename__ = "ai_drill_reviews"
    kind: Mapped[str] = mapped_column(primary_key=True)
    owner: Mapped[UUID] = mapped_column(primary_key=True)
    item: Mapped[str] = mapped_column(primary_key=True)
    drill: Mapped[str] = mapped_column(primary_key=True)
    version: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    fingerprint: Mapped[str]
    tags: Mapped[str]
    findings: Mapped[str | None]
    created: Mapped[int]
    dismissed: Mapped[bool] = mapped_column(default=False)


class ContentHold(Base):
    __tablename__ = "content_holds"
    kind: Mapped[str] = mapped_column(primary_key=True)
    owner: Mapped[UUID] = mapped_column(primary_key=True)
    item: Mapped[str] = mapped_column(primary_key=True)
    created: Mapped[int]


class ContentReport(Base):
    __tablename__ = "content_reports"
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kind: Mapped[str]
    owner: Mapped[UUID]
    item: Mapped[str]
    source: Mapped[str]
    binding: Mapped[str]
    reason: Mapped[str]
    created: Mapped[int] = mapped_column(index=True)
    closed: Mapped[bool] = mapped_column(default=False)


class ModerationEvent(Base):
    __tablename__ = "moderation_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[UUID]
    kind: Mapped[str]
    owner: Mapped[UUID] = mapped_column(index=True)
    item: Mapped[str]
    action: Mapped[str]
    reason: Mapped[str]
    created: Mapped[int]
    acknowledged: Mapped[bool] = mapped_column(default=False)


class SecurityReport(Base):
    __tablename__ = "security_reports"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created: Mapped[int] = mapped_column(index=True)
    category: Mapped[str]
    email: Mapped[str | None]
    description: Mapped[str]
    steps: Mapped[str]
    status: Mapped[str] = mapped_column(default="new", index=True)
    notes: Mapped[str] = mapped_column(default="")
    revision: Mapped[int] = mapped_column(default=1)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(
        String().with_variant(String(collation="NOCASE"), "sqlite"), unique=True
    )
    salt: Mapped[bytes]
    password_hash: Mapped[bytes]
    public_identity: Mapped["UserPublicIdentity"] = relationship(cascade="all, delete-orphan")


Index("ix_users_username_lower", func.lower(User.username), unique=True).ddl_if(
    dialect="postgresql"
)


class UserPublicIdentity(Base):
    __tablename__ = "user_public_identities"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    public_id: Mapped[UUID] = mapped_column(unique=True, default=uuid4)


class UserLocale(Base):
    __tablename__ = "user_locales"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    language: Mapped[str]


class RetiredUserId(Base):
    __tablename__ = "retired_user_ids"

    id: Mapped[int] = mapped_column(primary_key=True)


class UserEmail(Base):
    __tablename__ = "user_emails"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    address: Mapped[str]
    lookup_key: Mapped[str] = mapped_column(unique=True)


class EmailConfirmation(Base):
    __tablename__ = "email_confirmations"

    token_hash: Mapped[bytes] = mapped_column(primary_key=True)
    email: Mapped[str]
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    username: Mapped[str | None]
    password_salt: Mapped[bytes | None]
    password_digest: Mapped[bytes]
    code_salt: Mapped[bytes]
    code_digest: Mapped[bytes]
    expires: Mapped[int] = mapped_column(index=True)
    attempts_left: Mapped[int]
    return_to: Mapped[str]


class PasswordResetRequest(Base):
    __tablename__ = "password_reset_requests"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    email_key: Mapped[str]
    password_digest: Mapped[bytes]
    expires: Mapped[int] = mapped_column(index=True)


class UserMembership(Base):
    __tablename__ = "user_memberships"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    tier: Mapped[str]


class FreePlanLimits(Base):
    __tablename__ = "free_plan_limits"

    id: Mapped[int] = mapped_column(primary_key=True)
    drills: Mapped[int]
    plans: Mapped[int]


class MembershipExpiration(Base):
    __tablename__ = "membership_expirations"

    user_id: Mapped[int] = mapped_column(ForeignKey("user_memberships.user_id"), primary_key=True)
    expires_on: Mapped[date]


class PromotionCode(Base):
    __tablename__ = "promotion_codes"

    code: Mapped[str] = mapped_column(primary_key=True)
    redeem_until: Mapped[date]
    duration_days: Mapped[int]
    max_uses: Mapped[int | None]
    enabled: Mapped[bool]


class DeletedPromotionCode(Base):
    __tablename__ = "deleted_promotion_codes"

    code: Mapped[str] = mapped_column(ForeignKey("promotion_codes.code"), primary_key=True)


class PromotionRedemption(Base):
    __tablename__ = "promotion_redemptions"

    code: Mapped[str] = mapped_column(ForeignKey("promotion_codes.code"), primary_key=True)
    # Account IDs are never reused, and deleting an account does not restore its use.
    user_id: Mapped[int] = mapped_column(primary_key=True)


class SubscriptionReminder(Base):
    __tablename__ = "subscription_reminders"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    expires_on: Mapped[date] = mapped_column(primary_key=True)


class WorkerHeartbeat(Base):
    __tablename__ = "worker_heartbeats"

    name: Mapped[str] = mapped_column(primary_key=True)
    last_seen: Mapped[int]
    last_check: Mapped[int | None]
    check_ok: Mapped[bool | None]


class WorkerSchedule(Base):
    __tablename__ = "worker_schedules"

    name: Mapped[str] = mapped_column(ForeignKey("worker_heartbeats.name"), primary_key=True)
    last_success: Mapped[int | None]
    next_check: Mapped[int]


class DrillGenerationPause(Base):
    __tablename__ = "drill_generation_pause"

    id: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str]
    retry_at: Mapped[int | None]


class FailedEmail(Base):
    __tablename__ = "failed_emails"

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    address: Mapped[str]
    reference: Mapped[str]
    language: Mapped[str]
    occurred_at: Mapped[int] = mapped_column(index=True)
    expires: Mapped[int | None]
    error: Mapped[str]
    state: Mapped[str]
    retry_started: Mapped[int | None]


class EmailDeliveryEvent(Base):
    __tablename__ = "email_delivery_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[int] = mapped_column(index=True)
    succeeded: Mapped[bool]


def subscription_today() -> date:
    return datetime.now(UTC).date()


def default_subscription_expiration() -> date:
    return subscription_today() + timedelta(days=365)


STAFF_ROLES = ("admin", "editorial")


def effective_tier(tier: str | None, expires_on: date | None, *, lifetime=False) -> str:
    if lifetime:
        return "full"
    if tier == "full" and (expires_on is None or expires_on < subscription_today()):
        return "free"
    return tier or "free"


class UserAccess(Base):
    __tablename__ = "user_access"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str]
    enabled: Mapped[bool]


class AccountSession(Base):
    __tablename__ = "sessions"

    token_hash: Mapped[bytes] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    expires: Mapped[int]


class LibraryRecord(Base):
    """Store a versioned library item, with a null body representing a deletion."""

    __tablename__ = "library_records"
    __table_args__ = (
        UniqueConstraint("owner_id", "collection", "id"),
        {"sqlite_autoincrement": True},
    )

    revision: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int]
    collection: Mapped[str]
    id: Mapped[str]
    body: Mapped[str | None]


class DrillShare(Base):
    __tablename__ = "drill_shares"

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    drill_id: Mapped[str] = mapped_column(primary_key=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)


class PlanShare(Base):
    __tablename__ = "plan_shares"

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    plan_id: Mapped[str] = mapped_column(primary_key=True)
    recipient_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)


class PracticeGroup(Base):
    __tablename__ = "practice_groups"

    id: Mapped[str] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]


class GroupMember(Base):
    __tablename__ = "group_members"

    group_id: Mapped[str] = mapped_column(
        ForeignKey("practice_groups.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class GroupInvitation(Base):
    __tablename__ = "group_invitations"

    group_id: Mapped[str] = mapped_column(
        ForeignKey("practice_groups.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class GroupPlanShare(Base):
    __tablename__ = "group_plan_shares"

    group_id: Mapped[str] = mapped_column(
        ForeignKey("practice_groups.id", ondelete="CASCADE"), primary_key=True
    )
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    plan_id: Mapped[str] = mapped_column(primary_key=True)


class PlanShareLink(Base):
    __tablename__ = "plan_share_links"

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    plan_id: Mapped[str] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(unique=True)


class DrillShareLink(Base):
    __tablename__ = "drill_share_links"

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    drill_id: Mapped[str] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(unique=True)


class PlatformDrill(Base):
    """Represent legacy platform publications for the startup migration."""

    __tablename__ = "platform_drills"

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    drill_id: Mapped[str] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(unique=True)


class PlatformDrillSubmission(Base):
    __tablename__ = "platform_drill_submissions"

    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    drill_id: Mapped[str] = mapped_column(primary_key=True)


class PlatformDrillCopy(Base):
    """Store an editable submission independent of its original personal drill."""

    __tablename__ = "platform_drill_copies"
    __table_args__ = (UniqueConstraint("owner_id", "source_id"),)

    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    drill_id: Mapped[str] = mapped_column(primary_key=True)
    source_id: Mapped[str]
    author: Mapped[str]
    source_revision: Mapped[int]
    revision: Mapped[int]
    body: Mapped[str]


class PublishedPlatformDrill(Base):
    """Store a public drill and its attribution independently of the author account."""

    __tablename__ = "published_platform_drills"
    __table_args__ = (UniqueConstraint("owner_public_id", "source_id"),)

    owner_public_id: Mapped[UUID] = mapped_column(primary_key=True)
    drill_id: Mapped[str] = mapped_column(primary_key=True)
    source_id: Mapped[str]
    author: Mapped[str]
    source_revision: Mapped[int]
    body: Mapped[str]
    token: Mapped[str] = mapped_column(unique=True)

    @property
    def display_author(self) -> str | None:
        return None if self.author.casefold() == "admin" else self.author


def configured_database() -> URL | None:
    host = getenv("HOCKEYPLANNER_DB_HOST")
    if not host:
        return None
    password = getenv("HOCKEYPLANNER_DB_PASSWORD")
    if not password:
        raise ValueError("HOCKEYPLANNER_DB_PASSWORD is required for PostgreSQL.")
    return URL.create(
        "postgresql+psycopg",
        username=getenv("HOCKEYPLANNER_DB_USER", "hockeyplanner"),
        password=password,
        host=host,
        port=int(getenv("HOCKEYPLANNER_DB_PORT", "5432")),
        database=getenv("HOCKEYPLANNER_DB_NAME", "hockeyplanner"),
    )


def lock_postgres(connection: Connection, key: int) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(select(func.pg_advisory_xact_lock(1279345490, key)))


def conflict_insert(session: Session, model):
    """Create a dialect-specific insert that supports conflict handling."""
    dialect_insert = (
        postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    )
    return dialect_insert(model)


def database_engine(target: Path | URL) -> Engine:
    if isinstance(target, Path):
        target.parent.mkdir(parents=True, exist_ok=True)
        return create_engine(
            URL.create("sqlite", database=str(target)),
            hide_parameters=True,
            connect_args={"autocommit": False},
        )
    return create_engine(
        target, hide_parameters=True, pool_pre_ping=True, connect_args={"connect_timeout": 5}
    )


def open_database(target: Path | URL) -> sessionmaker[Session]:
    """Initialize the schema, preserve compatible data, and return a session factory."""
    engine = database_engine(target)
    for attempt in range(20):
        try:
            connection = engine.connect()
            break
        except OperationalError:
            if engine.dialect.name != "postgresql" or attempt == 19:
                raise
            sleep(1)
    with connection, connection.begin():
        lock_postgres(connection, 1)
        bootstrap_access = not inspect(connection).has_table("user_access")
        Base.metadata.create_all(connection)
        columns = inspect(connection).get_columns("ai_drill_reviews")
        if not any(column["name"] == "findings" for column in columns):
            connection.exec_driver_sql("ALTER TABLE ai_drill_reviews ADD COLUMN findings VARCHAR")
        missing_identities = connection.scalars(
            select(User.id).where(
                ~select(UserPublicIdentity.user_id)
                .where(UserPublicIdentity.user_id == User.id)
                .exists(),
            )
        )
        for batch in missing_identities.partitions(500):
            connection.execute(
                insert(UserPublicIdentity.__table__), [{"user_id": user_id} for user_id in batch]
            )
        if bootstrap_access:
            first_user = select(User.id, literal("admin"), literal(True)).order_by(User.id).limit(1)
            connection.execute(
                insert(UserAccess.__table__).from_select(
                    ["user_id", "role", "enabled"],
                    first_user,
                )
            )
        # Upgrade legacy roles once, while holding the schema initialization lock.
        # Never elevate a regular account based on its username.
        connection.execute(
            update(UserAccess)
            .where(
                UserAccess.role == "poweruser",
                UserAccess.user_id.in_(select(User.id).where(func.lower(User.username) == "admin")),
            )
            .values(role="admin")
        )
        connection.execute(
            update(UserAccess).where(UserAccess.role == "poweruser").values(role="editorial")
        )
        staff = select(UserAccess.user_id).where(UserAccess.role.in_(STAFF_ROLES))
        fallback = select(User.id).where(func.lower(User.username) == "admin")
        connection.execute(
            update(UserAccess)
            .where(
                UserAccess.user_id.in_(fallback),
                UserAccess.role == "admin",
                UserAccess.enabled.is_(False),
            )
            .values(enabled=True)
        )
        connection.execute(
            update(UserMembership)
            .where(
                UserMembership.user_id.in_(staff),
                UserMembership.tier != "full",
            )
            .values(tier="full")
        )
        connection.execute(
            insert(UserMembership.__table__).from_select(
                ["user_id", "tier"],
                staff.add_columns(literal("full")).where(
                    ~select(UserMembership.user_id)
                    .where(UserMembership.user_id == UserAccess.user_id)
                    .exists(),
                ),
            )
        )
        connection.execute(
            delete(MembershipExpiration).where(MembershipExpiration.user_id.in_(staff))
        )
        connection.execute(
            insert(MembershipExpiration.__table__).from_select(
                ["user_id", "expires_on"],
                select(UserMembership.user_id, literal(default_subscription_expiration())).where(
                    UserMembership.tier == "full",
                    UserMembership.user_id.not_in(staff),
                    ~select(MembershipExpiration.user_id)
                    .where(
                        MembershipExpiration.user_id == UserMembership.user_id,
                    )
                    .exists(),
                ),
            )
        )
        if connection.dialect.name == "sqlite" and inspect(connection).has_table("records"):
            previous = Table("records", MetaData(), autoload_with=connection)
            columns = previous.c
            owner = columns.owner_id if "owner_id" in columns else literal(0)
            connection.execute(
                insert(LibraryRecord.__table__).from_select(
                    ["revision", "owner_id", "collection", "id", "body"],
                    select(columns.revision, owner, columns.collection, columns.id, columns.body),
                )
            )
            previous.drop(connection)
        editorial_drills = (
            select(PlatformDrill.owner_id, PlatformDrill.drill_id)
            .union(select(PlatformDrillSubmission.owner_id, PlatformDrillSubmission.drill_id))
            .subquery()
        )
        connection.execute(
            insert(PlatformDrillCopy.__table__).from_select(
                [
                    "owner_id",
                    "drill_id",
                    "source_id",
                    "author",
                    "source_revision",
                    "revision",
                    "body",
                ],
                select(
                    editorial_drills.c.owner_id,
                    editorial_drills.c.drill_id,
                    editorial_drills.c.drill_id,
                    User.username,
                    LibraryRecord.revision,
                    literal(1),
                    LibraryRecord.body,
                )
                .join(User, User.id == editorial_drills.c.owner_id)
                .join(
                    LibraryRecord,
                    (LibraryRecord.owner_id == editorial_drills.c.owner_id)
                    & (LibraryRecord.id == editorial_drills.c.drill_id),
                )
                .where(
                    LibraryRecord.collection == "drills",
                    LibraryRecord.body.is_not(None),
                    ~select(PlatformDrillCopy.drill_id)
                    .where(
                        PlatformDrillCopy.owner_id == editorial_drills.c.owner_id,
                        PlatformDrillCopy.drill_id == editorial_drills.c.drill_id,
                    )
                    .exists(),
                ),
            )
        )
        connection.execute(
            insert(PublishedPlatformDrill.__table__).from_select(
                [
                    "owner_public_id",
                    "drill_id",
                    "source_id",
                    "author",
                    "source_revision",
                    "body",
                    "token",
                ],
                select(
                    UserPublicIdentity.public_id,
                    PlatformDrill.drill_id,
                    PlatformDrillCopy.source_id,
                    PlatformDrillCopy.author,
                    PlatformDrillCopy.source_revision,
                    PlatformDrillCopy.body,
                    PlatformDrill.token,
                )
                .select_from(PlatformDrill)
                .join(UserPublicIdentity, UserPublicIdentity.user_id == PlatformDrill.owner_id)
                .join(
                    PlatformDrillCopy,
                    (PlatformDrillCopy.owner_id == PlatformDrill.owner_id)
                    & (PlatformDrillCopy.drill_id == PlatformDrill.drill_id),
                ),
            )
        )
        connection.execute(
            delete(PlatformDrillCopy).where(
                select(PlatformDrill.drill_id)
                .where(
                    PlatformDrill.owner_id == PlatformDrillCopy.owner_id,
                    PlatformDrill.drill_id == PlatformDrillCopy.drill_id,
                )
                .exists()
            )
        )
        connection.execute(delete(PlatformDrill))
        migrate_drill_languages(connection)
    return sessionmaker(engine, expire_on_commit=False)


def migrate_drill_languages(connection: Connection) -> None:
    """Upgrade legacy JSON in place without changing IDs, revisions or share links."""
    from .drill_languages import upgrade_drill

    for model in (LibraryRecord, PlatformDrillCopy, PublishedPlatformDrill):
        table = model.__table__
        query = select(*table.primary_key, table.c.body).where(
            table.c.body.not_like('%"original_language"%')
        )
        for row in connection.execute(query).mappings():
            record = json.loads(row["body"])
            if "activities" in record:
                updated = {**record, "activities": [upgrade_drill(d) for d in record["activities"]]}
            else:
                updated = upgrade_drill(record)
            if updated != record:
                connection.execute(
                    table.update()
                    .where(*(col == row[col.name] for col in table.primary_key))
                    .values(body=json.dumps(updated))
                )


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_id", "reference"), {"sqlite_autoincrement": True})
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    event: Mapped[str]
    reference: Mapped[str | None]
    message: Mapped[str]
    target: Mapped[str]
    context: Mapped[str] = mapped_column(default="")
    created: Mapped[int]
    read_at: Mapped[int | None]
    mail: Mapped[str] = mapped_column(index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    scheduled: Mapped[int | None]
    sent_at: Mapped[int | None]
