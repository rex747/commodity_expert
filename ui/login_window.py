# ui/login_window.py
"""
Functional port of login_window.h (phone + password, on-screen keyboard optional,
eye toggle, async login via QThread).

ИЗМЕНЕНИЕ (продакшн): в поле ввода пароля добавлена возможность вставки
пароля из буфера обмена:
  1) отдельная кнопка «Вставить» справа от поля пароля (для терминалов
     без физической клавиатуры);
  2) штатное сочетание Ctrl+V (QLineEdit поддерживает его нативно);
  3) штатное контекстное меню поля (пункт «Вставить»).
Сам пароль НИКОГДА не пишется в журнал — только длина вставленного значения.
Логика входа, сигналы, коды ошибок и интерфейс остальных элементов не изменены.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QMessageBox,
    QFormLayout,
    QWidget,
)

from auth_manager import g_auth
from logger import g_logger
from services import client_service
from string_utils import normalize_phone, trim


class LoginWorker(QThread):
    finished_ok = Signal(dict)
    finished_err = Signal(str, int)  # message, code

    def __init__(self, phone: str, password: str) -> None:
        super().__init__()
        self.phone = phone
        self.password = password

    def run(self) -> None:
        try:
            resp = client_service.login_by_phone(self.phone, self.password)
            if resp is None:
                self.finished_err.emit("Ошибка сети или сервер недоступен.", 0)
                return
            if not isinstance(resp, dict):
                self.finished_err.emit("Некорректный ответ сервера.", 0)
                return

            # Server error shapes from handleClientByPhone (server.cpp):
            #   404 {"error":"Client not found"}
            #   403 {"error":"...", "blocked": true}
            #   401 {"error":"Password required for staff login", "password_required": true}
            #   401 {"error":"Invalid password", "invalid_password": true}
            #   403 {"error":"Access denied: not a worker"}
            if resp.get("blocked") is True:
                self.finished_err.emit(
                    resp.get("error")
                    or "Учётная запись заблокирована. Обратитесь к администрации магазина.",
                    3,
                )
                return

            err = str(resp.get("error") or "")
            err_l = err.lower()
            if resp.get("invalid_password") or "invalid password" in err_l:
                self.finished_err.emit("Неверный пароль.", 4)
                return
            if resp.get("password_required") or "password required" in err_l:
                self.finished_err.emit(
                    "Для входа товароведа/директора требуется пароль.", 4
                )
                return
            if "not found" in err_l or err == "Client not found":
                self.finished_err.emit(
                    "Клиент не найден. Проверьте номер телефона "
                    "(нужен формат как в базе, обычно +7…).",
                    2,
                )
                return
            if "access denied" in err_l:
                self.finished_err.emit("Доступ запрещён для данной роли.", 4)
                return
            if err and not resp.get("access_token"):
                self.finished_err.emit(f"Ошибка сервера: {err}", 0)
                return

            # Success body (server.cpp):
            # id, name, phone, role, access_token, refresh_token, expires_at
            access = str(resp.get("access_token") or "")
            refresh = str(resp.get("refresh_token") or "")
            if not access:
                self.finished_err.emit("Не удалось получить токен авторизации.", 4)
                return

            expires_at = resp.get("expires_at")
            expires_in = None
            if isinstance(expires_at, (int, float)) and expires_at > 0:
                import time as _time

                expires_in = max(60, int(expires_at - _time.time()))
            else:
                expires_in = int(resp.get("expires_in") or 3600)

            g_auth.set_auth_tokens(access, refresh, expires_in)
            client_id = int(resp.get("id") or resp.get("client_id") or 0)
            # server returns "name", not "full_name"
            full_name = str(
                resp.get("name")
                or resp.get("full_name")
                or resp.get("fio")
                or ""
            )
            role = str(resp.get("role") or "worker")
            phone = str(resp.get("phone") or self.phone)
            g_auth.set_logged_in(True, client_id, full_name, phone)
            g_auth.set_role(role)
            self.finished_ok.emit(resp)
        except Exception as e:
            g_logger.error(f"LoginWorker exception: {e}")
            self.finished_err.emit(f"Ошибка: {e}", 0)


class LoginWindow(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Вход товароведа — Магазин «Добро»")
        self.setMinimumSize(420, 360)
        self.setModal(True)
        self._worker: LoginWorker | None = None
        self._success = False
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setSpacing(16)
        layout.setContentsMargins(32, 32, 32, 32)

        title = QLabel("Вход в систему")
        title.setObjectName("titleLabel")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(12)

        self.phone_edit = QLineEdit()
        self.phone_edit.setPlaceholderText("+7 ___ ___-__-__")
        self.phone_edit.setMaxLength(15)
        form.addRow("Телефон:", self.phone_edit)

        pass_row = QHBoxLayout()
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setPlaceholderText("Пароль")
        # Штатное контекстное меню QLineEdit содержит пункт «Вставить»
        # (Copy/Cut в режиме Password отключены Qt автоматически).
        # Явно фиксируем политику, чтобы вставка из буфера была доступна
        # и по правому клику мыши.
        self.password_edit.setContextMenuPolicy(
            Qt.ContextMenuPolicy.DefaultContextMenu
        )
        self.password_edit.setToolTip(
            "Пароль можно ввести вручную, вставить кнопкой «Вставить», "
            "сочетанием Ctrl+V или через контекстное меню поля."
        )

        # Кнопка вставки пароля из буфера обмена (для терминалов без клавиатуры).
        self.paste_btn = QPushButton("Вставить")
        self.paste_btn.setObjectName("secondaryBtn")
        self.paste_btn.setFixedWidth(90)
        self.paste_btn.setToolTip("Вставить пароль из буфера обмена")
        self.paste_btn.clicked.connect(self._on_paste_password)

        self.eye_btn = QPushButton("👁")
        self.eye_btn.setFixedWidth(40)
        self.eye_btn.setCheckable(True)
        self.eye_btn.toggled.connect(self._toggle_password)

        pass_row.addWidget(self.password_edit)
        pass_row.addWidget(self.paste_btn)
        pass_row.addWidget(self.eye_btn)
        form.addRow("Пароль:", pass_row)

        layout.addLayout(form)

        self.status_label = QLabel("")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.submit_btn = QPushButton("Войти")
        self.submit_btn.clicked.connect(self._on_submit)
        layout.addWidget(self.submit_btn)

        self.password_edit.returnPressed.connect(self._on_submit)
        self.phone_edit.returnPressed.connect(
            lambda: self.password_edit.setFocus()
        )

    def _toggle_password(self, checked: bool) -> None:
        if checked:
            self.password_edit.setEchoMode(QLineEdit.EchoMode.Normal)
        else:
            self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)

    def _on_paste_password(self) -> None:
        """
        Вставка пароля из буфера обмена.
        - содержимое буфера НЕ журналируется (только длина);
        - концевые пробелы/переводы строк убираются (trim), внутренние
          символы CR/LF удаляются, так как поле пароля однострочное;
        - все ошибки перехватываются и показываются в status_label.
        """
        try:
            clipboard = QApplication.clipboard()
            if clipboard is None:
                g_logger.error("Paste password: clipboard unavailable")
                self.status_label.setText("Буфер обмена недоступен.")
                return
            raw = clipboard.text()
            if not raw:
                g_logger.warning("Paste password: clipboard is empty")
                self.status_label.setText(
                    "Буфер обмена пуст — скопируйте пароль и повторите."
                )
                return
            password = trim(raw).replace("\r", "").replace("\n", "")
            if not password:
                g_logger.warning("Paste password: clipboard has no usable text")
                self.status_label.setText(
                    "В буфере обмена нет текста пароля."
                )
                return
            self.password_edit.setText(password)
            self.password_edit.setCursorPosition(len(password))
            self.password_edit.setFocus()
            # В журнал пишется ТОЛЬКО длина, никогда сам пароль.
            g_logger.info(
                f"Password pasted from clipboard (length={len(password)})"
            )
            self.status_label.setText("Пароль вставлен из буфера обмена.")
        except Exception as e:
            g_logger.error(f"Paste password exception: {e}")
            self.status_label.setText(f"Не удалось вставить пароль: {e}")

    def _on_submit(self) -> None:
        phone = normalize_phone(self.phone_edit.text())
        password = trim(self.password_edit.text())
        # C++ normalizePhone returns "" if length < 11 (including leading +)
        if not phone:
            self.status_label.setText(
                "Неверный формат телефона. Пример: +79001234567"
            )
            return
        if not password:
            self.status_label.setText("Введите пароль.")
            return
        g_auth.set_login_attempted(True, phone)
        self.submit_btn.setEnabled(False)
        self.status_label.setText("Выполняется вход…")
        self._worker = LoginWorker(phone, password)
        self._worker.finished_ok.connect(self._on_ok)
        self._worker.finished_err.connect(self._on_err)
        self._worker.start()

    def _on_ok(self, resp: dict) -> None:
        self._success = True
        self.status_label.setText("Вход выполнен успешно.")
        g_logger.info(
            f"Login success role={g_auth.get_role()} phone={g_auth.get_phone()}"
        )
        self.accept()

    def _on_err(self, message: str, code: int) -> None:
        self.submit_btn.setEnabled(True)
        self.status_label.setText(message)
        g_logger.warning(f"Login failed code={code}: {message}")

    def show_modal(self) -> bool:
        self.exec()
        return self._success
