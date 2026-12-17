"""Render server-side pages and public sharing previews."""

import re
from os import getenv
from pathlib import Path
from typing import get_args
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_babel import format_date, gettext, ngettext

from .accounts import AccountNotFound, Accounts
from .api import session_token
from .database import subscription_today
from .demo import sample_drill
from .drill_generation import configured_key
from .groups import Groups
from .i18n import LANGUAGES, LOCALE_COOKIE
from .library import Library, PlatformDrillNotFound
from .models import DrillLevel
from .moderation import Moderation
from .notifications import banner
from .security_reports import SecurityReports, categories, statuses
from .sharing import ShareNotFound, Sharing

TOKEN = r"[A-Za-z0-9_-]{43}"
UUID_PATH = r"[0-9a-fA-F-]{36}"
NEXT_PATH = re.compile(
    rf"/(?:editor(?:/demo-draft|/{UUID_PATH}|/plan/{UUID_PATH}/{UUID_PATH})?"
    r"|drills|plans|groups|admin(?:/(?:users|workers|system|integrations|limits|promotions"
    r"|platform-drills|security-reports|notifications|moderation))?"
    r"|notifications|account|membership(?:\?plan=(?:free|full))?"
    rf"|share/{TOKEN}(?:/present|/drill/{UUID_PATH})?)"
)


def create_pages(
    accounts: Accounts,
    library: Library,
    sharing: Sharing,
    practice_groups: Groups,
    public_root: str,
    reports: SecurityReports,
    moderation: Moderation,
) -> Blueprint:
    """Register localized page routes with account-aware access and navigation."""
    pages = Blueprint("pages", __name__)
    tag_manager_id = getenv("HOCKEYPLANNER_GTM_CONTAINER_ID", "").strip()
    if not re.fullmatch(r"GTM-[A-Z0-9]{4,20}", tag_manager_id):
        tag_manager_id = ""
    measurement_id = getenv("HOCKEYPLANNER_GA_MEASUREMENT_ID", "").strip()
    if not re.fullmatch(r"G-[A-Z0-9]{4,20}", measurement_id):
        measurement_id = ""
    tracked_pages = {"welcome", "membership"}

    @pages.before_request
    def load_account():
        g.account = accounts.get_user(session_token())

    @pages.after_request
    def private_page(response):
        response.cache_control.no_store = True
        return response

    def render(page, title, **context):
        user = g.account
        if page in ("register", "forgot_password", "login", "security_report", "content_report"):
            g.turnstile_key = current_app.config["TURNSTILE_SITE_KEY"]
        if page in ("editor", "drills", "public_drills"):
            context["drill_levels"] = get_args(DrillLevel)
        context.setdefault("free_pdf", bool(user and user.tier == "free"))
        counts = {}
        if user and user.email and user.tier != "pending":
            counts = library.counts(user.id)
            counts["groups"] = practice_groups.count(user.id)
        tracked = (
            user is None
            and page in tracked_pages
            and not request.query_string
            and not request.view_args
        )
        g.allow_analytics = tracked and bool(tag_manager_id or measurement_id)
        alert = None
        if user and user.email and user.tier != "pending":
            with moderation.sessions() as session:
                alert = banner(session, user.id)
        return render_template(
            f"{page}.html",
            page=page,
            title=title,
            user=user,
            counts=counts,
            alert=alert,
            notice=moderation.warning(user.public_id)
            if user and user.email and user.tier != "pending"
            else None,
            tag_manager_id=tag_manager_id if tracked else "",
            analytics_id=measurement_id if tracked and not tag_manager_id else "",
            **context,
        )

    def next_path():
        path = request.args.get("next", "")
        return path if NEXT_PATH.fullmatch(path) else ""

    def require_user(*, email=True, selected_plan=True):
        if g.account is None:
            abort(401)
        if email and not g.account.email:
            return redirect(url_for("pages.account"))
        if selected_plan and g.account.tier == "pending":
            return redirect(url_for("pages.membership", next=next_path() or request.path))
        return None

    @pages.get("/sitemap.xml")
    def sitemap():
        """List stable public pages and the canonical URLs of published drills."""
        urlset = Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
        for endpoint in ("index", "demo", "public_drills", "membership", "privacy"):
            location = public_root + url_for(f"pages.{endpoint}").lstrip("/")
            SubElement(SubElement(urlset, "url"), "loc").text = location
        for entry in sharing.public_platform_drills():
            path = url_for("pages.share", token=entry["token"], drill_id=entry["drill"]["id"])
            SubElement(SubElement(urlset, "url"), "loc").text = public_root + path.lstrip("/")
        return (
            tostring(urlset, encoding="utf-8", xml_declaration=True),
            200,
            {
                "Content-Type": "application/xml; charset=utf-8",
            },
        )

    @pages.get("/.well-known/security.txt")
    def security_contact():
        template = Path(__file__).with_name("security.txt").read_text(encoding="utf-8")
        content = template.replace("{public_root}", public_root)
        return content, 200, {"Content-Type": "text/plain; charset=utf-8"}

    @pages.get("/report-content")
    def content_report():
        return render("content_report", gettext("Report this content"))

    @pages.get("/security-report")
    def security_report():
        return render(
            "security_report", gettext("Report a security issue"), categories=categories()
        )

    @pages.get("/security-policy")
    def security_policy():
        return render("security_policy", gettext("Security disclosure policy"))

    @pages.get("/robots.txt")
    def robots():
        excluded = (
            "/account",
            "/admin",
            "/api/",
            "/confirm-email/",
            "/drills",
            "/editor",
            "/forgot-password",
            "/login",
            "/plans",
            "/register",
            "/reset-password/",
        )
        lines = [
            "User-agent: *",
            *(f"Disallow: {path}" for path in excluded),
            "",
            f"Sitemap: {public_root}sitemap.xml",
            "",
        ]
        return "\n".join(lines), 200, {"Content-Type": "text/plain; charset=utf-8"}

    @pages.get("/")
    def index():
        if g.account:
            return redirect(url_for("pages.editor"))
        return render("welcome", gettext("Plan your next practice"))

    @pages.get("/demo")
    def demo():
        return render(
            "editor", gettext("Try a sample drill"), drill=sample_drill(), demo=True, free_pdf=True
        )

    @pages.get("/drill-library")
    def public_drills():
        return render(
            "public_drills",
            gettext("Public Drill Library"),
            drills=sharing.public_platform_drills(),
            free_pdf=True,
        )

    @pages.get("/privacy")
    def privacy():
        return render("privacy", gettext("Policies and privacy"))

    def policy_pdf(filename, title):
        return send_from_directory(
            current_app.static_folder,
            filename,
            as_attachment=True,
            download_name=f"{title}.pdf",
        )

    @pages.get("/privacy/politique-de-confidentialite.pdf", defaults={"language": "fr"})
    @pages.get("/privacy/privacy-policy.pdf", defaults={"language": "en"})
    def privacy_pdf(language):
        if language == "en":
            return policy_pdf("privacy-policy.pdf", "Privacy Policy")
        return policy_pdf("politique-de-confidentialite.pdf", "Politique de confidentialité")

    @pages.get("/privacy/conditions-utilisation.pdf", defaults={"language": "fr"})
    @pages.get("/privacy/terms-of-use.pdf", defaults={"language": "en"})
    def terms_pdf(language):
        if language == "en":
            return policy_pdf("terms-of-use.pdf", "Terms of Use")
        return policy_pdf("conditions-utilisation.pdf", "Conditions d’utilisation")

    @pages.get("/editor/demo-draft")
    def demo_draft():
        if g.account is None:
            return redirect(url_for("pages.login", next=request.path))
        denied = require_user()
        if denied is not None:
            return denied
        return render("editor", gettext("Drill Editor"), drill=sample_drill(), restore_demo=True)

    @pages.post("/language")
    def choose_language():
        request.max_content_length = 4096
        language = request.form.get("language")
        if language not in LANGUAGES:
            abort(400)
        if g.account:
            accounts.set_locale(g.account.id, language)
        target = request.form.get("next", "")
        if (
            not target.startswith("/")
            or target.startswith("//")
            or "\\" in target
            or urlsplit(target).netloc
        ):
            target = url_for("pages.index")
        response = redirect(target, code=303)
        response.set_cookie(
            LOCALE_COOKIE,
            language,
            max_age=365 * 24 * 60 * 60,
            httponly=True,
            secure=current_app.config["SESSION_COOKIE_SECURE"] or request.is_secure,
            samesite="Lax",
        )
        return response

    @pages.get("/login")
    def login():
        destination = next_path()
        # Plan preferences belong to registration. The editor checks for pending accounts.
        if destination.partition("?")[0] == "/membership":
            destination = ""
        return render("login", gettext("Sign in"), next_path=destination)

    @pages.get("/register")
    def register():
        return render("register", gettext("Create an account"), next_path=next_path())

    @pages.get("/forgot-password")
    def forgot_password():
        return render("forgot_password", gettext("Forgot your password?"), next_path=next_path())

    @pages.get("/confirm-email/<token>")
    def confirm_email(token):
        if not re.fullmatch(TOKEN, token):
            abort(404)
        return render("confirm_email", gettext("Confirm your email"), token=token)

    @pages.get("/reset-password/<token>")
    def reset_password(token):
        if not re.fullmatch(TOKEN, token):
            abort(404)
        return render("reset_password", gettext("Reset your password"), token=token)

    @pages.get("/editor")
    @pages.get("/editor/<uuid:drill_id>")
    @pages.get("/editor/plan/<uuid:plan_id>/<uuid:drill_id>")
    def editor(drill_id=None, plan_id=None):
        denied = require_user()
        if denied is not None:
            return denied
        drill = None
        if plan_id is not None:
            plan = library.get(g.account.id, "plans", str(plan_id))
            snapshot = (
                next((drill for drill in plan["activities"] if drill["id"] == str(drill_id)), None)
                if plan
                else None
            )
            if snapshot is None:
                abort(404)
            if snapshot.get("platformSource"):
                abort(403)
            drill = library.get(g.account.id, "drills", str(drill_id)) or {**snapshot, "id": None}
        elif drill_id is not None:
            drill = library.get(g.account.id, "drills", str(drill_id))
            if drill is None:
                abort(404)
        return render(
            "editor",
            gettext("Drill Editor"),
            drill=drill,
            ai_drill_available=bool(configured_key()),
        )

    @pages.get("/drills")
    def drills():
        return require_user() or render("drills", gettext("Drill Library"))

    @pages.get("/plans")
    def plans():
        return require_user() or render("plans", gettext("Practice Plans"))

    @pages.get("/groups")
    def groups():
        return require_user() or render("groups", gettext("Groups"))

    @pages.get("/account")
    def account():
        denied = require_user(email=False, selected_plan=False)
        if denied is not None:
            return denied
        expiration_message = None
        expiration_date = None
        if g.account.tier == "full" and g.account.expires_on is not None:
            days = (g.account.expires_on - subscription_today()).days
            expiration_message = (
                ngettext("%(num)d day remaining", "%(num)d days remaining", days)
                if days > 0
                else gettext("Expires today")
            )
            expiration_date = format_date(g.account.expires_on, format="long")
        return render(
            "account",
            gettext("Account Profile"),
            free_limits=library.free_limits(),
            expiration_message=expiration_message,
            expiration_date=expiration_date,
        )

    @pages.get("/membership")
    def membership():
        if g.account and not g.account.email:
            return redirect(url_for("pages.account"))
        pending = g.account and g.account.tier == "pending"
        plan = request.args.get("plan")
        return render(
            "membership",
            gettext("Choose your plan") if pending else gettext("Compare plans"),
            preferred_plan=plan if pending and plan in ("free", "full") else None,
            canonical_url=public_root + "membership",
            next_path=next_path(),
            free_limits=library.free_limits(),
        )

    def require_poweruser():
        denied = require_user()
        if denied is not None:
            return denied
        if g.account.role != "poweruser":
            abort(403)
        return None

    @pages.get("/admin")
    @pages.get("/admin/users")
    def admin():
        return require_poweruser() or render("admin", gettext("Users"))

    @pages.get("/notifications")
    def notifications():
        return require_user() or render("notifications", gettext("Notifications"))

    @pages.get("/admin/notifications")
    def admin_notifications():
        denied = require_poweruser()
        if denied is not None:
            return denied
        if not g.account.lifetime_access:
            abort(403)
        return render("admin_notifications", gettext("Notification tracking"))

    @pages.get("/admin/moderation")
    def admin_moderation():
        denied = require_poweruser()
        if denied is not None:
            return denied
        if not g.account.lifetime_access:
            abort(403)
        return render(
            "admin_moderation",
            gettext("Content moderation"),
            **moderation.dashboard(
                request.args.get("tab", "reports"), request.args.get("page", 1, type=int)
            ),
        )

    @pages.get("/admin/security-reports")
    def admin_security_reports():
        denied = require_poweruser()
        if denied is not None:
            return denied
        if not g.account.lifetime_access:
            abort(403)
        options = statuses()
        status = request.args.get("status", "")
        if status and status not in options:
            abort(400)
        return render(
            "admin_security_reports",
            gettext("Security reports"),
            categories=categories(),
            statuses=options,
            **reports.inbox(status, request.args.get("page", 1, type=int)),
        )

    @pages.get("/admin/workers")
    def admin_workers():
        return require_poweruser() or render("admin_workers", gettext("Platform workers"))

    @pages.get("/admin/system")
    def admin_system():
        return require_poweruser() or render("admin_system", gettext("System health"))

    @pages.get("/admin/integrations")
    def admin_integrations():
        return require_poweruser() or render("admin_integrations", gettext("Integrations"))

    @pages.get("/admin/limits")
    def admin_limits():
        return require_poweruser() or render(
            "admin_limits", gettext("Free plan limits"), limits=library.free_limits()
        )

    @pages.get("/admin/promotions")
    def admin_promotions():
        return require_poweruser() or render("admin_promotions", gettext("Promotion codes"))

    @pages.get("/admin/platform-drills")
    def admin_platform_drills():
        return require_poweruser() or render(
            "admin_platform_drills",
            gettext("Drill submissions"),
            submissions=library.platform_submissions(),
            flags=moderation.submission_tags() if g.account.lifetime_access else {},
        )

    @pages.get("/admin/published-drills/<uuid:owner_id>/<uuid:drill_id>/edit")
    def edit_published_drill(owner_id, drill_id):
        denied = require_poweruser()
        if denied is not None:
            return denied
        if not g.account.lifetime_access:
            abort(403)
        try:
            publication = library.published_drill(owner_id, str(drill_id))
        except PlatformDrillNotFound:
            abort(404)
        return render(
            "editor",
            gettext("Edit platform drill"),
            drill=publication["drill"],
            editorial=publication,
            editing_publication=True,
            ai_drill_available=bool(configured_key()),
        )

    @pages.get("/admin/platform-drills/<uuid:owner_id>/<uuid:drill_id>/edit")
    def edit_platform_drill(owner_id, drill_id):
        denied = require_poweruser()
        if denied is not None:
            return denied
        try:
            submission = library.platform_submission(
                accounts.internal_id(owner_id), str(drill_id), owner_id
            )
        except AccountNotFound, PlatformDrillNotFound:
            abort(404)
        return render(
            "editor",
            gettext("Edit editorial copy"),
            drill=submission["drill"],
            editorial=submission,
        )

    @pages.get("/share/<token>")
    @pages.get("/share/<token>/drill/<uuid:drill_id>")
    def share(token, drill_id=None):
        """Render a shared preview with indexing and exit navigation based on its origin."""
        if not re.fullmatch(TOKEN, token):
            abort(404)
        title = gettext("Shared Practice Plan")
        try:
            data = sharing.preview_link(
                token, str(drill_id) if drill_id else None, include_plan=True
            )
        except ShareNotFound as error:
            abort(404, str(error))
        platform = data.get("platform")
        canonical_url = None
        presentation_exit_url = None
        if platform:
            title = data["plan"]["name"]
            canonical_url = public_root + url_for(
                "pages.share", token=token, drill_id=drill_id
            ).lstrip("/")
            source = request.args.get("from_library")
            if source == "1":
                presentation_exit_url = url_for("pages.public_drills")
            elif source == "account":
                endpoint = (
                    "pages.drills"
                    if g.account and g.account.email and g.account.tier != "pending"
                    else "pages.public_drills"
                )
                presentation_exit_url = url_for(endpoint)
        elif data.get("standalone"):
            title = gettext("Shared Drill")
        owner_free = data.pop("owner_free")
        free_pdf = data.get("platform") or (g.account.tier == "free" if g.account else owner_free)
        html = render(
            "share",
            title,
            shared={**data, "token": token},
            canonical_url=canonical_url,
            presentation_exit_url=presentation_exit_url,
            free_pdf=free_pdf,
            print_drill=drill_id is not None,
            guest_free=not g.account and owner_free,
            signup_url=url_for(
                "pages.register", next=None if data.get("standalone") else f"/share/{token}"
            ),
            login_url=url_for("pages.login", next=f"/share/{token}"),
        )
        return html, 200, {} if platform else {"X-Robots-Tag": "noindex"}

    @pages.get("/share/<token>/present")
    def share_presentation(token):
        return share(token)

    return pages
