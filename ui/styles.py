# ui/styles.py
# Modern stylesheet matching original colour palette.
#
# ИСПРАВЛЕНИЕ (продакшн): выпадающий список очередей (QComboBox) отображался
# чёрным, пункты были видны только при наведении мыши.
# Причина: контейнер выпадающего списка (QComboBoxPrivateContainer) и его
# внутренний вид (QListView / QAbstractItemView) не покрывались ни одним
# правилом фона в APP_STYLESHEET и получали системный тёмный фон Windows 11,
# тогда как цвет текста принудительно задавался тёмным (#212121) правилом
# QWidget. Тёмный текст на тёмном фоне = невидимые пункты.
# Решение: явно задать светлый фон, цвет текста, цвета выделения и наведения
# для контейнера и пунктов выпадающего списка в существующей палитре
# программы. Основной интерфейс (кнопки, поля, таблицы, список талонов)
# не изменён — все прежние правила сохранены дословно.
from config import (
    PRIMARY_COLOR,
    SECONDARY_COLOR,
    ACCENT_COLOR,
    BACK_BUTTON_COLOR,
)

APP_STYLESHEET = f"""
QWidget {{
    font-family: "Segoe UI", "Arial";
    font-size: 14px;
    color: #212121;
}}
QMainWindow, QDialog {{
    background-color: #FAFAFA;
}}
QPushButton {{
    min-height: 40px;
    padding: 8px 16px;
    border: none;
    border-radius: 6px;
    font-weight: 600;
    background-color: {PRIMARY_COLOR};
    color: white;
}}
QPushButton:hover {{
    background-color: #43A047;
}}
QPushButton:pressed {{
    background-color: #388E3C;
}}
QPushButton:disabled {{
    background-color: #BDBDBD;
    color: #757575;
}}
QPushButton#secondaryBtn {{
    background-color: {SECONDARY_COLOR};
}}
QPushButton#secondaryBtn:hover {{
    background-color: #1E88E5;
}}
QPushButton#dangerBtn {{
    background-color: {BACK_BUTTON_COLOR};
}}
QPushButton#dangerBtn:hover {{
    background-color: #C62828;
}}
QPushButton#accentBtn {{
    background-color: {ACCENT_COLOR};
}}
QLineEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit {{
    padding: 8px;
    border: 1px solid #BDBDBD;
    border-radius: 4px;
    background: white;
    min-height: 28px;
}}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
    border: 2px solid {SECONDARY_COLOR};
}}
QListWidget, QTableWidget, QTreeWidget {{
    border: 1px solid #E0E0E0;
    border-radius: 4px;
    background: white;
    alternate-background-color: #F5F5F5;
}}
QHeaderView::section {{
    background-color: #ECEFF1;
    padding: 6px;
    border: none;
    font-weight: 600;
}}
QTabWidget::pane {{
    border: 1px solid #E0E0E0;
    background: white;
}}
QTabBar::tab {{
    background: #ECEFF1;
    padding: 10px 20px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
}}
QTabBar::tab:selected {{
    background: white;
    border-bottom: 3px solid {PRIMARY_COLOR};
}}
QLabel#titleLabel {{
    font-size: 22px;
    font-weight: 700;
    color: #1B5E20;
}}
QLabel#statusLabel {{
    color: #546E7A;
    font-size: 13px;
}}
QGroupBox {{
    font-weight: 600;
    border: 1px solid #E0E0E0;
    border-radius: 6px;
    margin-top: 12px;
    padding-top: 12px;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
}}
QScrollArea {{
    border: none;
}}

/* ==================================================================
   ИСПРАВЛЕНИЕ: выпадающий список QComboBox (перечень очередей).
   Контейнер выпадающего списка получает явный светлый фон и рамку
   в палитре программы, чтобы не использоваться системный тёмный фон.
   ================================================================== */
QComboBoxPrivateContainer {{
    background-color: #FFFFFF;
    border: 1px solid #BDBDBD;
    border-radius: 4px;
}}

/* Внутренний вид списка: светлый фон, тёмный читаемый текст,
   выделение — фирменный синий, текст выделения — белый. */
QComboBox QAbstractItemView {{
    background-color: #FFFFFF;
    color: #212121;
    border: 1px solid #BDBDBD;
    border-radius: 4px;
    selection-background-color: {SECONDARY_COLOR};
    selection-color: #FFFFFF;
}}

/* Каждый пункт перечня очередей виден без наведения:
   явный светлый фон и тёмный текст в обычном состоянии. */
QComboBox QAbstractItemView::item {{
    min-height: 30px;
    padding: 6px 10px;
    background-color: #FFFFFF;
    color: #212121;
}}

/* Наведение мыши: мягкая голубая подсветка в палитре secondary. */
QComboBox QAbstractItemView::item:hover {{
    background-color: #E3F2FD;
    color: #0D47A1;
}}

/* Выбранный пункт: фирменный синий фон, белый текст. */
QComboBox QAbstractItemView::item:selected {{
    background-color: {SECONDARY_COLOR};
    color: #FFFFFF;
}}

/* Полоса прокрутки выпадающего списка (если очередей больше,
   чем помещается): выполнена в нейтральной палитре программы,
   а не системным тёмным скроллбаром. */
QComboBox QAbstractItemView QScrollBar:vertical {{
    width: 10px;
    background: #F5F5F5;
    border-radius: 5px;
}}
QComboBox QAbstractItemView QScrollBar::handle:vertical {{
    background: #BDBDBD;
    min-height: 24px;
    border-radius: 5px;
}}
QComboBox QAbstractItemView QScrollBar::handle:vertical:hover {{
    background: #9E9E9E;
}}
QComboBox QAbstractItemView QScrollBar::add-line:vertical,
QComboBox QAbstractItemView QScrollBar::sub-line:vertical {{
    height: 0px;
}}
QComboBox QAbstractItemView QScrollBar::add-page:vertical,
QComboBox QAbstractItemView QScrollBar::sub-page:vertical {{
    background: #F5F5F5;
}}
"""
