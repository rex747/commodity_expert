# ui/worker_window.py
"""
=============================================================================
Functional modern port of worker_window.h
Preserves: queue types, accept/serve/delete, item input, first_time registration,
batch save, appendix, daily amount, client search, print.

ИСПРАВЛЕНИЯ (продакшн):
Выделение талона не сбрасывается автообновлением (_on_tickets).
В строке талона после номера — id комитента (_on_tickets).
Номер приложения отображается НАД "№" (appendix_label),
резервируется GET /api/v1/appendix/next и передаётся в items/batch.
"Состояние" всегда "состояние износа 30%" (readonly).
Enter-навигация: Наименование -> Цена -> Количество -> Примечание.
Защита от гонок и повторных нажатий; полное логгирование и обработка ошибок.
ПЕЧАТЬ (_after_items_saved): приложение к договору и ценники на каждую
единицу товара печатаются по receipt_printer.h / price_tag_printer.h
с серверными id (SHOP<id>). Кнопка разблокируется только после печати.
Редактирование позиций до сохранения: кнопка «Редактировать строку»
слева от «Удалить строку»; inline-редактирование ячеек отключено.
Обязательный ИНН физлица: валидатор [0-9]{0,12}, блокирующая проверка
ровно 12 ASCII-цифр; кнопка блокируется на время запроса; успех только
при валидном client_id; поля комитента очищаются при приёме/возврате.
finished рабочих QThread обрабатывается в GUI-потоке (queued).
Поиск клиента выполняется в фоновом ApiWorker (GUI не замораживается).
closeEvent корректно дожидается рабочие потоки.
Поля «Цена» и «Количество» — только целые значения: setDecimals(0).
При Enter-переходе каретка в КРАЙНЕМ ЛЕВОМ положении (позиция 0).
«Цена» отображается ПУСТОЙ при значении 0 (EmptyZeroPriceSpinBox).
Добавление позиции с пустой (нулевой) ценой блокируется.
Надпись «Приложение к договору № …» — ЖИРНАЯ и ЯРКО-ЧЁРНАЯ.
ФИО КОМИТЕНТА У ТОВАРОВЕДА ВО ВСЕХ ВИДАХ ОЧЕРЕДЕЙ: для общих очередей и
«На доверии» ФИО загружается фоном по client_id талона через
GET /api/v1/clients/search?id=... (client_service.search_clients),
для «В первый раз» — подставляется после «Сохранить комитента».
Устаревшие ответы отбрасываются по сверке client_id и режима страницы.
ФИО комитента передаётся в print_receipt() и печатается ЖИРНЫМ сразу
после строки «ИФНС РФ по г.Санкт-Петербургу №23» (см. print_service).
КОПИИ ПРИЛОЖЕНИЯ: 2 экземпляра ТОЛЬКО для очереди «В первый раз»
(комитент только что зарегистрирован в БД); во всех остальных очередях
и последующих случаях — 1 экземпляр (print_service.RECEIPT_COPIES_*).

ИСПРАВЛЕНИЕ ИНТЕРФЕЙСА (ТЕКУЩАЯ ЗАДАЧА):
21) Надпись «Комитент: Фамилия Имя Отчество» размещена ВНУТРИ блока
    «Позиция товара» (QGroupBox item_group) и стоит ПЕРВОЙ строкой его
    QFormLayout — непосредственно НАД строкой «Приложение к договору № …».
    Ранее надпись ошибочно добавлялась в левую колонку ВНЕ блока
    «Позиция товара» (над блоком «Данные комитента»). Теперь порядок
    строк блока: «Комитент: …» -> «Приложение к договору № …» -> «№» ->
    «Наименование» -> «Цена» -> «Количество» -> «Состояние» ->
    «Примечание» -> кнопки. Надпись жирная, ярко-чёрная, с переносом
    длинного ФИО (setWordWrap). Данные и логика не изменены.
=============================================================================
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from PySide6.QtCore import Qt, QTimer, QThread, Signal, QEvent, QRegularExpression
from PySide6.QtGui import QRegularExpressionValidator, QValidator
from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QComboBox,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QLineEdit,
    QDoubleSpinBox,
    QAbstractSpinBox,
    QFormLayout,
    QGroupBox,
    QStackedWidget,
    QMessageBox,
    QHeaderView,
    QAbstractItemView,
    QSplitter,
)

from auth_manager import g_auth
from api_client import g_api
from config import (
    QUEUE_TYPES,
    MAX_ITEMS_GENERAL_QUEUE,
    WORKER_REFRESH_INTERVAL_MS,
    WORKER_WINDOW_MAPPING,
    get_app_data_path,
)
from logger import g_logger
from models import ItemRow, Ticket
from services import client_service, queue_service, print_service
from string_utils import normalize_phone

# Константа поля "Состояние" — дословно из оригинала worker_window.h (ES_READONLY).
CONDITION_DEFAULT_TEXT = "состояние износа 30%"

# ИНН физлица: ровно 12 ASCII-цифр.
_INN_INPUT_RE = QRegularExpression("[0-9]{0,12}")
_INN_REQUIRED_LEN = 12


class EmptyZeroPriceSpinBox(QDoubleSpinBox):
    """
    QDoubleSpinBox, отображающий ПУСТОЕ поле вместо нуля/минимума.
    setSpecialValueText("") в Qt ОТКЛЮЧАЕТ спец-текст, поэтому переопределяем
    виртуальные методы преобразования текста/значения.
    """

    def textFromValue(self, value: float) -> str:
        if value == self.minimum():
            return ""
        return super().textFromValue(value)

    def valueFromText(self, text: str) -> float:
        stripped = (text or "").strip()
        if not stripped:
            return self.minimum()
        return super().valueFromText(stripped)

    def validate(self, text: str, pos: int):
        if not (text or "").strip():
            return (QValidator.State.Intermediate, text, pos)
        return super().validate(text, pos)


class RefreshWorker(QThread):
    """Фоновый запрос списка ожидающих талонов выбранной очереди."""

    tickets_ready = Signal(list)

    def __init__(self, queue_type: str) -> None:
        super().__init__()
        self.queue_type = queue_type

    def run(self) -> None:
        try:
            tickets = queue_service.fetch_waiting_tickets(self.queue_type)
        except Exception as e:
            g_logger.error(
                f"RefreshWorker: fetch_waiting_tickets('{self.queue_type}') exception: {e}"
            )
            return
        if tickets is None:
            g_logger.warning(f"RefreshWorker: empty response for '{self.queue_type}'")
            return
        g_logger.debug(
            f"RefreshWorker: '{self.queue_type}' fetched {len(tickets)} ticket(s)"
        )
        self.tickets_ready.emit(tickets)


class ApiWorker(QThread):
    """Generic one-shot API worker to keep UI thread free."""

    done = Signal(object)
    error = Signal(str)

    def __init__(self, fn, *args, **kwargs) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
            self.done.emit(result)
        except Exception as e:
            g_logger.error(f"ApiWorker: {getattr(self.fn, '__name__', self.fn)}: {e}")
            self.error.emit(str(e))


class WorkerWindow(QMainWindow):
    MODE_QUEUE = 0
    MODE_ITEMS = 1

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Товаровед — Магазин «СОВЕТСКИЙ»")
        self.resize(1280, 800)
        self._queue_type = QUEUE_TYPES[0][1]
        self._tickets: list[Ticket] = []
        self._selected: Optional[Ticket] = None
        self._current_client_id = 0
        self._temp_items: list[ItemRow] = []
        self._is_commit_saved = False
        self._workers: list[QThread] = []
        self._daily_amount = 0.0
        self._appendix_number = 0
        self._edit_index = -1
        # ФИО комитента, с товарами которого работает товаровед.
        # Изменяется ТОЛЬКО в GUI-потоке (сигналы ApiWorker.done) — гонки нет.
        self._current_client_name = ""
        self._build_ui()
        self._load_daily_amount()
        self._update_worker_name()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_tickets)
        self._timer.start(WORKER_REFRESH_INTERVAL_MS)
        self._refresh_tickets()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        header = QHBoxLayout()
        self.title_label = QLabel("Очередь товароведа")
        self.title_label.setObjectName("titleLabel")
        header.addWidget(self.title_label)
        header.addStretch()
        self.worker_name_label = QLabel("")
        header.addWidget(self.worker_name_label)
        self.daily_label = QLabel("Сумма за день: 0.00")
        header.addWidget(self.daily_label)
        root.addLayout(header)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Тип очереди:"))
        self.queue_combo = QComboBox()
        for name, qid in QUEUE_TYPES:
            self.queue_combo.addItem(name, qid)
        self.queue_combo.currentIndexChanged.connect(self._on_queue_changed)
        controls.addWidget(self.queue_combo)

        self.accept_btn = QPushButton("Принять")
        self.accept_btn.setObjectName("secondaryBtn")
        self.accept_btn.clicked.connect(self._on_accept)
        controls.addWidget(self.accept_btn)

        self.serve_btn = QPushButton("Обслужен (следующий)")
        self.serve_btn.clicked.connect(self._on_serve)
        controls.addWidget(self.serve_btn)

        self.delete_btn = QPushButton("Удалить талон")
        self.delete_btn.setObjectName("dangerBtn")
        self.delete_btn.clicked.connect(self._on_delete)
        controls.addWidget(self.delete_btn)

        self.search_btn = QPushButton("Поиск клиента")
        self.search_btn.clicked.connect(self._on_search_client)
        controls.addWidget(self.search_btn)

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self._refresh_tickets)
        controls.addWidget(self.refresh_btn)
        controls.addStretch()
        root.addLayout(controls)

        self.status_label = QLabel("Готово")
        self.status_label.setObjectName("statusLabel")
        root.addWidget(self.status_label)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, stretch=1)

        queue_page = QWidget()
        qp_layout = QVBoxLayout(queue_page)
        self.ticket_list = QListWidget()
        self.ticket_list.itemSelectionChanged.connect(self._on_ticket_selected)
        qp_layout.addWidget(self.ticket_list)
        self.stack.addWidget(queue_page)

        item_page = QWidget()
        ip_layout = QHBoxLayout(item_page)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_l = QVBoxLayout(left)

        self.commit_group = QGroupBox("Данные комитента (очередь «В первый раз»)")
        cg = QFormLayout(self.commit_group)
        self.commit_last = QLineEdit()
        self.commit_first = QLineEdit()
        self.commit_middle = QLineEdit()
        self.commit_birth = QLineEdit()
        self.commit_birth.setPlaceholderText("ДД.ММ.ГГГГ")
        self.commit_pass_type = QComboBox()
        self.commit_pass_type.addItems(["Паспорт РФ", "Иной документ"])
        self.commit_pass_series = QLineEdit()
        self.commit_pass_number = QLineEdit()
        self.commit_phone = QLineEdit()
        self.commit_address = QLineEdit()
        self.commit_inn = QLineEdit()
        self.commit_inn.setMaxLength(12)
        self.commit_inn.setPlaceholderText("12 цифр")
        self.commit_inn.setValidator(
            QRegularExpressionValidator(_INN_INPUT_RE, self.commit_inn)
        )
        cg.addRow("Фамилия:", self.commit_last)
        cg.addRow("Имя:", self.commit_first)
        cg.addRow("Отчество:", self.commit_middle)
        cg.addRow("Дата рождения:", self.commit_birth)
        cg.addRow("Документ:", self.commit_pass_type)
        cg.addRow("Серия:", self.commit_pass_series)
        cg.addRow("Номер:", self.commit_pass_number)
        cg.addRow("Телефон:", self.commit_phone)
        cg.addRow("Адрес:", self.commit_address)
        cg.addRow("ИНН:", self.commit_inn)
        commit_btns = QHBoxLayout()
        self.commit_save_btn = QPushButton("Сохранить комитента")
        self.commit_save_btn.clicked.connect(self._on_commit_save)
        self.commit_cancel_btn = QPushButton("Отмена")
        self.commit_cancel_btn.setObjectName("dangerBtn")
        self.commit_cancel_btn.clicked.connect(self._return_to_queue)
        commit_btns.addWidget(self.commit_save_btn)
        commit_btns.addWidget(self.commit_cancel_btn)
        cg.addRow(commit_btns)
        left_l.addWidget(self.commit_group)

        item_group = QGroupBox("Позиция товара")
        ig = QFormLayout(item_group)
        # ИСПРАВЛЕНИЕ ИНТЕРФЕЙСА (ЗАДАЧА): ФИО комитента — ВНУТРИ блока
        # «Позиция товара», ПЕРВОЙ строкой, непосредственно НАД строкой
        # «Приложение к договору № …». addRow(widget) занимает всю ширину
        # формы; setWordWrap переносит длинное ФИО, не обрезая его.
        self.client_fio_label = QLabel("Комитент: —")
        self.client_fio_label.setObjectName("statusLabel")
        self.client_fio_label.setStyleSheet("font-weight: bold; color: #000000;")
        self.client_fio_label.setWordWrap(True)
        ig.addRow(self.client_fio_label)
        # Номер приложения — строкой НИЖЕ ФИО и НАД номером позиции.
        self.appendix_label = QLabel("Приложение к договору: —")
        self.appendix_label.setObjectName("statusLabel")
        # Надпись «Приложение к договору № …» — ЖИРНАЯ и ЯРКО-ЧЁРНАЯ.
        self.appendix_label.setStyleSheet("font-weight: bold; color: #000000;")
        ig.addRow(self.appendix_label)
        self.item_number = QLineEdit()
        self.item_number.setReadOnly(True)
        self.item_desc = QLineEdit()
        # Только целочисленные значения и ПУСТОЕ поле вместо нуля.
        self.item_price = EmptyZeroPriceSpinBox()
        self.item_price.setMinimum(0)
        self.item_price.setMaximum(1_000_000)
        self.item_price.setDecimals(0)
        self.item_price.setSingleStep(1)
        self.item_qty = QDoubleSpinBox()
        self.item_qty.setMaximum(10_000)
        self.item_qty.setDecimals(0)
        self.item_qty.setSingleStep(1)
        self.item_qty.setValue(1)
        self.item_condition = QLineEdit()
        self.item_condition.setText(CONDITION_DEFAULT_TEXT)
        self.item_condition.setReadOnly(True)
        self.item_note = QLineEdit()
        ig.addRow("№:", self.item_number)
        ig.addRow("Наименование:", self.item_desc)
        ig.addRow("Цена:", self.item_price)
        ig.addRow("Количество:", self.item_qty)
        ig.addRow("Состояние:", self.item_condition)
        ig.addRow("Примечание:", self.item_note)
        item_btns = QHBoxLayout()
        self.item_add_btn = QPushButton("Добавить позицию")
        self.item_add_btn.clicked.connect(self._on_item_add)
        self.item_save_btn = QPushButton("Сохранить все позиции")
        self.item_save_btn.setObjectName("accentBtn")
        self.item_save_btn.clicked.connect(self._on_item_save)
        self.item_cancel_btn = QPushButton("Отмена ввода")
        self.item_cancel_btn.setObjectName("dangerBtn")
        self.item_cancel_btn.clicked.connect(self._return_to_queue)
        item_btns.addWidget(self.item_add_btn)
        item_btns.addWidget(self.item_save_btn)
        item_btns.addWidget(self.item_cancel_btn)
        ig.addRow(item_btns)
        left_l.addWidget(item_group)
        left_l.addStretch()
        splitter.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        self.items_table = QTableWidget(0, 6)
        self.items_table.setHorizontalHeaderLabels(
            ["№", "Наименование", "Кол-во", "Цена", "Состояние", "Примечание"]
        )
        self.items_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.items_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.items_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.items_table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        rl.addWidget(self.items_table)

        totals = QHBoxLayout()
        self.total_qty_label = QLabel("Кол-во: 0")
        self.total_price_label = QLabel("Сумма: 0.00")
        totals.addWidget(self.total_qty_label)
        totals.addWidget(self.total_price_label)
        totals.addStretch()
        self.item_edit_btn = QPushButton("Редактировать строку")
        self.item_edit_btn.setObjectName("secondaryBtn")
        self.item_edit_btn.setToolTip(
            "Выберите позицию в таблице и нажмите для её редактирования "
            "до сохранения всех позиций на сервер"
        )
        self.item_edit_btn.clicked.connect(self._on_edit_row)
        totals.addWidget(self.item_edit_btn)
        del_row_btn = QPushButton("Удалить строку")
        del_row_btn.setObjectName("dangerBtn")
        del_row_btn.clicked.connect(self._on_delete_row)
        totals.addWidget(del_row_btn)
        rl.addLayout(totals)

        splitter.addWidget(right)
        splitter.setSizes([480, 700])
        ip_layout.addWidget(splitter)
        self.stack.addWidget(item_page)

        # ---------------- Enter-навигация ----------------
        self._enter_fields = (
            self.commit_last,
            self.commit_first,
            self.commit_middle,
            self.commit_birth,
            self.commit_pass_series,
            self.commit_pass_number,
            self.commit_phone,
            self.commit_address,
            self.commit_inn,
            self.item_desc,
            self.item_price,
            self.item_qty,
            self.item_note,
        )
        for w in self._enter_fields:
            w.installEventFilter(self)
            if isinstance(w, QAbstractSpinBox):
                le = w.lineEdit()
                le.installEventFilter(self)
                le.returnPressed.connect(lambda s=w: self._advance_focus(s))
            elif isinstance(w, QLineEdit):
                w.returnPressed.connect(lambda f=w: self._advance_focus(f))

    # ------------------------------------------------------------------
    # Enter navigation
    # ------------------------------------------------------------------
    def _place_cursor_left(self, w) -> None:
        """Каретка в КРАЙНЕЕ ЛЕВОЕ положение (позиция 0), выделение снято."""
        try:
            if isinstance(w, QAbstractSpinBox):
                le = w.lineEdit()
                le.deselect()
                le.setCursorPosition(0)
            elif isinstance(w, QLineEdit):
                w.deselect()
                w.setCursorPosition(0)
        except Exception as e:
            g_logger.error(f"_place_cursor_left exception: {e}")

    def _advance_focus(self, current) -> None:
        """Перенос фокуса на следующую пригодную графу (аналог оригинала)."""
        nodes = self._enter_fields
        cur = current
        if isinstance(cur, QLineEdit):
            parent = cur.parentWidget()
            if parent in nodes:
                cur = parent
        try:
            idx = nodes.index(cur)
        except ValueError:
            return
        n = len(nodes)
        for step in range(1, n):
            cand = nodes[(idx + step) % n]
            if not cand.isVisible() or not cand.isEnabled():
                continue
            if isinstance(cand, QLineEdit) and cand.isReadOnly():
                continue
            # При Enter-переходе в «Цена» (режим добавления) поле ПУСТОЕ.
            if cand is self.item_price and self._edit_index < 0:
                self.item_price.setValue(self.item_price.minimum())
            cand.setFocus()
            self._place_cursor_left(cand)
            g_logger.debug(
                "Enter navigation: focus moved to next input field (cursor leftmost)"
            )
            return
        g_logger.warning("Enter navigation: no suitable next input field found")

    def eventFilter(self, obj, event) -> bool:
        if (
            event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            node = obj
            if isinstance(obj, QLineEdit):
                parent = obj.parentWidget()
                if parent in self._enter_fields:
                    node = parent
            if node in self._enter_fields:
                self._advance_focus(node)
                return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _track(self, w: QThread) -> None:
        """Регистрация рабочего потока. Очистка — ТОЛЬКО в GUI-потоке (queued)."""
        self._workers.append(w)
        w.finished.connect(
            lambda w=w: self._forget_worker(w),
            Qt.ConnectionType.QueuedConnection,
        )

    def _forget_worker(self, w: QThread) -> None:
        """GUI-поток: удаление завершённого воркера из списка (без гонок)."""
        try:
            if w in self._workers:
                self._workers.remove(w)
        except ValueError:
            pass
        w.deleteLater()

    def _window_number(self) -> int:
        phone = g_auth.get_phone()
        return WORKER_WINDOW_MAPPING.get(phone, 0)

    def _update_worker_name(self) -> None:
        name = g_auth.get_full_name() or g_auth.get_phone()
        win = self._window_number()
        self.worker_name_label.setText(f"{name}  |  окно {win}" if win else name)

    def _daily_file(self):
        return get_app_data_path() / f"daily_{datetime.now().strftime('%Y%m%d')}.txt"

    def _load_daily_amount(self) -> None:
        path = self._daily_file()
        try:
            if path.exists():
                self._daily_amount = float(path.read_text(encoding="utf-8").strip() or 0)
        except Exception as e:
            g_logger.error(f"load daily amount: {e}")
            self._daily_amount = 0.0
        self.daily_label.setText(f"Сумма за день: {self._daily_amount:.2f}")

    def _save_daily_amount(self) -> None:
        try:
            self._daily_file().write_text(str(self._daily_amount), encoding="utf-8")
        except Exception as e:
            g_logger.error(f"save daily amount: {e}")
        self.daily_label.setText(f"Сумма за день: {self._daily_amount:.2f}")

    def _clear_item_inputs(self) -> None:
        """Очистка полей ввода позиции (как после добавления в оригинале)."""
        self.item_desc.clear()
        self.item_price.setValue(0)
        self.item_qty.setValue(1)
        self.item_condition.setText(CONDITION_DEFAULT_TEXT)
        self.item_note.clear()

    def _clear_commit_inputs(self) -> None:
        """Очистка полей комитента: данные предыдущего клиента не протекают."""
        self.commit_last.clear()
        self.commit_first.clear()
        self.commit_middle.clear()
        self.commit_birth.clear()
        self.commit_pass_type.setCurrentIndex(0)
        self.commit_pass_series.clear()
        self.commit_pass_number.clear()
        self.commit_phone.clear()
        self.commit_address.clear()
        self.commit_inn.clear()

    def _exit_edit_mode(self) -> None:
        """Сброс режима редактирования: индекс и текст кнопки добавления."""
        if self._edit_index >= 0:
            g_logger.info(f"Edit mode exited: index={self._edit_index}")
        self._edit_index = -1
        self.item_add_btn.setText("Добавить позицию")

    # ------------------------------------------------------------------
    # ФИО комитента (надпись в блоке «Позиция товара» над «Приложение…»)
    # ------------------------------------------------------------------
    def _set_client_fio(self, name: str) -> None:
        """Фиксирует ФИО комитента в состоянии и в надписи блока ввода позиций."""
        self._current_client_name = (name or "").strip()
        if self._current_client_name:
            self.client_fio_label.setText(f"Комитент: {self._current_client_name}")
        else:
            self.client_fio_label.setText("Комитент: —")
        g_logger.info(f"Client FIO label updated: '{self._current_client_name}'")

    def _fetch_client_name(self, client_id: int) -> None:
        """
        Фоновая загрузка ФИО комитента по client_id через существующий
        GET /api/v1/clients/search?id=... (client_service.search_clients).
        Сервер в талонах общих очередей ФИО не передаёт, поэтому имя
        догружается отдельно; вызов НЕ блокирует GUI.
        """
        cid = client_id
        g_logger.info(f"Fetching client full name for client_id={cid}")

        def do_fetch():
            return client_service.search_clients(client_id=cid)

        w = ApiWorker(do_fetch)
        w.done.connect(lambda r: self._on_client_name_ready(r, cid))
        w.error.connect(lambda e: g_logger.error(f"client name fetch failed: {e}"))
        self._track(w)
        w.start()

    def _on_client_name_ready(self, results, client_id: int) -> None:
        """GUI-поток: применяет загруженное ФИО, если талон всё ещё текущий."""
        if self._current_client_id != client_id:
            g_logger.warning(
                f"Stale client name response discarded: client_id={client_id}, "
                f"current={self._current_client_id}"
            )
            return
        if self.stack.currentIndex() != self.MODE_ITEMS:
            g_logger.debug("Client name response ignored: not in item mode")
            return
        name = ""
        try:
            if isinstance(results, list) and results:
                first = results[0]
                if isinstance(first, dict):
                    name = str(first.get("full_name") or "").strip()
                else:
                    name = str(getattr(first, "full_name", "") or "").strip()
        except Exception as e:
            g_logger.error(f"_on_client_name_ready parse exception: {e}")
            name = ""
        if name:
            self._set_client_fio(name)
        else:
            g_logger.warning(
                f"Client full name NOT found for client_id={client_id}"
            )
            self._set_client_fio("")

    # ------------------------------------------------------------------
    # Appendix number
    # ------------------------------------------------------------------
    def _reserve_appendix(self, client_id: int) -> None:
        if client_id <= 0:
            g_logger.debug("reserve appendix skipped: client_id <= 0")
            return
        cid = client_id
        g_logger.info(f"Reserving appendix number for client_id={cid}")

        def do_reserve():
            return g_api.get(
                f"/api/v1/appendix/next?client_id={cid}",
                auth_token=g_auth.get_auth_token(),
            )

        w = ApiWorker(do_reserve)
        w.done.connect(lambda r: self._apply_appendix(r, cid))
        w.error.connect(lambda e: g_logger.error(f"appendix/next failed: {e}"))
        self._track(w)
        w.start()

    def _apply_appendix(self, resp, client_id: int) -> None:
        if self.stack.currentIndex() != self.MODE_ITEMS:
            g_logger.debug("appendix response ignored: not in item mode")
            return
        if self._current_client_id != client_id:
            g_logger.debug("appendix response ignored: client changed")
            return
        num = 0
        if isinstance(resp, dict):
            try:
                num = int(resp.get("appendix_number") or 0)
            except (TypeError, ValueError) as e:
                g_logger.error(f"appendix_number parse error: {e}")
                num = 0
        if num > 0:
            self._appendix_number = num
            self.appendix_label.setText(f"Приложение к договору № {num}")
            g_logger.info(f"Appendix reserved: {num} client_id={client_id}")
        else:
            self._appendix_number = 0
            self.appendix_label.setText("Приложение к договору: Загрузка...")
            g_logger.warning(f"Appendix NOT reserved client_id={client_id}")

    # ------------------------------------------------------------------
    # Queue list
    # ------------------------------------------------------------------
    def _on_queue_changed(self, index: int) -> None:
        self._queue_type = self.queue_combo.itemData(index)
        g_logger.info(f"Queue type changed to '{self._queue_type}'")
        self._selected = None
        self.ticket_list.blockSignals(True)
        try:
            self.ticket_list.clear()
        finally:
            self.ticket_list.blockSignals(False)
        self._return_to_queue()
        self._refresh_tickets()

    def _refresh_tickets(self) -> None:
        for w in list(self._workers):
            if (
                isinstance(w, RefreshWorker)
                and w.isRunning()
                and w.queue_type == self._queue_type
            ):
                g_logger.debug(f"Refresh '{self._queue_type}' in progress - skipped")
                return
        w = RefreshWorker(self._queue_type)
        w.tickets_ready.connect(
            lambda tickets, qt=w.queue_type: (
                self._on_tickets(tickets)
                if qt == self._queue_type
                else g_logger.warning(f"Stale tickets '{qt}' discarded")
            )
        )
        self._track(w)
        w.start()

    def _on_tickets(self, tickets: list) -> None:
        if not isinstance(tickets, list):
            g_logger.error(f"_on_tickets: invalid payload {type(tickets).__name__}")
            return
        selected_number = ""
        if self._selected is not None:
            selected_number = self._selected.ticket_number
        if not selected_number:
            sel = self.ticket_list.selectedItems()
            if sel:
                data = sel[0].data(Qt.ItemDataRole.UserRole)
                if data is not None:
                    selected_number = data.ticket_number
        scroll_pos = self.ticket_list.verticalScrollBar().value()
        self._tickets = tickets
        restored_item = None
        self.ticket_list.blockSignals(True)
        try:
            self.ticket_list.clear()
            for t in tickets:
                if not isinstance(t, Ticket):
                    g_logger.error(f"_on_tickets: skip non-Ticket row {type(t).__name__}")
                    continue
                if t.client_id > 0:
                    cid_text = str(t.client_id)
                else:
                    cid_text = "—"
                    g_logger.debug(f"Ticket {t.ticket_number}: client_id missing")
                text = f"№ {t.ticket_number}  |  {cid_text}  |  {t.phone}"
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, t)
                self.ticket_list.addItem(item)
                if selected_number and t.ticket_number == selected_number:
                    restored_item = item
            if restored_item is not None:
                self.ticket_list.setCurrentItem(restored_item)
                self._selected = restored_item.data(Qt.ItemDataRole.UserRole)
                g_logger.debug(f"Selection restored: {selected_number}")
            else:
                if selected_number:
                    g_logger.info(f"Ticket {selected_number} left queue; selection cleared")
                self._selected = None
        finally:
            self.ticket_list.blockSignals(False)
        self.ticket_list.verticalScrollBar().setValue(scroll_pos)
        self.status_label.setText(
            f"Очередь «{self.queue_combo.currentText()}»: {len(tickets)} талон(ов)"
        )

    def _on_ticket_selected(self) -> None:
        items = self.ticket_list.selectedItems()
        self._selected = items[0].data(Qt.ItemDataRole.UserRole) if items else None
        if self._selected is not None:
            g_logger.debug(f"Ticket selected: {self._selected.ticket_number}")

    def _on_accept(self) -> None:
        if not self._selected:
            QMessageBox.information(self, "Приём", "Выберите талон.")
            return
        ticket = self._selected
        g_logger.info(
            f"Accept: ticket={ticket.ticket_number} queue='{self._queue_type}' "
            f"client_id={ticket.client_id}"
        )
        w = ApiWorker(queue_service.accept_ticket, self._queue_type, ticket.ticket_number)
        w.done.connect(lambda r: self._after_accept(r, ticket))
        w.error.connect(lambda e: QMessageBox.critical(self, "Ошибка", e))
        self._track(w)
        w.start()

    def _after_accept(self, resp, ticket: Ticket) -> None:
        if resp is None:
            g_logger.warning(f"Accept failed: {ticket.ticket_number}")
            QMessageBox.warning(self, "Приём", "Не удалось принять талон.")
            return
        self._selected = ticket
        self._current_client_id = ticket.client_id
        self._temp_items.clear()
        self._clear_commit_inputs()
        self._exit_edit_mode()
        self._is_commit_saved = self._queue_type != "first_time"
        self._appendix_number = 0
        g_logger.info(f"Accept ok: {ticket.ticket_number} client_id={ticket.client_id}")
        # ФИО комитента во всех видах очередей (надпись в блоке «Позиция товара»).
        name = (ticket.client_name or "").strip()
        if name:
            self._set_client_fio(name)
        elif ticket.client_id > 0:
            # Сервер не передаёт ФИО в талоне — догружаем фоном по client_id.
            self._set_client_fio("")
            self._fetch_client_name(ticket.client_id)
        else:
            # «В первый раз»: комитент ещё не зарегистрирован — ФИО появится
            # после «Сохранить комитента».
            self._set_client_fio("")
        self._show_item_mode()
        self._reserve_appendix(ticket.client_id)
        self._refresh_tickets()

    def _on_serve(self) -> None:
        if not self._selected:
            QMessageBox.information(self, "Обслуживание", "Выберите талон.")
            return
        ticket = self._selected
        g_logger.info(f"Serve: {ticket.ticket_number} queue='{self._queue_type}'")
        w = ApiWorker(queue_service.serve_ticket, self._queue_type, ticket.ticket_number)
        w.done.connect(lambda r: self._after_serve(r, ticket))
        w.error.connect(lambda e: QMessageBox.critical(self, "Ошибка", e))
        self._track(w)
        w.start()

    def _after_serve(self, resp, ticket: Ticket) -> None:
        if resp is None:
            g_logger.warning(f"Serve failed: {ticket.ticket_number}")
            QMessageBox.warning(self, "Обслуживание", "Не удалось обслужить.")
            return
        g_logger.info(f"Serve ok: {ticket.ticket_number}")
        self.status_label.setText(f"Талон {ticket.ticket_number} обслужен.")
        self._refresh_tickets()

    def _on_delete(self) -> None:
        if not self._selected:
            return
        ticket = self._selected
        reply = QMessageBox.question(
            self,
            "Удаление талона",
            f"Удалить талон {ticket.ticket_number} из очереди "
            f"«{self.queue_combo.currentText()}»?\n\n"
            "Комитент не подошёл к окну в течение 2 минут.",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        g_logger.info(f"Delete: {ticket.ticket_number} queue='{self._queue_type}'")
        w = ApiWorker(queue_service.delete_ticket, self._queue_type, ticket.ticket_number)
        w.done.connect(lambda r: self._refresh_tickets())
        self._track(w)
        w.start()

    def _on_search_client(self) -> None:
        """Поиск клиента в фоновом потоке: GUI не замораживается сетевым запросом."""
        from PySide6.QtWidgets import QInputDialog

        q, ok = QInputDialog.getText(self, "Поиск клиента", "Телефон или ID:")
        if not ok or not q.strip():
            return
        q = q.strip()
        if not self.search_btn.isEnabled():
            g_logger.warning("Search already in progress - click ignored")
            return
        self.search_btn.setEnabled(False)
        if q.isdigit() and len(q) < 10:
            fn = lambda: client_service.search_clients(client_id=int(q))
        else:
            fn = lambda: client_service.search_clients(query=normalize_phone(q) or q)
        w = ApiWorker(fn)
        w.done.connect(self._on_search_done)
        w.error.connect(self._on_search_error)
        self._track(w)
        w.start()

    def _on_search_done(self, results) -> None:
        self.search_btn.setEnabled(True)
        if not results or not isinstance(results, list):
            QMessageBox.information(self, "Поиск", "Ничего не найдено.")
            return
        lines = "\n".join(
            f"{c.id}: {c.full_name}  {c.phone}" + (" [БЛОК]" if c.blocked else "")
            for c in results[:20]
        )
        QMessageBox.information(self, "Результаты поиска", lines)

    def _on_search_error(self, message: str) -> None:
        self.search_btn.setEnabled(True)
        g_logger.error(f"Client search error: {message}")
        QMessageBox.critical(self, "Ошибка", message)

    # ------------------------------------------------------------------
    # Item input mode
    # ------------------------------------------------------------------
    def _show_item_mode(self) -> None:
        is_first = self._queue_type == "first_time"
        self.commit_group.setVisible(is_first and not self._is_commit_saved)
        self.stack.setCurrentIndex(self.MODE_ITEMS)
        if self._appendix_number > 0:
            self.appendix_label.setText(f"Приложение к договору № {self._appendix_number}")
        else:
            self.appendix_label.setText("Приложение к договору: Загрузка...")
        self.item_condition.setText(CONDITION_DEFAULT_TEXT)
        self._update_next_number()
        self._refresh_items_table()
        if self._selected:
            self.commit_phone.setText(self._selected.phone)
            if self._selected.client_name:
                parts = self._selected.client_name.split()
                if parts:
                    self.commit_last.setText(parts[0])
                if len(parts) > 1:
                    self.commit_first.setText(parts[1])
                if len(parts) > 2:
                    self.commit_middle.setText(parts[2])

    def _return_to_queue(self) -> None:
        self._temp_items.clear()
        self._exit_edit_mode()
        self._clear_commit_inputs()
        self._is_commit_saved = False
        self._appendix_number = 0
        self.appendix_label.setText("Приложение к договору: —")
        self.item_condition.setText(CONDITION_DEFAULT_TEXT)
        # ФИО комитента сбрасывается вместе с текущим талоном.
        self._set_client_fio("")
        self.stack.setCurrentIndex(self.MODE_QUEUE)
        self._refresh_tickets()

    def _update_next_number(self) -> None:
        self.item_number.setText(str(len(self._temp_items) + 1))

    def _refresh_items_table(self) -> None:
        self.items_table.setRowCount(0)
        total_qty = 0.0
        total_price = 0.0
        for it in self._temp_items:
            row = self.items_table.rowCount()
            self.items_table.insertRow(row)
            vals = [
                str(it.number),
                it.description,
                f"{it.qty:.0f}",
                f"{it.price:.0f}",
                it.condition,
                it.note,
            ]
            for col, v in enumerate(vals):
                self.items_table.setItem(row, col, QTableWidgetItem(v))
            total_qty += it.qty
            total_price += it.price * it.qty
        self.total_qty_label.setText(f"Кол-во: {total_qty:.0f}")
        self.total_price_label.setText(f"Сумма: {total_price:.2f}")
        self._update_next_number()

    def _on_item_add(self) -> None:
        """Добавление новой позиции ИЛИ фиксация редактируемой."""
        desc = self.item_desc.text().strip()
        if not desc:
            QMessageBox.warning(self, "Позиция", "Укажите наименование.")
            return
        if self._edit_index >= 0:
            self._apply_edit_from_inputs(desc)
            return
        if self.item_price.value() <= 0:
            g_logger.warning("Item add blocked: price is empty/zero")
            QMessageBox.warning(
                self, "Цена",
                "Укажите цену товара: поле «Цена» не может быть пустым.",
            )
            self.item_price.setFocus()
            self._place_cursor_left(self.item_price)
            return
        if len(self._temp_items) >= MAX_ITEMS_GENERAL_QUEUE:
            QMessageBox.warning(
                self, "Лимит", f"Достигнут лимит {MAX_ITEMS_GENERAL_QUEUE} позиций."
            )
            return
        it = ItemRow(
            number=len(self._temp_items) + 1,
            description=desc,
            price=self.item_price.value(),
            qty=self.item_qty.value(),
            condition=self.item_condition.text().strip(),
            note=self.item_note.text().strip(),
        )
        self._temp_items.append(it)
        g_logger.info(f"Item added: #{it.number} '{it.description}'")
        self._clear_item_inputs()
        self._refresh_items_table()
        self.item_desc.setFocus()

    # ------------------------------------------------------------------
    # Редактирование позиции (до «Сохранить все позиции»)
    # ------------------------------------------------------------------
    def _on_edit_row(self) -> None:
        """Кнопка «Редактировать строку»: загрузка выбранной позиции в поля."""
        try:
            rows = self.items_table.selectionModel().selectedRows()
            if not rows:
                QMessageBox.information(
                    self,
                    "Редактирование",
                    "Выберите строку позиции в таблице для редактирования.",
                )
                return
            idx = rows[0].row()
            if not (0 <= idx < len(self._temp_items)):
                g_logger.error(
                    f"Edit row: invalid index {idx} (items={len(self._temp_items)})"
                )
                QMessageBox.warning(
                    self, "Редактирование", "Выбранная строка не найдена."
                )
                return
            if self._edit_index >= 0 and self._edit_index != idx:
                pending_desc = self.item_desc.text().strip()
                if not pending_desc:
                    QMessageBox.warning(
                        self,
                        "Редактирование",
                        "Сначала укажите наименование редактируемой позиции "
                        "и нажмите «Сохранить изменения».",
                    )
                    return
                self._apply_edit_from_inputs(pending_desc)
            it = self._temp_items[idx]
            self._edit_index = idx
            self.item_desc.setText(it.description)
            self.item_price.setValue(it.price)
            self.item_qty.setValue(it.qty)
            self.item_condition.setText(CONDITION_DEFAULT_TEXT)
            self.item_note.setText(it.note)
            self.item_add_btn.setText("Сохранить изменения")
            self.item_desc.setFocus()
            self.status_label.setText(
                f"Редактирование позиции № {it.number}: измените поля и нажмите "
                "«Сохранить изменения» либо сразу «Сохранить все позиции»."
            )
            g_logger.info(
                f"Edit mode entered: row={idx} number={it.number} "
                f"desc='{it.description}' price={it.price:.2f} qty={it.qty:.0f}"
            )
        except Exception as e:
            g_logger.error(f"_on_edit_row exception: {e}")
            QMessageBox.critical(self, "Ошибка", f"Ошибка редактирования: {e}")

    def _apply_edit_from_inputs(self, desc: str) -> None:
        """Фиксация значений полей ввода в редактируемой позиции _temp_items."""
        idx = self._edit_index
        if not (0 <= idx < len(self._temp_items)):
            g_logger.error(
                f"Apply edit: invalid index {idx} (items={len(self._temp_items)})"
            )
            self._exit_edit_mode()
            QMessageBox.warning(
                self, "Редактирование", "Строка для редактирования не найдена."
            )
            return
        it = self._temp_items[idx]
        old_desc = it.description
        it.description = desc
        it.price = self.item_price.value()
        it.qty = self.item_qty.value()
        it.condition = self.item_condition.text().strip()
        it.note = self.item_note.text().strip()
        g_logger.info(
            f"Item updated: #{it.number} '{old_desc}' -> '{it.description}' "
            f"price={it.price:.2f} qty={it.qty:.0f}"
        )
        edited_row = idx
        self._exit_edit_mode()
        self._clear_item_inputs()
        self._refresh_items_table()
        if 0 <= edited_row < self.items_table.rowCount():
            self.items_table.selectRow(edited_row)
        self.status_label.setText(
            f"Позиция № {edited_row + 1} обновлена. "
            "Нажмите «Сохранить все позиции» для отправки на сервер."
        )
        self.item_desc.setFocus()

    def _on_delete_row(self) -> None:
        rows = self.items_table.selectionModel().selectedRows()
        if not rows:
            return
        idx = rows[0].row()
        if 0 <= idx < len(self._temp_items):
            if idx == self._edit_index:
                self._exit_edit_mode()
                self._clear_item_inputs()
            elif self._edit_index > idx:
                self._edit_index -= 1
            del self._temp_items[idx]
            for i, it in enumerate(self._temp_items, 1):
                it.number = i
            g_logger.info(f"Item row deleted: index={idx}")
            self._refresh_items_table()

    # ------------------------------------------------------------------
    # Регистрация комитента (обязательный ИНН физлица)
    # ------------------------------------------------------------------
    def _on_commit_save(self) -> None:
        try:
            last = self.commit_last.text().strip()
            first = self.commit_first.text().strip()
            if not last or not first:
                QMessageBox.warning(self, "Комитент", "Укажите фамилию и имя.")
                return
            inn = self.commit_inn.text().strip()
            if not inn:
                g_logger.warning("Committee save blocked: INN is empty")
                QMessageBox.warning(
                    self, "ИНН",
                    "ИНН обязателен: укажите 12 цифр ИНН физического лица.",
                )
                self.commit_inn.setFocus()
                return
            if len(inn) != _INN_REQUIRED_LEN or not all("0" <= ch <= "9" for ch in inn):
                g_logger.warning(
                    f"Committee save blocked: invalid INN (len={len(inn)})"
                )
                QMessageBox.warning(
                    self, "ИНН",
                    "ИНН должен содержать ровно 12 цифр (формат физлица).\n"
                    "Буквы, пробелы и символы не допускаются.",
                )
                self.commit_inn.setFocus()
                return
            if not self.commit_save_btn.isEnabled():
                g_logger.warning("Committee save already in progress - click ignored")
                return
            self.commit_save_btn.setEnabled(False)
            data = {
                "last_name": last,
                "first_name": first,
                "middle_name": self.commit_middle.text().strip(),
                "birth_date": self.commit_birth.text().strip(),
                "passport_type": self.commit_pass_type.currentText(),
                "passport_series": self.commit_pass_series.text().strip(),
                "passport_number": self.commit_pass_number.text().strip(),
                "phone": normalize_phone(self.commit_phone.text()),
                "address": self.commit_address.text().strip(),
                "inn": inn,
            }
            g_logger.info(
                f"Committee save requested: last='{last}' inn_len={len(inn)}"
            )
            w = ApiWorker(client_service.register_committee, data)
            w.done.connect(self._after_commit)
            w.error.connect(self._on_commit_save_error)
            self._track(w)
            w.start()
        except Exception as e:
            self.commit_save_btn.setEnabled(True)
            g_logger.error(f"_on_commit_save exception: {e}")
            QMessageBox.critical(self, "Ошибка", f"Ошибка регистрации: {e}")

    def _on_commit_save_error(self, message: str) -> None:
        self.commit_save_btn.setEnabled(True)
        g_logger.error(f"Committee registration error: {message}")
        QMessageBox.critical(self, "Ошибка", message)

    def _after_commit(self, resp) -> None:
        try:
            if not resp or not isinstance(resp, dict):
                g_logger.warning("Committee registration failed: empty/invalid response")
                QMessageBox.warning(self, "Комитент", "Не удалось зарегистрировать.")
                return
            try:
                cid = int(resp.get("client_id") or resp.get("id") or 0)
            except (TypeError, ValueError) as e:
                g_logger.error(f"Committee client_id parse error: {e}")
                cid = 0
            if cid <= 0:
                g_logger.warning("Committee registration failed: no client_id in response")
                QMessageBox.warning(
                    self, "Комитент",
                    "Сервер не вернул идентификатор комитента. Регистрация не завершена.",
                )
                return
            self._current_client_id = cid
            self._is_commit_saved = True
            self.commit_group.setVisible(False)
            g_logger.info(f"Committee saved: client_id={cid}")
            # ФИО комитента («В первый раз») — из введённых полей; надпись
            # обновляется в блоке «Позиция товара» над «Приложение к договору».
            fio = " ".join(
                part for part in (
                    self.commit_last.text().strip(),
                    self.commit_first.text().strip(),
                    self.commit_middle.text().strip(),
                )
                if part
            ).strip()
            self._set_client_fio(fio)
            self._reserve_appendix(cid)
            QMessageBox.information(self, "Комитент", "Данные комитента сохранены.")
        except Exception as e:
            g_logger.error(f"_after_commit exception: {e}")
            QMessageBox.critical(self, "Ошибка", f"Ошибка обработки регистрации: {e}")
        finally:
            self.commit_save_btn.setEnabled(True)

    # ------------------------------------------------------------------
    # Batch save + print
    # ------------------------------------------------------------------
    def _on_item_save(self) -> None:
        if not self._temp_items:
            QMessageBox.warning(self, "Сохранение", "Нет позиций для сохранения.")
            return
        if self._queue_type == "first_time" and not self._is_commit_saved:
            QMessageBox.warning(self, "Сохранение", "Сначала сохраните данные комитента.")
            return
        if self._current_client_id <= 0 and self._selected:
            self._current_client_id = self._selected.client_id
        if self._current_client_id <= 0:
            QMessageBox.warning(self, "Сохранение", "Не определён client_id.")
            return
        if self._edit_index >= 0:
            pending_desc = self.item_desc.text().strip()
            if not pending_desc:
                QMessageBox.warning(
                    self,
                    "Сохранение",
                    "Укажите наименование редактируемой позиции "
                    "или завершите редактирование кнопкой «Сохранить изменения».",
                )
                return
            g_logger.info(
                f"Save: auto-applying pending edit of row {self._edit_index} before batch save"
            )
            self._apply_edit_from_inputs(pending_desc)
        if not self.item_save_btn.isEnabled():
            g_logger.warning("Save already in progress - click ignored")
            return
        self.item_save_btn.setEnabled(False)
        items_copy = list(self._temp_items)
        total = sum(i.price * i.qty for i in items_copy)
        cid = self._current_client_id
        appendix = self._appendix_number
        worker_id = g_auth.get_client_id()
        items_payload = []
        for it in items_copy:
            d = it.to_api_dict()
            p = it.price
            if p > 50000.0:
                cp, sp = 80.0, 20.0
            elif p >= 7001.0:
                cp, sp = 70.0, 30.0
            elif p >= 1.0:
                cp, sp = 50.0, 50.0
            else:
                cp, sp = 0.0, 0.0
            d["client_percent"] = cp
            d["store_percent"] = sp
            d["client_amount"] = p * it.qty * cp / 100.0
            d["store_amount"] = p * it.qty * sp / 100.0
            items_payload.append(d)
        payload = {
            "client_id": cid,
            "items": items_payload,
            "worker_id": worker_id,
        }
        if appendix > 0:
            payload["appendix_number"] = appendix
            g_logger.info(f"Save: reserved appendix_number={appendix} client_id={cid}")
        else:
            g_logger.warning("Save: appendix_number=0, server will generate")

        def do_save():
            return g_api.post(
                "/api/v1/items/batch", payload, auth_token=g_auth.get_auth_token()
            )

        w = ApiWorker(do_save)
        w.done.connect(lambda r: self._after_items_saved(r, total, items_copy))
        w.error.connect(self._on_item_save_error)
        self._track(w)
        w.start()

    def _on_item_save_error(self, message: str) -> None:
        self.item_save_btn.setEnabled(True)
        g_logger.error(f"Items batch save error: {message}")
        QMessageBox.critical(self, "Ошибка", message)

    def _after_items_saved(self, resp, total: float, items: list[ItemRow]) -> None:
        """
        Обработка ответа POST /api/v1/items/batch и ПЕЧАТЬ.
        ФИО комитента берётся из self._current_client_name и печатается ЖИРНЫМ
        сразу после строки «ИФНС РФ по г.Санкт-Петербургу №23».
        КОПИИ: 2 — очередь «В первый раз», 1 — все остальные случаи.
        Печать выполняется в GUI-потоке; кнопка разблокируется в finally.
        """
        try:
            if not isinstance(resp, dict) or not resp.get("success"):
                err = str(resp.get("error") or "") if isinstance(resp, dict) else ""
                g_logger.warning(f"Items save failed: {err or 'empty response'}")
                QMessageBox.warning(
                    self, "Сохранение",
                    "Не удалось сохранить позиции." + (f"\n{err}" if err else ""),
                )
                return
            try:
                saved_appendix = int(resp.get("appendix_number") or 0)
            except (TypeError, ValueError) as e:
                g_logger.error(f"appendix_number parse error: {e}")
                saved_appendix = 0
            created = resp.get("items") or []
            if not isinstance(created, list):
                g_logger.warning("items/batch: 'items' is not a list, fallback []")
                created = []
            g_logger.info(
                f"Items saved: count={len(items)} total={total:.2f} "
                f"appendix={saved_appendix} created={len(created)}"
            )
            if saved_appendix > 0:
                self._appendix_number = saved_appendix
                self.appendix_label.setText(f"Приложение к договору № {saved_appendix}")
            self._daily_amount += total
            self._save_daily_amount()
            name = ""
            phone = ""
            if self._selected:
                name = self._selected.client_name
                phone = self._selected.phone
            # Приоритет: загруженное/введённое ФИО текущего комитента.
            client_full_name = (
                self._current_client_name
                or (name or "").strip()
                or (
                    f"{self.commit_last.text()} {self.commit_first.text()} "
                    f"{self.commit_middle.text()}"
                ).strip()
            )
            client_phone = phone or self.commit_phone.text()
            worker_full_name = g_auth.get_full_name() or g_auth.get_phone()
            g_logger.info(
                f"Print start: appendix={saved_appendix} client_id={self._current_client_id} "
                f"client='{client_full_name}' phone='{client_phone}' worker='{worker_full_name}'"
            )
            # Копии приложения: 2 только для «В первый раз», иначе 1.
            copies = (
                print_service.RECEIPT_COPIES_FIRST_TIME
                if self._queue_type == "first_time"
                else print_service.RECEIPT_COPIES_DEFAULT
            )
            g_logger.info(
                f"Print copies decision: queue='{self._queue_type}' -> copies={copies}"
            )
            # 1. Приложение к договору (ФИО жирным после реквизитов, копии по задаче).
            receipt_ok = False
            try:
                receipt_ok = print_service.print_receipt(
                    appendix_number=saved_appendix,
                    client_id=self._current_client_id,
                    client_full_name=client_full_name,
                    items=items,
                    created=created,
                    copies=copies,
                )
            except Exception as e:
                g_logger.error(f"print_receipt exception: {e}")
                receipt_ok = False
            # 2. Ценники на каждую единицу товара (без изменений).
            tags_ok = False
            try:
                tags_ok = print_service.print_price_tags(
                    appendix_number=saved_appendix,
                    client_id=self._current_client_id,
                    client_full_name=client_full_name,
                    worker_full_name=worker_full_name,
                    items=items,
                    created=created,
                )
            except Exception as e:
                g_logger.error(f"print_price_tags exception: {e}")
                tags_ok = False
            g_logger.info(f"Print result: receipt_ok={receipt_ok} tags_ok={tags_ok}")
            if not receipt_ok or not tags_ok:
                g_logger.error(
                    f"Print problems: appendix={saved_appendix} "
                    f"receipt_ok={receipt_ok} tags_ok={tags_ok}"
                )
                QMessageBox.warning(
                    self,
                    "Печать",
                    "Позиции сохранены, но печать выполнена не полностью.\n"
                    "Подробности в журнале worker.log; PNG-копии документов — "
                    "в каталогах receipts и pricetags.",
                )
            QMessageBox.information(
                self, "Сохранено", "Позиции сохранены, чек отправлен на печать."
            )
            self._return_to_queue()
        except Exception as e:
            g_logger.error(f"_after_items_saved exception: {e}")
            QMessageBox.critical(self, "Ошибка", f"Ошибка обработки сохранения: {e}")
        finally:
            self.item_save_btn.setEnabled(True)

    def closeEvent(self, event) -> None:
        """Корректное завершение: таймер стоп, рабочие потоки дожидаются."""
        self._timer.stop()
        for w in list(self._workers):
            if w.isRunning():
                if not w.wait(2000):
                    g_logger.warning(
                        "closeEvent: worker still running after 2s; "
                        "waiting up to API timeout (30s) for clean shutdown"
                    )
                    w.wait(30000)
        super().closeEvent(event)
