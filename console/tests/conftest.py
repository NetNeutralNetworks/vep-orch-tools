"""The app imports with development keys and an in-memory database; no Redis, so a
task would run as a thread (helpers/task_runner.py).

With VEP_CONSOLE_TEST_OIDC=1 it imports as in production instead: Authentik sign-in,
with a signing key made here standing in for Authentik's (tests/test_oidc_flow.py).
"""
import json
import os

from authlib.jose import JsonWebKey

os.environ.setdefault("VEP_CONSOLE_DATABASE_URI", "sqlite://")
OIDC = os.environ.get("VEP_CONSOLE_TEST_OIDC") == "1"
SIGNING_KEY = JsonWebKey.generate_key("RSA", 2048, is_private=True, options={"kid": "test"})
JWKS = {"keys": [SIGNING_KEY.as_dict(is_private=False)]}

if OIDC:
    os.environ.pop("VEP_CONSOLE_DEV", None)
    os.environ.update({
        "VEP_CONSOLE_SECRET_KEY": "t" * 48,
        "VEP_CONSOLE_MASTER_KEY": "eiyJ8fY2FFZ18T384TVbu-QrhGUtp8d47YAoXaL7S98=",
        "AUTHENTIK_HOST": "https://authentik.test",
        "AUTHENTIK_CLIENT_ID": "console-client",
        "AUTHENTIK_JWKS": json.dumps(JWKS),
        "VEP_CONSOLE_DENY_NETWORKS": "100.69.0.0/16,fd69::/64",
    })
else:
    os.environ.setdefault("VEP_CONSOLE_DEV", "1")
