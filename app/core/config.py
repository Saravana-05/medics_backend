import os
import sys
from pathlib import Path

IS_FROZEN = getattr(sys, "frozen", False)
BUNDLE_DIR = Path(sys._MEIPASS) if IS_FROZEN else Path(__file__).resolve().parents[2]


def _desktop_project_root():
    directory = Path(sys.executable).resolve().parent
    if (directory / "Protos").is_dir() or not (directory.parent / "Protos").is_dir():
        return directory
    return directory.parent


BACKEND_DIR = _desktop_project_root() / "medics_backend" if IS_FROZEN else BUNDLE_DIR


def load_setting(name, default):
    configured_value = os.environ.get(name)
    if configured_value:
        return configured_value

    env_file = BACKEND_DIR / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() == name:
                configured_value = value.strip().strip('"').strip("'")
                if configured_value:
                    return configured_value

    return default


BASE_DIR = BACKEND_DIR.parent if IS_FROZEN else Path(load_setting("EMEDIX_PROJECT_ROOT", str(BACKEND_DIR.parent)))
FRONTEND_ORIGIN = load_setting("EMEDIX_FRONTEND_ORIGIN", "").rstrip("/")

# Database directories
PROTOS_DIR = BASE_DIR / "Protos" if IS_FROZEN else Path(load_setting("EMEDIX_DB_DIR", str(BASE_DIR / "Protos")))
DATA_DIR = BASE_DIR / "Data"

# Database files
TEMPLATE_DB = PROTOS_DIR / load_setting("EMEDIX_TEMPLATE_DB_NAME", "TriSki.db")
PROFILE_DB = PROTOS_DIR / load_setting("EMEDIX_PROFILE_DB_NAME", "Profile.db")
PROFILE_MIRROR_DB = DATA_DIR / "DataPro.db"
