"""Settings kept in the database, encrypted: the login the worker uses on the devices."""
from flask_appbuilder import Model
from sqlalchemy import Column, String

from ..crypto import EncryptedText

SSH_USER = "ssh_user"
SSH_PASSWORD = "ssh_password"  # noqa: S105 (the name of the setting)


class Setting(Model):
    key = Column(String(64), primary_key=True)
    value = Column(EncryptedText)

    def __repr__(self):
        return self.key


def get(key):
    from .. import db

    row = db.session.get(Setting, key)
    return row.value if row else None


def put(key, value):
    from .. import db

    row = db.session.get(Setting, key)
    if row is None:
        row = Setting(key=key)
        db.session.add(row)
    row.value = value
