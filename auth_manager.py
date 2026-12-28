# auth_manager.py
# Port of auth_manager.h — JWT, refresh, TOTP, role/phone state.
# All locking preserved via threading.RLock to avoid races.
# ИЗМЕНЕНИЯ: все state-поля (включая _login_attempted/_last_attempt_phone)
# читаются/пишутся только под _state_lock; int(expires_in) защищён;
# TOTP при пустом токене логирует предупреждение.
from __future__ import annotations

import time
from dataclasses import dataclass
from threading import RLock
from typing import Optional

from api_client import g_api
from logger import g_logger


@dataclass
class AuthToken:
    access_token: str = ""
    refresh_token: str = ""
    expires_at: int = 0  # unix seconds

    def is_valid(self) -> bool:
        # 60-second safety margin (exact from original)
        return time.time() < (self.expires_at - 60)


class AuthManager:
    def __init__(self) -> None:
        self._token: Optional[AuthToken] = None
        self._token_lock = RLock()
        self._refresh_lock = RLock()
        self._state_lock = RLock()
        self._phone: str = ""
        self._role: str = ""
        self._is_logged_in: bool = False
        self._client_id: int = 0
        self._full_name: str = ""
        self._login_attempted: bool = False
        self._last_attempt_phone: str = ""

    # ------------------------------------------------------------------
    # Token management
    # ------------------------------------------------------------------
    def set_auth_tokens(
        self, access: str, refresh: str, expires_in: int | None = None
    ) -> None:
        exp = int(time.time()) + (expires_in or 3600)
        with self._token_lock:
            self._token = AuthToken(access, refresh, exp)
        g_logger.info("Auth tokens set")

    def get_auth_token(self) -> str:
        with self._token_lock:
            if self._token and self._token.is_valid():
                return self._token.access_token
        # try refresh
        if self.refresh_access_token():
            with self._token_lock:
                if self._token:
                    return self._token.access_token
        return ""

    def refresh_access_token(self) -> bool:
        with self._refresh_lock:
            with self._token_lock:
                if self._token and self._token.is_valid():
                    return True
                if not self._token or not self._token.refresh_token:
                    return False
                refresh_tok = self._token.refresh_token
            g_logger.info("[refreshAccessToken] Starting token refresh...")
            resp = g_api.post(
                "/api/v1/auth/refresh",
                {"refresh_token": refresh_tok},
            )
            if not resp or not isinstance(resp, dict):
                g_logger.error("Token refresh failed: empty response")
                return False
            access = resp.get("access_token") or resp.get("accessToken") or ""
            new_refresh = (
                resp.get("refresh_token")
                or resp.get("refreshToken")
                or refresh_tok
            )
            expires_raw = resp.get("expires_in") or resp.get("expiresIn") or 3600
            if not access:
                g_logger.error("Token refresh failed: no access_token in response")
                return False
            # Guarded parse: мусорное значение сервера не убивает рабочий поток.
            try:
                expires_in = int(expires_raw)
            except (TypeError, ValueError):
                g_logger.warning(
                    f"Token refresh: invalid expires_in={expires_raw!r}, "
                    f"fallback 3600"
                )
                expires_in = 3600
            with self._token_lock:
                self._token = AuthToken(
                    access, new_refresh, int(time.time()) + expires_in
                )
            g_logger.info("Token refresh succeeded")
            return True

    def is_authenticated(self) -> bool:
        with self._token_lock:
            return bool(self._token and self._token.is_valid())

    def logout(self) -> None:
        with self._token_lock:
            self._token = None
        with self._state_lock:
            self._phone = ""
            self._role = ""
            self._is_logged_in = False
            self._client_id = 0
            self._full_name = ""
            self._login_attempted = False
            self._last_attempt_phone = ""
        g_logger.info("Logged out")

    # ------------------------------------------------------------------
    # Login state
    # ------------------------------------------------------------------
    def set_logged_in(
        self,
        logged: bool,
        client_id: int = 0,
        full_name: str = "",
        phone: str = "",
    ) -> None:
        with self._state_lock:
            self._is_logged_in = logged
            self._client_id = client_id
            self._full_name = full_name
            if phone:
                self._phone = phone
        g_logger.info(
            f"Login state set: logged={logged}, clientId={client_id}, name={full_name}"
        )

    def is_logged_in(self) -> bool:
        with self._state_lock:
            return self._is_logged_in

    def get_client_id(self) -> int:
        with self._state_lock:
            return self._client_id

    def get_full_name(self) -> str:
        with self._state_lock:
            return self._full_name

    def get_phone(self) -> str:
        with self._state_lock:
            return self._phone

    def set_role(self, role: str) -> None:
        with self._state_lock:
            self._role = role
        g_logger.info(f"AuthManager::setRole: role={role}")

    def get_role(self) -> str:
        with self._state_lock:
            return self._role

    def set_login_attempted(self, attempted: bool, phone: str = "") -> None:
        with self._state_lock:
            self._login_attempted = attempted
            self._last_attempt_phone = phone if phone else ""
            last = self._last_attempt_phone
        g_logger.info(
            f"AuthManager::setLoginAttempted: {attempted}, phone={last}"
        )

    def was_login_attempted(self) -> bool:
        with self._state_lock:
            return self._login_attempted

    def get_last_attempt_phone(self) -> str:
        with self._state_lock:
            return self._last_attempt_phone

    # ------------------------------------------------------------------
    # TOTP helpers (endpoints from auth_manager.h)
    # ------------------------------------------------------------------
    def setup_totp(self) -> Optional[dict]:
        token = self.get_auth_token()
        if not token:
            g_logger.warning("setup_totp: empty auth token, request will be unauthenticated")
        return g_api.post("/api/v1/auth/totp/setup", {}, auth_token=token)

    def verify_totp(self, code: str) -> Optional[dict]:
        token = self.get_auth_token()
        if not token:
            g_logger.warning("verify_totp: empty auth token, request will be unauthenticated")
        return g_api.post(
            "/api/v1/auth/totp/verify",
            {"code": code},
            auth_token=token,
        )


g_auth = AuthManager()
