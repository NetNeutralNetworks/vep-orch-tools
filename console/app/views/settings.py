"""Configuration -> Device login: the account the worker uses on the VEPs. Admins only.

One login for the whole fleet, as the playbooks had it (ANSIBLE_USER and
ANSIBLE_PASSWORD), but stored encrypted in the database instead of in someone's shell
environment. The password is never shown again; leave it empty to keep the stored one.
"""
from flask import flash, redirect, request, url_for
from flask_appbuilder import BaseView, expose, has_access

from .. import appbuilder, db
from ..models import setting


class DeviceLoginView(BaseView):
    route_base = "/device-login"
    default_view = "index"

    @expose("/")
    @has_access
    def index(self):
        return self.render_template("device_login.html", title="Device login",
                                    user=setting.get(setting.SSH_USER) or "",
                                    has_password=bool(setting.get(setting.SSH_PASSWORD)))

    @expose("/save", methods=["POST"])
    @has_access
    def save(self):
        user = (request.form.get("user") or "").strip()
        password = request.form.get("password") or ""
        if not user:
            flash("The user name can't be empty.", "danger")
            return redirect(url_for("DeviceLoginView.index"))
        setting.put(setting.SSH_USER, user)
        if password:
            setting.put(setting.SSH_PASSWORD, password)
        db.session.commit()
        flash("Saved." if password else "Saved; the stored password was kept.", "info")
        return redirect(url_for("DeviceLoginView.index"))


appbuilder.add_view(DeviceLoginView, "Device login", icon="fa-key", category="Configuration",
                    category_icon="fa-cog")
