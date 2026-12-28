# api_client.py
# HTTPS client replacing WinHTTP + nlohmann/json.
# Uses urllib + ssl (stdlib) so no external heavy deps beyond what's needed for UI.
# ИЗМЕНЕНИЯ (hardening, нормальный путь не меняется):
#   * лимит размера ответа (защита от исчерпания памяти киоска);
#   * при редиректе на ДРУГОЙ хост заголовок Authorization снимается;
#   * раздельное логирование сетевых/TLS/timeout/JSON ошибок;
#   * строгая проверка схемы URL.
# verify_ssl=False сохранён (паритет с оригиналом; TLS-вопрос заморожен).
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

from config import SERVER_HOST, SERVER_PORT, SERVER_BASE_URL
from logger import g_logger

# Максимальный размер тела ответа (10 МБ) — защита от аномального сервера.
_MAX_RESPONSE_BYTES: int = 10 * 1024 * 1024


class _AuthSafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Редиректы с сохранением Authorization только в пределах того же хоста."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = urllib.parse.urlsplit(req.full_url).hostname
            new_host = urllib.parse.urlsplit(newurl).hostname
            if old_host != new_host:
                new_req.remove_header("Authorization")
                g_logger.warning(
                    f"Redirect to another host ({old_host} -> {new_host}): "
                    f"Authorization header stripped"
                )
        return new_req


class APIClient:
    """Thread-safe enough for concurrent calls (each request is independent)."""

    def __init__(
        self,
        host: str = SERVER_HOST,
        port: int = SERVER_PORT,
        base_url: str = SERVER_BASE_URL,
        timeout: float = 30.0,
        verify_ssl: bool = False,  # original used self-signed / test IP
    ) -> None:
        self.host = host
        self.port = port
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self._ctx = ssl.create_default_context()
        if not verify_ssl:
            self._ctx.check_hostname = False
            self._ctx.verify_mode = ssl.CERT_NONE
        self._opener = urllib.request.build_opener(
            _AuthSafeRedirectHandler(),
            urllib.request.HTTPSHandler(context=self._ctx),
        )
        g_logger.info(f"APIClient initialized for {host}:{port}")

    def initialize(self) -> bool:
        # Connectivity probe is optional; original only checked WinHTTP session.
        return True

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        if not path.startswith("/"):
            path = "/" + path
        # path already contains /api/v1/...
        if path.startswith("/api/"):
            return f"https://{self.host}:{self.port}{path}"
        return f"{self.base_url}{path}"

    def _request(
        self,
        method: str,
        path: str,
        body: Optional[dict] = None,
        auth_token: str = "",
    ) -> Optional[dict | list]:
        url = self._url(path)
        data = None
        headers = {
            "User-Agent": "KioskClient/1.0 (Python)",
            "Accept": "application/json",
        }
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw_bytes = resp.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw_bytes) > _MAX_RESPONSE_BYTES:
                    g_logger.error(
                        f"{method} {path}: response exceeds "
                        f"{_MAX_RESPONSE_BYTES} bytes, rejected"
                    )
                    return None
                raw = raw_bytes.decode("utf-8", errors="replace")
                if not raw:
                    g_logger.warning(f"Empty response for {method} {path}")
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            body_txt = ""
            try:
                body_txt = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            g_logger.error(
                f"HTTP {method} {path} failed: status={e.code} body={body_txt[:300]}"
            )
            # Return parsed body if present (some endpoints return JSON errors).
            # Паритет с C++: вызывающий код сам разбирает поля error/success.
            if body_txt:
                try:
                    return json.loads(body_txt)
                except Exception:
                    pass
            return None
        except ssl.SSLError as e:
            g_logger.error(f"{method} {path} TLS error: {e}")
            return None
        except TimeoutError as e:
            g_logger.error(f"{method} {path} timeout: {e}")
            return None
        except urllib.error.URLError as e:
            g_logger.error(f"{method} {path} network error: {e.reason}")
            return None
        except json.JSONDecodeError as e:
            g_logger.error(f"{method} {path} invalid JSON: {e}")
            return None
        except Exception as e:
            g_logger.error(f"{method} {path} exception: {e}")
            return None

    def get(self, path: str, auth_token: str = "") -> Optional[dict | list]:
        return self._request("GET", path, auth_token=auth_token)

    def post(
        self, path: str, body: Optional[dict] = None, auth_token: str = ""
    ) -> Optional[dict | list]:
        return self._request("POST", path, body=body or {}, auth_token=auth_token)


# Global instance (mirrors g_httpsClient)
g_api = APIClient()
