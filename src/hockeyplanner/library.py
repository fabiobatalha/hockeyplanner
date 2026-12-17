"""Persist personal drills, practice plans, and editorial copies."""

import json
import secrets
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID, uuid4

from flask_babel import gettext
from pydantic import ValidationError
from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .accounts import AccountNotFound, AdministrationDenied
from .database import (
    ContentHold,
    DrillShare,
    DrillShareLink,
    FreePlanLimits,
    GroupPlanShare,
    LibraryRecord,
    MembershipExpiration,
    PlanShare,
    PlanShareLink,
    PlatformDrillCopy,
    PlatformDrillSubmission,
    PublishedPlatformDrill,
    ReviewJob,
    User,
    UserAccess,
    UserMembership,
    UserPublicIdentity,
    conflict_insert,
    effective_tier,
    is_lifetime_admin,
)
from .drill_languages import copied_drill, localized_drill, localized_record
from .models import (
    Drill,
    FreePlanLimitUpdate,
    LibraryImport,
    PracticePlan,
    Station,
    overlapping_stations,
)
from .notifications import notify

MODELS = {"drills": Drill, "plans": PracticePlan}
FREE_LIMITS = {"drills": 20, "plans": 3}


def free_plan_limits(session: Session) -> dict[str, int]:
    limits = session.get(FreePlanLimits, 1)
    return {"drills": limits.drills, "plans": limits.plans} if limits else FREE_LIMITS.copy()


class PlatformDrillNotFound(Exception):
    pass


class PlanChanged(Exception):
    pass


class StationOverlap(Exception):
    pass


def visible_platform():
    return (
        ~select(ContentHold.item)
        .where(
            ContentHold.kind == "platform",
            ContentHold.owner == PublishedPlatformDrill.owner_public_id,
            ContentHold.item == PublishedPlatformDrill.drill_id,
        )
        .exists()
    )


def visible_shared_item(kind):
    return (
        ~select(ContentHold.item)
        .where(
            ContentHold.kind == kind,
            ContentHold.owner == UserPublicIdentity.public_id,
            ContentHold.item == LibraryRecord.id,
        )
        .exists()
    )


def on_hold(session, owner_id, kind, item):
    owner = session.get(UserPublicIdentity, owner_id)
    return owner and session.get(ContentHold, (kind, owner.public_id, item)) is not None


def published_platform_drills(session: Session):
    """Read published drills in the stable ordering shared by both libraries."""
    return session.scalars(
        select(PublishedPlatformDrill)
        .where(visible_platform())
        .order_by(
            PublishedPlatformDrill.source_revision.desc(),
            PublishedPlatformDrill.drill_id,
        )
    )


def platform_records(session: Session, *, include_author=False):
    result = {
        (str(record.owner_public_id), record.drill_id): {
            **json.loads(record.body),
            **({"platformAuthor": record.display_author} if include_author else {}),
        }
        for record in published_platform_drills(session)
    }
    public_drill_sources(session, list(result.values()))
    return result


def public_drill_sources(session: Session, drills: list[dict]) -> list[dict]:
    """Normalize legacy numeric owner references to public UUIDs in place."""
    legacy_sources = [
        (drill, name, source)
        for drill in drills
        for name in ("platformSource", "sharedSource")
        if isinstance(source := drill.get(name), dict) and type(source.get("ownerId")) is int
    ]
    if legacy_sources:
        owners = {source["ownerId"] for _, _, source in legacy_sources}
        identities = dict(
            session.execute(
                select(UserPublicIdentity.user_id, UserPublicIdentity.public_id).where(
                    UserPublicIdentity.user_id.in_(owners),
                )
            ).all()
        )
        for drill, name, source in legacy_sources:
            public_id = identities.get(source["ownerId"])
            drill[name] = {**source, "ownerId": str(public_id) if public_id else None}
    return drills


def with_plan_duration(drill: dict, snapshot: dict) -> dict:
    if "duration_minutes" in snapshot:
        return {**drill, "duration_minutes": snapshot["duration_minutes"]}
    return drill


def resolve_platform_drills(drills: list[dict], platforms: dict) -> list[dict]:
    """Refresh linked platform drills while preserving each plan entry's identity and duration."""
    resolved = []
    for drill in drills:
        source = drill.get("platformSource")
        current = None
        if isinstance(source, dict):
            key = (source.get("ownerId"), source.get("drillId"))
            if isinstance(key[0], str) and isinstance(key[1], str):
                current = platforms.get(key)
        if current:
            resolved.append(
                with_plan_duration({**current, "id": drill["id"], "platformSource": source}, drill)
            )
        else:
            resolved.append(drill)
    return resolved


def plan_body(plan: dict) -> str:
    updated_at = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return json.dumps({**plan, "updated_at": updated_at})


def drill_body(drill: Drill) -> str:
    """Serialize a standalone drill without attribution or plan-specific fields."""
    return drill.model_dump_json(
        exclude_unset=True,
        exclude_none=True,
        exclude={"platformSource", "sharedSource", "duration_minutes", "platformAuthor"},
    )


class CapacityExceeded(Exception):
    def __init__(self, collection: str, limit: int, used: int, requested: int) -> None:
        self.collection = collection
        self.limit = limit
        self.used = used
        self.requested = requested
        if collection == "drills":
            message = gettext("Free accounts can save up to %(limit)d drills.", limit=limit)
        else:
            message = gettext("Free accounts can save up to %(limit)d practice plans.", limit=limit)
        super().__init__(message)


def lock_library(session: Session, owner_id: int) -> None:
    # Serialize library writes for this account before checking capacity.
    """Serialize writes for an account within the caller's transaction."""
    result = session.execute(update(User).where(User.id == owner_id).values(username=User.username))
    if not result.rowcount:
        raise AccountNotFound


def check_capacity(session: Session, owner_id: int, collection: str, additions: int) -> None:
    """Reject new additions beyond the account's allowance while permitting edits."""
    if additions <= 0:
        return
    membership = session.get(UserMembership, owner_id)
    expiration = session.get(MembershipExpiration, owner_id)
    user = session.get(User, owner_id)
    access = session.get(UserAccess, owner_id)
    lifetime = user is not None and is_lifetime_admin(
        user.username, access.role if access else None
    )
    if (
        effective_tier(
            membership.tier if membership else None,
            expiration.expires_on if expiration else None,
            lifetime=lifetime,
        )
        == "full"
    ):
        return
    total = session.scalar(
        select(func.count())
        .select_from(LibraryRecord)
        .where(
            LibraryRecord.owner_id == owner_id,
            LibraryRecord.collection == collection,
            LibraryRecord.body.is_not(None),
        )
    )
    limit = free_plan_limits(session)[collection]
    if total + additions > limit:
        raise CapacityExceeded(collection, limit, total, additions)


def valid_id(value: str) -> bool:
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


class Library:
    """Manage account library records and the separate platform publication lifecycle."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def free_limits(self) -> dict[str, int]:
        with self.sessions() as session:
            return free_plan_limits(session)

    def set_free_limits(self, limits: FreePlanLimitUpdate) -> None:
        values = limits.model_dump()
        with self.sessions.begin() as session:
            session.execute(
                conflict_insert(session, FreePlanLimits)
                .values(id=1, **values)
                .on_conflict_do_update(index_elements=["id"], set_=values)
            )

    def counts(self, owner_id: int) -> dict[str, int]:
        """Read navigation totals, including the published platform catalog."""
        with self.sessions() as session:
            rows = session.execute(
                select(LibraryRecord.collection, func.count())
                .where(
                    LibraryRecord.owner_id == owner_id,
                    LibraryRecord.body.is_not(None),
                )
                .group_by(LibraryRecord.collection)
            )
            counts = {collection: count for collection, count in rows}
            counts["platform_drills"] = session.scalar(
                select(func.count()).select_from(PublishedPlatformDrill).where(visible_platform())
            )
            return counts

    def counts_by_owner(self) -> dict[int, dict[str, int]]:
        """Count personal records in bulk for the administrator's user list."""
        with self.sessions() as session:
            rows = session.execute(
                select(LibraryRecord.owner_id, LibraryRecord.collection, func.count())
                .where(LibraryRecord.body.is_not(None))
                .group_by(LibraryRecord.owner_id, LibraryRecord.collection)
            )
            counts = {}
            for owner_id, collection, count in rows:
                counts.setdefault(owner_id, {})[collection] = count
            return counts

    def get(self, owner_id: int, collection: str, record_id: str) -> dict | None:
        with self.sessions() as session:
            body = session.scalar(
                select(LibraryRecord.body).where(
                    LibraryRecord.owner_id == owner_id,
                    LibraryRecord.collection == collection,
                    LibraryRecord.id == record_id,
                )
            )
            if body is None:
                return None
            item = json.loads(body)
            public_drill_sources(session, item["activities"] if collection == "plans" else [item])
            return localized_record(item)

    def read(self, owner_id: int) -> dict:
        """Build a library response with normalized references and resolved plan drills."""
        result = {collection: [] for collection in MODELS}
        with self.sessions() as session:
            records = session.scalars(
                select(LibraryRecord)
                .where(LibraryRecord.owner_id == owner_id, LibraryRecord.body.is_not(None))
                .order_by(LibraryRecord.revision.desc())
            )
            platforms = platform_records(session, include_author=True)
            result["platform_drills"] = [
                {
                    **localized_drill(drill),
                    "platformSource": {"ownerId": platform_owner, "drillId": drill_id},
                }
                for (platform_owner, drill_id), drill in platforms.items()
            ]
            for drill in platforms.values():
                drill.pop("platformAuthor", None)
            for record in records:
                item = json.loads(record.body)
                if record.collection == "plans":
                    item["revision"] = record.revision
                    item["activities"] = resolve_platform_drills(
                        public_drill_sources(session, item["activities"]), platforms
                    )
                else:
                    public_drill_sources(session, [item])
                result[record.collection].append(localized_record(item))
        return result

    @staticmethod
    def _platform_copy_for_source(session, owner_id, drill_id):
        return session.scalar(
            select(PlatformDrillCopy).where(
                PlatformDrillCopy.owner_id == owner_id,
                PlatformDrillCopy.source_id == drill_id,
            )
        )

    @staticmethod
    def _published_for_source(session, owner_id, drill_id):
        return session.scalar(
            select(PublishedPlatformDrill)
            .join(
                UserPublicIdentity,
                UserPublicIdentity.public_id == PublishedPlatformDrill.owner_public_id,
            )
            .where(
                UserPublicIdentity.user_id == owner_id, PublishedPlatformDrill.source_id == drill_id
            )
        )

    def platform_status(self, owner_id: int, drill_id: str) -> str:
        """Return the editorial status associated with a personal drill."""
        with self.sessions() as session:
            if self._published_for_source(session, owner_id, drill_id):
                return "published"
            return "pending" if self._platform_copy_for_source(session, owner_id, drill_id) else ""

    def submit_platform_drill(self, owner_id: int, drill_id: str) -> str:
        """Create a review copy once and return its current editorial status."""
        with self.sessions.begin() as session:
            lock_library(session, owner_id)
            access = session.get(UserAccess, owner_id)
            if access is not None and not access.enabled:
                raise AccountNotFound
            record = self._drill_record(session, owner_id, drill_id)
            if record is None or on_hold(session, owner_id, "drills", drill_id):
                raise PlatformDrillNotFound
            if self._published_for_source(session, owner_id, drill_id):
                return "published"
            copy = self._platform_copy_for_source(session, owner_id, drill_id)
            if copy is None:
                copy_id = str(uuid4())
                author = session.get(User, owner_id).username
                body = json.dumps({**json.loads(record.body), "id": copy_id})
                session.add(
                    PlatformDrillCopy(
                        owner_id=owner_id,
                        drill_id=copy_id,
                        source_id=drill_id,
                        author=author,
                        source_revision=record.revision,
                        revision=1,
                        body=body,
                    )
                )
                session.add(PlatformDrillSubmission(owner_id=owner_id, drill_id=copy_id))
                session.add(
                    ReviewJob(
                        kind="submission",
                        owner=session.get(UserPublicIdentity, owner_id).public_id,
                        item=copy_id,
                        drill=copy_id,
                        automatic=True,
                    )
                )
            return "pending"

    @staticmethod
    def _submission_payload(copy, public_id):
        return {
            "username": copy.author,
            "ownerId": str(public_id),
            "revision": copy.revision,
            "drill": localized_drill(json.loads(copy.body)),
        }

    def platform_submissions(self) -> list[dict]:
        with self.sessions() as session:
            rows = session.execute(
                select(PlatformDrillCopy, UserPublicIdentity.public_id)
                .join(
                    PlatformDrillSubmission,
                    and_(
                        PlatformDrillSubmission.owner_id == PlatformDrillCopy.owner_id,
                        PlatformDrillSubmission.drill_id == PlatformDrillCopy.drill_id,
                    ),
                )
                .join(UserPublicIdentity, UserPublicIdentity.user_id == PlatformDrillCopy.owner_id)
                .order_by(PlatformDrillCopy.source_revision, PlatformDrillCopy.drill_id)
            )
            return [self._submission_payload(copy, public_id) for copy, public_id in rows]

    def platform_submission(self, owner_id, drill_id, public_id):
        with self.sessions() as session:
            copy = self._pending_copy(session, owner_id, drill_id)
            return self._submission_payload(copy, public_id)

    @staticmethod
    def _pending_copy(session, owner_id, drill_id, revision=None):
        key = (owner_id, drill_id)
        copy = session.get(PlatformDrillCopy, key)
        if copy is None or session.get(PlatformDrillSubmission, key) is None:
            raise PlatformDrillNotFound
        if revision is not None and revision != copy.revision:
            raise PlanChanged(
                gettext(
                    "The drill changed during review. Reload the page to review the latest version."
                )
            )
        return copy

    def update_platform_submission(self, owner_id, drill_id, revision, drill: Drill):
        """Save the editorial copy only if the submitted revision is current."""
        with self.sessions.begin() as session:
            lock_library(session, owner_id)
            copy = self._pending_copy(session, owner_id, drill_id, revision)
            if str(drill.id) != drill_id:
                raise ValueError("The record ID must match the requested ID.")
            if overlapping_stations(drill.items):
                raise StationOverlap(gettext("Practice stations cannot overlap."))
            copy.body = drill_body(drill)
            copy.revision += 1
            return copy.revision

    def review_platform_submission(
        self, owner_id: int, drill_id: str, revision: int, approve: bool
    ) -> None:
        """Move an approved copy into the platform catalog or discard a declined copy."""
        with self.sessions.begin() as session:
            lock_library(session, owner_id)
            copy = self._pending_copy(session, owner_id, drill_id, revision)
            self.finish_submission(session, copy, approve)

    @staticmethod
    def finish_submission(session, copy, approve):
        owner_id, drill_id = copy.owner_id, copy.drill_id
        identity = session.get(UserPublicIdentity, owner_id)
        session.execute(
            delete(ReviewJob).where(
                ReviewJob.kind == "submission",
                ReviewJob.owner == identity.public_id,
                ReviewJob.item == drill_id,
            )
        )
        if approve:
            session.add(
                PublishedPlatformDrill(
                    owner_public_id=identity.public_id,
                    drill_id=drill_id,
                    source_id=copy.source_id,
                    author=copy.author,
                    source_revision=copy.source_revision,
                    body=copy.body,
                    token=secrets.token_urlsafe(32),
                )
            )
        notify(
            session,
            owner_id,
            "approved" if approve else "declined",
            "editor/" + str(copy.source_id),
            localized_drill(json.loads(copy.body)).get("title", ""),
        )
        session.delete(copy)
        session.delete(session.get(PlatformDrillSubmission, (owner_id, drill_id)))

    @staticmethod
    def _drill_record(session: Session, owner_id: int, drill_id: str) -> LibraryRecord | None:
        return session.scalar(
            select(LibraryRecord).where(
                LibraryRecord.owner_id == owner_id,
                LibraryRecord.id == drill_id,
                LibraryRecord.collection == "drills",
                LibraryRecord.body.is_not(None),
            )
        )

    def published_drill(self, owner_id: UUID, drill_id: str) -> dict:
        with self.sessions() as session:
            record = session.get(PublishedPlatformDrill, (owner_id, drill_id))
            if record is None:
                raise PlatformDrillNotFound
            return {
                "ownerId": str(owner_id),
                "username": record.author,
                "revision": sha256(record.body.encode()).hexdigest(),
                "drill": localized_drill(json.loads(record.body)),
            }

    def update_published_drill(
        self, owner_id: UUID, drill_id: str, revision: str, drill: Drill
    ) -> str:
        """Update only the published body, retaining attribution, source and share token."""
        if str(drill.id) != drill_id:
            raise ValueError("The record ID must match the requested ID.")
        if overlapping_stations(drill.items):
            raise StationOverlap(gettext("Practice stations cannot overlap."))
        with self.sessions.begin() as session:
            record = session.get(PublishedPlatformDrill, (owner_id, drill_id), with_for_update=True)
            if record is None:
                raise PlatformDrillNotFound
            if sha256(record.body.encode()).hexdigest() != revision:
                raise PlanChanged(gettext("The published drill changed. Reload it before saving."))
            record.body = drill_body(drill)
            return sha256(record.body.encode()).hexdigest()

    def platform_link(self, owner_id: UUID, drill_id: str) -> str:
        with self.sessions() as session:
            record = session.get(PublishedPlatformDrill, (owner_id, drill_id))
            if record is None or session.get(ContentHold, ("platform", owner_id, drill_id)):
                raise PlatformDrillNotFound
            return record.token

    def remove_published_platform_drill(self, owner_id: UUID, drill_id: str) -> None:
        """Remove a publication and invalidate its public share token."""
        with self.sessions.begin() as session:
            result = session.execute(
                delete(PublishedPlatformDrill).where(
                    PublishedPlatformDrill.owner_public_id == owner_id,
                    PublishedPlatformDrill.drill_id == drill_id,
                )
            )
            if not result.rowcount:
                raise PlatformDrillNotFound

    def copy_platform_drill(self, user_id: int, owner_id: UUID, drill_id: str, copy_id: str) -> str:
        """Save an independently editable personal copy of a published drill."""
        with self.sessions.begin() as session:
            lock_library(session, user_id)
            source = session.get(PublishedPlatformDrill, (owner_id, drill_id))
            if source is None or session.get(ContentHold, ("platform", owner_id, drill_id)):
                raise PlatformDrillNotFound
            existing = session.scalar(
                select(LibraryRecord).where(
                    LibraryRecord.owner_id == user_id,
                    LibraryRecord.collection == "drills",
                    LibraryRecord.id == copy_id,
                )
            )
            if existing is not None:
                if existing.body is not None and copy_id != drill_id:
                    return copy_id
                raise ValueError("Use a new drill ID for the copy.")
            if copy_id == drill_id:
                raise ValueError("Use a new drill ID for the copy.")
            check_capacity(session, user_id, "drills", 1)
            drill = json.loads(source.body)
            drill.pop("platformSource", None)
            drill = copied_drill(drill, copy_id)
            session.add(
                LibraryRecord(
                    owner_id=user_id, collection="drills", id=copy_id, body=json.dumps(drill)
                )
            )
            return copy_id

    def write(
        self, owner_id: int, collection: str, record_id: str, payload: Drill | PracticePlan | None
    ) -> str | None:
        with self.sessions.begin() as session:
            lock_library(session, owner_id)
            return self.write_locked(session, owner_id, collection, record_id, payload)

    def write_locked(
        self,
        session: Session,
        owner_id: int,
        collection: str,
        record_id: str,
        payload: Drill | PracticePlan | None,
    ) -> str | None:
        """Write under the caller's library lock and return the serialized record."""
        body = None
        if payload is not None and str(payload.id) != record_id:
            raise ValueError("The record ID must match the requested ID.")
        existing_drill = (
            self._drill_record(session, owner_id, record_id) if collection == "drills" else None
        )
        if collection == "drills" and existing_drill is None:
            published = session.scalar(
                select(PublishedPlatformDrill.drill_id)
                .where(
                    PublishedPlatformDrill.drill_id == record_id,
                )
                .limit(1)
            )
            if published is not None:
                raise AdministrationDenied(gettext("Copy the platform drill before editing it."))
        if payload is not None:
            active = session.scalar(
                select(LibraryRecord.revision).where(
                    LibraryRecord.owner_id == owner_id,
                    LibraryRecord.collection == collection,
                    LibraryRecord.id == record_id,
                    LibraryRecord.body.is_not(None),
                )
            )
            check_capacity(session, owner_id, collection, int(active is None))
            if isinstance(payload, PracticePlan):
                if payload.revision is not None and payload.revision != active:
                    raise PlanChanged(
                        gettext(
                            "This plan changed while you were editing. Reopen it and try again."
                        )
                    )
                plan = payload.model_dump(
                    mode="json", exclude_unset=True, exclude_none=True, exclude={"revision"}
                )
                public_drill_sources(session, plan["activities"])
                if any(drill.get("platformSource") for drill in plan["activities"]):
                    plan["activities"] = resolve_platform_drills(
                        plan["activities"], platform_records(session)
                    )
                body = plan_body(plan)
            else:
                if overlapping_stations(payload.items):
                    previous = (
                        [
                            item
                            for item in json.loads(existing_drill.body)["items"]
                            if item.get("type") == "station"
                        ]
                        if existing_drill
                        else []
                    )
                    proposed = [
                        item.model_dump(exclude_none=True)
                        for item in payload.items
                        if isinstance(item, Station)
                    ]
                    if previous != proposed:
                        raise StationOverlap(gettext("Practice stations cannot overlap."))
                body = drill_body(payload)
        # A new revision controls display order. Keep a null revision for deletions.
        session.execute(
            delete(LibraryRecord).where(
                LibraryRecord.owner_id == owner_id,
                LibraryRecord.collection == collection,
                LibraryRecord.id == record_id,
            )
        )
        record = LibraryRecord(owner_id=owner_id, collection=collection, id=record_id, body=body)
        session.add(record)
        if collection == "plans" and payload is None:
            for relation in (PlanShare, PlanShareLink, GroupPlanShare):
                session.execute(
                    delete(relation).where(
                        relation.owner_id == owner_id, relation.plan_id == record_id
                    )
                )
        if collection == "drills" and payload is None:
            session.execute(
                delete(DrillShare).where(
                    DrillShare.owner_id == owner_id, DrillShare.drill_id == record_id
                )
            )
            session.execute(
                delete(DrillShareLink).where(
                    DrillShareLink.owner_id == owner_id,
                    DrillShareLink.drill_id == record_id,
                )
            )
        if collection == "plans" and body is not None:
            session.flush()
            return json.dumps({**localized_record(json.loads(body)), "revision": record.revision})
        return body

    def import_legacy(self, owner_id: int, data: LibraryImport) -> None:
        """Import former browser records without replacing existing library entries."""
        with self.sessions.begin() as session:
            lock_library(session, owner_id)
            for collection, model in MODELS.items():
                rows = []
                for candidate in reversed(getattr(data, collection)):
                    try:
                        payload = model.model_validate(candidate)
                    except ValidationError:
                        continue
                    rows.append(
                        {
                            "owner_id": owner_id,
                            "collection": collection,
                            "id": str(payload.id),
                            "body": drill_body(payload)
                            if isinstance(payload, Drill)
                            else payload.model_dump_json(exclude_unset=True, exclude_none=True),
                        }
                    )
                if rows:
                    existing = set(
                        session.scalars(
                            select(LibraryRecord.id).where(
                                LibraryRecord.owner_id == owner_id,
                                LibraryRecord.collection == collection,
                            )
                        )
                    )
                    check_capacity(
                        session, owner_id, collection, len({row["id"] for row in rows} - existing)
                    )
                    statement = conflict_insert(session, LibraryRecord).on_conflict_do_nothing(
                        index_elements=["owner_id", "collection", "id"],
                    )
                    session.execute(statement, rows)
