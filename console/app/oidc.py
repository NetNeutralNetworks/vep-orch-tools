"""Sign-in through Authentik without a connection from this server to Authentik.

The orchestration server has no route to Authentik, so nothing here calls it. The
browser does the round trip (OIDC implicit flow, ``response_type=id_token``):

1. ``/login/`` sends the browser to Authentik with a fresh ``state`` and ``nonce``.
2. Authentik sends it back to ``/oidc/callback`` with the ID token in the URL
   fragment. The fragment never reaches a server, so that page's script posts it to
   ``/oidc/complete``.
3. ``/oidc/complete`` checks the token's signature against Authentik's public keys,
   which are configured here (``AUTHENTIK_JWKS``) because they cannot be fetched,
   and its issuer, audience, expiry and nonce. Then FAB signs the user in; the
   roles follow the token's ``groups`` (AUTH_ROLES_MAPPING).
"""
from __future__ import annotations

import hmac
import json
import logging
import secrets
from urllib.parse import urlencode

from authlib.jose import JsonWebKey, JsonWebToken
from authlib.jose.errors import JoseError
from flask import current_app, redirect, request, session, url_for
from flask_appbuilder import expose
from flask_appbuilder.security.sqla.manager import SecurityManager
from flask_appbuilder.security.views import AuthView
from flask_login import current_user, login_user

logger = logging.getLogger(__name__)

# Asymmetric only: with HS256 the "key" would be the client secret, and a public
# key accepted as an HMAC secret is the classic way to forge a token.
ALGORITHMS = ["RS256", "ES256"]
_SESSION_KEY = "oidc_login"


class TokenRejected(Exception):
    pass


def verify_id_token(token, *, jwks, issuer, client_id, nonce, leeway=60):
    """The claims of a valid ID token; TokenRejected otherwise."""
    if not token or not nonce:
        raise TokenRejected("no token or no sign-in in progress")
    try:
        claims = JsonWebToken(ALGORITHMS).decode(
            token, JsonWebKey.import_key_set(jwks),
            claims_options={
                "iss": {"essential": True, "value": issuer},
                "aud": {"essential": True, "value": client_id},
                "exp": {"essential": True},
                "sub": {"essential": True},
            })
        claims.validate(leeway=leeway)
    except (JoseError, ValueError, TypeError, KeyError) as e:
        raise TokenRejected(f"{type(e).__name__}: {e}") from e
    if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
        raise TokenRejected("the nonce is not the one this sign-in started with")
    return claims


def userinfo(claims):
    """What FAB's auth_user_oauth wants, from Authentik's claims."""
    name = (claims.get("name") or "").strip()
    first, _, last = name.partition(" ")
    username = claims.get("preferred_username") or claims.get("email") or claims["sub"]
    return {
        "username": username,
        "email": claims.get("email") or f"{username}@invalid",
        "first_name": claims.get("given_name") or first or username,
        "last_name": claims.get("family_name") or last or "",
        "role_keys": list(claims.get("groups") or []),
    }


def _safe_next(target):
    """Only a path on this site."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return None


class OidcAuthView(AuthView):
    """/login/, /oidc/callback, /oidc/complete; /logout/ is AuthView's."""

    def _refused(self, reason, status):
        return self.render_template("oidc_failed.html", reason=reason), status

    @expose("/login/")
    def login(self):
        if current_user.is_authenticated:
            return redirect(self.appbuilder.get_url_for_index)
        config = current_app.config
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        session[_SESSION_KEY] = {"state": state, "nonce": nonce,
                                 "next": _safe_next(request.args.get("next"))}
        return redirect(config["AUTHENTIK_HOST"].rstrip("/") + "/application/o/authorize/?"
                        + urlencode({
                            "client_id": config["AUTHENTIK_CLIENT_ID"],
                            "redirect_uri": url_for(".callback", _external=True),
                            "response_type": "id_token",
                            "scope": "openid email profile",
                            "state": state,
                            "nonce": nonce,
                        }))

    @expose("/oidc/callback")
    def callback(self):
        return self.render_template("oidc_callback.html")

    @expose("/oidc/complete", methods=["POST"])
    def complete(self):
        # One attempt per started sign-in: state and nonce are gone after this.
        started = session.pop(_SESSION_KEY, None) or {}
        config = current_app.config
        try:
            if not hmac.compare_digest(request.form.get("state", ""),
                                       started.get("state") or secrets.token_urlsafe(8)):
                raise TokenRejected("the state is not the one this sign-in started with")
            claims = verify_id_token(
                request.form.get("id_token"), jwks=config["AUTHENTIK_JWKS"],
                issuer=config["AUTHENTIK_ISSUER"], client_id=config["AUTHENTIK_CLIENT_ID"],
                nonce=started.get("nonce"))
        except TokenRejected as e:
            logger.warning("Sign-in refused: %s", e)
            return self._refused("The sign-in could not be verified.", 400)
        user = self.appbuilder.sm.auth_user_oauth(userinfo(claims))
        if user is None:
            logger.warning("Sign-in refused: no active account for %s", claims.get("sub"))
            return self._refused("Your account is not active in this console.", 403)
        login_user(user, remember=False)
        return redirect(started.get("next") or self.appbuilder.get_url_for_index)

    @expose("/oidc/failed")
    def failed(self):
        """Authentik answered with an error instead of a token (the callback page
        sends the browser here)."""
        session.pop(_SESSION_KEY, None)
        return self._refused("Authentik did not sign you in.", 400)


class ConsoleSecurityManager(SecurityManager):
    authoauthview = OidcAuthView


def load_jwks(text):
    """AUTHENTIK_JWKS: the JSON that Authentik serves at
    /application/o/<slug>/jwks/, pasted into the environment."""
    jwks = json.loads(text)
    keys = jwks.get("keys") if isinstance(jwks, dict) else None
    if not keys:
        raise ValueError("no keys in it")
    return jwks
