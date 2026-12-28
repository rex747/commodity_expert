# services/print_service.py
"""
=============================================================================
services/print_service.py
=============================================================================
ПОРТ МОДУЛЕЙ ПЕЧАТИ C++ (построчно по предоставленным исходникам):
    receipt_printer.h   -> ReceiptPrinter   -> print_receipt()
    price_tag_printer.h -> PriceTagPrinter  -> print_price_tags()
    shop_barcode.h      -> ShopBarcode      -> shop_barcode_*()

Печать выполняется штатными средствами Windows: QPrinter работает через
Windows GDI / спулер (StartDoc/StartPage/EndPage/EndDoc). Документ растрируется
в QImage @300 DPI ровно как DIB в C++ (MulDiv, миллиметры, шрифты Arial),
затем выводится на ленту с fit-scale к печатающей головке. PySide6 + stdlib.

Многопоточность: все функции печати вызываются ТОЛЬКО из GUI-потока
(ui/worker_window.py::_after_items_saved, сигнал ApiWorker.done).
Кэш изображения статуи защищён threading.Lock (аналог std::call_once).

ИСПРАВЛЕНИЕ ТЕКУЩЕЙ ОШИБКИ (AttributeError RECEIPT_COPIES_DEFAULT):
    ui/worker_window.py ссылается на print_service.RECEIPT_COPIES_FIRST_TIME
    и print_service.RECEIPT_COPIES_DEFAULT. Ранее в модуле была только
    константа RECEIPT_COPIES, что давало AttributeError при сохранении.
    Теперь определены ОБЕ константы:
        RECEIPT_COPIES_FIRST_TIME = 2  (комитент только что зарегистрирован);
        RECEIPT_COPIES_DEFAULT    = 1  (все последующие случаи).
    RECEIPT_COPIES сохранён как алиас = RECEIPT_COPIES_FIRST_TIME (совместимость).
    print_receipt(..., copies=RECEIPT_COPIES_DEFAULT) принимает число экземпляров
    от вызывающей стороны; копии печатаются страницами в ОДНОМ задании.

Прочие сохранённые исправления:
    * ФИО комитента печатается ЖИРНЫМ сразу после строки
      «ИФНС РФ по г.Санкт-Петербургу №23», далее — юридический текст и таблицы.
    * Ценник, строка "id": значение client_id в 0,5 см справа от надписи "id".
    * Итоги «Перечень товаров»: три строки «подпись | значение» без наложений.
    * format_price_spaced(): группировка по количеству ЦИФР (cnt < len(s)).
    * Перекраска статуи через QPainter CompositionMode (без заморозки GUI).
    * Примечание на ценнике переносится по строкам и не залезает на штрих-код;
      напротив id печатается ФАМИЛИЯ товароведа.

Математика комиссий, штрих-коды, контракт печати и бизнес-логика НЕ изменены.
=============================================================================
"""
from __future__ import annotations

import math
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import Qt, QRectF, QPointF
from PySide6.QtGui import QPageLayout
from PySide6.QtGui import (
    QImage,
    QPainter,
    QFont,
    QFontMetricsF,
    QColor,
    QPen,
)
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo
from PySide6.QtWidgets import QApplication

from config import get_app_data_path
from logger import g_logger
from models import ItemRow

# -----------------------------------------------------------------------------
# ReceiptConfig (receipt_printer.h) — значения перенесены дословно.
# -----------------------------------------------------------------------------
APPENDIX_VALID_DAYS: int = 15
TAPE_WIDTH_MM: int = 70
PRINTER_NAME_OVERRIDE: str = ""
CONTRACT_TITLE: str = "Приложение к договору"
STORE_NAME: str = "«СОВЕТСКИЙ»"
STORE_REQUISITES: tuple[str, ...] = (
    "«Комиссионный магазин «СОВЕТСКИЙ»",
    "ИП ПЕРЕГУДА Е.А. ИНН 7714112374650",
    "Телефон 622-8770",
    "ИФНС РФ по г.Санкт-Петербургу №23",
)
CONSIGNOR_LINES: tuple[str, ...] = (
    "именуемый в дальнейшем «комитент»,",
    "заключил настоящее приложение к договору",
    "в соответствии с Правилами",
    "комиссионной торговли и Правилами",
    "комиссионной торговли б/у товарами",
)
NOTE_LINES: tuple[str, ...] = (
    "Получатель вещей может наблюдать",
    "сразу после продажи.",
    "Просим учесть, что передача б/у товара",
    "другому лицу по доверенности возможна",
    "только при наличии паспорта.",
)
FOOTER_LINES: tuple[str, ...] = (
    "Работаем с 10.00 до 21.00 без обеда",
    "без выходных",
    "ул.Садовая д.28-30. 5-1 т.622-87-70",
)
# Колонки таблицы товаров (без «Характеристики»), проценты от tableW (сумма=100).
RECEIPT_COL_PCT: tuple[int, ...] = (6, 42, 8, 20, 24)

# -----------------------------------------------------------------------------
# КОЛИЧЕСТВО ЭКЗЕМПЛЯРОВ ПРИЛОЖЕНИЯ К ДОГОВОРУ (ИСПРАВЛЕНИЕ ОШИБКИ).
# 2 — только для только что зарегистрированного комитента (очередь «В первый раз»);
# 1 — во всех последующих случаях. Вызывающая сторона (worker_window) передаёт
# нужное значение через параметр copies функции print_receipt().
# -----------------------------------------------------------------------------
RECEIPT_COPIES_FIRST_TIME: int = 2
RECEIPT_COPIES_DEFAULT: int = 1
# Алиас для обратной совместимости со старым кодом, ссылавшимся на RECEIPT_COPIES.
RECEIPT_COPIES: int = RECEIPT_COPIES_FIRST_TIME

# -----------------------------------------------------------------------------
# PriceTagConfig (price_tag_printer.h).
# -----------------------------------------------------------------------------
TAG_WIDTH_MM: int = 76   # 7.6 cm
TAG_HEIGHT_MM: int = 87  # 8.7 cm
STATUE_RED: tuple[int, int, int] = (211, 47, 47)
TAG_STORE_HEADER: str = STORE_NAME
RENDER_DPI: int = 300
STATUE_FILE_NAMES: tuple[str, ...] = ("rc.png", "statue.png")
SHOP_BARCODE_PREFIX: str = "SHOP"
_INT_MAX: int = 2147483647
TAG_NOTE_MAX_LINES: int = 4


# =============================================================================
# shop_barcode.h
# =============================================================================
def shop_barcode_make(item_id: int) -> str:
    """ShopBarcode::make — 'SHOP' + id; пустая строка при id <= 0."""
    if item_id <= 0:
        return ""
    return f"{SHOP_BARCODE_PREFIX}{item_id}"


def shop_barcode_is_valid(barcode: str) -> bool:
    """ShopBarcode::isValid — 'SHOP' + только цифры, длина >= 5."""
    if not barcode or len(barcode) < 5:
        return False
    if barcode[:4] != SHOP_BARCODE_PREFIX:
        return False
    for ch in barcode[4:]:
        if ch < "0" or ch > "9":
            return False
    return True


def shop_barcode_try_parse(barcode: str) -> int:
    """ShopBarcode::tryParse — возвращает item_id либо 0."""
    if not shop_barcode_is_valid(barcode):
        return 0
    id_text = barcode[4:]
    if not id_text:
        return 0
    try:
        value = int(id_text)
    except (TypeError, ValueError):
        return 0
    if value <= 0 or value > _INT_MAX:
        return 0
    return value


# =============================================================================
# ReceiptUtils / CommissionCalc (receipt_printer.h)
# =============================================================================
def commission_calculate_by_price(unit_price: float) -> tuple[float, float]:
    """CommissionCalc::calculateByPrice. Возвращает (storePercent, clientPercent)."""
    if unit_price > 50000.0:
        return 20.0, 80.0
    if unit_price >= 7001.0:
        return 30.0, 70.0
    if unit_price >= 1.0:
        return 50.0, 50.0
    return 0.0, 0.0


def commission_client_amount(unit_price: float, quantity: int) -> float:
    """CommissionCalc::calculateClientAmount."""
    _, client_percent = commission_calculate_by_price(unit_price)
    return unit_price * float(quantity) * client_percent / 100.0


def commission_store_amount(unit_price: float, quantity: int) -> float:
    """CommissionCalc::calculateStoreAmount."""
    store_percent, _ = commission_calculate_by_price(unit_price)
    return unit_price * float(quantity) * store_percent / 100.0


def format_money(value: float) -> str:
    """ReceiptUtils::formatMoney — '%.10g' с заменой '.' на ','."""
    return f"{value:.10g}".replace(".", ",")


def format_date_ddmmyyyy(t: float) -> str:
    """ReceiptUtils::formatDateDDMMYYYY — локальная дата DD.MM.YYYY."""
    lt = time.localtime(t)
    return f"{lt.tm_mday:02d}.{lt.tm_mon:02d}.{lt.tm_year:04d}"


def format_price_spaced(value: float) -> str:
    """
    PriceTagPrinter::formatPriceSpaced — llround до целых рублей и группировка
    по 3 цифры пробелом справа налево. Группировка по количеству ЦИФР
    (cnt < len(s)), а не по длине строки с уже вставленными пробелами.
    """
    if value >= 0:
        rub = int(math.floor(value + 0.5))
    else:
        rub = -int(math.floor(-value + 0.5))
    s = str(abs(rub))
    out = ""
    cnt = 0
    for ch in reversed(s):
        out = ch + out
        cnt += 1
        if cnt % 3 == 0 and cnt < len(s):
            out = " " + out
    return ("-" + out) if rub < 0 else out


def _muldiv(a: int, b: int, c: int) -> int:
    """Windows MulDiv: округление (a*b + c/2) / c, 64-битный промежуточный."""
    return int((a * b + c // 2) // c)


def _mm(mm: int, dpi: int) -> int:
    """mmX/mmY из C++: MulDiv(mm * 10, dpi, 254)."""
    return _muldiv(mm * 10, dpi, 254)


# =============================================================================
# Code128 (receipt_printer.h) — таблицы и построитель модулей.
# =============================================================================
_EAN_L_A = ("0001101", "0011001", "0010011", "0111101", "0100011",
            "0110001", "0101111", "0111011", "0110111", "0001011")
_EAN_L_B = ("0100111", "0110011", "0011011", "0100001", "0111101",
            "0111001", "0000101", "0010001", "0001001", "0010111")
_EAN_R_C = ("1110010", "1100110", "1101100", "1000010", "1011100",
            "1001110", "1010000", "1000100", "1001000", "1110100")
_EAN_FIRST = ("AAAAAA", "AABABB", "AABBAB", "AABBBA", "ABAABB",
              "ABBAAB", "ABBBAA", "ABABAB", "ABABBA", "ABBABA")
_CODE128_WIDTHS: tuple[str, ...] = (
    "212222", "222122", "222221", "121223", "121322", "131222", "122213",
    "122312", "132212", "221213", "221312", "231212", "112232", "122132",
    "122231", "113222", "123122", "123221", "223211", "221132", "221231",
    "213212", "223112", "312131", "311222", "321122", "321221", "312212",
    "322112", "322211", "212123", "212321", "232121", "111323", "131123",
    "131321", "112313", "132113", "132311", "211313", "231113", "231311",
    "112133", "112331", "132131", "113123", "113321", "133121", "313121",
    "211331", "231131", "213113", "213311", "213131", "311123", "311321",
    "331121", "312113", "312311", "332111", "314111", "221411", "431111",
    "111224", "111422", "121124", "121421", "141122", "141221", "112214",
    "112412", "122114", "122411", "142112", "142211", "241211", "221114",
    "413111", "241112", "134111", "111242", "121142", "121241", "114212",
    "124112", "124211", "411212", "421112", "421211", "212141", "214121",
    "412121", "111143", "111341", "131141", "114113", "114311", "411113",
    "411311", "113141", "114131", "311141", "411131", "211412", "211214",
    "211232", "2331112",
)


def code128_build_modules(payload: str) -> list[int]:
    """
    Code128::buildModules — дословный порт.
    Если payload — ровно 13 цифр, строится EAN-13 (95 модулей),
    иначе Code128 (Start B = 104, checksum = sum % 103, Stop = 106).
    """
    is_ean13 = len(payload) == 13 and all("0" <= c <= "9" for c in payload)
    if is_ean13:
        first_digit = ord(payload[0]) - ord("0")
        structure = _EAN_FIRST[first_digit]
        pattern = "101"
        for i in range(1, 7):
            digit = ord(payload[i]) - ord("0")
            pattern += _EAN_L_A[digit] if structure[i - 1] == "A" else _EAN_L_B[digit]
        pattern += "01010"
        for i in range(7, 13):
            digit = ord(payload[i]) - ord("0")
            pattern += _EAN_R_C[digit]
        pattern += "101"
        g_logger.info("Code128::buildModules: detected EAN-13, generated 95 modules")
        return [1 if bit == "1" else 0 for bit in pattern]
    values = [104]
    total = 104
    pos = 1
    for ch in payload:
        code = ord(ch)
        v = (code - 32) if 32 <= code <= 126 else (ord("?") - 32)
        values.append(v)
        total += v * pos
        pos += 1
    values.append(total % 103)
    values.append(106)
    modules: list[int] = []
    for v in values:
        bar = True
        for ch in _CODE128_WIDTHS[v]:
            modules.extend([1 if bar else 0] * int(ch))
            bar = not bar
    return modules


def _draw_barcode_line(p: QPainter, area_left: int, area_right: int, y: int,
                       max_h: int, payload: str,
                       max_module_px: Optional[float] = 3.0) -> None:
    """
    ReceiptPrinter::drawBarcodeLine — дословный порт, включая ограничение
    модуля 3.0 px, центрирование и суперсэмплинг x4 при модуле < 1.5 px.
    max_module_px=None — не ограничивать ширину модуля (штрих-код приложения).
    """
    modules = code128_build_modules(payload)
    g_logger.info(f"drawBarcodeLine: payload='{payload}', modules={len(modules)}")
    if not modules or area_right <= area_left or max_h <= 0:
        g_logger.warning("drawBarcodeLine: invalid geometry or empty modules")
        return
    n = len(modules)
    area_w = area_right - area_left
    module = float(area_w) / float(n)
    if max_module_px is not None and max_module_px > 0.0 and module > max_module_px:
        module = max_module_px
    actual_w = int(math.floor(module * n + 0.5))
    start_x = area_left + (area_w - actual_w) // 2
    g_logger.info(
        f"drawBarcodeLine: n={n}, areaW={area_w}, module={module}, "
        f"actualW={actual_w}, startX={start_x}"
    )
    if module >= 1.5:
        cur = float(start_x)
        for m in modules:
            nxt = cur + module
            if m:
                x0 = int(math.floor(cur + 0.5))
                x1 = int(math.floor(nxt + 0.5))
                if x1 > x0:
                    p.fillRect(x0, y, x1 - x0, max_h, Qt.GlobalColor.black)
            cur = nxt
        return
    ss = 4
    sw = actual_w * ss
    sh = max_h * ss
    g_logger.info(f"drawBarcodeLine: supersampling x{ss} ({sw}x{sh})")
    tmp = QImage(sw, sh, QImage.Format.Format_ARGB32)
    if tmp.isNull():
        g_logger.warning("drawBarcodeLine: temp image failed, direct draw")
        cur = float(start_x)
        for m in modules:
            nxt = cur + module
            if m:
                x0 = int(math.floor(cur + 0.5))
                x1 = int(math.floor(nxt + 0.5))
                if x1 > x0:
                    p.fillRect(x0, y, x1 - x0, max_h, Qt.GlobalColor.black)
            cur = nxt
        return
    tmp.fill(Qt.GlobalColor.white)
    tp = QPainter(tmp)
    try:
        module2 = module * ss
        cur = 0.0
        for m in modules:
            nxt = cur + module2
            if m:
                x0 = int(math.floor(cur + 0.5))
                x1 = int(math.floor(nxt + 0.5))
                if x1 > x0:
                    tp.fillRect(x0, 0, x1 - x0, sh, Qt.GlobalColor.black)
            cur = nxt
    finally:
        tp.end()
    scaled = tmp.scaled(actual_w, max_h,
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)
    p.drawImage(start_x, y, scaled)


def _draw_barcode_vertical(p: QPainter, x: int, area_top: int, area_bottom: int,
                           bar_length: int, payload: str,
                           max_module_px: Optional[float] = 3.0) -> None:
    """
    Вертикальный штрих-код ценника: каждый чёрный модуль рисуется НЕПОСРЕДСТВЕННО
    горизонтальной полосой-баром длиной bar_length и толщиной module в
    целочисленных пиксельных координатах — без поворота растра и повторного
    масштабирования, границы жёсткие.
    """
    modules = code128_build_modules(payload)
    g_logger.info(f"drawBarcodeVertical: payload='{payload}', modules={len(modules)}")
    if not modules or area_bottom <= area_top or bar_length <= 0:
        g_logger.warning("drawBarcodeVertical: invalid geometry or empty modules")
        return
    n = len(modules)
    area_h = area_bottom - area_top
    module = float(area_h) / float(n)
    if max_module_px is not None and max_module_px > 0.0 and module > max_module_px:
        module = max_module_px
    actual_h = int(math.floor(module * n + 0.5))
    start_y = area_top + (area_h - actual_h) // 2
    g_logger.info(
        f"drawBarcodeVertical: n={n}, areaH={area_h}, module={module}, "
        f"actualH={actual_h}, startY={start_y}, barLength={bar_length}"
    )
    cur = float(start_y)
    for m in modules:
        nxt = cur + module
        if m:
            y0 = int(math.floor(cur + 0.5))
            y1 = int(math.floor(nxt + 0.5))
            if y1 > y0:
                p.fillRect(x, y0, bar_length, y1 - y0, Qt.GlobalColor.black)
        cur = nxt


# =============================================================================
# Вспомогательные функции рисования (аналоги GDI).
# =============================================================================
def _make_font(pt: int, bold: bool, dpi: int) -> QFont:
    """CreateFontW(-MulDiv(pt, dpi, 72), ..., L"Arial")."""
    f = QFont("Arial")
    f.setPixelSize(max(1, _muldiv(pt, dpi, 72)))
    f.setWeight(QFont.Weight.Bold if bold else QFont.Weight.Normal)
    f.setStyleStrategy(QFont.StyleStrategy.PreferOutline)
    return f


def _extent(p: QPainter, text: str) -> tuple[int, int]:
    """GetTextExtentPoint32W -> (cx, cy)."""
    fm = QFontMetricsF(p.font())
    return int(math.ceil(fm.horizontalAdvance(text))), int(math.ceil(fm.height()))


def _text_out(p: QPainter, x: int, y_top: int, text: str) -> None:
    """TextOutW: y — ВЕРХ ячейки текста (в QPainter — базовая линия)."""
    if not text:
        return
    fm = QFontMetricsF(p.font())
    p.drawText(QPointF(float(x), float(y_top) + fm.ascent()), text)


def _text_out_vertical(p: QPainter, x: int, y_start: int, text: str) -> None:
    """TextOutW шрифтом с escapement/orientation 900 (90 градусов против часовой)."""
    if not text:
        return
    fm = QFontMetricsF(p.font())
    p.save()
    p.translate(float(x), float(y_start))
    p.rotate(-90.0)
    p.drawText(QPointF(0.0, fm.ascent()), text)
    p.restore()


def _hline(p: QPainter, x1: int, y: int, x2: int) -> None:
    """MoveToEx/LineTo: GDI не включает конечную точку."""
    p.drawLine(x1, y, x2 - 1, y)


def _rect(p: QPainter, left: int, top: int, right: int, bottom: int) -> None:
    """GDI Rectangle с NULL_BRUSH: правый/нижний края не включаются."""
    p.drawRect(left, top, right - left - 1, bottom - top - 1)


def _wrap_text_px(p: QPainter, text: str, max_w: int) -> list[str]:
    """ReceiptPrinter::wrapTextPx — перенос по пиксельной ширине (по словам)."""
    out: list[str] = []
    if max_w <= 0 or not text:
        return out
    fm = QFontMetricsF(p.font())
    cur = ""
    pos = 0
    n = len(text)
    while pos < n:
        while pos < n and text[pos] == " ":
            pos += 1
        if pos >= n:
            break
        sp = text.find(" ", pos)
        word = text[pos:] if sp == -1 else text[pos:sp]
        test = word if not cur else cur + " " + word
        if cur and fm.horizontalAdvance(test) > max_w:
            out.append(cur)
            cur = word
        else:
            cur = test
        pos = n if sp == -1 else sp + 1
    if cur:
        out.append(cur)
    return out


def _wrap_text_px_hard(p: QPainter, text: str, max_w: int) -> list[str]:
    """
    Перенос по пиксельной ширине с ГАРАНТИЕЙ непревышения max_w.
    Сначала по словам; если отдельное слово длиннее max_w — режется посимвольно.
    """
    lines = _wrap_text_px(p, text, max_w)
    if not lines or max_w <= 0:
        return []
    fm = QFontMetricsF(p.font())
    out: list[str] = []
    for ln in lines:
        if fm.horizontalAdvance(ln) <= max_w:
            out.append(ln)
            continue
        cur = ""
        for ch in ln:
            if cur and fm.horizontalAdvance(cur + ch) > max_w:
                out.append(cur)
                cur = ch
            else:
                cur += ch
        if cur:
            out.append(cur)
    return out


def _fit_text_px(p: QPainter, text: str, max_w: int) -> str:
    """Обрезка строки по пиксельной ширине с добавлением '...' (ellipsis)."""
    if not text or max_w <= 0:
        return ""
    fm = QFontMetricsF(p.font())
    if fm.horizontalAdvance(text) <= max_w:
        return text
    ell = "..."
    if fm.horizontalAdvance(ell) > max_w:
        return ""
    s = text
    while s and fm.horizontalAdvance(s + ell) > max_w:
        s = s[:-1]
    return s + ell


def _truncate35(s: str) -> str:
    """Обрезка из price_tag_printer.h: >35 -> 32 символа + '...'."""
    return s[:32] + "..." if len(s) > 35 else s


def _worker_first_name(full_name: str) -> str:
    """Извлечение имени из ФИО (сохранено для совместимости)."""
    parts = str(full_name or "").split()
    if len(parts) >= 2:
        return parts[1]
    return parts[0] if parts else ""


def _worker_last_name(full_name: str) -> str:
    """Извлечение ФАМИЛИИ из ФИО (первое слово) — печатается напротив id."""
    parts = str(full_name or "").split()
    return parts[0] if parts else ""


# =============================================================================
# Статуя (IDR_PNG_STATUE). Кэш потокобезопасен — аналог std::call_once.
# =============================================================================
_STATUE_LOCK = threading.Lock()
_STATUE_CACHE: Optional[QImage] = None
_STATUE_TRIED: bool = False


def _load_statue() -> Optional[QImage]:
    """
    PriceTagPrinter::loadStatue — загрузка PNG и перекраска непрозрачных
    пикселей в STATUE_RED через CompositionMode_DestinationIn (без заморозки GUI).
    Если файла нет — None (как при неудачной loadStatue в C++).
    """
    global _STATUE_CACHE, _STATUE_TRIED
    with _STATUE_LOCK:
        if _STATUE_TRIED:
            return _STATUE_CACHE
        _STATUE_TRIED = True
        try:
            here = Path(__file__).resolve().parent
            roots = (get_app_data_path(), here, here.parent)
            found: Optional[Path] = None
            for root in roots:
                for name in STATUE_FILE_NAMES:
                    candidate = root / name
                    if candidate.is_file():
                        found = candidate
                        break
                if found:
                    break
            if found is None:
                g_logger.warning(
                    "loadStatue: rc.png/statue.png не найден — ценник печатается "
                    "без изображения статуи (как в C++ при отсутствии ресурса)"
                )
                return None
            g_logger.info(f"loadStatue: loading statue resource '{found}'")
            img = QImage(str(found))
            if img.isNull():
                g_logger.error(f"loadStatue: не удалось загрузить '{found}'")
                return None
            img = img.convertToFormat(QImage.Format.Format_ARGB32)
            red = QColor(STATUE_RED[0], STATUE_RED[1], STATUE_RED[2])
            tinted = QImage(img.size(), QImage.Format.Format_ARGB32)
            tinted.fill(red)
            tp = QPainter(tinted)
            try:
                # DestinationIn: остаётся красный цвет там, где alpha исходника > 0,
                # с сохранением исходной alpha (полупрозрачность не теряется).
                tp.setCompositionMode(
                    QPainter.CompositionMode.CompositionMode_DestinationIn
                )
                tp.drawImage(0, 0, img)
            finally:
                tp.end()
            _STATUE_CACHE = tinted
            g_logger.info(
                f"loadStatue: statue recolored to RED, "
                f"size={tinted.width()}x{tinted.height()}"
            )
            return _STATUE_CACHE
        except Exception as exc:
            g_logger.error(f"loadStatue exception: {exc}")
            return None


# =============================================================================
# Выбор принтера и определение «интерактивного» порта (receipt_printer.h).
# =============================================================================
def _select_printer() -> Optional[QPrinterInfo]:
    """ReceiptPrinter::selectPrinter — override -> default -> первый локальный."""
    try:
        if PRINTER_NAME_OVERRIDE:
            g_logger.info(f"selectPrinter: using OVERRIDE printer = {PRINTER_NAME_OVERRIDE}")
            for info in QPrinterInfo.availablePrinters():
                if info.printerName() == PRINTER_NAME_OVERRIDE:
                    return info
            g_logger.error("selectPrinter: OVERRIDE printer not found")
            return None
        default = QPrinterInfo.defaultPrinter()
        if not default.isNull():
            g_logger.info(f"selectPrinter: default printer = {default.printerName()}")
            return default
        g_logger.warning("selectPrinter: no default printer, enumerating local printers")
        printers = QPrinterInfo.availablePrinters()
        if printers:
            g_logger.info(f"selectPrinter: fallback printer = {printers[0].printerName()}")
            return printers[0]
        g_logger.error("selectPrinter: no printers available")
        return None
    except Exception as exc:
        g_logger.error(f"selectPrinter exception: {exc}")
        return None


def _printer_port_name(printer_name: str) -> str:
    """Имя порта через штатный Windows Winspool API (GetPrinterW, level 2)."""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        winspool = ctypes.WinDLL("winspool.drv")
        handle = wintypes.HANDLE()
        ok = winspool.OpenPrinterW(ctypes.c_wchar_p(printer_name),
                                   ctypes.byref(handle), None)
        if not ok:
            g_logger.warning(
                f"_printer_port_name: OpenPrinterW failed, err={ctypes.GetLastError()}"
            )
            return ""
        try:
            needed = wintypes.DWORD(0)
            winspool.GetPrinterW(handle, 2, None, 0, ctypes.byref(needed))
            if needed.value == 0:
                return ""
            buf = (ctypes.c_ubyte * needed.value)()
            if not winspool.GetPrinterW(handle, 2, buf, needed, ctypes.byref(needed)):
                return ""

            class PRINTER_INFO_2W(ctypes.Structure):
                _fields_ = [
                    ("pServerName", wintypes.LPWSTR),
                    ("pPrinterName", wintypes.LPWSTR),
                    ("pShareName", wintypes.LPWSTR),
                    ("pPortName", wintypes.LPWSTR),
                    ("pDriverName", wintypes.LPWSTR),
                    ("pComment", wintypes.LPWSTR),
                    ("pLocation", wintypes.LPWSTR),
                    ("pDevMode", ctypes.c_void_p),
                    ("pSepFile", wintypes.LPWSTR),
                    ("pPrintProcessor", wintypes.LPWSTR),
                    ("pDatatype", wintypes.LPWSTR),
                    ("pParameters", wintypes.LPWSTR),
                    ("pSecurityDescriptor", ctypes.c_void_p),
                    ("Attributes", wintypes.DWORD),
                    ("Priority", wintypes.DWORD),
                    ("DefaultPriority", wintypes.DWORD),
                    ("StartTime", wintypes.DWORD),
                    ("UntilTime", wintypes.DWORD),
                    ("Status", wintypes.DWORD),
                    ("cJobs", wintypes.DWORD),
                    ("AveragePPM", wintypes.DWORD),
                ]

            info = PRINTER_INFO_2W.from_buffer(buf)
            return info.pPortName or ""
        finally:
            winspool.ClosePrinter(handle)
    except Exception as exc:
        g_logger.warning(f"_printer_port_name exception: {exc}")
        return ""


def _is_prompt_port(printer_name: str) -> bool:
    """ReceiptPrinter::isPromptPort — виртуальные принтеры и PORTPROMPT:/FILE:."""
    try:
        lower = printer_name.lower()
        for marker in ("print to pdf", "xps", "onenote", "fax"):
            if marker in lower:
                g_logger.info(
                    f"isPromptPort: printer name indicates interactive/virtual: {printer_name}"
                )
                return True
        port = _printer_port_name(printer_name)
        if port:
            g_logger.info(f"isPromptPort: printer '{printer_name}' port = {port}")
            if port.upper() in ("PORTPROMPT:", "FILE:"):
                return True
        return False
    except Exception as exc:
        g_logger.warning(f"isPromptPort exception: {exc}")
        return False


def _create_printer(info: QPrinterInfo, doc_name: str) -> Optional[QPrinter]:
    """
    ReceiptPrinter::createLandscapeDC — для ленты (cross < 120 мм) PORTRAIT,
    иначе LANDSCAPE. Метрики страницы берутся как HORZRES/VERTRES/LOGPIXELS.
    """
    try:
        if QApplication.instance() is None:
            g_logger.error("_create_printer: no QApplication")
            return None
        printer = QPrinter(info, QPrinter.PrinterMode.HighResolution)
        printer.setFullPage(False)  # начало координат = печатная область, как в GDI DC
        printer.setDocName(doc_name)
        rect = printer.pageRect(QPrinter.Unit.DevicePixel)
        dpi_x = printer.logicalDpiX() or printer.resolution()
        dpi_y = printer.logicalDpiY() or printer.resolution()
        if dpi_x <= 0 or dpi_y <= 0 or rect.width() <= 0 or rect.height() <= 0:
            g_logger.error("_create_printer: invalid printer metrics")
            return None
        cross_mm = min(rect.width() * 25.4 / dpi_x, rect.height() * 25.4 / dpi_y)
        g_logger.info(
            f"_create_printer: probe - HORZRES={int(rect.width())}, "
            f"VERTRES={int(rect.height())}, dpi={dpi_x}x{dpi_y}, crossAxis={cross_mm} mm"
        )
        if cross_mm < 120.0:
            printer.setPageOrientation(QPageLayout.Orientation.Portrait)
            g_logger.info("_create_printer: TAPE detected -> PORTRAIT orientation")
        else:
            printer.setOrientation(QPrinter.Orientation.Landscape)
            g_logger.info("_create_printer: LANDSCAPE orientation")
        return printer
    except Exception as exc:
        g_logger.error(f"_create_printer exception: {exc}")
        return None


def _printer_metrics(printer: QPrinter) -> tuple[int, int, int, int]:
    """pageW, pageH, dpiX, dpiY (аналог GetDeviceCaps)."""
    rect = printer.pageRect(QPrinter.Unit.DevicePixel)
    dpi_x = printer.logicalDpiX() or printer.resolution()
    dpi_y = printer.logicalDpiY() or printer.resolution()
    return int(rect.width()), int(rect.height()), int(dpi_x), int(dpi_y)


def _save_png(image: QImage, path: Path) -> bool:
    """Сохранение PNG-превью (аналог Gdiplus::Bitmap::Save)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if image.save(str(path), "PNG"):
            return True
        g_logger.error(f"_save_png: PNG save failed for {path}")
        return False
    except Exception as exc:
        g_logger.error(f"_save_png exception for {path}: {exc}")
        return False


# =============================================================================
# Формирование данных документа из ItemRow + ответа сервера.
# =============================================================================
def _build_receipt_items(items: list[ItemRow], created: Any) -> list[dict]:
    """
    Аналог обогащения m_receiptSnapshot.items реальными id из ответа
    server.cpp::handleAddItemsBatch (okResp["items"] — созданные записи).
    Содержимое берётся из локальных позиций, из сервера — только id и barcode.
    """
    result: list[dict] = []
    server_rows: list[dict] = []
    if isinstance(created, list):
        server_rows = [c for c in created if isinstance(c, dict)]
    else:
        g_logger.warning("_build_receipt_items: сервер не вернул items[]")
    if len(server_rows) != len(items):
        g_logger.warning(
            f"_build_receipt_items: count mismatch local={len(items)} "
            f"server={len(server_rows)} — сопоставление по наименованию/цене"
        )
    used: set[int] = set()
    for idx, it in enumerate(items):
        row: Optional[dict] = None
        if len(server_rows) == len(items):
            row = server_rows[idx]
            used.add(idx)
        else:
            for j, cand in enumerate(server_rows):
                if j in used:
                    continue
                cand_desc = str(cand.get("description") or "")
                try:
                    cand_price = float(cand.get("estimated_price")
                                       or cand.get("price") or 0.0)
                except (TypeError, ValueError):
                    cand_price = 0.0
                if cand_desc == it.description and abs(cand_price - it.price) < 0.005:
                    row = cand
                    used.add(j)
                    break
        item_id = 0
        barcode = ""
        if row is not None:
            try:
                item_id = int(row.get("id") or row.get("item_id") or 0)
            except (TypeError, ValueError):
                item_id = 0
            barcode = str(row.get("barcode") or "")
            if barcode and not shop_barcode_is_valid(barcode):
                g_logger.warning(
                    f"_build_receipt_items: некорректный barcode '{barcode}' "
                    f"для позиции #{idx + 1}"
                )
                barcode = ""
            if not barcode and item_id > 0:
                barcode = shop_barcode_make(item_id)
            if barcode and item_id <= 0:
                item_id = shop_barcode_try_parse(barcode)
        else:
            g_logger.error(
                f"_build_receipt_items: позиция #{idx + 1} '{it.description}' "
                f"не сопоставлена с записью сервера"
            )
        qty_raw = float(it.qty)
        if qty_raw.is_integer():
            quantity = int(qty_raw)
        else:
            quantity = int(math.floor(qty_raw + 0.5))
            g_logger.warning(
                f"_build_receipt_items: дробное количество {qty_raw} позиции "
                f"#{idx + 1} приведено к целому {quantity} (ReceiptItem.quantity — int)"
            )
        result.append({
            "item_id": item_id,
            "barcode": barcode,
            "description": it.description,
            "characteristic": it.condition,
            "quantity": quantity,
            "price": float(it.price),
            "client_amount": commission_client_amount(float(it.price), quantity),
            "note": it.note,
        })
        g_logger.info(
            f"_build_receipt_items: #{idx + 1} id={item_id} "
            f"barcode='{barcode}' desc='{it.description}' "
            f"price={it.price} qty={quantity}"
        )
    return result


def _build_receipt_data(appendix_number: int, client_id: int,
                        client_full_name: str,
                        receipt_items: list[dict]) -> dict:
    """ReceiptData (receipt_printer.h)."""
    total_qty = sum(int(i["quantity"]) for i in receipt_items)
    total_value = sum(float(i["price"]) * int(i["quantity"]) for i in receipt_items)
    total_client = sum(commission_client_amount(float(i["price"]), int(i["quantity"]))
                       for i in receipt_items)
    return {
        "appendix_number": int(appendix_number),
        "client_id": int(client_id),
        "client_full_name": client_full_name,
        "items": receipt_items,
        "total_qty": total_qty,
        "total_value": total_value,
        "total_client_amount": total_client,
    }


# =============================================================================
# ReceiptPrinter::renderDocument — растрирование приложения к договору.
# =============================================================================
def _render_receipt_document(p: QPainter, d: dict, dpi: int,
                             page_w: int, page_h: int) -> None:
    """Дословный порт renderDocument (режим spool = false, tape-native)."""
    g_logger.info(
        f"renderDocument dpi={dpi}, pageW={page_w}, pageH={page_h} (tape-native layout)"
    )
    f_title = _make_font(10, True, dpi)
    f_normal = _make_font(10, False, dpi)
    f_bold = _make_font(10, True, dpi)
    f_small = _make_font(8, False, dpi)
    f_big = _make_font(10, True, dpi)
    f_small_bold = _make_font(8, True, dpi)
    line_step = _muldiv(14, dpi, 72)
    now = time.time()
    valid_until = now + float(APPENDIX_VALID_DAYS) * 86400.0
    left = _mm(1, dpi)
    right = page_w - _mm(1, dpi)
    printable_w = right - left
    title_right = right
    num_right = right
    table_w = printable_w
    row_h = line_step + 2
    g_logger.info(f"renderDocument: tableW={table_w} px (printableW={printable_w})")
    p.setPen(QPen(QColor(0, 0, 0)))
    y = _mm(1, dpi)
    p.setFont(f_title)
    cx, cy = _extent(p, STORE_NAME)
    _text_out(p, title_right - cx, y, STORE_NAME)
    y += cy
    p.setFont(f_bold)
    cx, cy = _extent(p, CONTRACT_TITLE)
    _text_out(p, title_right - cx, y, CONTRACT_TITLE)
    y += cy
    p.setFont(f_bold)
    date_str = format_date_ddmmyyyy(now)
    num_str = f"Приложение № {d['appendix_number']}"
    date_w, _ = _extent(p, date_str)
    num_w, _ = _extent(p, num_str)
    gap = _mm(2, dpi)
    if date_w + gap + num_w <= printable_w:
        _text_out(p, left, y, date_str)
        _text_out(p, num_right - num_w, y, num_str)
        y += line_step
    else:
        _text_out(p, left, y, date_str)
        y += line_step
        _text_out(p, num_right - num_w, y, num_str)
        y += line_step
    area_left = 0
    area_right = page_w
    payload = f"SHOPAPP{d['appendix_number']}".replace(" ", "")
    _draw_barcode_line(
        p, area_left, area_right, y, _mm(8, dpi), payload,
        max_module_px=None,
    )
    y += _mm(8, dpi)
    # Реквизиты магазина (последняя строка — «ИФНС РФ по г.Санкт-Петербургу №23»).
    p.setFont(f_small)
    for s in STORE_REQUISITES:
        for ln in _wrap_text_px(p, s, printable_w):
            _text_out(p, left, y, ln)
            y += _extent(p, ln)[1]
    # ФИО комитента ЖИРНЫМ сразу после реквизитов, далее — текст/таблицы.
    p.setFont(f_bold)
    fio_lines = _wrap_text_px(p, d["client_full_name"], printable_w)
    if fio_lines:
        for ln in fio_lines:
            _text_out(p, left, y, ln)
            y += _extent(p, ln)[1]
        g_logger.info(
            f"ReceiptPrinter: consignor FIO printed in BOLD after requisites: "
            f"'{d['client_full_name']}' ({len(fio_lines)} line(s))"
        )
    else:
        g_logger.warning(
            "ReceiptPrinter: client_full_name is EMPTY - FIO line NOT printed"
        )
    p.setFont(f_normal)
    for line in CONSIGNOR_LINES:
        for ln in _wrap_text_px(p, line, printable_w):
            _text_out(p, left, y, ln)
            y += _extent(p, ln)[1]
    p.setFont(f_bold)
    _text_out(p, left, y, "Перечень товаров")
    y += line_step
    pen = QPen(QColor(0, 0, 0))
    pen.setWidth(1)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    def col_x(i: int) -> int:
        x = left
        for k in range(i):
            x += table_w * RECEIPT_COL_PCT[k] // 100
        return x

    g_logger.info("ReceiptPrinter: === COMMISSION CALCULATION CONTROL ===")
    calculated: list[float] = []
    total_client_calc = 0.0
    total_store_calc = 0.0
    for i, item in enumerate(d["items"]):
        store_pct, client_pct = commission_calculate_by_price(item["price"])
        ca = commission_client_amount(item["price"], item["quantity"])
        sa = commission_store_amount(item["price"], item["quantity"])
        calculated.append(ca)
        total_client_calc += ca
        total_store_calc += sa
        g_logger.info(
            f"ReceiptPrinter: item #{i + 1} desc='{item['description']}', "
            f"price={item['price']}, qty={item['quantity']}, "
            f"clientPercent={client_pct}%, storePercent={store_pct}%, "
            f"clientAmount={ca}, storeAmount={sa}"
        )
    g_logger.info(
        f"ReceiptPrinter: TOTAL calculated - clientAmount={total_client_calc}, "
        f"storeAmount={total_store_calc}"
    )

    def draw_column_header() -> None:
        nonlocal y
        hdr_h = line_step + 2
        p.setFont(f_small_bold)
        _rect(p, left, y, left + table_w, y + hdr_h)
        for c in range(1, 5):
            p.drawLine(col_x(c), y, col_x(c), y + hdr_h - 1)
        _text_out(p, col_x(0) + 1, y + 2, "№")
        _text_out(p, col_x(1) + 1, y + 2, "Товар")
        _text_out(p, col_x(2) + 1, y + 2, "Кол")
        _text_out(p, col_x(3) + 1, y + 2, "Цена")
        _text_out(p, col_x(4) + 1, y + 2, "На руки")
        y += hdr_h

    def draw_totals_row() -> None:
        """ИТОГИ «Перечень товаров» — без наложения подписей и значений."""
        nonlocal y
        label_w = table_w * 55 // 100
        value_x = left + label_w
        value_cell_w = table_w - label_w - 6
        rows = (
            ("Общее количество", str(d["total_qty"]), f_small),
            ("Сумма на продажу", format_money(d["total_value"]), f_small),
            ("Сумма на руки", format_money(total_client_calc), f_small_bold),
        )
        for label, value, font in rows:
            p.setFont(font)
            lines = _wrap_text_px(p, label, label_w - 4)
            row_h_cur = max(1, len(lines)) * line_step + 2
            _rect(p, left, y, left + table_w, y + row_h_cur)
            p.drawLine(value_x, y, value_x, y + row_h_cur - 1)
            for idx, ln in enumerate(lines):
                _text_out(p, left + 2, y + 2 + idx * line_step, ln)
            value_txt = _fit_text_px(p, value, value_cell_w)
            vw, _ = _extent(p, value_txt)
            vx = left + table_w - 2 - vw
            if vx < value_x + 2:
                vx = value_x + 2
            _text_out(p, vx, y + 2, value_txt)
            g_logger.info(
                f"renderDocument: totals row '{label}' = '{value_txt}' "
                f"(labelX={left + 2}, valueX={vx}, rowH={row_h_cur})"
            )
            y += row_h_cur

    draw_column_header()
    p.setFont(f_normal)
    desc_col_w = table_w * RECEIPT_COL_PCT[1] // 100 - 4
    for i, item in enumerate(d["items"]):
        if y + row_h * 3 > page_h - _mm(8, dpi):
            g_logger.warning("renderDocument: table overflow within single tape raster")
        lines_d = _wrap_text_px(p, item["description"], desc_col_w)
        row_lines = max(1, len(lines_d))
        row_h_cur = row_lines * line_step + 2
        _rect(p, left, y, left + table_w, y + row_h_cur)
        for c in range(1, 5):
            p.drawLine(col_x(c), y, col_x(c), y + row_h_cur - 1)
        _text_out(p, col_x(0) + 1, y + 2, str(i + 1))
        _text_out(p, col_x(2) + 1, y + 2, str(item["quantity"]))
        _text_out(p, col_x(3) + 1, y + 2, format_money(item["price"]))
        _text_out(p, col_x(4) + 1, y + 2, format_money(calculated[i]))
        idx_d = 0
        for ln in lines_d:
            _text_out(p, col_x(1) + 1, y + 2 + idx_d * line_step, ln)
            idx_d += 1
        y += row_h_cur
    draw_totals_row()
    p.setFont(f_big)
    label = "Приложение действительно до"
    _text_out(p, left, y, label)
    y += _extent(p, label)[1]
    valid_str = format_date_ddmmyyyy(valid_until)
    _text_out(p, left, y, valid_str)
    y += _extent(p, valid_str)[1]
    p.setFont(f_normal)
    for line in NOTE_LINES:
        for ln in _wrap_text_px(p, line, printable_w):
            _text_out(p, left, y, ln)
            y += _extent(p, ln)[1]
    p.setFont(f_bold)
    for line in FOOTER_LINES:
        for ln in _wrap_text_px(p, line, printable_w):
            _text_out(p, left, y, ln)
            y += _extent(p, ln)[1]
    bottom_cell_w = printable_w * 2 // 4
    bh = 6 * line_step + 4
    _rect(p, left, y, left + bottom_cell_w, y + bh)
    p.setFont(f_bold)
    _text_out(p, left + 2, y + 2, "Комитент")
    p.setFont(f_small_bold)
    _text_out(p, left + 2, y + line_step, str(d["client_id"]))
    y += bh
    g_logger.info(
        f"ReceiptPrinter: document rendered, appendix={d['appendix_number']}, height={y}px"
    )


def _render_receipt_preview_png(d: dict) -> str:
    """ReceiptPrinter::renderPreviewPng -> %LOCALAPPDATA%\\TerminalKiosk\\receipts."""
    try:
        need_mm = 260 + len(d["items"]) * 15
        dpi = RENDER_DPI
        px_w = int(math.floor(TAPE_WIDTH_MM / 25.4 * dpi + 0.5))
        px_h = int(math.floor(need_mm / 25.4 * dpi + 0.5))
        g_logger.info(f"ReceiptPrinter: preview DIB {px_w}x{px_h} @ {dpi} DPI (tape-native)")
        img = QImage(px_w, px_h, QImage.Format.Format_ARGB32)
        if img.isNull():
            g_logger.error("ReceiptPrinter: preview image allocation failed")
            return ""
        img.fill(Qt.GlobalColor.white)
        p = QPainter(img)
        try:
            _render_receipt_document(p, d, dpi, px_w, px_h)
        finally:
            p.end()
        img.setDotsPerMeterX(int(dpi / 0.0254))
        img.setDotsPerMeterY(int(dpi / 0.0254))
        path = get_app_data_path() / "receipts" / f"appendix{d['appendix_number']}.png"
        return str(path) if _save_png(img, path) else ""
    except Exception as exc:
        g_logger.error(f"_render_receipt_preview_png exception: {exc}")
        return ""


def print_receipt(appendix_number: int, client_id: int, client_full_name: str,
                  items: list[ItemRow], created: Any,
                  copies: int = RECEIPT_COPIES_DEFAULT) -> bool:
    """
    ReceiptPrinter::print — печать приложения к договору на ленте 70 мм.
    Число экземпляров задаётся copies (RECEIPT_COPIES_FIRST_TIME=2 только для
    впервые зарегистрированного комитента, иначе RECEIPT_COPIES_DEFAULT=1).
    ФИО комитента печатается жирным после реквизитов.
    Печать ценников (print_price_tags) не затрагивается.
    """
    if not isinstance(copies, int) or copies < 1:
        g_logger.warning(f"ReceiptPrinter::print: invalid copies={copies!r}, forced 1")
        copies = 1
    receipt_items = _build_receipt_items(items, created)
    d = _build_receipt_data(appendix_number, client_id, client_full_name, receipt_items)
    g_logger.info(
        f"ReceiptPrinter::print: started, appendix={d['appendix_number']}, "
        f"client={d['client_id']}, items={len(d['items'])}, copies={copies}, "
        f"client_fio='{client_full_name}'"
    )
    try:
        png = _render_receipt_preview_png(d)
        if png:
            g_logger.info(f"ReceiptPrinter: PNG preview saved: {png}")
        else:
            g_logger.warning("ReceiptPrinter: PNG preview was NOT created")
        info = _select_printer()
        if info is None:
            g_logger.error("ReceiptPrinter::print: no printer available")
            return False
        name = info.printerName()
        g_logger.info(f"ReceiptPrinter: selected printer = {name}")
        if _is_prompt_port(name):
            g_logger.warning(
                f"ReceiptPrinter: printer '{name}' is interactive. "
                f"Spooler print SKIPPED; inspect PNG preview: {png}"
            )
            return True
        doc_name = f"Приложение_лента_{d['appendix_number']}"
        printer = _create_printer(info, doc_name)
        if printer is None:
            g_logger.error(f"ReceiptPrinter::print: CreateDC failed for {name}")
            return False
        page_w, page_h, dpi_x, dpi_y = _printer_metrics(printer)
        cross_mm = min(page_w * 25.4 / dpi_x, page_h * 25.4 / dpi_y)
        g_logger.info(
            f"ReceiptPrinter: printer type detection - HORZRES={page_w}, VERTRES={page_h}, "
            f"LOGPIXELSX={dpi_x}, LOGPIXELSY={dpi_y}, crossAxis={cross_mm} mm, "
            f"isTape={'YES' if cross_mm < 120.0 else 'NO'}"
        )
        if cross_mm >= 120.0:
            g_logger.warning(
                "ReceiptPrinter: non-tape DC detected, but A4 is ABOLISHED by spec - "
                "forcing tape pipeline"
            )
        need_mm = 260 + len(d["items"]) * 15
        g_logger.info(f"ReceiptPrinter: estimated doc height={need_mm} mm (along tape)")
        src_w = int(math.floor(TAPE_WIDTH_MM / 25.4 * RENDER_DPI + 0.5))
        src_h = int(math.floor(need_mm / 25.4 * RENDER_DPI + 0.5))
        g_logger.info(
            f"ReceiptPrinter: source DIB {src_w}x{src_h} @ {RENDER_DPI} DPI (tape-native, NO A4)"
        )
        img = QImage(src_w, src_h, QImage.Format.Format_ARGB32)
        if img.isNull():
            g_logger.error("ReceiptPrinter::print: CreateDIBSection failed")
            return False
        img.fill(Qt.GlobalColor.white)
        rp = QPainter(img)
        try:
            _render_receipt_document(rp, d, RENDER_DPI, src_w, src_h)
        finally:
            rp.end()
        max_safe_mm = 70
        spec_w = _mm(min(TAPE_WIDTH_MM, max_safe_mm), dpi_x)
        avail_px = min(page_w, spec_w) - _mm(1, dpi_x)
        if avail_px <= 0:
            g_logger.error("ReceiptPrinter::print: printable width <= 0")
            return False
        k = float(avail_px) / float(src_w)
        dest_w = avail_px
        dest_h = int(math.floor(src_h * k + 0.5))
        off_x = 0
        off_y = _mm(2, dpi_y)
        g_logger.info(
            f"ReceiptPrinter: FIT-SCALE k={k}, dest={dest_w}x{dest_h} px "
            f"({dest_w * 25.4 / dpi_x}x{dest_h * 25.4 / dpi_y} mm), "
            f"offX={off_x}, offY={off_y}, page={page_w}x{page_h}, ROTATION=NONE"
        )
        painter = QPainter()
        if not painter.begin(printer):
            g_logger.error("ReceiptPrinter::print: StartDoc/StartPage failed")
            return False
        try:
            for copy_index in range(copies):
                painter.fillRect(0, 0, page_w, page_h, Qt.GlobalColor.white)
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawImage(
                    QRectF(float(off_x), float(off_y), float(dest_w), float(dest_h)),
                    img, QRectF(0.0, 0.0, float(src_w), float(src_h)),
                )
                g_logger.info(
                    f"ReceiptPrinter: copy {copy_index + 1}/{copies} spooled, "
                    f"appendix={d['appendix_number']}"
                )
                if copy_index < copies - 1:
                    if not printer.newPage():
                        g_logger.error(
                            f"ReceiptPrinter::print: StartPage failed for copy "
                            f"{copy_index + 2}"
                        )
                        return False
        finally:
            if not painter.end():
                g_logger.error("ReceiptPrinter::print: EndDoc failed")
                return False
        g_logger.info(
            f"ReceiptPrinter::print: finished, ok=true, appendix={d['appendix_number']}, "
            f"copies={copies}"
        )
        return True
    except Exception as exc:
        g_logger.error(f"ReceiptPrinter::print exception: {exc}")
        return False


# =============================================================================
# PriceTagPrinter::renderTagDocument — растрирование одного ценника.
# =============================================================================
def _render_tag_document(p: QPainter, t: dict, dpi: int) -> None:
    """Отрисовка ценника 76 x 87 мм (исправления наложений сохранены)."""
    line_step = _muldiv(14, dpi, 72)
    f_head = _make_font(10, True, dpi)
    f_lbl = _make_font(8, False, dpi)
    f_val = _make_font(8, True, dpi)
    f_small = _make_font(8, False, dpi)
    f_big = _make_font(10, True, dpi)
    f_vert = _make_font(7, False, dpi)
    value_shift = _mm(5, dpi)

    def xmm(mm: float) -> int:
        return _mm(int(round(mm * 76.0 / 57.0)), dpi)

    def ymm(mm: float) -> int:
        return _mm(int(round(mm * 52.0 / 40.0)), dpi)

    payload = shop_barcode_make(t["item_id"])
    if not payload:
        g_logger.error(f"buildTagPayload: invalid itemId={t['item_id']}")
        return
    g_logger.info(f"buildTagPayload: itemId={t['item_id']}, barcode='{payload}'")
    p.setPen(QPen(QColor(0, 0, 0)))
    left_margin = xmm(1)
    right_edge = xmm(38)
    vertical_barcode_width = _mm(6, dpi)
    vertical_barcode_x = xmm(39) + _mm(10, dpi)
    vertical_barcode_top = ymm(6)
    vertical_barcode_bottom = ymm(38) + _mm(10, dpi) + _mm(5, dpi)
    text_right = vertical_barcode_x - _mm(2, dpi)
    gap = _mm(2, dpi)
    val_x = xmm(14) + value_shift
    y = ymm(2)
    _hline(p, left_margin, y, right_edge)
    y += line_step
    p.setFont(f_head)
    cx, _ = _extent(p, TAG_STORE_HEADER)
    _text_out(p, left_margin + (right_edge - left_margin - cx) // 2, y, TAG_STORE_HEADER)
    y += line_step
    statue = _load_statue()
    if statue is not None and not statue.isNull():
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.drawImage(
            QRectF(float(left_margin), float(y), float(xmm(6)), float(ymm(6))),
            statue,
            QRectF(0.0, 0.0, float(statue.width()), float(statue.height())),
        )
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
    top_left = xmm(7)
    top_right = xmm(33)
    top_top = y
    top_bottom = y + ymm(4)
    top_w = top_right - top_left
    top_h = top_bottom - top_top
    barcode_img = QImage(top_w, top_h, QImage.Format.Format_ARGB32)
    if barcode_img.isNull():
        g_logger.error("PriceTagPrinter: barcode image allocation failed")
        return
    barcode_img.fill(Qt.GlobalColor.white)
    bp = QPainter(barcode_img)
    try:
        _draw_barcode_line(bp, 0, top_w, 0, top_h, payload)
    finally:
        bp.end()
    p.drawImage(top_left, top_top, barcode_img)
    p.setFont(f_lbl)
    cx, _ = _extent(p, payload)
    _text_out(p, top_left + (top_w - cx) // 2, top_bottom, payload)
    y = top_bottom + line_step
    y += 2 * line_step
    # ---------------- Строка "Товарный ярлык" ----------------
    p.setFont(f_lbl)
    label = "Товарный ярлык"
    _text_out(p, left_margin, y, label)
    lbl_w, _ = _extent(p, label)
    p.setFont(f_val)
    num_val = f"{t['appendix_number']}+{t['ordinal']}"
    num_w, _ = _extent(p, num_val)
    num_x = max(val_x, left_margin + lbl_w + gap)
    _text_out(p, num_x, y, num_val)
    if num_x + num_w > text_right:
        g_logger.warning(
            f"PriceTagPrinter: tag number '{num_val}' width {num_w}px exceeds "
            f"text area (numX={num_x}, textRight={text_right})"
        )
    p.setFont(f_lbl)
    date_lbl = "дата"
    date_lbl_w, _ = _extent(p, date_lbl)
    p.setFont(f_val)
    date_str = format_date_ddmmyyyy(t["date"])
    date_w, _ = _extent(p, date_str)
    date_lbl_x = num_x + num_w + gap
    if date_lbl_x + date_lbl_w + gap + date_w <= text_right:
        p.setFont(f_lbl)
        _text_out(p, date_lbl_x, y, date_lbl)
        p.setFont(f_val)
        _text_out(p, date_lbl_x + date_lbl_w + gap, y, date_str)
        g_logger.info(
            f"PriceTagPrinter: tag number='{num_val}' at x={num_x} (w={num_w}), "
            f"date='{date_str}' on same line at x={date_lbl_x + date_lbl_w + gap}"
        )
    else:
        y += line_step
        p.setFont(f_lbl)
        _text_out(p, left_margin, y, date_lbl)
        p.setFont(f_val)
        _text_out(p, left_margin + date_lbl_w + gap, y, date_str)
        g_logger.info(
            f"PriceTagPrinter: tag number='{num_val}' at x={num_x} (w={num_w}); "
            f"date='{date_str}' WRAPPED to next line (no overlap)"
        )
    y += line_step
    # ---------------- Наименование ----------------
    p.setFont(f_lbl)
    _text_out(p, left_margin, y, "Наименование")
    p.setFont(f_val)
    desc = _fit_text_px(p, _truncate35(t["description"]), text_right - val_x)
    _text_out(p, val_x, y, desc)
    y += line_step
    # ---------------- Характеристика ----------------
    p.setFont(f_lbl)
    _text_out(p, left_margin, y, "Характеристика")
    p.setFont(f_val)
    charact = _fit_text_px(p, _truncate35(t["characteristic"]), text_right - val_x)
    _text_out(p, val_x, y, charact)
    y += line_step
    # ---------------- Примечание ----------------
    p.setFont(f_lbl)
    _text_out(p, left_margin, y, "Примечание:")
    note_text = str(t.get("note") or "").replace("\r", " ").replace("\n", " ").strip()
    if note_text:
        p.setFont(f_small)
        note_w = text_right - val_x
        note_lines = _wrap_text_px_hard(p, note_text, note_w)
        if len(note_lines) > TAG_NOTE_MAX_LINES:
            g_logger.warning(
                f"PriceTagPrinter: note too long ({len(note_lines)} lines), "
                f"truncated to {TAG_NOTE_MAX_LINES} lines"
            )
            kept = note_lines[:TAG_NOTE_MAX_LINES - 1]
            rest = " ".join(note_lines[TAG_NOTE_MAX_LINES - 1:])
            kept.append(_fit_text_px(p, rest, note_w))
            note_lines = kept
        for i, ln in enumerate(note_lines):
            _text_out(p, val_x, y + i * line_step, ln)
        y += (len(note_lines) - 1) * line_step
        g_logger.info(
            f"PriceTagPrinter: note printed in {len(note_lines)} line(s), "
            f"right limit={text_right}px (no barcode overlap)"
        )
    else:
        g_logger.warning("PriceTagPrinter: note is empty; only 'Примечание:' label printed")
    y += line_step
    # ---------------- Цена ----------------
    p.setFont(f_big)
    _text_out(p, left_margin, y, "Цена:")
    _text_out(p, val_x, y, format_price_spaced(t["price"]))
    p.setFont(f_lbl)
    _text_out(p, xmm(34), y, "руб.")
    y += line_step
    # ---------------- id комитента + ФАМИЛИЯ товароведа ----------------
    p.setFont(f_lbl)
    id_label = "id:"
    _text_out(p, left_margin, y, id_label)
    id_label_w, _ = _extent(p, id_label)
    p.setFont(f_val)
    id_x = left_margin + id_label_w + _mm(5, dpi)
    id_str = str(t["client_id"])
    _text_out(p, id_x, y, id_str)
    id_w, _ = _extent(p, id_str)
    g_logger.info(
        f"PriceTagPrinter: id value shifted left: id_x={id_x} "
        f"(label_w={id_label_w}, gap=5mm), old val_x={val_x}"
    )
    p.setFont(f_small)
    worker_full_name = str(t.get("worker_full_name") or "").strip()
    worker_str = _worker_last_name(worker_full_name)
    if worker_str:
        worker_x = id_x + id_w + _mm(5, dpi)
        worker_str = _fit_text_px(p, _truncate35(worker_str), text_right - worker_x)
        _text_out(p, worker_x, y, worker_str)
        g_logger.info(
            f"PriceTagPrinter: worker LAST name printed: '{worker_str}' "
            f"(original: '{worker_full_name}', x={worker_x}, y={y})"
        )
    else:
        g_logger.error(
            "PriceTagPrinter: worker_full_name is empty; worker last name cannot "
            "be printed. Pass the operator's full name to print_price_tags()."
        )
    y += line_step
    _hline(p, left_margin, y, right_edge)
    # ---------------- Вертикальный штрих-код ----------------
    _draw_barcode_vertical(
        p, vertical_barcode_x, vertical_barcode_top, vertical_barcode_bottom,
        vertical_barcode_width, payload,
        max_module_px=None,
    )
    g_logger.info(
        f"drawBarcodeVertical: DIRECT draw at x={vertical_barcode_x}, "
        f"area=[{vertical_barcode_top},{vertical_barcode_bottom}], "
        f"barLength={vertical_barcode_width}, module=UNCAPPED (no rotation/resampling)"
    )
    p.setFont(f_vert)
    fm_vert = QFontMetricsF(f_vert)
    text_h = fm_vert.ascent() + fm_vert.descent()
    barcode_center_x = vertical_barcode_x + vertical_barcode_width // 2
    text_x = barcode_center_x - int(text_h / 2) + _mm(10, dpi)
    max_text_x = _mm(TAG_WIDTH_MM, dpi) - text_h - _mm(1, dpi)
    if text_x > max_text_x:
        text_x = max_text_x
    cx, _ = _extent(p, payload)
    text_y = vertical_barcode_top + ((vertical_barcode_bottom - vertical_barcode_top) - cx) // 2
    _text_out_vertical(p, text_x, text_y, payload)
    page_h_px = _mm(TAG_HEIGHT_MM, dpi)
    if y > page_h_px - _mm(2, dpi):
        g_logger.warning(
            f"PriceTagPrinter: tag content bottom y={y}px exceeds safe height "
            f"{page_h_px - _mm(2, dpi)}px; check note length / date wrap"
        )


def _render_tag_preview_png(t: dict) -> str:
    """PriceTagPrinter::renderTagPreviewPng -> ...\\TerminalKiosk\\pricetags."""
    try:
        dpi = RENDER_DPI
        px_w = int(math.floor(TAG_WIDTH_MM / 25.4 * dpi + 0.5))
        px_h = int(math.floor(TAG_HEIGHT_MM / 25.4 * dpi + 0.5))
        g_logger.info(f"PriceTagPrinter: preview DIB {px_w}x{px_h} @ {dpi} DPI")
        img = QImage(px_w, px_h, QImage.Format.Format_ARGB32)
        if img.isNull():
            g_logger.error("PriceTagPrinter: preview CreateDIBSection failed")
            return ""
        img.fill(Qt.GlobalColor.white)
        p = QPainter(img)
        try:
            _render_tag_document(p, t, dpi)
        finally:
            p.end()
        img.setDotsPerMeterX(int(dpi / 0.0254))
        img.setDotsPerMeterY(int(dpi / 0.0254))
        path = (get_app_data_path() / "pricetags" /
                f"appendix{t['appendix_number']}_item{t['ordinal']}.png")
        return str(path) if _save_png(img, path) else ""
    except Exception as exc:
        g_logger.error(f"_render_tag_preview_png exception: {exc}")
        return ""


def print_price_tags(appendix_number: int, client_id: int, client_full_name: str,
                     worker_full_name: str, items: list[ItemRow], created: Any) -> bool:
    """
    PriceTagPrinter::printForReceipt — печать ценников ПО ОДНОМУ НА КАЖДУЮ
    ЕДИНИЦУ товара, со штрих-кодом SHOP<item_id> из данных сервера.
    При невалидном item_id печать прерывается целиком (как в C++).
    Печать ценников НЕ изменена (по одному экземпляру на единицу).
    """
    receipt_items = _build_receipt_items(items, created)
    g_logger.info(
        f"PriceTagPrinter::printForReceipt: started, appendix={appendix_number}, "
        f"worker='{worker_full_name}', positions={len(receipt_items)}"
    )
    try:
        if not receipt_items:
            g_logger.warning("PriceTagPrinter::printForReceipt: no items, nothing to print")
            return True
        units: list[dict] = []
        ordinal = 0
        for it in receipt_items:
            qty = it["quantity"] if it["quantity"] > 0 else 1
            for _ in range(qty):
                ordinal += 1
                _, client_pct = commission_calculate_by_price(it["price"])
                t = {
                    "appendix_number": int(appendix_number),
                    "ordinal": ordinal,
                    "item_id": int(it["item_id"]),
                    "client_id": int(client_id),
                    "client_full_name": client_full_name,
                    "worker_full_name": worker_full_name,
                    "description": it["description"],
                    "characteristic": it["characteristic"],
                    "note": it["note"],
                    "price": float(it["price"]),
                    "per_unit_pay": float(it["price"]) * client_pct / 100.0,
                    "date": time.time(),
                }
                g_logger.info(
                    f"PriceTagPrinter: unit #{ordinal}, itemId={t['item_id']}, "
                    f"barcode={shop_barcode_make(t['item_id'])}, "
                    f"desc='{t['description']}', price={t['price']}"
                )
                if t["item_id"] <= 0:
                    g_logger.error(
                        f"PriceTagPrinter: itemId is invalid, barcode cannot be generated. "
                        f"appendix={appendix_number}, ordinal={ordinal}"
                    )
                    return False
                units.append(t)
        g_logger.info(f"PriceTagPrinter: total units to print={len(units)}")
        for t in units:
            png = _render_tag_preview_png(t)
            if png:
                g_logger.info(f"PriceTagPrinter: PNG preview saved: {png}")
            else:
                g_logger.warning(
                    f"PriceTagPrinter: PNG preview NOT created, ordinal={t['ordinal']}"
                )
        info = _select_printer()
        if info is None:
            g_logger.error("PriceTagPrinter: no printer available")
            return False
        name = info.printerName()
        g_logger.info(f"PriceTagPrinter: selected printer = {name}")
        if _is_prompt_port(name):
            g_logger.warning(
                f"PriceTagPrinter: printer '{name}' is interactive; "
                f"spool SKIPPED, inspect PNG previews"
            )
            return True
        printer = _create_printer(info, f"Ценники_приложение_{appendix_number}")
        if printer is None:
            g_logger.error(f"PriceTagPrinter: CreateDC failed for {name}")
            return False
        page_w, page_h, dpi_x, dpi_y = _printer_metrics(printer)
        g_logger.info(
            f"PriceTagPrinter: printer DC diagnostics - LOGPIXELSX={dpi_x}, "
            f"LOGPIXELSY={dpi_y}, HORZRES={page_w}, VERTRES={page_h}"
        )
        src_w = int(math.floor(TAG_WIDTH_MM / 25.4 * RENDER_DPI + 0.5))
        src_h = int(math.floor(TAG_HEIGHT_MM / 25.4 * RENDER_DPI + 0.5))
        cross_mm = min(page_w * 25.4 / dpi_x, page_h * 25.4 / dpi_y)
        tape = cross_mm < 120.0
        painter = QPainter()
        if not painter.begin(printer):
            g_logger.error("PriceTagPrinter: StartDocW failed")
            return False
        ok = True
        try:
            for index, t in enumerate(units):
                img = QImage(src_w, src_h, QImage.Format.Format_ARGB32)
                if img.isNull():
                    g_logger.error("PriceTagPrinter: CreateDIBSection failed completely")
                    ok = False
                    break
                img.fill(Qt.GlobalColor.white)
                rp = QPainter(img)
                try:
                    _render_tag_document(rp, t, RENDER_DPI)
                finally:
                    rp.end()
                g_logger.info(
                    f"PriceTagPrinter: renderTagDocument ordinal={t['ordinal']}, "
                    f"renderDpi={RENDER_DPI}, DIB={src_w}x{src_h}, mode=SPOOL"
                )
                painter.fillRect(0, 0, page_w, page_h, Qt.GlobalColor.white)
                if tape:
                    dest_w = _muldiv(src_w, dpi_x, RENDER_DPI)
                    dest_h = _muldiv(src_h, dpi_y, RENDER_DPI)
                    max_printable_mm = 76  # match TAG_WIDTH_MM 7.6 cm
                    spec_w = _mm(min(TAG_WIDTH_MM, max_printable_mm), dpi_x)
                    avail_px = min(page_w, spec_w) - _mm(1, dpi_x)
                    need_scale = False
                    if dest_w > avail_px and dest_w > 0:
                        need_scale = True
                        k = float(avail_px) / float(dest_w)
                        dest_w = avail_px
                        dest_h = int(math.floor(dest_h * k + 0.5))
                        g_logger.warning(f"PriceTagPrinter: tag clamped to print head, k={k}")
                    off_x = 0
                    off_y = _mm(2, dpi_y)
                    g_logger.info(
                        f"PriceTagPrinter: tape window check - cross={dest_w * 25.4 / dpi_x} mm "
                        f"of tape, along={(dest_h + off_y) * 25.4 / dpi_y} mm of tag area"
                    )
                    g_logger.info(
                        f"PriceTagPrinter: SPOOL NO ROTATION, tape=YES, dest={dest_w}x{dest_h} px, "
                        f"offX={off_x}, offY={off_y}, needScale={need_scale}"
                    )
                else:
                    dest_w, dest_h = src_w, src_h
                    off_x = (page_w - src_w) // 2 if page_w > src_w else 0
                    off_y = (page_h - src_h) // 2 if page_h > src_h else 0
                    g_logger.info(
                        f"PriceTagPrinter: SPOOL NO ROTATION, tape=NO, dest={dest_w}x{dest_h} px, "
                        f"offX={off_x}, offY={off_y}"
                    )
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.drawImage(
                    QRectF(float(off_x), float(off_y), float(dest_w), float(dest_h)),
                    img, QRectF(0.0, 0.0, float(src_w), float(src_h)),
                )
                g_logger.info(f"PriceTagPrinter: page spooled for unit #{t['ordinal']}")
                if index < len(units) - 1:
                    if not printer.newPage():
                        g_logger.error(
                            f"PriceTagPrinter: StartPage failed, ordinal={units[index + 1]['ordinal']}"
                        )
                        ok = False
                        break
        finally:
            if not painter.end():
                g_logger.error("PriceTagPrinter: EndDoc failed")
                ok = False
        g_logger.info(
            f"PriceTagPrinter::printForReceipt: finished, ok={ok}, appendix={appendix_number}"
        )
        return ok
    except Exception as exc:
        g_logger.error(f"PriceTagPrinter::printForReceipt exception: {exc}")
        return False


# =============================================================================
# Совместимость: ранее существовавшие функции модуля сохранены.
# =============================================================================
def format_receipt(client_name: str, client_phone: str, items: list[ItemRow],
                   ticket_number: str = "", appendix_number: str = "",
                   window_number: int = 0) -> str:
    """Текстовый дамп содержимого приложения (для журнала/диагностики)."""
    lines = [
        STORE_NAME,
        CONTRACT_TITLE,
        f"{format_date_ddmmyyyy(time.time())}    Приложение № {appendix_number}",
        f"Штрих-код: SHOPAPP{appendix_number}",
    ]
    lines.extend(STORE_REQUISITES)
    lines.append(client_name)
    lines.append(f"Телефон: {client_phone}")
    lines.extend(CONSIGNOR_LINES)
    lines.append("Перечень товаров")
    lines.append("№ | Товар | Кол | Цена | На руки")
    total_qty = 0
    total_value = 0.0
    total_client = 0.0
    for i, it in enumerate(items, 1):
        qty = int(it.qty)
        ca = commission_client_amount(it.price, qty)
        lines.append(f"{i} | {it.description} | {qty} | "
                     f"{format_money(it.price)} | {format_money(ca)}")
        total_qty += qty
        total_value += it.price * qty
        total_client += ca
    lines.append(f"Общее количество: {total_qty}")
    lines.append(f"Сумма на продажу: {format_money(total_value)}")
    lines.append(f"Сумма на руки: {format_money(total_client)}")
    lines.append("Приложение действительно до")
    lines.append(format_date_ddmmyyyy(time.time() + APPENDIX_VALID_DAYS * 86400))
    lines.extend(NOTE_LINES)
    lines.extend(FOOTER_LINES)
    lines.append("Комиссионер")
    lines.extend(STORE_REQUISITES)
    lines.append("Комитент")
    lines.append(f"Талон: {ticket_number}; окно: {window_number}")
    return "\n".join(lines)


def format_price_tag(description: str, price: float, barcode: str = "",
                     item_number: str = "", note: str = "") -> str:
    """Текстовый дамп ценника (для журнала/диагностики)."""
    return (
        f"{TAG_STORE_HEADER}\n"
        f"Штрих-код: {barcode}\n"
        f"Товарный ярлык {item_number}\n"
        f"Наименование {_truncate35(description)}\n"
        f"Примечание: {note}\n"
        f"Цена: {format_price_spaced(price)} руб.\n"
    )


def print_text(content: str, title: str = "Печать") -> bool:
    """Печать произвольного текста на ленте 70 мм штатными средствами Windows."""
    g_logger.info(f"print_text: '{title}'")
    try:
        info = _select_printer()
        if info is None:
            g_logger.error("print_text: no printer available")
            return False
        if _is_prompt_port(info.printerName()):
            g_logger.warning(f"print_text: interactive printer '{info.printerName()}' skipped")
            return False
        printer = _create_printer(info, title)
        if printer is None:
            return False
        page_w, page_h, dpi_x, dpi_y = _printer_metrics(printer)
        lines = content.split("\n")
        font = _make_font(10, False, dpi_y)
        step = _muldiv(14, dpi_y, 72)
        painter = QPainter()
        if not painter.begin(printer):
            g_logger.error("print_text: StartDoc failed")
            return False
        try:
            painter.fillRect(0, 0, page_w, page_h, Qt.GlobalColor.white)
            painter.setPen(QPen(QColor(0, 0, 0)))
            painter.setFont(font)
            y = _mm(2, dpi_y)
            for line in lines:
                _text_out(painter, _mm(1, dpi_x), y, line)
                y += step
        finally:
            if not painter.end():
                g_logger.error("print_text: EndDoc failed")
                return False
        g_logger.info(f"print_text: printed '{title}'")
        return True
    except Exception as exc:
        g_logger.error(f"print_text exception: {exc}")
        return False
