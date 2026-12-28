#!/usr/bin/env python3
# main.py
# Entry point — functional port of main.cpp / main_cpp.txt
#
# Flow (exact from original):
#   1. Init paths & HTTPS client
#   2. Show LoginWindow
#   3. If role == "director" -> DirectorWindow
#   4. Else -> WorkerWindow
# ИЗМЕНЕНИЕ (надёжность): верхнеуровневый перехват исключений — любой сбой
# фиксируется в журнале и показывается пользователю, а не убивает киоск молча.
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from api_client import g_api
from auth_manager import g_auth
from config import initialize_paths
from logger import g_logger
from ui.login_window import LoginWindow
from ui.director_window import DirectorWindow
from ui.worker_window import WorkerWindow
from ui.styles import APP_STYLESHEET


def main() -> int:
    try:
        initialize_paths()
        g_logger.info("WorkerApp started (Python)")
        app = QApplication(sys.argv)
        app.setApplicationName("CommodityExpert")
        app.setOrganizationName("ShopDobro")
        app.setStyle("Fusion")
        app.setStyleSheet(APP_STYLESHEET)

        if not g_api.initialize():
            g_logger.error("HTTPS client initialization failed")
            QMessageBox.critical(
                None, "Ошибка", "Не удалось инициализировать HTTPS клиент"
            )
            return 1

        login = LoginWindow()
        if not login.show_modal():
            g_logger.info("Login cancelled or failed, exiting WorkerApp")
            QMessageBox.information(
                None,
                "Внимание",
                "Для работы товароведа требуется вход в систему.",
            )
            return 0

        g_logger.info("Login successful")
        phone = g_auth.get_phone()
        role = g_auth.get_role()
        g_logger.info(f"User phone after login: {phone}")
        g_logger.info(f"User role after login: {role}")

        if role == "director":
            g_logger.info(f"DIRECTOR DETECTED: role={role}, phone={phone}")
            QMessageBox.information(
                None,
                "Вход выполнен успешно",
                "Добро пожаловать, директор магазина!\n"
                "Открывается панель управления.",
            )
            window = DirectorWindow()
            window.show()
            code = app.exec()
            g_logger.info("DirectorApp shut down")
            return code

        g_logger.info(f"WORKER DETECTED: role={role}, phone={phone}")
        window = WorkerWindow()
        window.show()
        code = app.exec()
        g_logger.info("WorkerApp shut down")
        return code
    except Exception as exc:
        # Последний рубеж: логируем и показываем пользователю, не падаем молча.
        try:
            g_logger.critical(f"Unhandled exception in main: {exc}")
        except Exception:
            pass
        try:
            QMessageBox.critical(
                None, "Критическая ошибка", f"Непредвиденная ошибка:\n{exc}"
            )
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
