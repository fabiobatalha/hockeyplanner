"""Scope moderation to public links and specifically reported shares."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from time import time
from typing import Annotated, Literal
from uuid import UUID

from flask import abort
from flask_babel import gettext
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy import func, literal, select, union_all, update

from .ai_review import active_flags, categories, current_drill, explanations
from .database import (
    ContentHold,
    ContentReport,
    DrillReview,
    DrillShare,
    DrillShareLink,
    GroupPlanShare,
    LibraryRecord,
    ManualReview,
    ModerationEvent,
    PlanShare,
    PlanShareLink,
    PublishedPlatformDrill,
    ReviewSchedule,
    User,
    UserPublicIdentity,
)
from .drill_languages import localized_drill
from .groups import Groups
from .library import visible_platform, visible_shared_item
from .notifications import notify
from .sharing import find_record, public_drill, resolved_plan
from .worker_health import iso_timestamp

Reason = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=5, max_length=1200, pattern=r"^[^\x00]*$"),
]
Kind = Literal["drills", "plans", "platform", "submission"]


class ReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")] | None = None
    owner: UUID | None = None
    plan: UUID | None = None
    drill: UUID | None = None
    group: UUID | None = None
    reason: Reason


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Kind
    owner: UUID
    item: UUID
    review: UUID | None = None
    report: UUID | None = None
    fingerprint: str | None = None
    action: Literal["inspect", "hold", "restore", "revoke", "unshare", "warn", "close", "dismiss"]
    reason: Reason
    inform: bool = True
    message: Annotated[
        str, StringConstraints(strip_whitespace=True, max_length=1200, pattern=r"^[^\x00]*$")
    ] = ""


def digest(token):
    return sha256(token.encode()).hexdigest()


def stamp(value):
    return datetime.fromtimestamp(value, UTC).strftime("%Y-%m-%d %H:%M UTC")


def identity(session, owner):
    return session.scalar(
        select(UserPublicIdentity.user_id).where(UserPublicIdentity.public_id == owner)
    )


def link_for(session, kind, owner, item, *, lock=False):
    if kind == "submission":
        return None
    if kind == "platform":
        return session.get(PublishedPlatformDrill, (owner, item), with_for_update=lock)
    model = PlanShareLink if kind == "plans" else DrillShareLink
    uid = identity(session, owner)
    return session.get(model, (uid, item), with_for_update=lock) if uid else None


def reported_share(session, report, uid):
    if report.source == "group":
        return session.get(GroupPlanShare, (report.binding, uid, report.item), with_for_update=True)
    if report.source == "direct":
        return session.get(
            DrillShare if report.kind == "drills" else PlanShare,
            (uid, report.item, int(report.binding)),
            with_for_update=True,
        )
    return None


def public_links():
    queries = []
    for kind, model, column in (
        ("plans", PlanShareLink, PlanShareLink.plan_id),
        ("drills", DrillShareLink, DrillShareLink.drill_id),
    ):
        queries.append(
            select(
                literal(kind).label("kind"),
                UserPublicIdentity.public_id.label("owner"),
                column.label("item"),
                model.token,
                LibraryRecord.body,
            )
            .select_from(model)
            .join(UserPublicIdentity, UserPublicIdentity.user_id == model.owner_id)
            .join(
                LibraryRecord,
                (LibraryRecord.owner_id == model.owner_id)
                & (LibraryRecord.id == column)
                & (LibraryRecord.collection == kind),
            )
            .where(LibraryRecord.body.is_not(None), visible_shared_item(kind))
        )
    platform = PublishedPlatformDrill
    queries.append(
        select(
            literal("platform"),
            platform.owner_public_id,
            platform.drill_id,
            platform.token,
            platform.body,
        ).where(visible_platform())
    )
    return union_all(*queries)


class Moderation:
    def __init__(self, sessions):
        self.sessions = sessions

    def report(self, data, user):
        with self.sessions.begin() as session:
            if data.token:
                if data.owner or data.plan or data.drill or data.group:
                    abort(400)
                for kind, model in (
                    ("plans", PlanShareLink),
                    ("drills", DrillShareLink),
                    ("platform", PublishedPlatformDrill),
                ):
                    link = session.scalar(select(model).where(model.token == data.token))
                    if link:
                        break
                else:
                    abort(404)
                if kind == "platform":
                    owner = link.owner_public_id
                else:
                    owner = session.get(UserPublicIdentity, link.owner_id).public_id
                item = link.plan_id if kind == "plans" else link.drill_id
                source, binding = "link", digest(data.token)
            else:
                if not user or not user.email or user.tier == "pending":
                    abort(403)
                if (
                    not data.owner
                    or bool(data.plan) == bool(data.drill)
                    or (data.drill and data.group)
                ):
                    abort(400)
                owner, item, kind = (
                    data.owner,
                    str(data.plan or data.drill),
                    "drills" if data.drill else "plans",
                )
                uid = identity(session, owner)
                if not uid or uid == user.id:
                    abort(404)
                if data.group:
                    Groups._group(session, user.id, str(data.group))
                    source, binding = "group", str(data.group)
                    share = session.get(GroupPlanShare, (binding, uid, item))
                else:
                    source, binding = "direct", str(user.id)
                    share = session.get(
                        DrillShare if data.drill else PlanShare, (uid, item, user.id)
                    )
                if not share:
                    abort(404)
            if session.get(ContentHold, (kind, owner, item)):
                abort(404)
            session.add(
                ContentReport(
                    kind=kind,
                    owner=owner,
                    item=item,
                    source=source,
                    binding=binding,
                    reason=data.reason,
                    created=int(time()),
                )
            )

    def act(self, actor, decision):
        kind, owner, item = decision.kind, decision.owner, str(decision.item)
        key = (kind, owner, item)
        action = decision.action
        legacy = action == "warn" and not {"message", "inform"}.intersection(
            decision.model_fields_set
        )
        if action == "warn" and not legacy and (not decision.inform or not decision.message):
            abort(400, gettext("Enter a message for the author."))
        with self.sessions.begin() as session:
            uid = identity(session, owner)
            if uid:
                session.get(User, uid, with_for_update=True)
            report = None
            share = None
            link = link_for(session, *key, lock=True)
            hold = session.get(ContentHold, key, with_for_update=True)
            review = None
            if decision.review:
                review = session.scalar(
                    select(DrillReview)
                    .where(DrillReview.version == decision.review)
                    .with_for_update()
                )
                if (
                    decision.report
                    or not review
                    or not review.tags
                    or review.dismissed
                    or (review.kind, review.owner, review.item) != key
                ):
                    abort(404)
                flagged = current_drill(session, review)
                if not flagged:
                    abort(409, gettext("The content status changed. Reload the page."))
            if kind == "submission" and (not review or action not in ("inspect", "dismiss")):
                abort(404)
            if decision.report:
                report = session.get(ContentReport, decision.report, with_for_update=True)
                if not report or report.closed or (report.kind, report.owner, report.item) != key:
                    abort(404)
                if report.source != "link":
                    share = reported_share(session, report, uid) if uid else None
            expected = (
                report.binding if report and report.source == "link" else decision.fingerprint
            )
            public = link and expected == digest(link.token)
            if action == "dismiss" and review:
                review.dismissed = True
            elif action == "inspect" and review:
                preview = dict(drills=[public_drill(flagged)], name=None)
            elif action == "close" and report:
                report.closed = True
            elif action == "restore" and hold:
                session.delete(hold)
            elif not public and not share:
                abort(404, gettext("This content is no longer shared."))
            elif action == "inspect":
                if kind == "platform":
                    drills = [json.loads(link.body)]
                else:
                    record = find_record(session, uid, item, kind)
                    drills = (
                        resolved_plan(session, record)["activities"]
                        if kind == "plans"
                        else [json.loads(record.body)]
                    )
                preview = dict(
                    drills=[public_drill(drill) for drill in drills],
                    name=json.loads(record.body)["name"] if kind == "plans" else None,
                )
            elif action == "hold" and not hold:
                session.add(ContentHold(kind=kind, owner=owner, item=item, created=int(time())))
            elif action == "revoke" and public:
                session.delete(link)
                if hold and kind == "platform":
                    session.delete(hold)
            elif action == "unshare" and share:
                session.delete(share)
            elif action == "warn" and uid:
                pass
            else:
                abort(409, gettext("The content status changed. Reload the page."))
            session.add(
                ModerationEvent(
                    actor=actor.public_id,
                    kind=kind,
                    owner=owner,
                    item=item,
                    action=action,
                    acknowledged=action == "warn",
                    reason=decision.reason,
                    created=int(time()),
                )
            )
            if uid and (
                action == "warn"
                or decision.inform
                and action in ("hold", "restore", "revoke", "unshare")
            ):
                event = "unpublish" if action == "revoke" and kind == "platform" else action
                source = getattr(link, "source_id", item)
                target = "plans" if kind == "plans" else "editor/" + str(source)
                message = decision.message
                if legacy:
                    message = decision.reason
                elif action == "warn":
                    event = "message"
                body = (
                    link.body
                    if kind == "platform" and link
                    else session.scalar(
                        select(LibraryRecord.body).where(
                            LibraryRecord.owner_id == uid,
                            LibraryRecord.id == source,
                            LibraryRecord.collection == kind,
                        )
                    )
                )
                context = ""
                if body:
                    record = json.loads(body)
                    context = (
                        record.get("name", "")
                        if kind == "plans"
                        else localized_drill(record).get("title", "")
                    )
                notify(session, uid, event, target, message, context=context)
        return preview if action == "inspect" else None

    def warning(self, owner):
        with self.sessions() as session:
            return session.scalar(
                select(ModerationEvent)
                .where(
                    ModerationEvent.owner == owner,
                    ModerationEvent.action == "warn",
                    ModerationEvent.acknowledged.is_(False),
                )
                .order_by(ModerationEvent.id)
                .limit(1)
            )

    def acknowledge(self, owner, event_id):
        with self.sessions.begin() as session:
            session.execute(
                update(ModerationEvent)
                .where(
                    ModerationEvent.owner == owner,
                    ModerationEvent.id == event_id,
                    ModerationEvent.action == "warn",
                )
                .values(acknowledged=True)
            )

    def submission_tags(self):
        with self.sessions() as session:
            query = select(DrillReview).where(
                DrillReview.kind == "submission",
                DrillReview.tags != "",
                DrillReview.dismissed.is_(False),
            )
            labels = categories()
            return {
                (str(row.owner), row.item): [labels[tag] for tag in row.tags.split(",")]
                for row in session.scalars(query)
                if current_drill(session, row)
            }

    def dashboard(self, tab, page):
        with self.sessions() as session:
            labels = {
                "ai": gettext("AI alerts"),
                "links": gettext("Public links"),
                "reports": gettext("Content reports"),
                "holds": gettext("Quarantine"),
                "closed": gettext("Closed reports"),
                "actions": gettext("Interventions"),
                "views": gettext("Access log"),
            }
            if tab not in labels:
                abort(404)
            queries = {
                "reports": select(ContentReport).where(ContentReport.closed.is_(False)),
                "closed": select(ContentReport).where(ContentReport.closed),
                "holds": select(ContentHold),
                "actions": select(ModerationEvent).where(ModerationEvent.action != "inspect"),
                "views": select(ModerationEvent).where(ModerationEvent.action == "inspect"),
            }
            counts = {
                name: session.scalar(select(func.count()).select_from(q.subquery()))
                for name, q in queries.items()
            }
            links = public_links()
            counts["links"] = session.scalar(select(func.count()).select_from(links.subquery()))
            flags = {}
            for review, drill in active_flags(session):
                flags.setdefault((review.kind, review.owner, review.item), []).append(
                    (review, drill)
                )
            counts["ai"] = sum(map(len, flags.values()))
            total = counts[tab]
            pages = max(1, (total + 19) // 20)
            page = max(1, min(page, pages))
            offset = (page - 1) * 20
            if tab == "ai":
                rows = []
                alerts = [entry for group in flags.values() for entry in group]
                for review, drill in alerts[offset : offset + 20]:
                    key = (review.kind, review.owner, review.item)
                    link = link_for(session, *key)
                    rows.append(
                        dict(
                            kind=review.kind,
                            owner=review.owner,
                            item=review.item,
                            review=review.version,
                            created=stamp(review.created),
                            title=localized_drill(drill)["title"],
                            tags=review.tags.split(","),
                            explanations=explanations(review),
                            fingerprint=digest(link.token) if link else None,
                        )
                    )
            elif tab == "links":
                rows = []
                for kind, owner, item, token, body in session.execute(
                    links.order_by("kind", "owner", "item").offset(offset).limit(20)
                ):
                    content = json.loads(body)
                    rows.append(
                        dict(
                            kind=kind,
                            owner=owner,
                            item=item,
                            fingerprint=digest(token),
                            title=content["name"]
                            if kind == "plans"
                            else localized_drill(content)["title"],
                        )
                    )

            else:
                model = queries[tab].column_descriptions[0]["entity"]
                entries = session.scalars(
                    queries[tab]
                    .order_by(model.created.desc(), *model.__table__.primary_key.columns)
                    .offset(offset)
                    .limit(20)
                )
                rows = []
                for row in entries:
                    data = dict(
                        kind=row.kind, owner=row.owner, item=row.item, created=stamp(row.created)
                    )
                    if tab == "holds":
                        link = link_for(session, row.kind, row.owner, row.item)
                        if link:
                            data["fingerprint"] = digest(link.token)
                    elif tab in ("reports", "closed"):
                        data.update(report=row.id, source=row.source, reason=row.reason)
                    else:
                        data.update(action=row.action, reason=row.reason, actor=row.actor)
                    rows.append(data)
            for data in rows:
                if tab == "links":
                    matching = flags.get((data["kind"], data["owner"], data["item"]), [])
                    data["explanations"] = list(
                        dict.fromkeys(
                            detail for review, _ in matching for detail in explanations(review)
                        )
                    )
                    data["tags"] = sorted(
                        {tag for review, _ in matching for tag in review.tags.split(",")}
                    )
                uid = identity(session, data["owner"])
                data["username"] = session.get(User, uid).username if uid else None
                data["held"] = (
                    session.get(ContentHold, (data["kind"], data["owner"], data["item"]))
                    is not None
                )
            settings = session.get(ReviewSchedule, 1)
            schedule_info = dict(
                queued=session.get(ManualReview, 1) is not None,
                minutes=settings.minutes if settings else 60,
                enabled=settings.enabled if settings else True,
                running=settings and settings.lease_until > time(),
                last=iso_timestamp(settings.last_run) if settings and settings.last_run else None,
                next=iso_timestamp(settings.next_run) if settings and settings.next_run else None,
                checked=settings.checked if settings else 0,
                failed=settings.failed if settings else 0,
            )
            return dict(
                schedule=schedule_info,
                categories=categories(),
                rows=rows,
                tabs=labels,
                tab=tab,
                totals=counts,
                number=page,
                pages=pages,
            )
