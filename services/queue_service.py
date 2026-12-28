# services/queue_service.py
# All queue-related API calls extracted from worker_window.h

from __future__ import annotations

from typing import Any, Optional

from api_client import g_api
from auth_manager import g_auth
from logger import g_logger
from models import Ticket


def _token() -> str:
    return g_auth.get_auth_token()


def fetch_waiting_tickets(queue_type: str) -> list[Ticket]:
    """
    Exact endpoints from original:
      first_time → /api/v1/queue/first_time/waiting
      trust      → /api/v1/queue/trust/waiting
      other      → /api/v1/queue/waiting?type=<type>
    """
    if queue_type == "first_time":
        path = "/api/v1/queue/first_time/waiting"
    elif queue_type == "trust":
        path = "/api/v1/queue/trust/waiting"
    else:
        path = f"/api/v1/queue/waiting?type={queue_type}"

    resp = g_api.get(path, auth_token=_token())
    if resp is None:
        return []
    items = resp if isinstance(resp, list) else resp.get("tickets") or resp.get("items") or []
    result = []
    for row in items:
        if isinstance(row, dict):
            result.append(Ticket.from_json(row))
    return result


def accept_ticket(queue_type: str, ticket_number: str, extra: Optional[dict] = None) -> Optional[dict]:
    if queue_type == "first_time":
        endpoint = "/api/v1/queue/first_time/accept"
    elif queue_type == "trust":
        endpoint = "/api/v1/queue/trust/accept"
    else:
        endpoint = "/api/v1/queue/accept"

    body: dict[str, Any] = {"ticket_number": ticket_number}
    if extra:
        body.update(extra)
    g_logger.info(f"accept_ticket {endpoint} {ticket_number}")
    return g_api.post(endpoint, body, auth_token=_token())


def serve_ticket(queue_type: str, ticket_number: str, extra: Optional[dict] = None) -> Optional[dict]:
    if queue_type == "first_time":
        endpoint = "/api/v1/queue/first_time/serve"
    elif queue_type == "trust":
        endpoint = "/api/v1/queue/trust/serve"
    else:
        endpoint = "/api/v1/queue/serve"

    body: dict[str, Any] = {"ticket_number": ticket_number}
    if extra:
        body.update(extra)
    g_logger.info(f"serve_ticket {endpoint} {ticket_number}")
    return g_api.post(endpoint, body, auth_token=_token())


def delete_ticket(queue_type: str, ticket_number: str) -> Optional[dict]:
    body = {"ticket_number": ticket_number, "queue_type": queue_type}
    g_logger.info(f"delete_ticket {ticket_number} type={queue_type}")
    return g_api.post("/api/v1/queue/delete_ticket", body, auth_token=_token())


def fetch_display_queue() -> Optional[dict | list]:
    return g_api.get("/api/v1/queue/display", auth_token=_token())
