"""Settings, all from the environment (../env/.env in production, see .env.example)."""
import os

from dotenv import load_dotenv
from flask_appbuilder.const import AUTH_DB, AUTH_OAUTH

load_dotenv()

basedir = os.path.abspath(os.path.dirname(__file__))

# Development (compose.dev.yml sets it): local users, fixed keys, no Authentik.
DEV = os.environ.get("VEP_CONSOLE_DEV") == "1"

CSRF_ENABLED = True
# Signs every session cookie: whoever knows it can log in as anyone.
SECRET_KEY = os.environ.get("VEP_CONSOLE_SECRET_KEY") or (
    "dev-only-not-a-secret-local-checkout-key" if DEV else None)
# Encrypts the device login stored in the database (app/crypto.py).
VEP_CONSOLE_MASTER_KEY = os.environ.get("VEP_CONSOLE_MASTER_KEY") or (
    "eiyJ8fY2FFZ18T384TVbu-QrhGUtp8d47YAoXaL7S98=" if DEV else None)

# ----- Login -----
# This server has no route to Authentik: the browser carries the ID token and the app
# verifies it with Authentik's public keys, configured here (app/oidc.py).
AUTHENTIK_HOST = os.environ.get("AUTHENTIK_HOST")
# The slug of the application in Authentik: its issuer is derived from it.
AUTHENTIK_APP_SLUG = os.environ.get("AUTHENTIK_APP_SLUG", "vep-console")
AUTHENTIK_CLIENT_ID = os.environ.get("AUTHENTIK_CLIENT_ID")
AUTHENTIK_ISSUER = os.environ.get("AUTHENTIK_ISSUER") or (
    f"{AUTHENTIK_HOST.rstrip('/')}/application/o/{AUTHENTIK_APP_SLUG}/" if AUTHENTIK_HOST else None)
# The JSON of <AUTHENTIK_HOST>/application/o/<slug>/jwks/, on one line.
AUTHENTIK_JWKS_JSON = os.environ.get("AUTHENTIK_JWKS")
AUTH_TYPE = AUTH_DB if DEV else int(os.environ.get("AUTH_TYPE", AUTH_OAUTH))
OAUTH_PROVIDERS = []

# Behind Traefik over HTTPS; the token is posted from our own page, so Lax is enough.
SESSION_COOKIE_SECURE = not DEV
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# Addresses that never get a page: the VEPs' own ranges on the tunnel
# (IPV4_PREFIX and IPV6_SUPERNET of /etc/ncubed/config/orchestration.yaml). A second
# lock behind the firewall rule of deploy/wg-guard.sh.
DENY_NETWORKS = [n.strip() for n in
                 os.environ.get("VEP_CONSOLE_DENY_NETWORKS", "").split(",") if n.strip()]

# SSO users are registered on first login as Viewer. Operator and Admin come from
# Authentik groups, re-evaluated at every login, so leaving a group removes the role.
AUTH_USER_REGISTRATION = AUTH_TYPE == AUTH_OAUTH
AUTH_USER_REGISTRATION_ROLE = "Viewer"
AUTH_ROLES_SYNC_AT_LOGIN = True
AUTH_ROLES_MAPPING = {
    os.environ.get("VEP_CONSOLE_OIDC_ADMIN_GROUP", "vep-console-admins"): ["Admin"],
    os.environ.get("VEP_CONSOLE_OIDC_OPERATOR_GROUP", "vep-console-operators"): ["Operator"],
}
AUTH_ROLE_ADMIN = "Admin"
AUTH_ROLE_PUBLIC = "Public"

# What Viewer and Operator may do. FAB matches with re.match (anchored at the start
# only), so every pattern ends with $. Admin gets everything from FAB itself.
_READ = [
    ["FleetView|TasksView|RolloutsView", "can_index$|can_show$|can_rows$|can_log$"],
    ["Fleet|Tasks|Rollouts|Logs", "menu_access$"],
    ["UserInfoEditView|UserDBModelView|UserOAuthModelView", "can_userinfo$"],
]
FAB_ROLES = {
    "Viewer": _READ,
    "Operator": _READ + [
        ["FleetView", "can_run$|can_refresh$|can_shell$"],
        ["TasksView", "can_cancel$"],
        ["RolloutsView", "can_stop$"],
    ],
}


# ----- Database and Redis -----
def database_uri():
    """VEP_CONSOLE_DATABASE_URI verbatim (tests), else Postgres from POSTGRES_*."""
    explicit = os.environ.get("VEP_CONSOLE_DATABASE_URI")
    if explicit:
        return explicit
    from urllib.parse import quote

    user = os.environ.get("POSTGRES_USER", "vep_console")
    password = os.environ.get("POSTGRES_PASSWORD", "")
    host = os.environ.get("POSTGRES_HOST", "postgres")
    port = os.environ.get("POSTGRES_PORT", "5432")
    name = os.environ.get("POSTGRES_DB", "vep_console")
    return (f"postgresql+psycopg2://{quote(user, safe='')}:{quote(password, safe='')}"
            f"@{host}:{port}/{quote(name, safe='')}")


SQLALCHEMY_DATABASE_URI = database_uri()
SQLALCHEMY_ENGINE_OPTIONS = (
    {"pool_pre_ping": True, "pool_size": 10, "max_overflow": 40, "pool_timeout": 30}
    if SQLALCHEMY_DATABASE_URI.startswith("postgresql") else {})
SQLALCHEMY_TRACK_MODIFICATIONS = False


def redis_url():
    """Celery's broker and Socket.IO's message queue. VEP_CONSOLE_REDIS_URL verbatim,
    else built from REDIS_PASSWORD, else None: tasks run as threads (tests)."""
    explicit = os.environ.get("VEP_CONSOLE_REDIS_URL")
    if explicit:
        return explicit
    password = os.environ.get("REDIS_PASSWORD")
    if password:
        from urllib.parse import quote

        host = os.environ.get("REDIS_HOST", "redis")
        port = os.environ.get("REDIS_PORT", "6379")
        return f"redis://:{quote(password, safe='')}@{host}:{port}/0"
    return None


REDIS_URL = redis_url()

# ----- The fleet -----
# Written by the attestation-sync service of this repo (server/services).
INVENTORY_FILE = os.environ.get("VEP_CONSOLE_INVENTORY",
                                "/opt/ncubed/ansible/inventories/hosts.yaml")
# The update packages: opt/ncubed/updates of this repo, mounted here by compose.
UPDATES_DIR = os.environ.get("VEP_CONSOLE_UPDATES_DIR", "/opt/ncubed/updates")
# What the header shows next to the page title: which orchestration server this is.
SERVER_NAME_LABEL = os.environ.get("VEP_CONSOLE_SERVER_NAME", "orch")

APP_NAME = "nc-VEP console"
APP_THEME = ""
BABEL_DEFAULT_LOCALE = "en"
LANGUAGES = {"en": {"flag": "gb", "name": "English"}}
FAB_API_SWAGGER_UI = False
