# models.py
# Data structures inferred from JSON usage in the original headers.
# ИЗМЕНЕНИЕ (продакшн, по факт-чекингу сервера server.cpp::handleAddItemsBatch):
# сервер ОТВЕРГАЕТ batch-запрос, если в каждой позиции отсутствуют
# client_percent и store_percent (сумма должна быть 100).
# Поэтому в ItemRow добавлены два поля комиссии, а to_api_dict()
# передаёт их серверу. Значения вычисляются в ui/worker_window.py
# ТОЧНО по оригинальной CommissionCalc::calculateByPrice
# (receipt_printer.h): >50000 -> 80/20, >=7001 -> 70/30, >=1 -> 50/50,
# иначе 0/0 (комитент/магазин). Математика не изменена.
# ИЗМЕНЕНИЕ (надёжность): все числовые конверсии из JSON защищены —
# мусорное значение сервера не убивает рабочий поток ValueError.
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from logger import g_logger


def _safe_int(value: Any, default: int = 0, field_name: str = "") -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        g_logger.warning(f"models: invalid int for '{field_name}': {value!r}")
        return default


def _safe_float(value: Any, default: float = 0.0, field_name: str = "") -> float:
    try:
        return float(value or default)
    except (TypeError, ValueError):
        g_logger.warning(f"models: invalid float for '{field_name}': {value!r}")
        return default


@dataclass
class Ticket:
    ticket_number: str = ""
    client_id: int = 0
    client_name: str = ""
    phone: str = ""
    queue_type: str = ""
    status: str = ""
    created_at: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: dict) -> "Ticket":
        return cls(
            ticket_number=str(data.get("ticket_number", "")),
            client_id=_safe_int(data.get("client_id"), 0, "client_id"),
            client_name=str(
                data.get("client_name")
                or data.get("full_name")
                or data.get("fio")
                or ""
            ),
            phone=str(data.get("phone", "")),
            queue_type=str(data.get("queue_type", "")),
            status=str(data.get("status", "")),
            created_at=str(data.get("created_at", "")),
            raw=data,
        )


@dataclass
class ItemRow:
    number: int = 0
    description: str = ""
    price: float = 0.0
    qty: float = 1.0
    condition: str = ""
    note: str = ""
    client_amount: float = 0.0
    store_amount: float = 0.0
    estimated_price: float = 0.0
    # Обязательные сервером поля комиссии (server.cpp::handleAddItemsBatch).
    # Заполняются в ui/worker_window.py::_on_item_add по CommissionCalc.
    client_percent: float = 0.0
    store_percent: float = 0.0

    def to_api_dict(self) -> dict:
        return {
            "description": self.description,
            "estimated_price": self.price,
            "quantity": self.qty,
            "condition": self.condition,
            "note": self.note,
            "client_amount": self.client_amount,
            "store_amount": self.store_amount,
            "client_percent": self.client_percent,
            "store_percent": self.store_percent,
        }


@dataclass
class ClientInfo:
    id: int = 0
    phone: str = ""
    full_name: str = ""
    last_name: str = ""
    first_name: str = ""
    middle_name: str = ""
    birth_date: str = ""
    passport_type: str = ""
    passport_series: str = ""
    passport_number: str = ""
    address: str = ""
    inn: str = ""
    blocked: bool = False
    block_reason: str = ""
    role: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: dict) -> "ClientInfo":
        fio = data.get("full_name") or data.get("fio") or ""
        parts = str(fio).split()
        return cls(
            id=_safe_int(data.get("id") or data.get("client_id"), 0, "id"),
            phone=str(data.get("phone", "")),
            full_name=str(fio),
            last_name=str(data.get("last_name") or (parts[0] if parts else "")),
            first_name=str(data.get("first_name") or (parts[1] if len(parts) > 1 else "")),
            middle_name=str(
                data.get("middle_name") or (parts[2] if len(parts) > 2 else "")
            ),
            birth_date=str(data.get("birth_date", "")),
            passport_type=str(data.get("passport_type", "")),
            passport_series=str(data.get("passport_series", "")),
            passport_number=str(data.get("passport_number", "")),
            address=str(data.get("address", "")),
            inn=str(data.get("inn", "")),
            blocked=bool(data.get("blocked") or data.get("is_blocked")),
            block_reason=str(data.get("block_reason", "")),
            role=str(data.get("role", "")),
            raw=data,
        )


@dataclass
class DirectorStats:
    total_clients: int = 0
    blocked_clients: int = 0
    total_workers: int = 0
    low_quality_count: int = 0
    expired_count: int = 0
    clients: list[dict] = field(default_factory=list)
    workers: list[dict] = field(default_factory=list)
    low_quality: list[dict] = field(default_factory=list)
    expired: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)

    @classmethod
    def from_json(cls, data: dict) -> "DirectorStats":
        return cls(
            total_clients=_safe_int(data.get("total_clients"), 0, "total_clients"),
            blocked_clients=_safe_int(data.get("blocked_clients"), 0, "blocked_clients"),
            total_workers=_safe_int(data.get("total_workers"), 0, "total_workers"),
            low_quality_count=_safe_int(data.get("low_quality_count"), 0, "low_quality_count"),
            expired_count=_safe_int(data.get("expired_count"), 0, "expired_count"),
            clients=list(data.get("clients") or []),
            workers=list(data.get("workers") or []),
            low_quality=list(data.get("low_quality") or data.get("low_quality_items") or []),
            expired=list(data.get("expired") or data.get("expired_items") or []),
            raw=data,
        )
