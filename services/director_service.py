# services/director_service.py
# Director panel API from director_window.h

from __future__ import annotations

from typing import Optional

from api_client import g_api
from auth_manager import g_auth
from logger import g_logger
from models import DirectorStats


def _token() -> str:
    return g_auth.get_auth_token()


def fetch_stats() -> Optional[DirectorStats]:
    resp = g_api.get("/api/v1/director/stats", auth_token=_token())
    if not resp or not isinstance(resp, dict):
        g_logger.error("director/stats failed or empty")
        return None
    return DirectorStats.from_json(resp)


def block_client(
    client_id: int, blocked: bool, block_reason: str = ""
) -> Optional[dict]:
    body = {
        "client_id": client_id,
        "blocked": blocked,
        "block_reason": block_reason[:1000],  # MAX_BLOCK_REASON_LENGTH
    }
    g_logger.info(
        f"block_client id={client_id} blocked={blocked} reason_len={len(block_reason)}"
    )
    return g_api.post("/api/v1/director/block_client", body, auth_token=_token())
