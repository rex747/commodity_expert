# logger.py
# Thread-safe logger ported from logger.h
# ИЗМЕНЕНИЯ (надёжность): хендлеры закрываются перед очисткой (нет утечки
# дескрипторов); propagate=False (нет дублей через root); создание файлового
# хендлера защищено — при сбое ФС логгер работает в консольном режиме.
from __future__ import annotations

import logging
import sys
from threading import Lock

from config import get_log_path, initialize_paths


class AppLogger:
    """Thread-safe file + console logger."""

    def __init__(self, filename: str = "worker.log") -> None:
        initialize_paths()
        self._lock = Lock()
        self._log_file = get_log_path() / filename
        self._logger = logging.getLogger("CommodityExpert")
        self._logger.setLevel(logging.DEBUG)
        # Не передаём записи в root-логгер: исключаем дублирование вывода.
        self._logger.propagate = False

        # Закрываем старые хендлеры перед очисткой (защита от утечки FD).
        for h in list(self._logger.handlers):
            try:
                h.close()
            except Exception:
                pass
        self._logger.handlers.clear()

        fmt = logging.Formatter(
            "[%(asctime)s] [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        # Файловый хендлер может не создаться (права/ФС) — не роняем процесс.
        try:
            fh = logging.FileHandler(self._log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            fh.setLevel(logging.DEBUG)
            self._logger.addHandler(fh)
        except OSError as exc:
            print(
                f"[logger] WARNING: file log unavailable ({exc}); "
                f"console-only mode",
                file=sys.stderr,
            )

        ch = logging.StreamHandler(sys.stdout)
        ch.setFormatter(fmt)
        ch.setLevel(logging.INFO)
        self._logger.addHandler(ch)

    def _log(self, level: int, message: str) -> None:
        with self._lock:
            self._logger.log(level, message)

    def debug(self, msg: str) -> None:
        self._log(logging.DEBUG, msg)

    def info(self, msg: str) -> None:
        self._log(logging.INFO, msg)

    def warning(self, msg: str) -> None:
        self._log(logging.WARNING, msg)

    def error(self, msg: str) -> None:
        self._log(logging.ERROR, msg)

    def critical(self, msg: str) -> None:
        self._log(logging.CRITICAL, msg)


# Global instance (mirrors g_logger)
g_logger = AppLogger("worker.log")
