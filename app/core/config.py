import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]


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


BASE_DIR = Path(load_setting("EMEDIX_PROJECT_ROOT", str(BACKEND_DIR.parent)))
FRONTEND_ORIGIN = load_setting("EMEDIX_FRONTEND_ORIGIN", "").rstrip("/")

# Database directories
PROTOS_DIR = Path(load_setting("EMEDIX_DB_DIR", str(BASE_DIR / "Protos")))
DATA_DIR = BASE_DIR / "Data"

# Database files
TEMPLATE_DB = PROTOS_DIR / load_setting("EMEDIX_TEMPLATE_DB_NAME", "TriSki.db")
PROFILE_DB = PROTOS_DIR / load_setting("EMEDIX_PROFILE_DB_NAME", "Profile.db")
PROFILE_MIRROR_DB = DATA_DIR / "DataPro.db"
