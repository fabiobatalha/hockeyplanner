"""Manage accounts, credentials, sessions, and subscription access."""

import hashlib
import hmac
import secrets
import time
from datetime import date
from uuid import UUID

from flask_babel import gettext
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, sessionmaker

from .database import (
    AccountSession,
    DrillShare,
    DrillShareLink,
    EmailConfirmation,
    GroupInvitation,
    GroupMember,
    GroupPlanShare,
    LibraryRecord,
    MembershipExpiration,
    PasswordResetRequest,
    PlanShare,
    PlanShareLink,
    PlatformDrill,
    PlatformDrillCopy,
    PlatformDrillSubmission,
    PracticeGroup,
    RetiredUserId,
    User,
    UserAccess,
    UserEmail,
    UserLocale,
    UserMembership,
    UserPublicIdentity,
    conflict_insert,
    default_subscription_expiration,
    effective_tier,
    is_lifetime_admin,
    lock_postgres,
)
from .models import (
    AccountProfile,
    AccountTier,
    AccountUpdate,
    AdminRecovery,
    Credentials,
    Login,
    PasswordChange,
    UserProfile,
)

SESSION_AGE = 7 * 24 * 60 * 60
ROUNDS = 600_000


class UsernameTaken(Exception):
    pass


class EmailTaken(Exception):
    pass


class IncorrectPassword(Exception):
    pass


class AccountNotFound(Exception):
    pass


class AdministrationDenied(Exception):
    pass


def profile(user: User, access: UserAccess | None) -> UserProfile:
    return UserProfile(
        id=user.id,
        public_id=user.public_identity.public_id,
        username=user.username,
        role=access.role if access else "user",
        enabled=access.enabled if access else True,
    )


def account_profile(
    account: UserProfile, email: str | None, tier: str | None, expires_on: date | None
) -> AccountProfile:
    lifetime = is_lifetime_admin(account.username, account.role)
    return AccountProfile(
        **account.model_dump(),
        email=email,
        tier=effective_tier(tier, expires_on, lifetime=lifetime),
        expires_on=None if lifetime else expires_on,
        lifetime_access=lifetime,
    )


def password_hash(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ROUNDS)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


class Accounts:
    """Coordinate account lifecycle changes and session invalidation."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    def create(
        self, credentials: Credentials, *, email: str | None = None, tier: AccountTier = "free"
    ) -> int:
        salt = secrets.token_bytes(16)
        digest = password_hash(credentials.password, salt)
        with self.sessions.begin() as session:
            return self.create_user(
                session, credentials.username, salt, digest, email=email, tier=tier
            )

    @classmethod
    def create_user(
        cls,
        session: Session,
        username: str,
        salt: bytes,
        digest: bytes,
        *,
        email: str | None = None,
        tier: AccountTier = "free",
    ) -> int:
        """Create an account and its access records in the caller's transaction."""
        # Keep account IDs unique even on databases created before account deletion existed.
        lock_postgres(session.connection(), 2)
        latest_user, latest_retired = session.execute(
            select(
                select(func.max(User.id)).scalar_subquery(),
                select(func.max(RetiredUserId.id)).scalar_subquery(),
            )
        ).one()
        next_id = max(latest_user or 0, latest_retired or 0) + 1
        user = User(
            id=next_id,
            username=username,
            salt=salt,
            password_hash=digest,
            public_identity=UserPublicIdentity(),
        )
        session.add(user)
        try:
            session.flush()
        except IntegrityError as error:
            raise UsernameTaken from error
        if email:
            cls.save_email(session, user.id, email)
        first_account = session.scalar(select(User.id).where(User.id != user.id).limit(1)) is None
        tier = "full" if first_account else tier
        session.add(UserMembership(user_id=user.id, tier=tier))
        if tier == "full" and not (first_account and is_lifetime_admin(username, "poweruser")):
            session.flush()
            session.add(
                MembershipExpiration(user_id=user.id, expires_on=default_subscription_expiration())
            )
        session.add(
            UserAccess(user_id=user.id, role="poweruser" if first_account else "user", enabled=True)
        )
        if first_account:
            session.execute(
                update(LibraryRecord).where(LibraryRecord.owner_id == 0).values(owner_id=user.id)
            )
        return user.id

    def select_free_tier(self, user_id: int, *, allow_downgrade: bool = False) -> bool:
        """Select Free Access without deleting saved drills or practice plans."""
        with self.sessions.begin() as session:
            eligible_tiers = ("pending", "full") if allow_downgrade else ("pending",)
            poweruser = (
                select(UserAccess.user_id)
                .where(
                    UserAccess.user_id == user_id,
                    UserAccess.role == "poweruser",
                )
                .exists()
            )
            changed = session.execute(
                update(UserMembership)
                .where(
                    UserMembership.user_id == user_id,
                    UserMembership.tier.in_(eligible_tiers),
                    ~poweruser,
                )
                .values(tier="free")
            )
            if changed.rowcount:
                session.execute(
                    delete(MembershipExpiration).where(MembershipExpiration.user_id == user_id)
                )
                return True
            membership = session.get(UserMembership, user_id)
            return membership is None or membership.tier == "free"

    def authenticate(self, credentials: Login) -> User | None:
        """Validate credentials by username or email and reject disabled accounts."""
        with self.sessions() as session:
            query = select(User)
            if "@" in credentials.identifier:
                query = query.join(UserEmail, UserEmail.user_id == User.id).where(
                    UserEmail.lookup_key == credentials.identifier
                )
            else:
                query = query.where(func.lower(User.username) == credentials.identifier.lower())
            user = session.scalar(query)
            salt, digest = (user.salt, user.password_hash) if user else (bytes(16), bytes(32))
            matched = hmac.compare_digest(password_hash(credentials.password, salt), digest)
            access = session.get(UserAccess, user.id) if user and matched else None
            return user if matched and (access is None or access.enabled) else None

    @staticmethod
    def replace_password(
        session: Session, user: User, salt: bytes, digest: bytes, *, allow_admin: bool = False
    ) -> None:
        """Replace the password and revoke existing sessions and reset requests."""
        if user.username.casefold() == "admin" and not allow_admin:
            raise AdministrationDenied(
                gettext("Only the admin account can change its own password online.")
            )
        user.salt = salt
        user.password_hash = digest
        session.execute(delete(AccountSession).where(AccountSession.user_id == user.id))
        session.execute(delete(PasswordResetRequest).where(PasswordResetRequest.user_id == user.id))

    def change_password(self, user_id: int, changes: PasswordChange) -> str:
        """Verify the current password and issue a new session after changing it."""
        token = secrets.token_urlsafe(32)
        salt = secrets.token_bytes(16)
        digest = password_hash(changes.new_password, salt)
        with self.sessions.begin() as session:
            user = session.get(User, user_id)
            if user is None or not hmac.compare_digest(
                password_hash(changes.current_password, user.salt), user.password_hash
            ):
                raise IncorrectPassword
            self.replace_password(session, user, salt, digest, allow_admin=True)
            session.add(
                AccountSession(
                    token_hash=token_hash(token),
                    user_id=user_id,
                    expires=int(time.time()) + SESSION_AGE,
                )
            )
        return token

    @staticmethod
    def save_email(session: Session, user_id: int, address: str) -> None:
        contact = session.get(UserEmail, user_id)
        if contact is None:
            contact = UserEmail(user_id=user_id)
            session.add(contact)
        contact.address = address
        contact.lookup_key = address.casefold()
        try:
            session.flush()
        except IntegrityError as error:
            raise EmailTaken from error

    def start_session(
        self, user_id: int, previous: str | None, expected_digest: bytes | None = None
    ) -> str | None:
        """Issue a session only if the account and optional credential digest are still valid."""
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self.sessions.begin() as session:
            session.execute(delete(AccountSession).where(AccountSession.expires <= now))
            user = session.get(User, user_id)
            access = session.get(UserAccess, user_id)
            if user is None or (access and not access.enabled):
                return None
            if expected_digest is not None and not hmac.compare_digest(
                expected_digest, user.password_hash
            ):
                return None
            if previous:
                session.execute(
                    delete(AccountSession).where(AccountSession.token_hash == token_hash(previous))
                )
            session.add(
                AccountSession(
                    token_hash=token_hash(token), user_id=user_id, expires=now + SESSION_AGE
                )
            )
        return token

    def get_user(self, token: str | None) -> AccountProfile | None:
        if not token:
            return None
        with self.sessions() as session:
            row = session.execute(
                select(
                    User,
                    UserAccess,
                    UserEmail.address,
                    UserMembership.tier,
                    MembershipExpiration.expires_on,
                )
                .join(AccountSession, AccountSession.user_id == User.id)
                .outerjoin(UserAccess, UserAccess.user_id == User.id)
                .outerjoin(UserEmail, UserEmail.user_id == User.id)
                .outerjoin(UserMembership, UserMembership.user_id == User.id)
                .outerjoin(MembershipExpiration, MembershipExpiration.user_id == User.id)
                .where(
                    AccountSession.token_hash == token_hash(token),
                    AccountSession.expires > int(time.time()),
                )
            ).one_or_none()
            if row is None:
                return None
            user, access, email, tier, expires_on = row
            account = profile(user, access)
            return account_profile(account, email, tier, expires_on) if account.enabled else None

    def list_users(self) -> list[AccountProfile]:
        with self.sessions() as session:
            rows = session.execute(
                select(
                    User,
                    UserAccess,
                    UserEmail.address,
                    UserMembership.tier,
                    MembershipExpiration.expires_on,
                )
                .options(selectinload(User.public_identity))
                .outerjoin(UserAccess, UserAccess.user_id == User.id)
                .outerjoin(UserEmail, UserEmail.user_id == User.id)
                .outerjoin(UserMembership, UserMembership.user_id == User.id)
                .outerjoin(MembershipExpiration, MembershipExpiration.user_id == User.id)
                .order_by(User.username)
            )
            return [
                account_profile(profile(user, access), email, tier, expires_on)
                for user, access, email, tier, expires_on in rows
            ]

    def internal_id(self, public_id: UUID) -> int:
        """Resolve a public account UUID to the database key used by services."""
        with self.sessions() as session:
            user_id = session.scalar(
                select(UserPublicIdentity.user_id).where(UserPublicIdentity.public_id == public_id)
            )
            if user_id is None:
                raise AccountNotFound
            return user_id

    def session_locale(self, token: str | None) -> str | None:
        if not token:
            return None
        with self.sessions() as session:
            return session.scalar(
                select(UserLocale.language)
                .join(
                    AccountSession,
                    AccountSession.user_id == UserLocale.user_id,
                )
                .where(
                    AccountSession.token_hash == token_hash(token),
                    AccountSession.expires > int(time.time()),
                )
            )

    def set_locale(self, user_id: int, language: str) -> None:
        with self.sessions.begin() as session:
            session.execute(
                conflict_insert(session, UserLocale)
                .values(user_id=user_id, language=language)
                .on_conflict_do_update(index_elements=["user_id"], set_={"language": language})
            )

    @staticmethod
    def require_account_administrator(
        session: Session, actor_id: int, user_id: int, *, allow_self=False
    ) -> None:
        """Check the acting administrator's ability to manage the target account."""
        if actor_id == user_id and not allow_self:
            raise AdministrationDenied(gettext("You cannot change your own account here."))
        # Check authority inside the write transaction to make concurrent role changes safe.
        result = session.execute(
            update(UserAccess)
            .where(
                UserAccess.user_id == actor_id,
                UserAccess.role == "poweruser",
                UserAccess.enabled.is_(True),
            )
            .values(role=UserAccess.role)
        )
        if not result.rowcount:
            raise AdministrationDenied(gettext("Poweruser access is required."))

    def set_own_subscription_expiration(self, user_id: int, expires_on: date) -> None:
        with self.sessions.begin() as session:
            self.require_account_administrator(session, user_id, user_id, allow_self=True)
            user = session.get(User, user_id)
            if is_lifetime_admin(user.username, "poweruser"):
                raise AdministrationDenied(gettext("Lifetime access has no expiration date."))
            membership = session.get(UserMembership, user_id)
            if not membership or membership.tier != "full":
                raise AdministrationDenied(
                    gettext("An expiration date requires a Full Access subscription.")
                )
            session.execute(
                conflict_insert(session, MembershipExpiration)
                .values(user_id=user_id, expires_on=expires_on)
                .on_conflict_do_update(index_elements=["user_id"], set_={"expires_on": expires_on})
            )

    def update_user(self, actor_id: int, user_id: int, changes: AccountUpdate) -> AccountProfile:
        with self.sessions.begin() as session:
            self.require_account_administrator(session, actor_id, user_id)
            user = session.get(User, user_id, with_for_update=True)
            if user is None:
                raise AccountNotFound
            access = session.get(UserAccess, user_id)
            if is_lifetime_admin(user.username, access.role if access else None) and (
                not changes.enabled
                or changes.role != "poweruser"
                or changes.tier == "free"
                or changes.expires_on is not None
            ):
                raise AdministrationDenied(
                    gettext("The fallback admin must remain active with lifetime Poweruser access.")
                )
            if access is None:
                access = UserAccess(user_id=user_id)
                session.add(access)
            access.role = changes.role
            access.enabled = changes.enabled
            if not changes.enabled:
                if changes.revoke_public_links:
                    for table in (DrillShareLink, PlanShareLink):
                        session.execute(delete(table).where(table.owner_id == user_id))
                if changes.revoke_shares:
                    for table in (PlanShare, DrillShare, GroupPlanShare):
                        session.execute(delete(table).where(table.owner_id == user_id))
                for table in (PlatformDrill, PlatformDrillCopy, PlatformDrillSubmission):
                    session.execute(delete(table).where(table.owner_id == user_id))
            membership = session.get(UserMembership, user_id)
            tier = "full" if changes.role == "poweruser" else changes.tier
            if tier is not None:
                if membership is None:
                    membership = UserMembership(user_id=user_id)
                    session.add(membership)
                membership.tier = tier
            expiration = session.get(MembershipExpiration, user_id)
            expires_on = None
            if (
                membership
                and membership.tier == "full"
                and not is_lifetime_admin(user.username, access.role)
            ):
                expires_on = changes.expires_on or (
                    expiration.expires_on if expiration else default_subscription_expiration()
                )
                if expiration:
                    expiration.expires_on = expires_on
                else:
                    session.flush()
                    session.add(MembershipExpiration(user_id=user_id, expires_on=expires_on))
            elif expiration:
                session.delete(expiration)
            if not changes.enabled:
                session.execute(delete(AccountSession).where(AccountSession.user_id == user_id))
                session.execute(
                    delete(PasswordResetRequest).where(PasswordResetRequest.user_id == user_id)
                )
            email = session.get(UserEmail, user_id)
            return account_profile(
                profile(user, access),
                email.address if email else None,
                membership.tier if membership else None,
                expires_on,
            )

    def delete_user(self, actor_id: int, user_id: int) -> None:
        with self.sessions.begin() as session:
            self.require_account_administrator(session, actor_id, user_id)
            user = session.get(User, user_id)
            if user is None:
                raise AccountNotFound

            self.purge_user(session, user)

    def delete_own_account(self, user_id: int, password: str) -> None:
        with self.sessions.begin() as session:
            # Lock before checking the password so a concurrent reset cannot race deletion.
            updated = session.execute(
                update(User).where(User.id == user_id).values(username=User.username)
            )
            if not updated.rowcount:
                raise AccountNotFound
            user = session.get(User, user_id)
            if not hmac.compare_digest(password_hash(password, user.salt), user.password_hash):
                raise IncorrectPassword
            self.purge_user(session, user)

    @staticmethod
    def purge_user(session: Session, user: User) -> None:
        """Remove personal content and access records while preserving published platform drills."""
        if user.username.casefold() == "admin":
            raise AdministrationDenied(gettext("The admin account cannot be deleted."))
        user_id = user.id
        owned_groups = select(PracticeGroup.id).where(PracticeGroup.owner_id == user_id)
        for table in (GroupInvitation, GroupMember):
            session.execute(
                delete(table).where(or_(table.user_id == user_id, table.group_id.in_(owned_groups)))
            )
        session.execute(
            delete(GroupPlanShare).where(
                or_(
                    GroupPlanShare.owner_id == user_id,
                    GroupPlanShare.group_id.in_(owned_groups),
                )
            )
        )
        session.execute(delete(PracticeGroup).where(PracticeGroup.owner_id == user_id))
        for table in (PlatformDrill, PlatformDrillCopy, PlatformDrillSubmission):
            session.execute(delete(table).where(table.owner_id == user_id))
        for model in (PlanShare, DrillShare):
            session.execute(
                delete(model).where(or_(model.owner_id == user_id, model.recipient_id == user_id))
            )
        session.execute(delete(PlanShareLink).where(PlanShareLink.owner_id == user_id))
        session.execute(delete(DrillShareLink).where(DrillShareLink.owner_id == user_id))
        session.execute(delete(LibraryRecord).where(LibraryRecord.owner_id == user_id))
        session.execute(
            delete(EmailConfirmation).where(
                or_(
                    EmailConfirmation.user_id == user_id,
                    func.lower(EmailConfirmation.username) == user.username.lower(),
                )
            )
        )
        for record in (
            AccountSession,
            PasswordResetRequest,
            UserEmail,
            UserLocale,
            MembershipExpiration,
            UserMembership,
            UserAccess,
        ):
            session.execute(delete(record).where(record.user_id == user_id))
        session.add(RetiredUserId(id=user_id))
        session.delete(user)

    def reset_admin_credentials(self, changes: AdminRecovery) -> None:
        """Replace the fallback administrator's credentials for console recovery."""
        salt = secrets.token_bytes(16)
        digest = password_hash(changes.password, salt)
        with self.sessions.begin() as session:
            user = session.scalar(
                select(User).where(func.lower(User.username) == "admin").with_for_update()
            )
            if user is None:
                raise AccountNotFound
            self.save_email(session, user.id, changes.email)
            self.replace_password(session, user, salt, digest, allow_admin=True)
            session.execute(delete(EmailConfirmation).where(EmailConfirmation.user_id == user.id))

    def end_session(self, token: str | None) -> None:
        if token:
            with self.sessions.begin() as session:
                session.execute(
                    delete(AccountSession).where(AccountSession.token_hash == token_hash(token))
                )
