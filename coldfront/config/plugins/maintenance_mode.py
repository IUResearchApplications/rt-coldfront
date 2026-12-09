import pathlib

from coldfront.config.base import INSTALLED_APPS, MIDDLEWARE
from coldfront.config.env import ENV, PROJECT_ROOT

INSTALLED_APPS += [
    "coldfront.plugins.maintenance_mode",
]

MIDDLEWARE += ["coldfront.plugins.maintenance_mode.middleware.MaintenanceModeMiddleware"]


MAINTENANCE_MODE_BASE_DIR = ENV.str("MAINTENANCE_MODE_BASE_DIR", default=PROJECT_ROOT("var/maintenance_mode"))

# Where generate_maintenance_page writes the static HTML. Defaults next to the flag file; override to serve it from a
# different location (e.g. a static volume the reverse proxy serves).
MAINTENANCE_MODE_HTML_PATH = ENV.str(
    "MAINTENANCE_MODE_HTML_PATH",
    default=str(pathlib.Path(MAINTENANCE_MODE_BASE_DIR) / "maintenance.html"),
)
