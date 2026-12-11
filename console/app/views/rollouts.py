"""Logs -> Rollouts: actions on several devices, per batch and per device."""
from flask import abort, flash, g, redirect, url_for
from flask_appbuilder import BaseView, expose, has_access

from .. import actions, appbuilder, db, rollouts
from ..models.rollout import Rollout, RolloutStatus

LIMIT = 100


class RolloutsView(BaseView):
    route_base = "/rollouts"
    default_view = "index"

    @expose("/")
    @has_access
    def index(self):
        rows = db.session.query(Rollout).order_by(Rollout.id.desc()).limit(LIMIT).all()
        return self.render_template(
            "rollouts.html", title="Rollouts", actions=actions.ACTIONS,
            rows=[(r, rollouts.summary(r)) for r in rows],
            running=any(r.status == RolloutStatus.RUNNING for r in rows))

    @expose("/<int:rollout_id>")
    @has_access
    def show(self, rollout_id):
        rollout = db.session.get(Rollout, rollout_id) or abort(404)
        return self.render_template(
            "rollout.html", title=f"Rollout #{rollout.id}", rollout=rollout,
            action=actions.ACTIONS[rollout.action], summary=rollouts.summary(rollout),
            running=rollout.status == RolloutStatus.RUNNING,
            crumbs=[("Rollouts", url_for("RolloutsView.index"))])

    @expose("/<int:rollout_id>/stop", methods=["POST"])
    @has_access
    def stop(self, rollout_id):
        rollout = db.session.get(Rollout, rollout_id) or abort(404)
        if rollouts.stop(rollout, g.user.username):
            flash("Stopped: no further batches start, and the running tasks stop at "
                  "their next step. Steps already applied are not rolled back.", "info")
        else:
            flash("This rollout had already ended.", "warning")
        return redirect(url_for("RolloutsView.show", rollout_id=rollout.id))


appbuilder.add_view(RolloutsView, "Rollouts", icon="fa-cubes", category="Logs",
                    category_icon="fa-history")
