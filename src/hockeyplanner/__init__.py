"""Assemble the Hockey Planner Flask application and run its local server."""

import argparse
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from secrets import token_urlsafe

from flask import Flask, g, render_template, request, url_for
from flask_babel import Babel, gettext
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from .accounts import Accounts
from .api import create_api, session_token
from .database import configured_database, open_database
from .drill_generation import DrillGenerator
from .email_confirmation import EmailConfirmations, smtp_confirmation
from .email_tasks import EmailTasks
from .failed_email import FailedEmails
from .groups import Groups
from .i18n import (
    LANGUAGES,
    PlannerDomain,
    browser_catalog,
    language_tag,
    request_language,
)
from .library import Library
from .moderation import Moderation
from .pages import create_pages
from .password_reset import PasswordResets, smtp_password_reset
from .promotions import Promotions
from .public_urls import public_base_url
from .security_reports import SecurityReports
from .sharing import Sharing
from .system_health import SystemHealth
from .turnstile import Turnstile
from .worker_health import WorkerHealth

PROJECT_DIR = Path(__file__).resolve().parents[2]


def create_app(
    data_file: Path | None = None,
    *,
    secure_cookies: bool = False,
    send_confirmation: Callable[[str, str, str], None] = smtp_confirmation,
    send_password_reset: Callable[[str, str], None] = smtp_password_reset,
) -> Flask:
    """Wire application services, localized templates, routes, and versioned assets."""
    web = PROJECT_DIR / "web"
    if not (web / "style.css").is_file():
        raise FileNotFoundError("Web directory not found. Run the editor from the project.")

    app = Flask(__name__, static_folder=str(web), static_url_path="/static")
    public_root = public_base_url()
    turnstile = Turnstile(public_root)
    app.config["TURNSTILE_SITE_KEY"] = turnstile.site_key

    app.config["SESSION_COOKIE_SECURE"] = secure_cookies

    @app.before_request
    def script_nonce():
        g.script_nonce = token_urlsafe(24)
        g.noindex = request.path in {
            "/notifications",
            "/admin/notifications",
            "/api/notifications",
            "/api/admin/notifications",
            "/report-content",
            "/admin/moderation",
            "/api/content-reports",
            "/api/admin/moderation",
            "/security-report",
            "/security-policy",
            "/admin/security-reports",
            "/api/security-reports",
        } or request.path.startswith("/api/admin/security-reports/")

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if g.get("noindex"):
            response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
        if response.mimetype == "text/html":
            scripts = f"script-src 'self' 'nonce-{g.script_nonce}'"
            connections = "connect-src 'self'"
            images = "img-src 'self' data: blob:"
            frames = "frame-src 'self'"
            if g.get("turnstile_key"):
                scripts += " https://challenges.cloudflare.com"
                frames += " https://challenges.cloudflare.com"
            if g.get("allow_analytics"):
                scripts += " https://www.googletagmanager.com"
                google = " https://*.google-analytics.com https://*.analytics.google.com"
                google += " https://*.googletagmanager.com"
                connections += google
                images += google
            response.headers["Content-Security-Policy"] = "; ".join(
                [
                    "default-src 'self'",
                    "object-src 'none'",
                    "base-uri 'none'",
                    "frame-ancestors 'none'",
                    "form-action 'self'",
                    "style-src 'self' 'unsafe-inline'",
                    scripts,
                    frames,
                    connections,
                    images,
                ]
            )
        return response

    @app.context_processor
    def public_link_context():
        language = language_tag()
        return {
            "public_root": public_root,
            "language": language,
            "languages": LANGUAGES,
            "browser_translations": browser_catalog(language),
        }

    asset_hash = sha256()
    for asset in sorted(path for path in web.rglob("*") if path.is_file()):
        asset_hash.update(asset.relative_to(web).as_posix().encode())
        asset_hash.update(b"\0")
        asset_hash.update(sha256(asset.read_bytes()).digest())
    version = asset_hash.hexdigest()[:16]

    @app.get(f"/static/{version}/<path:filename>")
    def web_asset(filename):
        return app.send_static_file(filename)

    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
    sessions = open_database(
        data_file or configured_database() or PROJECT_DIR / "data" / "hockeyplanner.sqlite3"
    )
    system_health = SystemHealth(sessions)
    email_tasks = EmailTasks(record_delivery=system_health.record_email)
    failures = FailedEmails(sessions)
    moderation = Moderation(sessions)
    reports = SecurityReports(sessions, email_tasks, public_root, failures)
    confirmations = EmailConfirmations(sessions, send_confirmation, email_tasks, failures)
    confirmations.cleanup()
    library, accounts, sharing = Library(sessions), Accounts(sessions), Sharing(sessions)
    groups = Groups(sessions, library)
    babel = Babel(
        app,
        locale_selector=lambda: request_language(accounts.session_locale(session_token())).replace(
            "-", "_"
        ),
    )
    babel.domain_instance = PlannerDomain()
    app.register_blueprint(
        create_api(
            library,
            accounts,
            sharing,
            confirmations,
            PasswordResets(sessions, send_password_reset, email_tasks, failures),
            WorkerHealth(sessions),
            Promotions(sessions),
            system_health,
            DrillGenerator(sessions),
            groups,
            failures,
            email_tasks,
            turnstile,
            reports,
            moderation,
        )
    )

    app.register_blueprint(
        create_pages(accounts, library, sharing, groups, public_root, reports, moderation)
    )

    @app.errorhandler(HTTPException)
    def http_error(error):
        code = error.code
        server_error = code is not None and 500 <= code < 600
        response = error.get_response()
        if request.path == "/api" or request.path.startswith("/api/"):
            response.set_data(
                app.json.dumps(
                    {
                        "error": gettext("The server could not complete the request.")
                        if server_error
                        else error.description,
                    }
                )
            )
            response.mimetype = "application/json"
        elif not request.path.startswith("/static/") and (server_error or code in (401, 403, 404)):
            if code == 401:
                title = gettext("Sign in required")
                message = gettext("Sign in to open this page.")
                action = (gettext("Sign in"), url_for("pages.login", next=request.path))
            elif code == 403:
                title = gettext("Access denied")
                message = gettext("You do not have permission to access this page.")
                action = None
            elif code == 404:
                title = gettext("Page not found")
                message = (
                    error.description
                    if error.description != type(error).description
                    else gettext("This page or shared link may have moved or expired.")
                )
                action = (gettext("Back to Hockey Planner"), url_for("pages.index"))
            else:
                if code == 503:
                    title = gettext("Service temporarily unavailable")
                    message = gettext(
                        "Hockey Planner is temporarily unavailable. "
                        "Please try again in a few minutes."
                    )
                else:
                    title = gettext("Something went wrong")
                    message = gettext(
                        "Hockey Planner couldn’t load this page. Try again in a moment."
                    )
                action = (
                    (gettext("Try again"), "")
                    if request.method == "GET"
                    else (gettext("Back to Hockey Planner"), url_for("pages.index"))
                )
            response.set_data(
                render_template(
                    "error.html",
                    page="error",
                    title=title,
                    error=message,
                    status_code=code,
                    action=action,
                )
            )
            response.mimetype = "text/html"
        response.cache_control.no_store = True
        return response

    return app


def main() -> None:
    """Run the local Flask server with command-line database and binding options."""
    parser = argparse.ArgumentParser(description="Start Hockey Planner.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--data-file", type=Path)
    parser.add_argument(
        "--secure-cookies", action="store_true", help="Require HTTPS for session cookies."
    )
    options = parser.parse_args()

    try:
        app = create_app(options.data_file, secure_cookies=options.secure_cookies)
    except (OSError, SQLAlchemyError, ValueError) as error:
        parser.exit(1, f"Could not start the local server: {error}\n")
    app.run(host=options.host, port=options.port)
