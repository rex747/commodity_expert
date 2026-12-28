# ui/director_window.py
# Port of director_window.h — tabs, ListViews, block with reason, stats.

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, QThread, Signal
from PySide6.QtWidgets import (
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QLineEdit,
    QMessageBox,
    QHeaderView,
    QAbstractItemView,
    QDialog,
    QTextEdit,
    QDialogButtonBox,
    QFormLayout,
)

from config import MAX_BLOCK_REASON_LENGTH, DIRECTOR_REFRESH_INTERVAL_MS
from logger import g_logger
from models import DirectorStats
from services import director_service


class StatsWorker(QThread):
    ready = Signal(object)
    error = Signal(str)

    def run(self) -> None:
        try:
            stats = director_service.fetch_stats()
            self.ready.emit(stats)
        except Exception as e:
            self.error.emit(str(e))


class BlockWorker(QThread):
    ready = Signal(object)
    error = Signal(str)

    def __init__(self, client_id: int, blocked: bool, reason: str) -> None:
        super().__init__()
        self.client_id = client_id
        self.blocked = blocked
        self.reason = reason

    def run(self) -> None:
        try:
            resp = director_service.block_client(
                self.client_id, self.blocked, self.reason
            )
            self.ready.emit(resp)
        except Exception as e:
            self.error.emit(str(e))


class BlockReasonDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Причина блокировки")
        self.setMinimumSize(480, 320)
        self.reason = ""
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Укажите причину блокировки комитента (до 1000 символов):"))
        self.edit = QTextEdit()
        self.edit.setPlaceholderText("Причина…")
        self.edit.textChanged.connect(self._update_count)
        layout.addWidget(self.edit)
        self.count_label = QLabel("0 / 1000")
        layout.addWidget(self.count_label)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_count(self) -> None:
        text = self.edit.toPlainText()
        if len(text) > MAX_BLOCK_REASON_LENGTH:
            self.edit.setPlainText(text[:MAX_BLOCK_REASON_LENGTH])
            text = self.edit.toPlainText()
        self.count_label.setText(f"{len(text)} / {MAX_BLOCK_REASON_LENGTH}")

    def _accept(self) -> None:
        self.reason = self.edit.toPlainText().strip()
        if not self.reason:
            QMessageBox.warning(self, "Причина", "Укажите причину блокировки.")
            return
        self.accept()


class DirectorWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Панель директора — Магазин «Добро»")
        self.resize(1200, 800)
        self._stats: DirectorStats | None = None
        self._selected_client_id = 0
        self._workers: list[QThread] = []
        self._build_ui()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._load_stats)
        self._timer.start(DIRECTOR_REFRESH_INTERVAL_MS)
        self._load_stats()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        header = QHBoxLayout()
        title = QLabel("Панель управления директора")
        title.setObjectName("titleLabel")
        header.addWidget(title)
        header.addStretch()
        self.summary_label = QLabel("")
        header.addWidget(self.summary_label)
        root.addLayout(header)

        tools = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по телефону / ФИО…")
        self.search_edit.textChanged.connect(self._apply_filter)
        tools.addWidget(self.search_edit)
        refresh_btn = QPushButton("Обновить")
        refresh_btn.clicked.connect(self._load_stats)
        tools.addWidget(refresh_btn)
        self.block_btn = QPushButton("Заблокировать")
        self.block_btn.setObjectName("dangerBtn")
        self.block_btn.clicked.connect(self._on_block)
        tools.addWidget(self.block_btn)
        self.unblock_btn = QPushButton("Разблокировать")
        self.unblock_btn.setObjectName("secondaryBtn")
        self.unblock_btn.clicked.connect(self._on_unblock)
        tools.addWidget(self.unblock_btn)
        root.addLayout(tools)

        self.status_label = QLabel("Загрузка…")
        self.status_label.setObjectName("statusLabel")
        root.addWidget(self.status_label)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, stretch=1)

        self.clients_table = self._make_table(
            [
                "ID",
                "ФИО",
                "Телефон",
                "Статус",
                "Причина блокировки",
            ]
        )
        self.clients_table.itemSelectionChanged.connect(self._on_client_selected)
        self.tabs.addTab(self.clients_table, "Комитенты")

        self.workers_table = self._make_table(["ID", "ФИО", "Телефон", "Роль"])
        self.tabs.addTab(self.workers_table, "Товароведы")

        self.low_table = self._make_table(
            ["ID", "Наименование", "Комитент", "Цена", "Дата"]
        )
        self.tabs.addTab(self.low_table, "Брак / не продано")

        self.expired_table = self._make_table(
            ["ID", "Наименование", "Комитент", "Цена", "Дата"]
        )
        self.tabs.addTab(self.expired_table, "Выбывшие")

    def _make_table(self, headers: list[str]) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        t.setAlternatingRowColors(True)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        return t

    def _track(self, w: QThread) -> None:
        self._workers.append(w)
        w.finished.connect(
            lambda: self._workers.remove(w) if w in self._workers else None
        )

    def _load_stats(self) -> None:
        self.status_label.setText("Обновление данных…")
        w = StatsWorker()
        w.ready.connect(self._on_stats)
        w.error.connect(lambda e: self.status_label.setText(f"Ошибка: {e}"))
        self._track(w)
        w.start()

    def _on_stats(self, stats: DirectorStats | None) -> None:
        if stats is None:
            self.status_label.setText("Не удалось загрузить статистику.")
            return
        self._stats = stats
        self.summary_label.setText(
            f"Комитентов: {stats.total_clients}  |  "
            f"Заблокировано: {stats.blocked_clients}  |  "
            f"Товароведов: {stats.total_workers}  |  "
            f"Брак: {stats.low_quality_count}  |  "
            f"Выбывшие: {stats.expired_count}"
        )
        self._fill_clients(stats.clients)
        self._fill_simple(
            self.workers_table,
            stats.workers,
            ["id", "full_name", "phone", "role"],
        )
        self._fill_simple(
            self.low_table,
            stats.low_quality,
            ["id", "description", "client_name", "price", "date"],
        )
        self._fill_simple(
            self.expired_table,
            stats.expired,
            ["id", "description", "client_name", "price", "date"],
        )
        self.status_label.setText("Данные обновлены.")
        self._apply_filter()

    def _fill_clients(self, rows: list[dict]) -> None:
        self.clients_table.setRowCount(0)
        for c in rows:
            r = self.clients_table.rowCount()
            self.clients_table.insertRow(r)
            blocked = bool(c.get("blocked") or c.get("is_blocked"))
            vals = [
                str(c.get("id") or c.get("client_id") or ""),
                str(c.get("full_name") or c.get("fio") or ""),
                str(c.get("phone") or ""),
                "Заблокирован" if blocked else "Активен",
                str(c.get("block_reason") or ""),
            ]
            for col, v in enumerate(vals):
                item = QTableWidgetItem(v)
                item.setData(Qt.ItemDataRole.UserRole, c)
                self.clients_table.setItem(r, col, item)

    def _fill_simple(
        self, table: QTableWidget, rows: list[dict], keys: list[str]
    ) -> None:
        table.setRowCount(0)
        for row in rows:
            r = table.rowCount()
            table.insertRow(r)
            for col, key in enumerate(keys):
                val = row.get(key)
                if val is None:
                    # try alternate keys
                    for alt in (
                        "name",
                        "title",
                        "client",
                        "full_name",
                        "created_at",
                        "updated_at",
                    ):
                        if alt in row:
                            val = row[alt]
                            break
                table.setItem(r, col, QTableWidgetItem(str(val if val is not None else "")))

    def _apply_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        for row in range(self.clients_table.rowCount()):
            if not q:
                self.clients_table.setRowHidden(row, False)
                continue
            text = " ".join(
                self.clients_table.item(row, c).text()
                for c in range(self.clients_table.columnCount())
                if self.clients_table.item(row, c)
            ).lower()
            self.clients_table.setRowHidden(row, q not in text)

    def _on_client_selected(self) -> None:
        items = self.clients_table.selectedItems()
        if not items:
            self._selected_client_id = 0
            return
        data = items[0].data(Qt.ItemDataRole.UserRole) or {}
        self._selected_client_id = int(
            data.get("id") or data.get("client_id") or 0
        )

    def _on_block(self) -> None:
        if not self._selected_client_id:
            QMessageBox.information(self, "Блокировка", "Выберите комитента.")
            return
        dlg = BlockReasonDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        w = BlockWorker(self._selected_client_id, True, dlg.reason)
        w.ready.connect(lambda r: self._after_block(r, True, dlg.reason))
        w.error.connect(lambda e: QMessageBox.critical(self, "Ошибка", e))
        self._track(w)
        w.start()

    def _on_unblock(self) -> None:
        if not self._selected_client_id:
            QMessageBox.information(self, "Разблокировка", "Выберите комитента.")
            return
        w = BlockWorker(self._selected_client_id, False, "")
        w.ready.connect(lambda r: self._after_block(r, False, ""))
        w.error.connect(lambda e: QMessageBox.critical(self, "Ошибка", e))
        self._track(w)
        w.start()

    def _after_block(self, resp, blocked: bool, reason: str) -> None:
        if resp is None:
            QMessageBox.warning(self, "Блокировка", "Операция не выполнена.")
            return
        msg = "Комитент заблокирован." if blocked else "Комитент разблокирован."
        if blocked and reason:
            msg += f"\n\nПричина: {reason}"
        QMessageBox.information(self, "Готово", msg)
        self._load_stats()

    def closeEvent(self, event) -> None:
        self._timer.stop()
        for w in list(self._workers):
            if w.isRunning():
                w.wait(2000)
        super().closeEvent(event)
