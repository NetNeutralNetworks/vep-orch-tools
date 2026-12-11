"""Development only (compose.dev.yml): local users, the stand-in fleet's login and a
first inventory sync. Safe to run again."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import app, appbuilder, db, fleet  # noqa: E402
from app.models import setting  # noqa: E402

with app.app_context():
    sm = appbuilder.sm
    for name, role in (("admin", "Admin"), ("operator", "Operator"), ("viewer", "Viewer")):
        if not sm.find_user(username=name):
            sm.add_user(name, name.capitalize(), "Dev", f"{name}@example.invalid",
                        sm.find_role(role), password=name)
    setting.put(setting.SSH_USER, "nc-admin")
    setting.put(setting.SSH_PASSWORD, "dev-device-password")
    db.session.commit()
print("seed:", fleet.sync_inventory(app, db))
