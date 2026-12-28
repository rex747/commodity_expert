# config.py
# Port of config.h — all values taken strictly from the original source.
# ИЗМЕНЕНИЕ (надёжность): initialize_paths() защищён от OSError; при
# недоступном LOCALAPPDATA используется аварийный fallback во временном
# каталоге с диагностикой в stderr (процесс не умирает до старта Qt).
# Ключи очередей приведены к точным литералам без хвостовых пробелов —
# именно их сравнивают ui/worker_window.py и services/queue_service.py.
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------
SERVER_HOST: str = "77.222.32.209"
SERVER_PORT: int = 8443  # for test
SERVER_BASE_URL: str = f"https://{SERVER_HOST}:{SERVER_PORT}/api/v1"

# ---------------------------------------------------------------------------
# Database (present in original config; client does not use them directly)
# ---------------------------------------------------------------------------
DB_HOST: str = "77.222.32.209"
DB_PORT: int = 5432
DB_NAME: str = "kiosk_db"
DB_USER: str = "kiosk_user"
DB_PASSWORD: str = "123"

# ---------------------------------------------------------------------------
# 1C Integration (present in original config)
# ---------------------------------------------------------------------------
ONEC_URL: str = "http://1c-server:1550/hs/exchange"
ONEC_USER: str = "1c_user"
ONEC_PASSWORD: str = "1c_password"

# ---------------------------------------------------------------------------
# Terminal / business rules (exact values from config.h)
# ---------------------------------------------------------------------------
MAX_ITEMS_GENERAL_QUEUE: int = 20
MAX_ITEMS_PAID_QUEUE: int = 20
PAID_ACCEPTANCE_PRICE: int = 200
EXPENSIVE_ITEM_THRESHOLD: int = 5000
TRUST_ACCEPTANCE_LIMIT: int = 1

# ---------------------------------------------------------------------------
# UI colours (RGB from config.h -> Qt-friendly hex)
# ---------------------------------------------------------------------------
PRIMARY_COLOR: str = "#4CAF50"       # RGB(76, 175, 80)
SECONDARY_COLOR: str = "#2196F3"     # RGB(33, 150, 243)
ACCENT_COLOR: str = "#FF5722"        # RGB(255, 87, 34)
BACK_BUTTON_COLOR: str = "#D32F2F"   # RGB(211, 47, 47)
BUTTON_HEIGHT: int = 60
BUTTON_MARGIN: int = 10

# ---------------------------------------------------------------------------
# Paths (mirror of SHGetFolderPathW + CSIDL_LOCAL_APPDATA)
# ---------------------------------------------------------------------------
# Аварийный override: устанавливается ТОЛЬКО при штатном пути, недоступном
# для записи. В нормальном режиме поведение идентично оригиналу.
_APP_DATA_FALLBACK: Optional[Path] = None


def get_app_data_path() -> Path:
    if _APP_DATA_FALLBACK is not None:
        return _APP_DATA_FALLBACK
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / "TerminalKiosk"
    return Path("C:/TerminalKiosk")


def get_log_path() -> Path:
    return get_app_data_path() / "logs"


def get_database_path() -> Path:
    return get_app_data_path() / "local.db"


def initialize_paths() -> None:
    """Создание каталогов данных/логов. Любая ошибка ФС перехватывается."""
    global _APP_DATA_FALLBACK
    try:
        get_log_path().mkdir(parents=True, exist_ok=True)
        get_app_data_path().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        # Штатный путь недоступен (ограниченная учётная запись киоска и т.п.).
        # Пробуем временный каталог, чтобы процесс жил и писал диагностику.
        try:
            fb = Path(tempfile.gettempdir()) / "TerminalKiosk"
            (fb / "logs").mkdir(parents=True, exist_ok=True)
            _APP_DATA_FALLBACK = fb
            print(
                f"[config] WARNING: app data path unavailable ({exc}); "
                f"fallback to {fb}",
                file=sys.stderr,
            )
        except OSError as exc2:
            print(
                f"[config] CRITICAL: no writable app data path ({exc}; {exc2})",
                file=sys.stderr,
            )


# ---------------------------------------------------------------------------
# Worker window mapping (phone -> window number)
# Full table was truncated in the downloaded config.h; extend as needed.
# ---------------------------------------------------------------------------
WORKER_WINDOW_MAPPING: dict[str, int] = {
    # Example entries — replace with real mapping from your deployment
    # "79001234567": 1,
}

# ---------------------------------------------------------------------------
# Queue type definitions (exact from WorkerWindow).
# Ключи БЕЗ хвостовых пробелов: worker_window/queue_service сравнивают
# строки "first_time"/"trust" дословно.
# ---------------------------------------------------------------------------
QUEUE_TYPES: list[tuple[str, str]] = [
    ("Общая очередь", "general"),
    ("В первый раз", "first_time"),
    ("+20 позиций", "extra_20"),
    ("На доверии", "trust"),
]

# ---------------------------------------------------------------------------
# Director
# ---------------------------------------------------------------------------
MAX_BLOCK_REASON_LENGTH: int = 1000
BLOCK_REASON_DIALOG_WIDTH: int = 480
BLOCK_REASON_DIALOG_HEIGHT: int = 320

# Refresh intervals (ms)
WORKER_REFRESH_INTERVAL_MS: int = 2000
DIRECTOR_REFRESH_INTERVAL_MS: int = 5000
