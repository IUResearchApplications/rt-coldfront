import logging
import pathlib

from django.conf import settings

logger = logging.getLogger(__name__)

MAINTENANCE_MODE_FILE_NAME = "maintenance_mode.on"

# The reverse proxy hard-stops every request while this file exists
PROXY_FLAG_FILE_NAME = "maintenance_on"


def _maintenance_file_path():
    return pathlib.Path(settings.MAINTENANCE_MODE_BASE_DIR).expanduser() / MAINTENANCE_MODE_FILE_NAME


def _proxy_flag_file_path():
    return _maintenance_file_path().parent / PROXY_FLAG_FILE_NAME


def get_maintenance_mode_status():
    return _maintenance_file_path().exists()


def set_maintenance_mode_status(status):
    maintenance_file = _maintenance_file_path()
    maintenance_file.parent.mkdir(parents=True, exist_ok=True)
    if status:
        maintenance_file.touch()
    else:
        maintenance_file.unlink(missing_ok=True)

    logger.info(f"Maintenance mode has been set to {status}")


def get_proxy_maintenance_flag():
    return _proxy_flag_file_path().exists()


def set_proxy_maintenance_flag(status):
    proxy_flag = _proxy_flag_file_path()
    proxy_flag.parent.mkdir(parents=True, exist_ok=True)
    if status:
        proxy_flag.touch()
    else:
        proxy_flag.unlink(missing_ok=True)

    logger.info(f"Proxy maintenance flag has been set to {status}")
