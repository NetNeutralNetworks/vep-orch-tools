"""Every view, imported once so its menu item and permissions are registered. The
order is the order of the menu."""
from . import fleet, rollouts, tasks, audit, settings  # noqa: F401, I001
