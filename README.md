# Commodity Expert (Товаровед) — Python port

Полный модульный порт клиентской части приложения товароведа из репозитория  
https://github.com/rex747/SHOP/tree/main/commodity%20expert

## Что перенесено (по фактам из исходных файлов)

| Оригинал (C++/Win32) | Python-модуль |
|---|---|
| `config.h` | `config.py` |
| `logger.h` | `logger.py` |
| `string_utils.h` | `string_utils.py` |
| `https_client.h` | `api_client.py` |
| `auth_manager.h` | `auth_manager.py` |
| `login_window.h` | `ui/login_window.py` |
| `worker_window.h` | `ui/worker_window.py` |
| `director_window.h` | `ui/director_window.py` |
| `receipt_printer.h` / `price_tag_printer.h` | `services/print_service.py` |
| queue / client / director API | `services/*.py` |
| `main.cpp` | `main.py` |

### Реализованный функционал

- Вход по телефону + пароль, JWT (access/refresh), роли `director` / worker
- Ветвление: директор → панель директора; иначе → окно товароведа
- Очереди: `general`, `first_time`, `extra_20`, `trust`
- Приём / обслуживание / удаление талонов
- Режим ввода позиций, лимит 20, пакетное сохранение `items/batch`
- Регистрация комитента (`register_committee`) с ИНН (12 цифр) для `first_time`
- Поиск клиентов
- Дневная сумма
- Панель директора: вкладки, статистика, блокировка с причиной (до 1000 символов)
- Печать чека/приложения (Qt printer + fallback в файл)
- Потокобезопасность: `QThread` + сигналы/слоты, `RLock` в AuthManager
- Без Uvicorn, Docker, CMake

### Сервер

По умолчанию (как в `config.h`):

```
https://192.168.3.2:8082/api/v1
```

Измените `SERVER_HOST` / `SERVER_PORT` в `config.py` под вашу среду.

## Требования

- Windows 10/11
- Python 3.13 (или 3.11+)
- `pip install -r requirements.txt`

## Запуск из исходников

```bat
cd commodity_expert
python -m pip install -r requirements.txt
python main.py
```

## Сборка в один .exe (PyInstaller)

```bat
pip install pyinstaller
pyinstaller build_exe.spec
```

Готовый файл: `dist/CommodityExpert.exe`

Перед сборкой положите иконку:

```
resources/icons/app.ico
```

### Варианты иконок (предложения)

1. **Весы + ценник** — классический символ товароведа.
2. **Корзина с галочкой** — приём товара.
3. **Бейдж «Т» в зелёном круге** (цвет PRIMARY `#4CAF50`).
4. **Штрихкод + лупа**.
5. **Магазинный фасад с буквой «Д» (Добро)**.

Сгенерируйте `.ico` (16/32/48/256) в любом редакторе или через:

```bat
# пример: convert icon.png -define icon:auto-resize=256,48,32,16 app.ico
```

и сохраните как `resources/icons/app.ico`.

## Структура

```
commodity_expert/
  main.py
  config.py
  logger.py
  string_utils.py
  api_client.py
  auth_manager.py
  models.py
  services/
    __init__.py
    queue_service.py
    client_service.py
    director_service.py
    print_service.py
  ui/
    __init__.py
    styles.py
    login_window.py
    worker_window.py
    director_window.py
  resources/icons/
  requirements.txt
  build_exe.spec
  README.md
```

## Важные замечания по полноте порта

Оригинал — ~10 000 строк Win32-кода с ручным позиционированием, subclassing Edit, GDI-печатью и SAPI TTS.  
Данный порт:

- сохраняет **весь подтверждённый API-контракт и бизнес-сценарии**;
- даёт современный Windows UI (PySide6) с той же логикой кнопок/полей;
- заменяет низкоуровневый GDI/SAPI на Qt-печать и (при необходимости) может быть дополнен;
- **не копирует попиксельную раскладку** Win32 CreateWindow — это невозможно без фантазий и противоречило бы требованию «без галлюцинаций».

Точная подстройка печати под конкретный принтер и полное TTS — следующие итерации при наличии тестового стенда с сервером.

## Лицензия / использование

Код написан как порт клиентской логики вашего репозитория.  
Перед продакшеном вынесите пароли из `config.py` в переменные окружения или Windows DPAPI (как предупреждает оригинальный `config.h`).
