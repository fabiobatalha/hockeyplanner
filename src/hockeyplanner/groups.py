"""Manage group membership, invitations, and collaborative practice plans."""

import json
from uuid import uuid4

from flask_babel import gettext
from sqlalchemy import and_, delete, func, or_, select

from .database import (
    GroupInvitation,
    GroupMember,
    GroupPlanShare,
    LibraryRecord,
    PlanShareLink,
    PracticeGroup,
    User,
    UserAccess,
    UserPublicIdentity,
    conflict_insert,
)
from .drill_languages import localized_record
from .library import lock_library, visible_shared_item
from .notifications import notify
from .sharing import ShareNotFound, find_plan, lock_share_owner, resolved_plan


class Groups:
    """Enforce owner and member permissions for collaborative practice planning."""

    def __init__(self, sessions, library):
        self.sessions = sessions
        self.library = library

    @staticmethod
    def _group(session, user_id, group_id, *, edit=False, owner_only=False):
        """Load a group and verify ownership or accepted membership as required."""
        query = select(PracticeGroup).where(PracticeGroup.id == group_id)
        group = session.scalar(query.with_for_update() if edit else query)
        if group is None or (
            group.owner_id != user_id
            and (owner_only or session.get(GroupMember, (group_id, user_id)) is None)
        ):
            raise ShareNotFound(gettext("Group not found."))
        return group

    @staticmethod
    def _participating(user_id):
        return or_(
            PracticeGroup.owner_id == user_id,
            PracticeGroup.id.in_(
                select(GroupMember.group_id).where(GroupMember.user_id == user_id)
            ),
        )

    def count(self, user_id):
        with self.sessions() as session:
            return session.scalar(
                select(func.count()).select_from(PracticeGroup).where(self._participating(user_id))
            )

    def counts_by_participant(self) -> dict[int, int]:
        """Count owned and joined groups without counting pending invitations."""
        participants = (
            select(PracticeGroup.owner_id.label("user_id"), PracticeGroup.id)
            .union(select(GroupMember.user_id, GroupMember.group_id))
            .subquery()
        )
        with self.sessions() as session:
            rows = session.execute(
                select(participants.c.user_id, func.count()).group_by(participants.c.user_id)
            )
            return {user_id: count for user_id, count in rows}

    def list(self, user_id):
        with self.sessions() as session:
            rows = session.scalars(
                select(PracticeGroup)
                .where(self._participating(user_id))
                .order_by(PracticeGroup.name, PracticeGroup.id)
            )
            return [
                {"id": group.id, "name": group.name, "is_owner": group.owner_id == user_id}
                for group in rows
            ]

    def create(self, user_id, name):
        group_id = str(uuid4())
        with self.sessions.begin() as session:
            session.add(PracticeGroup(id=group_id, owner_id=user_id, name=name))
        return group_id

    def invitations(self, user_id):
        with self.sessions() as session:
            rows = session.execute(
                select(PracticeGroup.id, PracticeGroup.name, User.username)
                .join(GroupInvitation, GroupInvitation.group_id == PracticeGroup.id)
                .join(User, User.id == PracticeGroup.owner_id)
                .where(GroupInvitation.user_id == user_id)
                .order_by(PracticeGroup.name)
            )
            return [
                {"id": group_id, "name": name, "inviter": inviter}
                for group_id, name, inviter in rows
            ]

    def answer_invitation(self, user_id, group_id, accept):
        """Consume a pending invitation and create membership only on acceptance."""
        with self.sessions.begin() as session:
            group = session.get(PracticeGroup, group_id, with_for_update=True)
            invitation = session.get(GroupInvitation, (group_id, user_id)) if group else None
            if invitation is None:
                raise ShareNotFound(gettext("Invitation not found."))
            if accept:
                session.execute(
                    conflict_insert(session, GroupMember)
                    .values(
                        group_id=group_id,
                        user_id=user_id,
                    )
                    .on_conflict_do_nothing()
                )
            session.delete(invitation)

    def rename(self, user_id, group_id, name):
        with self.sessions.begin() as session:
            self._group(session, user_id, group_id, edit=True, owner_only=True).name = name

    def delete(self, user_id, group_id):
        with self.sessions.begin() as session:
            group = self._group(session, user_id, group_id, edit=True, owner_only=True)
            for table in (GroupInvitation, GroupMember, GroupPlanShare):
                session.execute(delete(table).where(table.group_id == group_id))
            session.delete(group)

    def read(self, user_id, group_id):
        with self.sessions() as session:
            group = self._group(session, user_id, group_id)
            members = session.execute(
                select(UserPublicIdentity.public_id, User.username, User.id)
                .join(UserPublicIdentity, UserPublicIdentity.user_id == User.id)
                .where(
                    or_(
                        User.id == group.owner_id,
                        User.id.in_(
                            select(GroupMember.user_id).where(GroupMember.group_id == group_id),
                        ),
                    )
                )
                .order_by(User.username)
            )
            plans = session.execute(
                select(LibraryRecord, UserPublicIdentity.public_id)
                .select_from(GroupPlanShare)
                .join(
                    LibraryRecord,
                    and_(
                        LibraryRecord.owner_id == GroupPlanShare.owner_id,
                        LibraryRecord.id == GroupPlanShare.plan_id,
                    ),
                )
                .join(UserPublicIdentity, UserPublicIdentity.user_id == GroupPlanShare.owner_id)
                .where(
                    GroupPlanShare.group_id == group_id,
                    visible_shared_item("plans"),
                    LibraryRecord.collection == "plans",
                    LibraryRecord.body.is_not(None),
                )
                .order_by(LibraryRecord.revision.desc())
            )
            pending = []
            if group.owner_id == user_id:
                rows = session.execute(
                    select(UserPublicIdentity.public_id, User.username)
                    .join(GroupInvitation, GroupInvitation.user_id == UserPublicIdentity.user_id)
                    .join(User, User.id == GroupInvitation.user_id)
                    .where(GroupInvitation.group_id == group_id)
                    .order_by(User.username)
                )
                pending = [
                    {"id": str(public_id), "username": username} for public_id, username in rows
                ]
            return {
                "id": group.id,
                "name": group.name,
                "is_owner": group.owner_id == user_id,
                "members": [
                    {
                        "id": str(public_id),
                        "username": username,
                        "is_owner": member_id == group.owner_id,
                    }
                    for public_id, username, member_id in members
                ],
                "plans": [
                    {
                        "id": record.id,
                        "owner_id": str(owner_id),
                        "name": json.loads(record.body)["name"],
                    }
                    for record, owner_id in plans
                ],
                "pending": pending,
            }

    def invite(self, user_id, group_id, username):
        with self.sessions.begin() as session:
            group = self._group(session, user_id, group_id, edit=True, owner_only=True)
            member_id = session.scalar(
                select(User.id)
                .outerjoin(UserAccess, UserAccess.user_id == User.id)
                .where(
                    func.lower(User.username) == username.lower(),
                    or_(UserAccess.enabled.is_(True), UserAccess.user_id.is_(None)),
                )
            )
            if member_id is None:
                raise ShareNotFound(gettext("No active account matches that username."))
            if (
                member_id != group.owner_id
                and session.get(GroupMember, (group_id, member_id)) is None
            ):
                inserted = session.execute(
                    conflict_insert(session, GroupInvitation)
                    .values(
                        group_id=group_id,
                        user_id=member_id,
                    )
                    .on_conflict_do_nothing()
                )
                if inserted.rowcount:
                    notify(session, member_id, "invite", "groups", group.name, context=group_id)

    def remove_member(self, user_id, group_id, member_id):
        with self.sessions.begin() as session:
            self._group(session, user_id, group_id, edit=True, owner_only=user_id != member_id)
            for table in (GroupInvitation, GroupMember):
                session.execute(
                    delete(table).where(table.group_id == group_id, table.user_id == member_id)
                )

    def share(self, user_id, group_id, plan_id):
        with self.sessions.begin() as session:
            self._group(session, user_id, group_id, edit=True)
            lock_share_owner(session, user_id)
            find_plan(session, user_id, plan_id)
            session.execute(
                conflict_insert(session, GroupPlanShare)
                .values(
                    group_id=group_id,
                    owner_id=user_id,
                    plan_id=plan_id,
                )
                .on_conflict_do_nothing()
            )

    @staticmethod
    def _shared_plan(session, group_id, owner_id, plan_id):
        if session.get(GroupPlanShare, (group_id, owner_id, plan_id)) is None:
            raise ShareNotFound(gettext("Plan not found."))
        return find_plan(session, owner_id, plan_id)

    def plan(self, user_id, group_id, owner_id, plan_id):
        with self.sessions() as session:
            self._group(session, user_id, group_id)
            record = self._shared_plan(session, group_id, owner_id, plan_id)
            link = session.get(PlanShareLink, (owner_id, plan_id))
            return {
                **localized_record(resolved_plan(session, record)),
                "revision": record.revision,
                "share_token": link.token if link else None,
            }

    def update_plan(self, user_id, group_id, owner_id, plan_id, plan):
        """Save an authorized group edit in the plan owner's library."""
        with self.sessions.begin() as session:
            self._group(session, user_id, group_id, edit=True)
            lock_library(session, owner_id)
            self._shared_plan(session, group_id, owner_id, plan_id)
            return self.library.write_locked(session, owner_id, "plans", plan_id, plan)

    def unshare(self, user_id, group_id, owner_id, plan_id):
        with self.sessions.begin() as session:
            self._group(session, user_id, group_id, edit=True)
            session.execute(
                delete(GroupPlanShare).where(
                    GroupPlanShare.group_id == group_id,
                    GroupPlanShare.owner_id == owner_id,
                    GroupPlanShare.plan_id == plan_id,
                )
            )
