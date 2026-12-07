"""Manage promotional codes and apply time-limited Full Access upgrades."""

from datetime import timedelta
from secrets import token_hex

from flask_babel import gettext
from sqlalchemy import func, select, update

from .accounts import AccountNotFound
from .database import (
    DeletedPromotionCode,
    MembershipExpiration,
    PromotionCode,
    PromotionRedemption,
    User,
    UserAccess,
    UserMembership,
    conflict_insert,
    effective_tier,
    is_lifetime_admin,
    subscription_today,
)
from .library import lock_library


class PromotionUnavailable(Exception):
    pass


class Promotions:
    """Validate promotional eligibility and track usage by unique account."""

    def __init__(self, sessions):
        self.sessions = sessions

    @staticmethod
    def _uses():
        return (
            select(func.count())
            .select_from(PromotionRedemption)
            .where(PromotionRedemption.code == PromotionCode.code)
            .scalar_subquery()
        )

    def list(self):
        with self.sessions() as session:
            codes = (
                select(PromotionCode, self._uses())
                .where(
                    PromotionCode.redeem_until >= subscription_today(),
                    PromotionCode.code.not_in(select(DeletedPromotionCode.code)),
                )
                .order_by(PromotionCode.code)
            )
            return [
                {
                    "code": promo.code,
                    "redeem_until": promo.redeem_until.isoformat(),
                    "duration_days": promo.duration_days,
                    "max_uses": promo.max_uses,
                    "enabled": promo.enabled,
                    "uses": uses,
                    "active": promo.enabled and (promo.max_uses is None or uses < promo.max_uses),
                }
                for promo, uses in session.execute(codes)
            ]

    def create(self, settings):
        values = settings.model_dump(exclude={"code"})
        with self.sessions.begin() as session:
            while True:
                code = settings.code or "HP-" + token_hex(8).upper()
                inserted = session.execute(
                    conflict_insert(session, PromotionCode)
                    .values(code=code, **values)
                    .on_conflict_do_nothing()
                )
                if inserted.rowcount:
                    return code
                if settings.code is not None:
                    raise PromotionUnavailable(gettext("This promotion code already exists."))

    def update(self, code, settings):
        code = code.upper()
        with self.sessions.begin() as session:
            self._lock_code(session, code)
            promo = session.get(PromotionCode, code)
            if (
                promo is None
                or promo.redeem_until < subscription_today()
                or session.get(DeletedPromotionCode, code)
            ):
                raise PromotionUnavailable(gettext("Promotion code not found."))
            for field, value in settings.model_dump().items():
                setattr(promo, field, value)

    def delete(self, code):
        code = code.upper()
        with self.sessions.begin() as session:
            self._lock_code(session, code)
            if session.get(PromotionCode, code) is None:
                raise PromotionUnavailable(gettext("Promotion code not found."))
            session.execute(
                conflict_insert(session, DeletedPromotionCode)
                .values(code=code)
                .on_conflict_do_nothing()
            )

    @staticmethod
    def _lock_code(session, code):
        # Serialize redemptions and admin changes before reading eligibility.
        session.execute(
            update(PromotionCode)
            .where(PromotionCode.code == code)
            .values(enabled=PromotionCode.enabled)
        )

    def _available(self, session, user_id, code):
        user = session.get(User, user_id)
        if user is None:
            raise AccountNotFound
        access = session.get(UserAccess, user_id)
        membership = session.get(UserMembership, user_id)
        expiration = session.get(MembershipExpiration, user_id)
        lifetime = is_lifetime_admin(user.username, access.role if access else None)
        tier = effective_tier(
            membership.tier if membership else None,
            expiration.expires_on if expiration else None,
            lifetime=lifetime,
        )
        if tier == "full":
            raise PromotionUnavailable(gettext("Your account already has Full Access."))
        promo = session.get(PromotionCode, code)
        if (
            promo is None
            or not promo.enabled
            or promo.redeem_until < subscription_today()
            or session.get(DeletedPromotionCode, code) is not None
            or session.get(PromotionRedemption, (code, user_id)) is not None
            or (
                promo.max_uses is not None
                and session.scalar(
                    select(func.count())
                    .select_from(PromotionRedemption)
                    .where(PromotionRedemption.code == code)
                )
                >= promo.max_uses
            )
        ):
            raise PromotionUnavailable(
                gettext("This promotion code is invalid or no longer available for your account.")
            )
        return promo, membership

    def preview(self, user_id, code):
        """Report the grant duration without consuming a redemption."""
        with self.sessions() as session:
            promo, _ = self._available(session, user_id, code)
            return promo.duration_days

    def redeem(self, user_id, code):
        """Redeem an eligible code atomically and grant time-limited Full Access."""
        with self.sessions.begin() as session:
            lock_library(session, user_id)
            self._lock_code(session, code)
            promo, membership = self._available(session, user_id, code)
            expires_on = subscription_today() + timedelta(days=promo.duration_days - 1)
            if membership is None:
                session.add(UserMembership(user_id=user_id, tier="full"))
                session.flush()
            else:
                membership.tier = "full"
            session.execute(
                conflict_insert(session, MembershipExpiration)
                .values(user_id=user_id, expires_on=expires_on)
                .on_conflict_do_update(index_elements=["user_id"], set_={"expires_on": expires_on})
            )
            session.add(PromotionRedemption(code=code, user_id=user_id))
