import ipaddress
import logging
import os
import pathlib

from flask import Flask
from flask_appbuilder import SQLA, AppBuilder
from flask_appbuilder.const import AUTH_OAUTH
from flask_migrate import Migrate
from flask_socketio import SocketIO
from flask_wtf.csrf import CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

logging.basicConfig(format="%(asctime)s:%(levelname)s:%(name)s:%(message)s")
logging.getLogger().setLevel(logging.INFO)

from .helpers.redaction import install_redaction  # noqa: E402

# Credentials in process logs are masked on the handlers (helpers/redaction.py).
install_redaction()

app = Flask(__name__)
app.config.from_pyfile(
    os.getenv("VEP_CONSOLE_CONFIG", pathlib.Path(__file__).parent.parent.joinpath("config.py"))
)

from .security import check_secret_key  # noqa: E402

check_secret_key(app.config.get("SECRET_KEY"))

from . import crypto  # noqa: E402

crypto.configure(app.config.get("VEP_CONSOLE_MASTER_KEY"))

db = SQLA(app)
migrate = Migrate(app, db)
# Every POST needs a CSRF token (the base layout adds it to fetch calls). Set up
# before AppBuilder so FAB can exempt its token-auth REST API.
csrf = CSRFProtect(app)

# Events emitted by the worker (task logs) arrive through Redis and are delivered here.
socketio = SocketIO(app, async_mode="threading", message_queue=app.config.get("REDIS_URL"))

from . import oidc  # noqa: E402
from .index import FleetIndexView  # noqa: E402

if app.config["AUTH_TYPE"] == AUTH_OAUTH:
    # Refuse to start half-configured: a console nobody can sign in to, or one that
    # would accept tokens it cannot check.
    for name in ("AUTHENTIK_HOST", "AUTHENTIK_CLIENT_ID", "AUTHENTIK_JWKS_JSON"):
        if not app.config.get(name):
            raise RuntimeError(f"{name.removesuffix('_JSON')} is not set in ../env/.env")
    try:
        app.config["AUTHENTIK_JWKS"] = oidc.load_jwks(app.config["AUTHENTIK_JWKS_JSON"])
    except ValueError as e:
        raise RuntimeError(f"AUTHENTIK_JWKS is not Authentik's JWKS JSON: {e}") from e

if not app.config["DEV"]:
    # One proxy in front (Traefik): the client address, scheme and host are what it
    # passes on. The web container is reachable through Traefik only.
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

_DENIED = [ipaddress.ip_network(n) for n in app.config["DENY_NETWORKS"]]


@app.before_request
def _no_pages_for_devices():
    """The console is not for the VEPs: a request from their tunnel ranges gets
    nothing, signed in or not. The firewall (deploy/wg-guard.sh) should already have
    dropped it; this is the second lock."""
    if not _DENIED:
        return None
    from flask import abort, request

    try:
        address = ipaddress.ip_address((request.remote_addr or "").split("%")[0])
    except ValueError:
        abort(403)
    if getattr(address, "ipv4_mapped", None):
        address = address.ipv4_mapped
    if any(address.version == n.version and address in n for n in _DENIED):
        abort(403)
    return None


# The home page is the fleet.
appbuilder = AppBuilder(app, db.session, indexview=FleetIndexView,
                        security_manager_class=oidc.ConsoleSecurityManager)

from . import models, views  # noqa: E402, F401

# Signed out: straight to the login page. What stays reachable: the login views
# themselves, static files and /health.
_OPEN_ENDPOINTS = {"static", "appbuilder.static", "health"}


@app.before_request
def _signed_out_to_login():
    from flask import redirect, request, url_for
    from flask_login import current_user

    endpoint = request.endpoint or ""
    if current_user.is_authenticated or not endpoint or endpoint in _OPEN_ENDPOINTS:
        return None
    auth_view = type(appbuilder.sm.auth_view).__name__
    if endpoint.split(".")[0] in (auth_view, "LocaleView"):
        return None
    wanted = request.full_path.rstrip("?") if request.method == "GET" else None
    if wanted in (None, "/", appbuilder.get_url_for_index):
        return redirect(url_for(f"{auth_view}.login"))
    return redirect(url_for(f"{auth_view}.login", next=wanted))


from .audit import install_audit  # noqa: E402

# Who changed what: every change to an audited model, logins (app/audit.py).
install_audit(app, appbuilder)

# No db.create_all() here: the schema belongs to the migrations, applied by the
# migrate one-shot (tools/db_upgrade.py) before the app starts.

from .events import register_events  # noqa: E402
from .helpers.task_runner import configure_signals, init_socketio  # noqa: E402

init_socketio(socketio)
configure_signals(app.config.get("REDIS_URL"))
register_events(socketio, db)

from .shell import register_shell  # noqa: E402

# A live shell on a device (app/shell.py).
register_shell(socketio, db)

from .live import register_live  # noqa: E402

# The device page's live parts: WAN namespaces and service logs (app/live.py).
register_live(socketio, db)


@app.route("/health")
def health():
    """Liveness for Docker and Traefik: the process answers and the database does."""
    from sqlalchemy import text

    try:
        db.session.execute(text("SELECT 1"))
    except Exception:
        db.session.rollback()
        logging.getLogger(__name__).exception("Health check: database unreachable")
        return {"status": "error", "database": "unreachable"}, 503
    return {"status": "ok"}


def _may(permission, view):
    return appbuilder.sm.has_access(permission, view)


app.jinja_env.globals["may"] = _may
app.jinja_env.globals["server_label"] = lambda: app.config.get("SERVER_NAME_LABEL")
