"""Configuration -> Audit log: the audit trail, read-only and for admins (app/audit.py)."""
import json

from flask_appbuilder import ModelView
from flask_appbuilder.models.sqla.interface import SQLAInterface
from markupsafe import Markup, escape

from .. import appbuilder
from ..models.audit import AuditEvent


def _pretty(changes):
    if not changes:
        return ""
    return Markup("<pre>%s</pre>") % escape(json.dumps(changes, indent=2, sort_keys=True))


class AuditEventModelView(ModelView):
    list_title = "Audit log"
    show_title = "Audit event"
    add_title = "Add audit event"
    edit_title = "Edit audit event"
    datamodel = SQLAInterface(AuditEvent)
    # Append-only: list and show, nothing that adds, edits or deletes.
    base_permissions = ["can_list", "can_show"]
    base_order = ("id", "desc")
    page_size = 50
    list_columns = ["ts", "actor", "action", "object_type", "object_label", "source"]
    show_columns = ["ts", "actor", "action", "object_type", "object_id", "object_label",
                    "changes", "source", "note"]
    search_columns = ["actor", "action", "object_type", "object_label", "ts"]
    label_columns = {"ts": "When (UTC)", "object_label": "Object", "object_type": "Type"}
    formatters_columns = {"changes": _pretty}


appbuilder.add_view(
    AuditEventModelView,
    "Audit log",
    icon="fa-list-alt",
    category="Logs",
    category_icon="fa-history",
)
