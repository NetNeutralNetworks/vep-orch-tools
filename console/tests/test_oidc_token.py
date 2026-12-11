"""Which ID tokens the sign-in accepts."""
import base64
import hashlib
import hmac
import json
import time

import pytest
from authlib.jose import JsonWebKey, jwt
from conftest import JWKS, SIGNING_KEY

from app.oidc import TokenRejected, userinfo, verify_id_token

ISSUER = "https://authentik.test/application/o/vep-console/"
CHECK = {"jwks": JWKS, "issuer": ISSUER, "client_id": "console-client", "nonce": "n-1"}


def token(key=SIGNING_KEY, alg="RS256", **changes):
    claims = {"iss": ISSUER, "aud": "console-client", "sub": "abc", "nonce": "n-1",
              "iat": int(time.time()), "exp": int(time.time()) + 300,
              "preferred_username": "jdoe", "name": "Jane Doe", "email": "jdoe@example.invalid",
              "groups": ["vep-console-operators", "staff"]}
    claims.update(changes)
    claims["email"] = f"{claims['preferred_username']}@example.invalid"
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode({"alg": alg, "kid": "test"}, claims, key).decode()


def test_a_good_token_gives_the_user_and_groups():
    info = userinfo(verify_id_token(token(), **CHECK))
    assert info["username"] == "jdoe" and info["first_name"] == "Jane"
    assert info["role_keys"] == ["vep-console-operators", "staff"]


@pytest.mark.parametrize("changes", [
    {"nonce": "another"}, {"nonce": None},
    {"aud": "another-client"}, {"iss": "https://evil.test/application/o/vep-console/"},
    {"exp": int(time.time()) - 3600}, {"exp": None}, {"sub": None},
])
def test_wrong_claims_are_rejected(changes):
    with pytest.raises(TokenRejected):
        verify_id_token(token(**changes), **CHECK)


def test_a_token_signed_by_another_key_is_rejected():
    other = JsonWebKey.generate_key("RSA", 2048, is_private=True, options={"kid": "test"})
    with pytest.raises(TokenRejected):
        verify_id_token(token(key=other), **CHECK)


def test_hmac_with_the_public_key_as_secret_is_rejected():
    # Made by hand: authlib itself refuses to sign with a public key as the secret.
    def b64(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    good = token().split(".")
    signed = b64(json.dumps({"alg": "HS256", "kid": "test"}).encode()) + b"." + good[1].encode()
    mac = hmac.new(SIGNING_KEY.as_pem(is_private=False), signed, hashlib.sha256).digest()
    with pytest.raises(TokenRejected):
        verify_id_token((signed + b"." + b64(mac)).decode(), **CHECK)


def test_unsigned_and_garbage_are_rejected():
    for bad in ("", "not-a-token", token().rsplit(".", 1)[0] + "."):
        with pytest.raises(TokenRejected):
            verify_id_token(bad, **CHECK)
