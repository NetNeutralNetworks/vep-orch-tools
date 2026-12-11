"""The sign-in as the browser walks it, with the app set up as in production
(run with VEP_CONSOLE_TEST_OIDC=1; skipped otherwise)."""
import re
from urllib.parse import parse_qs, urlparse

import pytest
from conftest import OIDC
from test_oidc_token import token

pytestmark = pytest.mark.skipif(not OIDC, reason="needs VEP_CONSOLE_TEST_OIDC=1")
BASE = "https://console.test"
# As a browser posting from our own callback page: over HTTPS the CSRF check also
# wants the Referer to be this site.
PAGE = {"Referer": BASE + "/oidc/callback"}


@pytest.fixture()
def client():
    from app import app, db

    app.config["WTF_CSRF_ENABLED"] = True
    with app.app_context():
        db.create_all()
    return app.test_client()


def start(client):
    """/login/ → the parameters sent to Authentik, and the callback page's CSRF token."""
    r = client.get("/login/?next=/tasks/", base_url=BASE)
    assert r.status_code == 302
    url = urlparse(r.headers["Location"])
    assert url.netloc == "authentik.test" and url.path == "/application/o/authorize/"
    sent = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert sent["response_type"] == "id_token" and sent["client_id"] == "console-client"
    assert sent["redirect_uri"] == BASE + "/oidc/callback"
    page = client.get("/oidc/callback", base_url=BASE)
    assert page.status_code == 200
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.get_data(as_text=True)).group(1)
    return sent, csrf


def roles(username):
    from app import app, appbuilder

    with app.app_context():
        return sorted(r.name for r in appbuilder.sm.find_user(username=username).roles)


def test_signed_out_goes_to_login_and_no_password_form(client):
    r = client.get("/fleet/", base_url=BASE)
    assert r.status_code == 302 and "/login/" in r.headers["Location"]


def test_sign_in_maps_groups_to_roles_and_follows_next(client):
    sent, csrf = start(client)
    r = client.post("/oidc/complete", base_url=BASE, headers=PAGE, data={
        "csrf_token": csrf, "state": sent["state"], "id_token": token(nonce=sent["nonce"])})
    assert r.status_code == 302 and r.headers["Location"].endswith("/tasks/")
    assert roles("jdoe") == ["Operator", "Viewer"]
    assert client.get("/fleet/", base_url=BASE).status_code == 200
    cookie = r.headers.get("Set-Cookie", "")
    assert "Secure" in cookie and "HttpOnly" in cookie


def test_leaving_the_group_removes_the_role(client):
    sent, csrf = start(client)
    client.post("/oidc/complete", base_url=BASE, headers=PAGE, data={
        "csrf_token": csrf, "state": sent["state"],
        "id_token": token(nonce=sent["nonce"], preferred_username="leaver", groups=["staff"])})
    assert roles("leaver") == ["Viewer"]


def test_a_token_cannot_be_replayed(client):
    sent, csrf = start(client)
    data = {"csrf_token": csrf, "state": sent["state"],
            "id_token": token(nonce=sent["nonce"], preferred_username="replay")}
    assert client.post("/oidc/complete", base_url=BASE, headers=PAGE, data=data).status_code == 302
    client.get("/logout/", base_url=BASE)
    page = client.get("/oidc/callback", base_url=BASE).get_data(as_text=True)
    data["csrf_token"] = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
    assert client.post("/oidc/complete", base_url=BASE, headers=PAGE, data=data).status_code == 400
    assert client.get("/fleet/", base_url=BASE).status_code == 302


@pytest.mark.parametrize("change", ["state", "nonce", "csrf"])
def test_wrong_state_nonce_or_csrf_is_refused(client, change):
    sent, csrf = start(client)
    data = {"csrf_token": "x" if change == "csrf" else csrf,
            "state": "x" if change == "state" else sent["state"],
            "id_token": token(nonce="x" if change == "nonce" else sent["nonce"],
                              preferred_username="nobody")}
    assert client.post("/oidc/complete", base_url=BASE, headers=PAGE, data=data).status_code == 400
    assert client.get("/fleet/", base_url=BASE).status_code == 302


@pytest.mark.parametrize("address,status", [
    ("100.69.3.7", 403), ("fd69::1234", 403), ("::ffff:100.69.3.7", 403),
    ("10.20.30.40", 302), ("fd70::1", 302),
])
def test_device_ranges_get_nothing(client, address, status):
    # Traefik passes the client address on; the app trusts that one hop.
    r = client.get("/login/", base_url=BASE, headers={"X-Forwarded-For": address})
    assert r.status_code == status
