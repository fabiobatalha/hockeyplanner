"""Manage read-only shares, public links, and independent copies of practice plans."""

import json
import secrets
from uuid import uuid4

from flask_babel import gettext
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from .database import (
    DrillShare,
    DrillShareLink,
    LibraryRecord,
    MembershipExpiration,
    PlanShare,
    PlanShareLink,
    PublishedPlatformDrill,
    User,
    UserAccess,
    UserMembership,
    UserPublicIdentity,
    conflict_insert,
    effective_tier,
    is_lifetime_admin,
)
from .drill_languages import copied_drill, localized_drill, localized_record
from .library import (
    check_capacity,
    lock_library,
    on_hold,
    plan_body,
    platform_records,
    public_drill_sources,
    published_platform_drills,
    resolve_platform_drills,
    visible_platform,
    visible_shared_item,
    with_plan_duration,
)
from .notifications import notify


class ShareNotFound(Exception):
    pass


def lock_share_owner(session: Session, owner_id: int) -> None:
    """Serialize new shares with suspension, including requests already in progress."""
    lock_library(session, owner_id)
    access = session.get(UserAccess, owner_id)
    if access is not None and not access.enabled:
        raise ShareNotFound(gettext("No active account matches that username."))


def find_record(session: Session, owner_id: int, record_id: str, collection: str) -> LibraryRecord:
    record = session.scalar(
        select(LibraryRecord).where(
            LibraryRecord.owner_id == owner_id,
            LibraryRecord.id == record_id,
            LibraryRecord.collection == collection,
            LibraryRecord.body.is_not(None),
        )
    )
    if record is None:
        raise ShareNotFound(
            gettext("Plan not found.") if collection == "plans" else gettext("Drill not found.")
        )
    return record


def find_plan(session: Session, owner_id: int, plan_id: str) -> LibraryRecord:
    if on_hold(session, owner_id, "plans", plan_id):
        raise ShareNotFound(gettext("Plan not found."))
    return find_record(session, owner_id, plan_id, "plans")


def public_drill(drill: dict) -> dict:
    """Select the drill fields exposed in public previews and exports."""
    fields = (
        "id",
        "original_language",
        "translations",
        "title",
        "description",
        "layout",
        "items",
        "duration_minutes",
        "min_level",
        "max_level",
    )
    drill = localized_drill(drill)
    return {key: drill[key] for key in fields if key in drill}


def public_owner(session: Session, owner_id: int) -> dict:
    owner = session.get(User, owner_id)
    membership = session.get(UserMembership, owner_id)
    expiration = session.get(MembershipExpiration, owner_id)
    access = session.get(UserAccess, owner_id)
    lifetime = is_lifetime_admin(owner.username, access.role if access else None)
    tier = effective_tier(
        membership.tier if membership else None,
        expiration.expires_on if expiration else None,
        lifetime=lifetime,
    )
    return {"owner": owner.username, "owner_free": tier == "free"}


def find_link(session: Session, token: str, *, claim=False) -> PlanShareLink:
    query = select(PlanShareLink).where(PlanShareLink.token == token)
    link = session.scalar(query.with_for_update() if claim else query)
    if link is None or on_hold(session, link.owner_id, "plans", link.plan_id):
        raise ShareNotFound(gettext("This share link is no longer available."))
    return link


def resolved_plan(session: Session, record: LibraryRecord) -> dict:
    """Hydrate plan drills from their current sources while retaining saved snapshots as needed."""
    plan = json.loads(record.body)
    saved = plan["activities"]
    current = session.scalars(
        select(LibraryRecord).where(
            LibraryRecord.owner_id == record.owner_id,
            LibraryRecord.collection == "drills",
            LibraryRecord.id.in_({drill["id"] for drill in saved}),
            LibraryRecord.body.is_not(None),
        )
    )
    replacements = {drill.id: json.loads(drill.body) for drill in current}
    activities = [
        drill
        if drill.get("platformSource")
        else with_plan_duration(replacements.get(drill["id"], drill), drill)
        for drill in saved
    ]
    public_drill_sources(session, activities)
    if any(drill.get("platformSource") for drill in activities):
        activities = resolve_platform_drills(activities, platform_records(session))
    plan["activities"] = activities
    return plan


def direct_share(kind):
    if kind == "drills":
        return DrillShare, DrillShare.drill_id
    return PlanShare, PlanShare.plan_id


def require_shareable(session, owner_id, item, kind):
    if kind == "plans":
        return find_plan(session, owner_id, item)
    if on_hold(session, owner_id, kind, item):
        raise ShareNotFound(gettext("Drill not found."))
    return find_record(session, owner_id, item, kind)


class Sharing:
    """Manage direct shares and token-based public access to drills and plans."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def recipients(self, owner_id: int, item: str, *, kind="plans") -> list[dict]:
        model, column = direct_share(kind)
        with self.sessions() as session:
            require_shareable(session, owner_id, item, kind)
            rows = session.execute(
                select(UserPublicIdentity.public_id, User.username)
                .select_from(model)
                .join(User, User.id == model.recipient_id)
                .join(UserPublicIdentity, UserPublicIdentity.user_id == model.recipient_id)
                .where(model.owner_id == owner_id, column == item)
                .order_by(User.username)
            )
            return [{"id": str(row.public_id), "username": row.username} for row in rows]

    def share(self, owner_id: int, item: str, username: str, *, kind="plans") -> None:
        model, column = direct_share(kind)
        with self.sessions.begin() as session:
            lock_share_owner(session, owner_id)
            require_shareable(session, owner_id, item, kind)
            recipient_id = session.scalar(
                select(User.id)
                .outerjoin(UserAccess, UserAccess.user_id == User.id)
                .where(
                    func.lower(User.username) == username.lower(),
                    or_(UserAccess.enabled.is_(True), UserAccess.user_id.is_(None)),
                )
            )
            if recipient_id is None:
                raise ShareNotFound(gettext("No active account matches that username."))
            if recipient_id == owner_id:
                raise ValueError(
                    gettext("You already own this drill.")
                    if kind == "drills"
                    else "You already own this plan."
                )
            inserted = session.execute(
                conflict_insert(session, model)
                .values(
                    owner_id=owner_id,
                    **{column.key: item},
                    recipient_id=recipient_id,
                )
                .on_conflict_do_nothing()
            )
            if inserted.rowcount:
                notify(session, recipient_id, kind, kind, session.get(User, owner_id).username)

    def revoke(self, owner_id: int, item: str, recipient_id: int, *, kind="plans") -> None:
        model, column = direct_share(kind)
        with self.sessions.begin() as session:
            session.execute(
                delete(model).where(
                    model.owner_id == owner_id,
                    column == item,
                    model.recipient_id == recipient_id,
                )
            )

    def get_link(self, owner_id: int, plan_id: str) -> str | None:
        with self.sessions() as session:
            find_plan(session, owner_id, plan_id)
            link = session.get(PlanShareLink, (owner_id, plan_id))
            return link.token if link else None

    def create_link(self, owner_id: int, plan_id: str) -> str:
        """Return the plan's existing public token or create one."""
        with self.sessions.begin() as session:
            lock_share_owner(session, owner_id)
            find_plan(session, owner_id, plan_id)
            session.execute(
                conflict_insert(session, PlanShareLink)
                .values(
                    owner_id=owner_id,
                    plan_id=plan_id,
                    token=secrets.token_urlsafe(32),
                )
                .on_conflict_do_nothing(index_elements=["owner_id", "plan_id"])
            )
            return session.get(PlanShareLink, (owner_id, plan_id)).token

    def disable_link(self, owner_id: int, plan_id: str) -> None:
        with self.sessions.begin() as session:
            session.execute(
                delete(PlanShareLink).where(
                    PlanShareLink.owner_id == owner_id,
                    PlanShareLink.plan_id == plan_id,
                )
            )

    def received_link(self, recipient_id: int, owner_id: int, plan_id: str) -> str | None:
        with self.sessions() as session:
            if session.get(PlanShare, (owner_id, plan_id, recipient_id)) is None:
                raise ShareNotFound(gettext("Shared plan not found."))
            find_plan(session, owner_id, plan_id)
            link = session.get(PlanShareLink, (owner_id, plan_id))
            return link.token if link else None

    def get_drill_link(self, owner_id: int, drill_id: str) -> str | None:
        with self.sessions() as session:
            if on_hold(session, owner_id, "drills", drill_id):
                raise ShareNotFound(gettext("Drill not found."))
            find_record(session, owner_id, drill_id, "drills")
            link = session.get(DrillShareLink, (owner_id, drill_id))
            return link.token if link else None

    def create_drill_link(self, owner_id: int, drill_id: str) -> str:
        with self.sessions.begin() as session:
            lock_share_owner(session, owner_id)
            if on_hold(session, owner_id, "drills", drill_id):
                raise ShareNotFound(gettext("Drill not found."))
            find_record(session, owner_id, drill_id, "drills")
            session.execute(
                conflict_insert(session, DrillShareLink)
                .values(
                    owner_id=owner_id,
                    drill_id=drill_id,
                    token=secrets.token_urlsafe(32),
                )
                .on_conflict_do_nothing(index_elements=["owner_id", "drill_id"])
            )
            return session.get(DrillShareLink, (owner_id, drill_id)).token

    def disable_drill_link(self, owner_id: int, drill_id: str) -> None:
        with self.sessions.begin() as session:
            session.execute(
                delete(DrillShareLink).where(
                    DrillShareLink.owner_id == owner_id,
                    DrillShareLink.drill_id == drill_id,
                )
            )

    def public_platform_drills(self) -> list[dict]:
        with self.sessions() as session:
            return [
                {
                    "token": row.token,
                    "drill": public_drill(json.loads(row.body)),
                    "author": row.display_author,
                    "ownerId": str(row.owner_public_id),
                }
                for row in published_platform_drills(session)
            ]

    def preview_link(
        self, token: str, drill_id: str | None = None, *, include_plan: bool = False
    ) -> dict:
        """Resolve a guest preview and the starting drill for a presentation."""
        with self.sessions() as session:
            if drill_id is not None:
                standalone = session.scalar(
                    select(DrillShareLink).where(
                        DrillShareLink.token == token,
                        DrillShareLink.drill_id == drill_id,
                    )
                )
                if standalone and not on_hold(session, standalone.owner_id, "drills", drill_id):
                    drill = public_drill(
                        json.loads(
                            find_record(session, standalone.owner_id, drill_id, "drills").body
                        )
                    )
                    return {
                        **public_owner(session, standalone.owner_id),
                        "standalone": True,
                        "platform": False,
                        "plan": {"name": drill["title"], "activities": [drill]},
                    }
                published = session.scalar(
                    select(PublishedPlatformDrill).where(
                        visible_platform(),
                        PublishedPlatformDrill.token == token,
                        PublishedPlatformDrill.drill_id == drill_id,
                    )
                )
                if published:
                    drill = public_drill(json.loads(published.body))
                    return {
                        "owner": "Hockey Planner",
                        "author": published.display_author,
                        "owner_free": False,
                        "standalone": True,
                        "platform": True,
                        "platformSource": {
                            "ownerId": str(published.owner_public_id),
                            "drillId": published.drill_id,
                        },
                        "plan": {"name": drill["title"], "activities": [drill]},
                    }
            link = find_link(session, token)
            record = find_plan(session, link.owner_id, link.plan_id)
            plan = resolved_plan(session, record)
            activities = [public_drill(drill) for drill in plan["activities"]]
            start_index = 0
            if drill_id is not None:
                match = next(
                    (index for index, drill in enumerate(activities) if drill["id"] == drill_id),
                    None,
                )
                if match is None:
                    raise ShareNotFound(gettext("This drill is no longer in the shared plan."))
                if include_plan:
                    start_index = match
                else:
                    activities = [activities[match]]
            return {
                **public_owner(session, link.owner_id),
                "start_index": start_index,
                "plan": {"name": plan["name"], "activities": activities},
            }

    def claim_link(self, recipient_id: int, token: str) -> None:
        """Add the linked plan to the recipient's read-only shared plans."""
        with self.sessions.begin() as session:
            lock_library(session, recipient_id)
            link = find_link(session, token, claim=True)
            find_plan(session, link.owner_id, link.plan_id)
            if recipient_id != link.owner_id:
                session.execute(
                    conflict_insert(session, PlanShare)
                    .values(
                        owner_id=link.owner_id,
                        plan_id=link.plan_id,
                        recipient_id=recipient_id,
                    )
                    .on_conflict_do_nothing()
                )

    def incoming(self, recipient_id: int, *, kind="plans") -> list[dict]:
        model, column = direct_share(kind)
        with self.sessions() as session:
            matches = session.execute(
                select(LibraryRecord, User.username, UserPublicIdentity.public_id)
                .join(
                    model,
                    and_(
                        model.owner_id == LibraryRecord.owner_id,
                        column == LibraryRecord.id,
                    ),
                )
                .join(User, User.id == model.owner_id)
                .join(UserPublicIdentity, UserPublicIdentity.user_id == model.owner_id)
                .where(
                    model.recipient_id == recipient_id,
                    visible_shared_item(kind),
                    LibraryRecord.collection == kind,
                    LibraryRecord.body.is_not(None),
                )
                .order_by(LibraryRecord.revision.desc())
            )
            return [
                {
                    "owner_id": str(public_id),
                    "owner": username,
                    **(
                        {"drill": public_drill(json.loads(record.body))}
                        if kind == "drills"
                        else {"plan": localized_record(resolved_plan(session, record))}
                    ),
                }
                for record, username, public_id in matches
            ]

    def copy(self, recipient_id: int, owner_id: int, plan_id: str, copy_id: str) -> str:
        """Copy a plan and its personal drills into the recipient's library."""
        if copy_id == plan_id:
            raise ValueError("A copy requires a new plan ID.")
        with self.sessions.begin() as session:
            lock_library(session, recipient_id)
            share = session.get(PlanShare, (owner_id, plan_id, recipient_id))
            if share is None:
                raise ShareNotFound(gettext("Shared plan not found."))
            original = find_plan(session, owner_id, plan_id)
            existing = session.scalar(
                select(LibraryRecord.revision).where(
                    LibraryRecord.owner_id == recipient_id,
                    LibraryRecord.collection == "plans",
                    LibraryRecord.id == copy_id,
                )
            )
            if existing is not None:
                return copy_id

            plan = resolved_plan(session, original)
            check_capacity(session, recipient_id, "plans", 1)
            check_capacity(
                session,
                recipient_id,
                "drills",
                len(
                    {drill["id"] for drill in plan["activities"] if not drill.get("platformSource")}
                ),
            )
            copied = {}
            activities = []
            for drill in plan["activities"]:
                if drill.get("platformSource"):
                    activities.append(drill)
                    continue
                source_id = drill["id"]
                if source_id not in copied:
                    new_drill = copied_drill(drill, str(uuid4()))
                    new_drill.pop("sharedSource", None)
                    new_drill.pop("duration_minutes", None)
                    copied[source_id] = new_drill
                    session.add(
                        LibraryRecord(
                            owner_id=recipient_id,
                            collection="drills",
                            id=new_drill["id"],
                            body=json.dumps(new_drill),
                        )
                    )
                activities.append(with_plan_duration(copied[source_id], drill))
            plan = {**plan, "id": copy_id, "activities": activities}
            session.add(
                LibraryRecord(
                    owner_id=recipient_id, collection="plans", id=copy_id, body=plan_body(plan)
                )
            )
            return copy_id
