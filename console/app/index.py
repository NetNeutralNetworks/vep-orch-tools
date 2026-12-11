"""The home page is the fleet. On its own, without imports from the app: AppBuilder
needs it before the views (which need AppBuilder) can be imported."""
from flask import redirect, url_for
from flask_appbuilder import IndexView, expose


class FleetIndexView(IndexView):
    @expose("/")
    def index(self):
        return redirect(url_for("FleetView.index"))
