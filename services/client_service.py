# services/client_service.py
# Client / committee / items API from worker_window.h & login_window.h

from __future__ import annotations

from typing import Any, Optional

from api_client import g_api
from auth_manager import g_auth
from logger import g_logger
from models import ClientInfo, ItemRow


def _token() -> str:
    return g_auth.get_auth_token()


def login_by_phone(phone: str, password: str) -> Optional[dict]:
    """
    Original uses /api/v1/clients/by_phone.
    Exact request body is not fully shown in the truncated header;
    phone + password is the standard pattern used by the UI.
    """
    body = {"phone": phone, "password": password}
    g_logger.info(f"login_by_phone phone={phone}")
    return g_api.post("/api/v1/clients/by_phone", body)


def search_clients(query: str = "", client_id: int = 0) -> list[ClientInfo]:
    if client_id > 0:
        path = f"/api/v1/clients/search?id={client_id}"
    else:
        path = f"/api/v1/clients/search?q={query}" if query else "/api/v1/clients/search?"
    resp = g_api.get(path, auth_token=_token())
    if resp is None:
        return []
    items = resp if isinstance(resp, list) else resp.get("clients") or resp.get("items") or []
    return [ClientInfo.from_json(x) for x in items if isinstance(x, dict)]


def get_client_by_id(client_id: int) -> Optional[ClientInfo]:
    resp = g_api.get(f"/api/v1/clients/by_id?id={client_id}", auth_token=_token())
    if not resp or not isinstance(resp, dict):
        return None
    data = resp.get("client") if "client" in resp else resp
    return ClientInfo.from_json(data) if isinstance(data, dict) else None


def get_client_items(client_id: int) -> list[dict]:
    resp = g_api.get(f"/api/v1/items?client_id={client_id}", auth_token=_token())
    if resp is None:
        return []
    if isinstance(resp, list):
        return resp
    return list(resp.get("items") or [])


def register_committee(data: dict) -> Optional[dict]:
    """POST /api/v1/clients/register_committee — first_time registration."""
    g_logger.info("register_committee")
    return g_api.post("/api/v1/clients/register_committee", data, auth_token=_token())


def register_client(data: dict) -> Optional[dict]:
    return g_api.post("/api/v1/clients/register", data, auth_token=_token())


def save_items_batch(client_id: int, items: list[ItemRow], extra: Optional[dict] = None) -> Optional[dict]:
    payload: dict[str, Any] = {
        "client_id": client_id,
        "items": [it.to_api_dict() for it in items],
    }
    if extra:
        payload.update(extra)
    g_logger.info(f"items/batch client_id={client_id} count={len(items)}")
    return g_api.post("/api/v1/items/batch", payload, auth_token=_token())


def get_latest_appendix(client_id: int) -> Optional[dict]:
    return g_api.get(
        f"/api/v1/appendix/latest?client_id={client_id}", auth_token=_token()
    )


def get_next_appendix(client_id: int) -> Optional[dict]:
    return g_api.get(
        f"/api/v1/appendix/next?client_id={client_id}", auth_token=_token()
    )
