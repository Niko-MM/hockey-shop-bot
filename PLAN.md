# PLAN — рефакторинг на одну витрину `shop.db` + роли + живой каталог

Документ — порядок работ. Каждый шаг делается в отдельном чате: открыл чат → дал ему этот файл и номер шага → сделал → проверил → коммит. Код в плане не пишется, только что и где.

---

## 0. Утверждённые решения (не обсуждаются внутри шагов)

1. **Единый источник истины — `data/shop.db`.** `bot.db` (кассы, продавцы, старые продажи, списания, журнал поступлений, старый склад) больше не читается и не пишется. Модули `management.py`, `cash.py`, `sale.py`, `stock.py`, `writeoff.py`, `journal.py` и всё, что тянет `db/models.py`, удаляются.
2. **Роли.**
   - **Владелец** — `OWNER_IDS` в `.env`. Кабинет: список админов (добавить / удалить), импорт товаров из Google Таблицы в `shop.db` (листы «Клюшки», «Форма», «Аксессуары», колонка «цена продажи»), категории (скрыть / удалить без броней), фото моделей (`file_id`).  Вход в режим владельца — по команде `/boss` (по аналогии с `/admin` и `/shop`).

   - **Админ** — строки таблицы `admins` в `shop.db`. Ручное добавление б/у в карусель + обработка заявок и броней (Продано / Отмена).
   - **Покупатель** — все остальные.
   - Владелец умеет всё, что умеет админ.
3. **Клиент.** «Клюшки», «Форма», «Аксессуары» работают через один пайплайн: классы `Selection` (что выбрано) + `Step` (один вопрос) + `Pipeline` (порядок вопросов). Бронь «Формы» реально сохраняется. В карточке товара — фото модели, если владелец его привязал.

---

## 1. Правила выполнения шагов

- **1–2 файла на шаг.** Тест к шагу считается файлом. Пустые `__init__.py` в новых пакетах (`services/`, `services/catalog/`, `tests/`) не считаются.
- **После каждого шага бот запускается** (`python bot.py` без трейсбека) и проходит «дымовую» проверку: `/start` у владельца, админа и покупателя.
- **Общая проверка любого шага:**
  - `python -c "import bot"` — импорт без ошибок;
  - `pytest -q` — всё зелёное (с шага 0.1);
  - `rg "<удалённое имя>"` пусто, если шаг что-то удалял.
- **Миграции** — только через `_migrate_shop_schema` в `db/shop_engine.py`: идемпотентно (`create_all` + `ALTER TABLE ... ADD COLUMN` по проверке `inspect`). Перед шагами с миграцией — копия `data/shop.db` в `data/backup/`.
- **Один шаг — один коммит** в рабочей ветке (фазы 0–8 — `refactor/shop-db`, с фазы 9 — `v2`). Сообщение коммита начинается с номера шага: `2.3: AdminRepository`.
- Шаг не тянет работу следующего. Увидел проблему не из своего шага — запиши в раздел «Хвосты» внизу, не чини.

---

## 2. Открытые вопросы (закрыть до указанного шага)

| До шага | Вопрос | Рекомендация по умолчанию |
|--|--|--|
| 5.3 | Импорт = **снимок остатка** (лист перезаписывает количество и цену) или **приход** (добавляет штуки)? | Снимок: лист — склад владельца. Повторный импорт не удваивает остаток. Превью показывает «было → станет». |
| 5.1 | Как указывать листы? | Одна ссылка `CATALOG_SHEET_URL` + `gid` каждого листа в `.env` (`SHEET_GID_STICKS`, `SHEET_GID_GEAR`, `SHEET_GID_ACCESSORIES`). Эндпоинт `gviz` по имени листа не брать: он угадывает тип колонки и теряет «смешанные» значения (флекс `70` и `70/75`). |
| 3.1 | Что делать с текущим `ADMIN_IDS`? | При первом старте переносятся в таблицу `admins`, дальше переменная не читается. |
| 9.11 | Что считать «у модели нет вариаций цвета»? | В свободном остатке модели ≤ 1 значения поля «Цвет» (включая «Стандарт»). |
| 9.18 | Шаблон доставки в каталоге — такой же, как у б/у? | Да: способ доставки, адрес отделения, ФИО, телефон. |
| 9.21 | Подтверждение перед бронью в каталоге обязательно? | Да, как в б/у: «Проверьте заявку → Подтвердить». |
| 9.22 | Часовой пояс отметки «кто и когда закрыл»? | `SHOP_TZ`, по умолчанию `Europe/Moscow`. |
| 9.26 | Спрашивать подтверждение на «Продано» в карусели? | Нет (как в push-карточках). Ошибку видно по отметке с автором. |

---

## Фаза 0. Подготовка

### 0.1 Тестовый каркас
- **Файлы:** `requirements.txt`, `tests/conftest.py`.
- **Делаем:** добавить `pytest`, `pytest-asyncio`; убрать `matplotlib` (нужен только удаляемому отчёту кассы). В `conftest.py` — фикстура `shop_session`: in-memory `sqlite+aiosqlite`, `ShopBase.metadata.create_all`, `seed_shop_categories`, включённые внешние ключи.
- **Проверка:** `pytest -q` → «no tests ran», без ошибок импорта. `pip install -r requirements.txt` в `.venv` проходит.

### 0.2 (опционально) Хотфикс брони «Формы»
Делать, только если бот в бою и ждать фазы 7 нельзя. Иначе пропустить: баг закрывается шагом 7.6.
- **Файлы:** `handlers/shop.py`.
- **Делаем:** в `reserve()` ветка `flow == "gear"` сейчас ничего не пишет в БД — только показывает текст. Добавить: найти партию по `category_id/brand_id/model_id/picked`, создать `ShopReservation` на 1 шт через `_customer` + `_hold_sticks`-аналог, вызвать `_notify_channel`.
- **Проверка:** забронировать шлем Bauer Hyperlite M → `sqlite3 data/shop.db "select * from reservations order by id desc limit 1"` показывает новую строку `waiting`; админу пришла карточка с кнопками.

---

## Фаза 1. Отключение `bot.db`

Порядок важен: сначала отвязываем от точки входа, потом удаляем — на каждом шаге бот запускается.

### 1.1 Отцепить старые роутеры
- **Файлы:** `bot.py`.
- **Делаем:** убрать импорт и `include_router` для `cash`, `management`, `sale`, `stock`, `writeoff`, `journal`. `income`, `used`, `shop`, `common`, `menu` остаются.
- **Проверка:** бот стартует; у админа «Поступление» → «Подержанная клюшка» работает; кнопки «Журнал поступления» / «Списать» в «Сервисе» молчат (уйдут в 1.2).

### 1.2 Сервис-меню без старой номенклатуры
- **Файлы:** `keyboards/service.py`, `handlers/menu.py`.
- **Делаем:** в `service_menu` оставить только «Журнал б/у». Удалить `manage_menu`, `models_keyboard`, `colors_keyboard`, `sellers_keyboard`, `named_options_keyboard` и импорт `db.models`. В `menu.py` удалить `cb_manage`.
- **Проверка:** «Сервис» → одна кнопка «Журнал б/у», журнал открывается. `rg "db.models" keyboards/service.py` пусто.

### 1.3 «Поступление» без старого склада
- **Файлы:** `handlers/income.py`.
- **Делаем:** оставить только `open_income` и `income_gate` с одной кнопкой «Подержанная клюшка» → `begin_used`. Удалить сценарий «Из таблицы» и конструктор партий, импорты `db.models`, `repositories.*`, `keyboards.income`, `states.income`, параметр `session` из хендлеров.
- **Проверка:** админ добавляет б/у клюшку от начала до карусели. `rg "db.models|repositories" handlers/income.py` пусто.

### 1.4 Сессия middleware → `shop.db`
- **Файлы:** `middlewares/db.py`, `bot.py`.
- **Делаем:** `DbSessionMiddleware` открывает `shop_session_maker`. В `bot.py` убрать `from db import init_db` и вызов `init_db()`.
- **Проверка:** бот стартует, файл `data/bot.db` не меняет `mtime` после запуска и прогона сценариев покупателя/админа.

### 1.5 Сид без чтения `bot.db`
- **Файлы:** `db/shop_seed.py`.
- **Делаем:** удалить `import_demo_sticks`, `STICK_BRANDS`, импорт `sqlite3`/`Path`. `seed_shop_preview` пока оставить (уберём в 5.3, когда появится импорт).
- **Проверка:** `rg "bot.db|sqlite3" db/` пусто; бот стартует.

### 1.6–1.23 Удаление мёртвых файлов

После 1.5 ни один живой модуль их не импортирует. Каждая строка — отдельный шаг и коммит. Проверка каждого: `python -c "import bot"`, `rg "<имя модуля>"` пусто (кроме ещё не удалённых мёртвых файлов из следующих строк), бот стартует.

| Шаг | Удалить файлы |
|--|--|
| 1.6 | `handlers/cash.py`, `handlers/management.py` |
| 1.7 | `handlers/sale.py`, `handlers/stock.py` |
| 1.8 | `handlers/writeoff.py`, `handlers/journal.py` |
| 1.9 | `keyboards/cash.py`, `keyboards/sale.py` |
| 1.10 | `keyboards/stock.py`, `keyboards/writeoff.py` |
| 1.11 | `keyboards/journal.py`, `keyboards/income.py` |
| 1.12 | `states/income.py`, `states/journal.py` |
| 1.13 | `states/sale.py`, `states/sellers.py` |
| 1.14 | `states/writeoff.py`, `states/catalog.py` |
| 1.15 | `repositories/journal.py`, `repositories/reports.py` |
| 1.16 | `repositories/sheet_income.py`, `repositories/reservations.py` |
| 1.17 | `repositories/sales.py`, `repositories/sellers.py` |
| 1.18 | `repositories/writeoffs.py`, `repositories/stock.py` |
| 1.19 | `repositories/catalog.py`, `repositories/batches.py` |
| 1.20 | `db/engine.py`, `db/seed.py` |
| 1.21 | `db/models.py`, `db/__init__.py` (оставить пустым или удалить, если `db` уже работает как namespace) |
| 1.22 | `utils/dates.py`, `utils/revenue_chart.py` |
| 1.23 | удалить `utils/labels.py`; в `keyboards/callbacks.py` (файл остаётся) убрать `ManageCB`, `SaleCB`, `StockCB`, `JournalCB`, `WriteoffCB`. `IncomeCB` пока живёт — его использует урезанный `income.py`, уходит в 7.8 |

`data/bot.db` не удалять — перенести в `data/archive/` руками (не через бота), чтобы старые цифры остались под рукой.

**Итог фазы:** `rg "bot.db|db\.models|db\.engine"` по проекту пусто, бот на одной базе.

---

## Фаза 2. Схема и роли

### 2.1 Миграция: админы, скрытие и раздел категории
- **Файлы:** `db/shop_models.py`, `db/shop_engine.py`.
- **Делаем:**
  - новая таблица `ShopAdmin` (`admins`): `telegram_id` unique, `name`, `username`, `added_by`, `created_at`;
  - `Category.is_hidden: bool` (по умолчанию `False`);
  - `Category.section: str` — `sticks` / `gear` / `accessories`. Пайплайн и импорт решают по полю, а не по зашитому `FORM_NAMES`;
  - в `_migrate_shop_schema`: `ALTER TABLE categories ADD COLUMN is_hidden`, `ADD COLUMN section` + backfill (`Клюшки` → `sticks`, `Аксессуары` → `accessories`, остальные → `gear`).
- **Проверка:** скопировать боевую `shop.db` в `/tmp`, запустить `init_shop_db` дважды → `sqlite3 ... ".schema categories"` и `".schema admins"`; повторный запуск не падает; `select name, section, is_hidden from categories` — секции проставлены.

### 2.2 Конфиг владельцев и листов
- **Файлы:** `config.py`, `.env.example`.
- **Делаем:** `owner_ids` (`OWNER_IDS`, тот же парсер, что `admin_ids`), `is_owner(user_id)`; `catalog_sheet_url`, `sheet_gid_sticks`, `sheet_gid_gear`, `sheet_gid_accessories`. `admin_ids` пометить как «только для первого переноса» (см. 3.1). Удалить `db_path`, `income_sheet_url`.
- **Проверка:** `python -c "from config import settings; print(settings.owner_ids, settings.catalog_sheet_url)"` с заполненным `.env`.

### 2.3 Репозиторий админов
- **Файлы:** `repositories/admins.py`, `tests/test_admins.py`.
- **Делаем:** класс `AdminRepository(session)`: `list()`, `add(telegram_id, name, username, added_by)` (повтор — без ошибки, возвращает флаг «уже был»), `remove(telegram_id)`, `exists(telegram_id)`, `ids()`. `bootstrap(ids)` — разовый перенос `ADMIN_IDS`, если таблица пуста.
- **Проверка:** тесты: добавить → есть; добавить второй раз → одна строка; удалить → нет; `bootstrap` на непустой таблице ничего не меняет.

### 2.4 Роль пользователя и фильтры aiogram
- **Файлы:** `utils/access.py`, `tests/test_access.py`.
- **Делаем:** `Role` (enum `OWNER` / `ADMIN` / `BUYER`); `RoleResolver.role_of(session, user_id)` — сначала `settings.is_owner`, потом `AdminRepository.exists`. Фильтры-классы `IsOwner`, `IsStaff` (админ или владелец) на `BaseFilter`, берут `session` из middleware. `admin_only` переписать на `IsStaff`.
- **Проверка:** тесты резолвера на трёх id. Ручной: бот стартует, «Поступление» видно админу из таблицы и не видно покупателю.

---

## Фаза 3. Меню по ролям и кабинет владельца

### 3.1 Меню по ролям + перенос `ADMIN_IDS`
- **Файлы:** `keyboards/menu.py`, `handlers/common.py`.
- **Делаем:** `owner_menu()` = «Кабинет» + всё из `staff_menu()`; `staff_menu()` = «Добавить б/у», «Заявки», «Сервис», «Как покупатель» (бывшая «Поступление» переименовывается).`/start`, `/boss` (только для владельца — открывает `owner_menu()`), `/admin`, `/cancel` выбирают меню через `RoleResolver`.
. В `/start` владельца — разовый `AdminRepository.bootstrap(settings.admin_ids)`.
- **Проверка:** три аккаунта: владелец видит «Кабинет», админ — нет, покупатель видит каталог. После первого `/start` владельца `select * from admins` содержит бывшие `ADMIN_IDS`.

### 3.2 Колбэки и состояния кабинета
- **Файлы:** `keyboards/callbacks.py`, `states/owner.py`.
- **Делаем:** `OwnerCB(action, item_id, extra)`; группы состояний `AddAdmin` (ждём id или пересланное сообщение), `SheetImport` (выбор листа → превью → подтверждение), `AttachPhoto` (ждём фото для модели).
- **Проверка:** `python -c "from keyboards.callbacks import OwnerCB; print(OwnerCB(action='x').pack())"` — строка короче 64 байт.

### 3.3 Клавиатуры кабинета
- **Файлы:** `keyboards/owner.py`.
- **Делаем:** `cabinet_menu()` (Админы / Импорт / Категории / Фото моделей), `admins_keyboard(rows)`, `import_sections_keyboard()`, `import_confirm_keyboard()`, `categories_keyboard(rows)` (метка скрыта/видна, кнопки «Скрыть»/«Показать»/«Удалить»), `photo_models_keyboard(rows)` (✓ у моделей с фото). Каждая — со «« Кабинет».
- **Проверка:** `python -c "import keyboards.owner"`; ручная проверка будет в 3.4.

### 3.4 Кабинет: управление админами
- **Файлы:** `handlers/owner.py`, `bot.py`.
- **Делаем:** роутер с фильтром `IsOwner`. «Кабинет» → `cabinet_menu`. «Админы» → список с «Удалить», «Добавить» → `AddAdmin`: принимает числовой id или пересланное сообщение (берём `forward_from`, если пользователь не скрыл). Владельца из `OWNER_IDS` удалить нельзя (его нет в таблице). Подключить роутер в `bot.py` до `used`/`shop`.
- **Проверка:** владелец добавляет второй аккаунт → тот после `/start` видит `staff_menu`; удаляет → снова покупатель. Не-владелец на «Кабинет» не получает ответа от этого роутера.

---

## Фаза 4. Обычный админ: б/у и заявки

### 4.1 Единая рассылка админам
- **Файлы:** `services/notify.py`, `tests/test_notify.py`.
- **Делаем:** класс `StaffNotifier(bot, session)`: `recipients()` = `OWNER_IDS` ∪ `AdminRepository.ids()`; `send(text, markup, photos)` → список `(chat_id, message_id, kind)`; молча пропускает `TelegramForbiddenError` (админ не нажал /start). Замена `get_chat_administrators(ADMIN_CHAT)` и `settings.admin_ids`.
- **Проверка:** тест с фейковым ботом: два получателя, один кидает `Forbidden` → вернулась одна отправка, исключения нет.

### 4.2 Б/у на новых ролях
- **Файлы:** `handlers/used.py`.
- **Делаем:** `_notify_used_admins` → `StaffNotifier`; `_is_staff`, `_can_close`, проверка в журнале б/у → `RoleResolver`/`IsStaff`; убрать импорт `_is_channel_admin` из `handlers.shop`.
- **Проверка:** админ из таблицы добавляет б/у; покупатель бронирует из карусели → карточка с фото у владельца и админа; «Продажа» у одного — пометка у обоих.

### 4.3 Вход «Добавить б/у» переезжает в `used.py`
- **Файлы:** `handlers/used.py`, `bot.py`.
- **Делаем:** в `used.py` хендлер кнопки «Добавить б/у» под `IsStaff` → сразу `begin_used` (без промежуточного меню «Поступление»). В `bot.py` убрать импорт и `include_router` для `income`.
- **Проверка:** админ жмёт «Добавить б/у» → сценарий стартует; `rg "handlers.income"` пусто.

### 4.4 Удалить `income.py`
- **Файлы:** `handlers/income.py` (удалить).
- **Проверка:** `python -c "import bot"`; бот стартует.

### 4.5 Репозиторий заявок
- **Файлы:** `repositories/orders.py`, `tests/test_orders.py`.
- **Делаем:** `OrdersRepository`: `waiting()` — один список из `ShopReservation(status=waiting)` и `UsedOrder(status=waiting)` с общим видом (`OrderView`: тип, id, покупатель, строка товара, сумма, возраст); `close_reservation(id, sold, by)` — перенос логики `_close_reservation` из `shop.py` (группа по `admin_message_id`, списание `remaining_quantity` при продаже).
- **Проверка:** тесты: продажа уменьшает остаток партии; отмена — нет; повторное закрытие возвращает «уже закрыта».

### 4.6 Экран «Заявки» для обоих типов
- **Файлы:** `handlers/orders.py`, `bot.py`.
- **Делаем:** роутер под `IsStaff`: «Заявки» → список `OrdersRepository.waiting()`; карточка брони каталога с кнопками Продано/Отмена; обработчики `sale`/`cancel` для `ShopReservation` (проверка роли вместо админа канала, правка всех `ReservationNotice`). В `bot.py` подключить `orders` раньше `used` и `shop` — тогда старые обработчики «Заявок» и `sale`/`cancel` уже не срабатывают.
- **Проверка:** бронь б/у и бронь клюшки обе видны в «Заявках»; Продано/Отмена работают у админа, который **не** админ канала.

### 4.7 Убрать старые заявки из `used.py` и `shop.py`
- **Файлы:** `handlers/used.py`, `handlers/shop.py`.
- **Делаем:** удалить `open_orders`, `_waiting_orders`, `_orders_view` из `used.py` (заявки б/у открываются из `orders.py`, кнопки `uo_*` остаются в `used.py`). Из `shop.py` удалить `close_reservation`, `_close_reservation`, `_is_channel_admin`; `_notify_channel` пока остаётся до 7.11.
- **Проверка:** `rg "_is_channel_admin"` пусто; сценарии 4.6 работают.

---

## Фаза 5. Импорт из Google Таблицы

Формат листов (шапка, регистр не важен):

| Лист | Обязательные | Необязательные |
|--|--|--|
| Клюшки | фирма, модель, хват, флекс, загиб, количество, цена продажи | цвет (как сейчас: `белый` или `4 белый, 5 бордовый`) |
| Форма | категория, фирма, модель, размер, количество, цена продажи | цвет |
| Аксессуары | фирма, наименование, количество, цена продажи | — |

Новая «категория» на листе «Форма» создаёт категорию с `section=gear` и полями «Размер», «Цвет».

### 5.1 Загрузчик CSV по листу
- **Файлы:** `utils/sheet.py`, `tests/test_sheet.py`.
- **Делаем:** `csv_export_url(url, gid)` принимает `gid` явно; `map_headers(header_row, required, optional)` — схема снаружи, без зашитых `REQUIRED_HEADERS`; `parse_sheet_money` переименовать по смыслу в `parse_price` (продажа, не закуп). `parse_color_cell`, `normalize_*`, `fetch_csv` — без изменений.
- **Проверка:** тесты на строках CSV: шапка с лишними колонками; нет обязательной → понятная ошибка; цена `12 990 ₽` → `12990`.

### 5.2 Схемы листов (ООП)
- **Файлы:** `services/import_schema.py`, `tests/test_import_schema.py`.
- **Делаем:** базовый класс `SheetSchema` (`section`, `gid`, `required`, `optional`, `parse_row(cells) -> list[ImportRow] | RowError`); наследники `SticksSchema`, `GearSchema`, `AccessoriesSchema`. `ImportRow` — dataclass: `category`, `brand`, `model`, `attributes: dict[str, str]`, `quantity`, `price`. Клюшка с цветом `4 белый, 5 бордовый` даёт две строки.
- **Проверка:** тесты по строке каждого листа; ошибка содержит номер строки таблицы.

### 5.3 Запись в каталог
- **Файлы:** `repositories/catalog_writer.py`, `db/shop_seed.py`.
- **Делаем:** перенести `_brand`, `_value`, `_model`, `_variant`, `_batch`, `variant_signature` из `shop_seed.py` в класс `CatalogWriter(session, city)`: `ensure_category(name, section, attributes)`, `upsert(row: ImportRow) -> Change` (Change: было/стало количество и цена). Режим «снимок»: одна партия на вариант и город, `remaining_quantity` и `sell_price` перезаписываются; если новое количество меньше штук в ожидающих бронях → `RowError`. `shop_seed.py`: только `seed_shop_categories`, `seed_shop_preview` удалить.
- **Проверка:** `python -c "import bot"`; бот стартует, демо-шлем больше не появляется в чистой базе. Тесты — в 5.4.

### 5.4 Тесты записи
- **Файлы:** `tests/test_catalog_writer.py`.
- **Делаем:** новая модель → создались бренд/модель/значения/вариант/партия; повтор той же строки → ничего не удвоилось; новая цена → перезаписана; количество ниже брони → ошибка; новая категория «Гамаши» → `section=gear`.
- **Проверка:** `pytest -q tests/test_catalog_writer.py`.

### 5.5 Импортёр: превью и применение
- **Файлы:** `services/sheet_import.py`, `tests/test_sheet_import.py`.
- **Делаем:** класс `SheetImporter(schema, writer)`: `preview(csv_text) -> ImportPreview` (новых вариантов, изменений цены/количества, обнулится, ошибки по строкам) — внутри транзакции с откатом; `apply(csv_text)` — то же с коммитом. Варианты раздела, которых нет на листе, обнуляются (не удаляются — на них ссылаются брони). Скачивание (`fetch_csv`) — снаружи, импортёр получает текст.
- **Проверка:** тест на фикстурном CSV: превью не меняет базу; `apply` меняет; лист без одной модели → её остаток 0.

### 5.6 Кабинет: импорт
- **Файлы:** `handlers/owner.py`.
- **Делаем:** «Импорт» → выбор листа → `fetch_csv` (в `asyncio.to_thread`, сеть блокирующая) → превью сообщением (первые 10 ошибок + счётчики) → «Применить» / «Отмена». Пустой `gid` листа в `.env` → кнопка с пояснением «лист не настроен».
- **Проверка:** боевая таблица: превью → применить → в клиентском каталоге (после фазы 7) или через `sqlite3` видны новые партии с ценой продажи. Повторный импорт: «изменений 0».

---

## Фаза 6. Категории и фото моделей

### 6.1 Репозиторий управления каталогом
- **Файлы:** `repositories/catalog_admin.py`, `tests/test_catalog_admin.py`.
- **Делаем:** `CatalogAdmin(session)`: `categories()` (имя, раздел, скрыта, моделей, свободных штук); `set_hidden(id, bool)`; `delete_category(id)` — только если ни одна партия категории не упомянута в `reservations` (любой статус: FK), каскадно варианты/значения/партии/модели, иначе `CategoryInUseError` с советом «скрой»; `models(category_id)` с флагом фото; `set_photo(model_id, file_id)`, `clear_photo(model_id)`.
- **Проверка:** тесты: удаление пустой категории; отказ при брони; скрытие не трогает товары.

### 6.2 Кабинет: категории
- **Файлы:** `handlers/owner.py`.
- **Делаем:** «Категории» → список с ✓/скрыта; «Скрыть»/«Показать»; «Удалить» с подтверждением, при `CategoryInUseError` — текст отказа.
- **Проверка:** скрыть «Термо» → (после фазы 7) покупатель не видит; удалить пустую «Нагрудники» → пропала из списка и из `sqlite3`.

### 6.3 Кабинет: фото моделей
- **Файлы:** `handlers/owner.py`.
- **Делаем:** «Фото моделей» → раздел → категория (для «Формы») → фирма → модель → «Пришлите фото» (`AttachPhoto`) → сохраняем `message.photo[-1].file_id`, показываем фото с «Заменить» / «Убрать».
- **Проверка:** привязать фото к Bauer Flylite → `select photo_file_id from models where name='Flylite'` не пусто; бот перезапущен — фото открывается.

> [!danger] `file_id` привязан к боту. Фото, загруженное через другого бота (или тестовый токен), в бою не откроется. Фото привязывать уже под боевым токеном.

---

## Фаза 7. Клиентский пайплайн (ООП)

Схема: `StockLoader` грузит свободные позиции раздела → `Pipeline` по `Selection` решает, какой `Step` спросить → хендлер рисует кнопки и карточку → `ReservationService` создаёт бронь → `StaffNotifier` шлёт админам.

### 7.1 Загрузка остатка
- **Файлы:** `services/catalog/stock.py`, `tests/test_catalog_stock.py`.
- **Делаем:** `StockItem` (frozen dataclass): `batch_id`, `category_id/name`, `brand_id/name`, `model_id/name`, `photo_file_id`, `values: dict[attr_id, (value_id, attr_name, value)]`, `free`, `price`. `StockLoader.load(session, section) -> list[StockItem]`: один запрос с `GROUP BY` по ожидающим броням (сейчас — запрос на каждую партию), пропускает `free <= 0` и скрытые категории. Заменяет и `_sticks`, и `_offers`.
- **Проверка:** тесты: бронь уменьшает `free`; скрытая категория не попадает; позиция без значения атрибута не падает.

### 7.2 Состояние выбора
- **Файлы:** `services/catalog/selection.py`, `tests/test_selection.py`.
- **Делаем:** `Selection` (dataclass): `section`, `category_id`, `brand_id`, `model_id`, `picked: list[(attr_id, value_id)]`, `auto: set[шагов, выбранных автоматически]`, `qty`. `to_state()/from_state()` для FSM (только примитивы); `matches(item)`; `pick(step_key, value)`; `back()` — снимает последний **ручной** выбор вместе с автоматическими после него.
- **Проверка:** тесты: туда-обратно через `to_state`; `back` после авто-хвата возвращает к модели, а не к хвату.

### 7.3 Шаги
- **Файлы:** `services/catalog/steps.py`, `tests/test_steps.py`.
- **Делаем:** абстрактный `Step`: `key`, `question(selection, items)`, `options(items) -> list[Option(id, title)]`, `apply(selection, option_id)`, `is_done(selection)`, `sort_key`. Наследники: `CategoryStep` (для «Формы»), `BrandStep`, `ModelStep`, `AttributeStep(attr_name)` (флекс сортируется числом), `QtyStep(max_qty)`.
- **Проверка:** тесты: `options` группируют и считают штуки; `AttributeStep("Флекс")` — порядок `65, 70, 75, 85`.

### 7.4 Разделы
- **Файлы:** `services/catalog/sections.py`, `tests/test_sections.py`.
- **Делаем:** `SectionSpec`: заголовок, список шагов, `max_qty`. `STICKS`: Brand → Model → Хват → Цвет → Флекс → Загиб → Qty(3). `GEAR`: Category → Brand → Model → поля категории по `position` → Qty(1). `ACCESSORIES`: Brand → Model → Qty(…). Поля «Формы» берутся из `CategoryAttribute`, не зашиты. Вратарские клюшки — пока заглушка как сейчас, отдельной строкой в `STICKS`.
- **Проверка:** тест: у шлема шаги = Category, Brand, Model, Размер, Qty.

### 7.5 Пайплайн
- **Файлы:** `services/catalog/pipeline.py`, `tests/test_pipeline.py`.
- **Делаем:** `Pipeline(spec)`: `filter(items, selection)`; `next_step(items, selection)` — первый невыполненный шаг; шаг с одним вариантом выбирается сам (как сейчас хват и цвет) и помечается в `auto`; `None` → пора показывать карточку. `back(selection)`.
- **Проверка:** тесты на фикстуре: путь клюшки с одним хватом пропускает хват; «назад» с карточки возвращает на последний ручной вопрос; пустой остаток → «Пока нет».

### 7.6 Сервис брони (фикс «Формы»)
- **Файлы:** `services/catalog/reservation.py`, `tests/test_reservation.py`.
- **Делаем:** `ReservationService(session)`: `customer_for(user)` (перенос `_customer`); `reserve(selection, customer) -> list[ShopReservation]` — заново грузит остаток внутри транзакции, раскладывает `qty` по партиям (перенос `_hold_sticks`), фиксирует `unit_price`. Один путь для всех разделов — отсюда и исправление брони «Формы».
- **Проверка:** регрессионный тест «бронь шлема создаёт `ShopReservation(waiting)`»; бронь больше свободного → пусто; две брони подряд на последнюю штуку → вторая пустая.

### 7.7 Карточка товара
- **Файлы:** `services/catalog/card.py`, `tests/test_card.py`.
- **Делаем:** `ProductCard.from_items(items, selection)`: строки (фирма · модель, поля, цена, количество), `photo_file_id` модели, текст для продавца (перенос `reserve_text`). `CardPresenter.show(callback, text, markup, photo)` — правильный переход текст ↔ фото: было текстом, стало с фото → удалить старое и прислать фото; было фото → `edit_caption` или `edit_media` при другой модели. Заменяет `_edit`, `_present`, `_show_flylite_photo`.
- **Проверка:** тесты текста карточки; переходы проверяются руками в 7.9.

### 7.8 Клавиатуры и колбэки каталога
- **Файлы:** `keyboards/catalog.py`, `keyboards/callbacks.py`.
- **Делаем:** `CatalogCB(step, value)`; `step_keyboard(options, step_key, back)`, `card_keyboard(can_reserve)`, `seller_keyboard(text)` (перенос из `shop.py`). Из `callbacks.py` убрать `IncomeCB` (после 4.4 не используется).
- **Проверка:** `python -c "import keyboards.catalog"`; длина `pack()` меньше 64 байт на худшем случае.

### 7.9 Хендлер каталога: навигация
- **Файлы:** `handlers/catalog.py`, `bot.py`.
- **Делаем:** кнопки «Клюшки» / «Форма» / «Аксессуары» → `Selection(section)` → `Pipeline.next_step` → кнопки; `CatalogCB` → `apply` → следующий шаг или карточка через `CardPresenter`; «Назад» → `Pipeline.back`. Только тонкий слой: никаких запросов к БД, кроме `StockLoader`. Роутер в `bot.py` подключить **раньше** `shop`, чтобы заглушка «Раздел в разработке» больше не ловила кнопки.
- **Проверка:** вручную все три раздела до карточки; модель с фото → фото в карточке, без фото → текст; скрытая категория не видна; «Назад» с каждого шага.

### 7.10 Хендлер каталога: бронь
- **Файлы:** `handlers/catalog.py`.
- **Делаем:** «Забронировать» → `ReservationService.reserve` → `StaffNotifier` с кнопками Продано/Отмена (колбэки из 4.6) → сохранить `ReservationNotice` → покупателю «Заказ принят» + `seller_keyboard`.
- **Проверка:** бронь клюшки (2 шт), шлема и ленты: у каждой строка в `reservations`, карточка у владельца и админа, Продано в «Заявках» уменьшает остаток, отмена возвращает штуки в каталог.

### 7.11 Удаление старых сценариев магазина
- **Файлы:** `handlers/shop.py`, `data/photos/flylite-blue.png` (удалить).
- **Делаем:** из `shop.py` убрать `Stick`, `Offer`, `_sticks`, `_offers`, все `pick_*`, `go_back`, `gear_*`, `reserve`, `_notify_channel`, `_customer`, `_hold_sticks`, `closed_section`, `FORM_NAMES`, хак Flylite. Остаются `/shop`, «Как покупатель», `remember_direct_topic`.
- **Проверка:** файл короче 100 строк; `rg "FLYLITE|_sticks|gear_step"` пусто; сценарии 7.9–7.10 работают.

### 7.12 Чистка клавиатур магазина
- **Файлы:** `keyboards/shop.py`.
- **Делаем:** оставить `used_admin_keyboard` и `reservation_admin_keyboard`; удалить `shop_keyboard`, `stick_brand_keyboard`, `gear_keyboard`, `gear_step_keyboard`, `GOALIE_BRANDS`.
- **Проверка:** `python -c "import bot"`; `rg "gear_keyboard|stick_brand_keyboard"` пусто.

---

## Фаза 8. Финал

### 8.1 Документация и окружение
- **Файлы:** `README.md`, `.env.example`.
- **Делаем:** README — роли, формат трёх листов, как привязать фото, что `bot.db` в архиве. `.env.example` — `OWNER_IDS`, `CATALOG_SHEET_URL`, `SHEET_GID_*`; убрать `DB_PATH`, `INCOME_SHEET_URL`.
- **Проверка:** чистый клон + `.env` по примеру + `docker compose up -d --build` → бот отвечает тремя ролями.

### 8.2 Приёмка (без правок кода)
Прогон по ролям на боевой копии базы:
- владелец: добавил админа → импорт трёх листов → скрыл категорию → привязал фото;
- админ: добавил б/у → закрыл бронь каталога и б/у из «Заявок»;
- покупатель: бронь в каждом из трёх разделов, фото в карточке, скрытой категории нет.
Найденное — в «Хвосты», отдельными шагами.

---

## Фаза 9. Доработки по приёмке 8.2

Правила раздела 1 действуют. Уточнение: если шаг намеренно меняет поведение и ломает ожидание в **существующем** тесте (число категорий, порядок шагов, текст вопроса), правка этих строк входит в шаг и файлом не считается. Новый тестовый файл — считается.

### 9.0 Решения фазы (не обсуждаются внутри шагов)

1. **Вратарские клюшки** — скрытая системная категория «Вратарские клюшки» (`section=sticks`, `is_hidden=1`, поля как у «Клюшек»). В пайплайне клюшек первым идёт `CategoryStep`; пока видимая категория с остатком одна, он выбирается сам и покупатель его не видит. Включить в будущем = «Показать» в кабинете + остаток, без миграций схемы. Кнопки-заглушки Bauer/CCM удаляются из кода.
2. **Порядок клюшек:** Фирма → Модель → Хват → Загиб → Флекс → Цвет → Количество → Карточка → Оформление. Тот же порядок — в `position` полей категории, поэтому карточка, заявки и превью импорта показывают поля так же.
3. **Фото.** Общее фото модели — `models.photo_file_id` (как сейчас). Фото цвета — новая таблица `model_color_photos (model_id, value_id, file_id)`, уникальная по паре. Фото позиции: фото её цвета → общее фото модели → нет.
   Показ: если у модели в свободном остатке ≤ 1 значения «Цвет» (включая «Стандарт»), фото появляется сразу после выбора модели и остаётся на всех следующих шагах. Иначе — сразу после выбора цвета. Правило общее для всех разделов.
4. **Заказ = группа броней.** Колонка `reservations.order_no` (id первой брони заказа). Закрытие и список заявок группируют по `order_no`, а не по `admin_message_id`.
5. **Оформление у покупателя** — один паттерн для каталога и б/у: карточка с фото → «Оформить заявку» → «Проверьте заявку… Подтвердить?» → бронь → то же сообщение становится «Заявка №N принята» (фото, инструкция, «Написать продавцу») + отдельным сообщением шаблон для копирования. Тексты — в `services/checkout.py`.
6. **Заявки у админа — карусель** в одном сообщении: фото товара, «‹ 2/7 ›», «Продано» / «Отмена», «Написать покупателю». В FSM ничего не хранится: позиция приходит в колбэке, список перечитывается на каждое нажатие, поэтому карусель работает и после перезапуска бота. После «Продано»/«Отмена» сообщение **остаётся** с фото и текстом, получает строку «✅ Продано — Имя, 11.12 14:05» и теряет кнопки; следующая заявка приходит новым сообщением. Та же строка дописывается во все push-карточки заявки у других админов, исходный текст не затирается.
7. **Бронь и закрытие — атомарно.** Статус меняется только через `UPDATE … WHERE status='waiting'`. Остаток списывается выражением `remaining_quantity - qty`, а не записью числа из Python. После создания брони свободный остаток перепроверяется в той же транзакции. Коммит — до сетевых вызовов Telegram.

### 9.0.1 Что нашёл аудит после фаз 0–8

- **Перепродажа последней штуки.** `ReservationService.reserve` читает остаток вне транзакции (pysqlite открывает её только на `INSERT`), а коммит делает middleware уже после рассылки админам. Две одновременные брони обе проходят, либо вторая падает с `database is locked`. → 9.3, 9.21.
- **Двойное закрытие.** `close_reservation` читает статус и остаток через ORM и пишет абсолютное число. Если два админа одновременно нажмут «Продано» и «Отмена», статус и остаток разойдутся. → 9.4.
- **Группа брони по `admin_message_id` без `chat_id`.** Номера сообщений уникальны только в чате. Если рассылка никому не дошла, заказ на 2 партии превращается в 2 заявки. → 9.1, 9.4, 9.5.
- **Битый `file_id`** (фото от другого токена) в `StaffNotifier` / `CardPresenter` вызывает `TelegramBadRequest`, всё откатывается, и покупатель не получает ответа. → 9.6, 9.7.
- **Сид воскрешает удалённые категории** при каждом старте. В чистой базе «Клюшки» и «Аксессуары» получают `section=gear` до первого импорта. → 9.2.
- **В боевой базе у полей «Клюшек» дубли `position`** (Хват 0, Флекс 0), из-за этого порядок полей в карточке и заявках случаен. → 9.1.
- **После закрытия push-карточка каталога теряет текст** («Бронь закрыта. Продано»): не видно, что продали и кто. → 9.1, 9.23.
- **Удаление категории** после появления фото цветов упадёт на внешнем ключе, если не чистить новую таблицу. → 9.13.
- **UX-тупики:** кнопка с именем категории в кабинете ничего не делает; вратарские Bauer/CCM ведут в «Пока нет»; после «Добавить б/у» владелец получает меню админа без «Кабинета»; мёртвые `NavCB` и `"noop"`; неиспользуемые состояния `SheetImport.sheet/preview`. → 9.8, 9.16, 9.17, 9.28, 9.29.
- **Вопрос «Какой загиб?»** показывает флекс первой партии. После смены порядка это станет прямой ошибкой. → 9.9.

### Блок А. Схема и надёжность

#### 9.1 Миграция: заказ, отметка закрытия, фото цвета, порядок полей
- **Файлы:** `db/shop_models.py`, `db/shop_engine.py`.
- **Делаем:**
  - `ShopReservation.order_no: int | None`, `ShopReservation.closed_by: BigInteger | None`;
  - `ReservationNotice.body: String(1024) | None`, `ReservationNotice.kind: String(16) | None` (`text`/`photo`) — чтобы при закрытии дописывать отметку к исходному тексту;
  - модель `ModelColorPhoto` (`model_color_photos`): `model_id` → `models.id`, `value_id` → `attribute_values.id`, `file_id String(512)`, `UniqueConstraint(model_id, value_id)`;
  - в `_migrate_shop_schema`: `ADD COLUMN` для четырёх колонок по проверке `inspect`. Backfill `order_no`: брони с одинаковыми `(customer_id, admin_chat_id, admin_message_id)` и непустым `admin_message_id` получают `MIN(id)`, остальные — свой `id`. Позиции полей у категорий `section='sticks'`: Хват 0, Загиб 1, Флекс 2, Цвет 3 (один `UPDATE … CASE name`, идемпотентен).
- **Проверка:** бэкап; копия боевой базы в `/tmp`, `init_shop_db` дважды; `.schema reservations`, `.schema model_color_photos`; `select count(*) from reservations where order_no is null` → 0; поля «Клюшек» по `position` → Хват, Загиб, Флекс, Цвет; `pytest -q`.

#### 9.2 Сид: разделы, системные категории, вратарские
- **Файлы:** `db/shop_seed.py`, `tests/test_seed.py`.
- **Делаем:** у каждой строки `CATEGORIES` — раздел (`sticks` / `gear` / `accessories`); поля клюшек в новом порядке; новая строка «Вратарские клюшки» (`sticks`, поля как у клюшек, создаётся скрытой). `SYSTEM_CATEGORIES = ("Клюшки", "Вратарские клюшки", "Аксессуары")` — их сид создаёт, если их нет (скрытие и раздел существующих не трогает). Остальные категории — только если таблица `categories` пуста. Поправить ожидания «10 категорий» в `tests/test_catalog_admin.py`, `tests/test_catalog_writer.py`, докстринг `conftest.py`.
- **Проверка:** тесты: чистая база → «Клюшки» `section=sticks`; «Вратарские клюшки» скрыта; удалили «Нагрудники» + повторный сид → не вернулась; показанную владельцем вратарскую повторный сид не прячет.

#### 9.3 Бронь без гонки
- **Файлы:** `services/catalog/reservation.py`, `tests/test_reservation.py`.
- **Делаем:** после `add_all` + `flush` перечитать по затронутым партиям `remaining_quantity - SUM(waiting)` (SQLite уже держит блокировку записи). Если где-то < 0 — удалить созданные строки, `flush`, вернуть `[]`. Всем броням заказа проставить `order_no = id первой`. В докстринге: вызывающий коммитит сразу, до Telegram (9.21).
- **Проверка:** тест «устаревший остаток»: подменить `StockLoader.load` на снимок до чужой брони последней штуки → `reserve` вернул `[]`, в базе одна бронь `waiting`. Тест: заказ на 2 партии → общий `order_no`.

#### 9.4 Атомарное закрытие заявок
- **Файлы:** `repositories/orders.py`, `tests/test_orders.py`.
- **Делаем:**
  - `close_reservation(reservation_id, sold, closed_by)`: группа по `order_no`; `UPDATE reservations SET status, closed_at, closed_by WHERE order_no=… AND status='waiting' RETURNING batch_id, quantity`; пусто → `already_closed`; при продаже по вернувшимся строкам `UPDATE batches SET remaining_quantity = MAX(0, remaining_quantity - :q)`.
  - Новый `close_used(order_id, sold, closed_by) -> UsedClose` — перенос `_swap_status` + `_close_order` из `handlers/used.py` (тот же условный `UPDATE` по заявке и клюшке); возвращает `UsedOrderNotice` заявки.
  - `ReservationClose` / `UsedClose` содержат `closed_at`.
- **Проверка:** тесты: sold, затем cancel → второй `already_closed`, остаток уменьшен один раз; две брони одного заказа закрываются вместе; чужая бронь с тем же `admin_message_id`, но другим `order_no` не трогается; `close_used` дважды → второй `already_closed`.

#### 9.5 Заявка = заказ, с фото и контактом
- **Файлы:** `repositories/orders.py`, `tests/test_orders.py`.
- **Делаем:** `OrderView` + `key` (у каталога `order_no`, у б/у `order.id`), `lines` (поля по `position`), `quantity`, `photo_file_id`, `customer_username`. `_shop_waiting` группирует по `order_no` (сумма и количество складываются). Фото каталога: фото цвета варианта → фото модели; б/у — первое фото клюшки.
- **Проверка:** тесты: заказ на 2 партии → одна `OrderView` с суммой обеих; модель с фото цвета → `file_id` цвета; б/у без фото → `None`.

#### 9.6 Рассылка не падает на битом фото
- **Файлы:** `services/notify.py`, `tests/test_notify.py`.
- **Делаем:** `TelegramBadRequest` на `send_photo` / `send_media_group` → повтор этому получателю текстом (`kind="text"`).
- **Проверка:** тест: фейковый бот кидает `BadRequest` на фото → доставлено текстом, исключения нет.

#### 9.7 Витрина не падает на битом фото
- **Файлы:** `services/catalog/card.py`, `tests/test_card.py`.
- **Делаем:** в `CardPresenter.show` `TelegramBadRequest` на фото (кроме «message is not modified») → показать текстом через `_replace(…, None)`.
- **Проверка:** тест: `answer_photo` кидает `BadRequest` → ушёл `answer` с тем же текстом и кнопками.

### Блок Б. Клюшки у покупателя: порядок и фото

#### 9.8 Без вратарских, новый порядок
- **Файлы:** `services/catalog/sections.py`, `handlers/catalog.py`.
- **Делаем:**
  - `sections.py`: удалить `GOALIE_STUB`, `GOALIE_BRANDS`, `goalie_stub_text`, `SectionSpec.goalie_stub`; `STICK_ATTRIBUTE_NAMES = ("Хват", "Загиб", "Флекс", "Цвет")`; `sticks_spec` = `CategoryStep → BrandStep → ModelStep → поля → QtyStep(3)`.
  - `catalog.py`: удалить `show_goalie`, `ignore_goalie_title` и вратарские ветки в `_markup`, `_next_visible`, `_question`, `go_back`, `reserve`; из `_SERVICE_STEPS` — `goalie`, `noop`. `_has_progress` не учитывает шаги из `selection.auto` — иначе на первом вопросе появится «Назад» в никуда.
  - Поправить ожидания в `tests/test_sections.py`, `tests/test_pipeline.py`.
- **Проверка:** `rg "goalie|GOALIE" services handlers/catalog.py` пусто; «Клюшки» → сразу фирмы, без вратарской строки и без вопроса категории; порядок Хват → Загиб → Флекс → Цвет; «Назад» с каждого шага; в кабинете «Вратарские клюшки» — скрытая.

#### 9.9 Вопросы с уже выбранным
- **Файлы:** `services/catalog/steps.py`, `tests/test_steps.py`.
- **Делаем:** `AttributeStep.question` и `QtyStep.question` строят заголовок из модели и уже выбранных полей в порядке `selection.picked`: «Vapor 3X · левый · P28. Какой флекс?». Значения — из `items[0].values` (items уже отфильтрованы выбором). Особый случай «Загиб + флекс» удалить.
- **Проверка:** тест: после хвата и загиба вопрос флекса содержит оба значения; вопрос загиба не содержит флекс.

#### 9.10 Фото цвета в остатке
- **Файлы:** `services/catalog/stock.py`, `tests/test_catalog_stock.py`.
- **Делаем:** `StockLoader.load` вторым запросом берёт `model_color_photos` по моделям раздела; `StockItem.photo_file_id` = фото цвета партии → фото модели → `None`.
- **Проверка:** тесты: «чёрный» с фото цвета → его `file_id`; «белый» без фото → фото модели; модель без фото → `None`.

#### 9.11 Правило показа фото
- **Файлы:** `services/catalog/photo.py`, `tests/test_photo.py`.
- **Делаем:** `photo_for(items, selection) -> str | None` (items — весь остаток раздела). Модель не выбрана → `None`. Среди позиций модели считаем разные значения «Цвет»: ≤ 1 → первое фото среди позиций под выбор; > 1 и цвет не выбран → `None`; цвет выбран → фото позиций под выбор.
- **Проверка:** тесты: модель «Стандарт» → фото уже на шаге хвата; 2 цвета → `None` до цвета, фото цвета после; цвет без своего фото → фото модели; аксессуар → фото после модели.

#### 9.12 Фото на шагах витрины
- **Файлы:** `handlers/catalog.py`.
- **Делаем:** `_show_next` передаёт вопросу `photo_for(items, selection)` вместо `None`; карточка берёт то же фото. Переходы уже умеет `CardPresenter` (то же фото → подпись, другое → `edit_media`, без фото → текст).
- **Проверка:** модель без цветов — фото с вопроса хвата до карточки без мигания; модель с цветами — текст до цвета, фото после; «Назад» к модели — снова текст; смена цвета через «Назад» меняет кадр.

### Блок В. Кабинет владельца: категории и фото цветов

#### 9.13 Репозиторий: карточка категории и защита
- **Файлы:** `repositories/catalog_admin.py`, `tests/test_catalog_admin.py`.
- **Делаем:** `CategoryView` + `is_system`, `held_count`. `category_card(id) -> CategoryCard`: раздел, скрыта, системная, моделей / из них с фото, вариантов, свободно, в бронях, броней всего / продано, `can_delete`, `delete_block` («системная — только скрыть» / «есть история броней: N — только скрыть»). `delete_category`: системная → `CategoryProtectedError`; перед моделями и значениями удалять `model_color_photos`.
- **Проверка:** тесты: пустая категория `can_delete`; с проданной бронью — нет, причина с числом; «Клюшки» — нет; удаление категории с фото цвета без `IntegrityError`.

#### 9.14 Репозиторий: фото цветов
- **Файлы:** `repositories/catalog_admin.py`, `tests/test_catalog_admin.py`.
- **Делаем:** `colors(model_id) -> list[ColorView(value_id, value, has_photo)]` — значения «Цвет» из вариантов модели; `set_color_photo(model_id, value_id, file_id)` (upsert); `clear_color_photo(model_id, value_id)`. `ModelView` + `colors_total`, `colors_with_photo`.
- **Проверка:** тесты: 2 цвета → 2 строки; set → `has_photo`; повторный set → одна строка; clear.

#### 9.15 Клавиатуры кабинета
- **Файлы:** `keyboards/owner.py`.
- **Делаем:**
  - `categories_keyboard(rows)` — одна кнопка на категорию: «🟢 Шлемы · 5 шт», «⚪️ Термо · скрыта», «⚫️ Нагрудники · пусто»; порядок по разделам; новое действие `cat` — открыть карточку.
  - `category_card_keyboard(card)`: «Скрыть от покупателей» / «Показать покупателям», «Фото моделей» (→ `photos` с id категории), «Удалить» только при `can_delete`, «« Категории».
  - `category_delete_keyboard` — «Да, удалить навсегда» / «Отмена» (→ карточка).
  - `photo_colors_keyboard(model_id, colors)`: «Общее фото модели» + цвета с ✓, «« Модели»; `photo_actions_keyboard(model_id, category_id, value_id=0)` — `value_id` в `extra`.
  - `photo_models_keyboard`: ✓ — всё с фото, «2/3» — частично.
  - Обновить список действий в докстринге модуля.
- **Проверка:** `python -c "import keyboards.owner"`; `pack()` < 64 байт при `item_id=2**31`, `extra="999999"`.

#### 9.16 Экран «Категории»
- **Файлы:** `handlers/owner.py`.
- **Делаем:**
  - Список: текст по разделам с легендой «🟢 видна · ⚪️ скрыта · ⚫️ видна, но без остатка — покупатель её не увидит» и строкой «Нажмите на категорию».
  - Карточка `cat`: цифры из `category_card` и пояснение: «Скрыть — товары, брони и история остаются, покупатель перестаёт видеть категорию; вернуть — одной кнопкой. Удалить — стирает модели, остатки и фото навсегда; можно только если по категории не было броней». Удалить нельзя → строка причины вместо кнопки.
  - Скрыть/показать возвращают на карточку, удаление — на список. Подтверждение удаления перечисляет, что пропадёт (моделей, вариантов, штук, фото). Скрытие «Клюшек» предупреждает, что покупатель увидит «Клюшки. Пока нет».
  - `cat_hide` / `cat_show` / `cat_del` / `cat_ok` переиспользовать; `categories` с `item_id` больше не используется.
- **Проверка:** «Шлемы» → скрыть → ⚪️, покупатель не видит → показать; пустые «Нагрудники» → удалить → подтверждение со счётчиками → пропали; перезапуск → не вернулись; у «Клюшек» нет «Удалить», причина видна.

#### 9.17 Фото по цветам в кабинете
- **Файлы:** `handlers/owner.py`, `states/owner.py`.
- **Делаем:** нажатие на модель: ≥ 2 цветов → экран «Общее фото модели» + цвета с ✓, иначе как сейчас. `AttachPhoto` хранит `model_id` и `value_id` (0 = общее); сохранить / «Заменить» / «Убрать» работают для обоих. В `states/owner.py` убрать неиспользуемые `SheetImport.sheet`, `SheetImport.preview`, обновить докстринг `AttachPhoto`.
- **Проверка:** модель с цветами чёрный/белый → фото к «чёрный» → `select * from model_color_photos` одна строка; у покупателя «чёрный» → это фото, «белый» → общее; у модели «Стандарт» экрана цветов нет.

### Блок Г. Оформление заявки покупателем

#### 9.18 Тексты оформления
- **Файлы:** `services/checkout.py`, `tests/test_checkout.py`.
- **Делаем:** перенести из `handlers/used.py` `_admin_contact`, `_client_caption`, `_client_template` в класс `CheckoutText`: `confirm(body)` («Проверьте заявку … Подтвердить?»), `accepted_caption(head_lines, order_no)` (HTML: «Заявка №N принята», инструкция «Как оформить заказ», обрезка под 1024 без потери инструкции), `template(order_label)` (`<pre>` с полями доставки). Всё экранируется.
- **Проверка:** тесты: длинное описание режется, инструкция целиком; `<` и `&` экранированы; без `SELLER_CHAT` — «админу».

#### 9.19 Б/у на общих текстах
- **Файлы:** `handlers/used.py`.
- **Делаем:** `_client_caption` / `_client_template` / `_admin_contact` → `CheckoutText`. Колода не меняется; в подписи появляется «Заявка №<id заявки>».
- **Проверка:** бронь б/у: то же фото, инструкция и шаблон; номер совпадает с номером в карусели админа (после 9.26).

#### 9.20 Кнопки оформления
- **Файлы:** `keyboards/catalog.py`.
- **Делаем:** добавить `order_keyboard()` («Оформить заявку» → шаг `checkout`, «« Назад») и `confirm_keyboard()` («Подтвердить» → шаг `confirm`, «« Назад»). `card_keyboard` пока не трогать — его заменит 9.21.
- **Проверка:** `python -c "import keyboards.catalog"`; бот работает как раньше.

#### 9.21 Оформление в каталоге
- **Файлы:** `handlers/catalog.py`, `keyboards/catalog.py`.
- **Делаем:**
  - Карточка → `order_keyboard`. `checkout` → в FSM `stage="confirm"`, то же сообщение (фото остаётся) → `CheckoutText.confirm(card.text)` + `confirm_keyboard`. `back` при `stage="confirm"` → карточка без изменения выбора.
  - `confirm` → `ReservationService.reserve` → **сразу `session.commit()`** → `_notify_staff` (в `ReservationNotice` пишутся `body` и `kind`) → `commit` → то же сообщение = `accepted_caption` + `seller_keyboard`, следом сообщение с `template`; `state.clear()`. Штук нет → алерт и свежая карточка.
  - Удалить шаг `reserve` и `card_keyboard`.
- **Проверка:** клюшка 2 шт: «Оформить» → «Назад» → «Оформить» → «Подтвердить» → «Заявка №N принята» с фото + шаблон; у админа push. Два аккаунта одновременно на последнюю штуку → у второго «Столько сейчас забронировать нельзя», в базе одна бронь.

### Блок Д. Заявки у админа: карусель

#### 9.22 Часовой пояс магазина
- **Файлы:** `config.py`, `.env.example`.
- **Делаем:** `shop_tz: str = "Europe/Moscow"` (`SHOP_TZ`), свойство `tz -> ZoneInfo`.
- **Проверка:** `python -c "from config import settings; print(settings.tz)"`.

#### 9.23 Отметка закрытия и правка карточек
- **Файлы:** `services/order_notices.py`, `tests/test_order_notices.py`.
- **Делаем:** `closed_stamp(sold, actor_name, closed_at)` → «✅ Продано — Иван, 11.12 14:05» / «❌ Отменено — …» (время в `settings.tz`). `NoticeUpdater(bot).close(notices, stamp)`: `body + "\n\n" + stamp` (старые без `body` — только отметка); подпись или текст по `kind`; кнопки снимаются только у `with_buttons`; `Forbidden`/`BadRequest` пропускаются; одинаковые `(chat_id, message_id)` правятся один раз. Принимает `ReservationNotice` и `UsedOrderNotice`.
- **Проверка:** тесты с фейковым ботом: фото → `edit_message_caption` с телом и отметкой; текст → `edit_message_text`; одна карточка упала → остальные поправлены.

#### 9.24 Слайд карусели
- **Файлы:** `services/orders_carousel.py`, `tests/test_orders_carousel.py`.
- **Делаем:** `OrdersCarousel(views)`: `slide(pos) -> Slide | None` (pos зажимается в границы, пусто → `None`); `find(kind, key) -> int | None`. `Slide`: `view`, `pos`, `total`, `photo`, `text` (Заявка №, Каталог/Б/у, «ждёт 2 ч», покупатель, товар и поля, количество, сумма, «2 / 7»), `closed_text(stamp)` — тот же текст без «2 / 7» плюс отметка.
- **Проверка:** тесты: pos за концом → последний; поля каталога в порядке Хват/Загиб/Флекс/Цвет; подпись ≤ 1024.

#### 9.25 Колбэк и клавиатура карусели
- **Файлы:** `keyboards/callbacks.py`, `keyboards/orders.py`.
- **Делаем:** `OrdersCB(prefix="ord")`: `action` (`go` / `sale` / `cancel`), `kind` (`s` / `u`), `key`, `pos`. `carousel_keyboard(slide)`: «‹» · «2/7» (обновить) · «›»; «✅ Продано» · «❌ Отмена»; «Написать покупателю» (url `t.me/<username>`; нет ника — нет кнопки).
- **Проверка:** `pack()` < 64 байт при `key=2**31`, `pos=999`.

#### 9.26 Экран «Заявки» каруселью
- **Файлы:** `handlers/orders.py`.
- **Делаем:**
  - «Заявки» → первый слайд новым сообщением. `go` → перечитать `waiting()`, показать `pos` через `CardPresenter`.
  - `sale` / `cancel` → по `kind` `close_reservation` или `close_used`. Уже закрыта → алерт «Заявку уже закрыли» и актуальный слайд.
  - Иначе текущее сообщение правится в `closed_text(closed_stamp(...))` без кнопок (не удаляется), push-карточки — `NoticeUpdater.close`, следующая заявка — новым сообщением с той же позиции; пусто → «Все заявки разобраны».
  - Push-кнопки каталога `sale` / `cancel` остаются и ставят ту же отметку.
  - Удалить список-кнопки, `rsv_open`, `_closed_text`, `_edit_notice`, `_mark_pressed`.
- **Проверка:** 2 заявки каталога + 1 б/у → листание; «Продано» на второй → сообщение осталось с фото и «✅ Продано — Имя, время», пришёл следующий слайд; у второго админа push-карточка получила ту же строку, текст брони цел; перезапуск бота → старая карусель листается.

#### 9.27 Меню по роли
- **Файлы:** `keyboards/menu.py`, `handlers/common.py`.
- **Делаем:** `menu_for(role)` в `keyboards/menu.py` (перенос `_menu` из `common.py`). `main_menu` пока оставить.
- **Проверка:** `/start`, `/admin`, `/boss`, `/cancel` у трёх ролей — как раньше.

#### 9.28 Б/у: закрытие через репозиторий
- **Файлы:** `handlers/used.py`, `keyboards/menu.py`.
- **Делаем:** `close_order` (`uo_sale` / `uo_cancel`) и `close_used` (старые `used_sale` / `used_cancel`) → `OrdersRepository.close_used` + `NoticeUpdater.close(…, closed_stamp(...))`. Удалить `open_order_card` (`uo_open`), `_send_order`, `_age`, `_close_order`, `_mark_order_notices`, `_close_mark`. `main_menu()` → `menu_for(role)` — владелец после «Добавить б/у» больше не теряет «Кабинет»; `main_menu` удалить из `keyboards/menu.py`.
- **Проверка:** push б/у «Продажа» → отметка с автором, клюшка `sold`; повтор у второго админа → «уже закрыта»; `rg "uo_open|_send_order|main_menu"` пусто.

### Блок Е. Чистка и финал

#### 9.29 Мёртвые колбэки
- **Файлы:** `handlers/menu.py`, `keyboards/callbacks.py`.
- **Делаем:** удалить `cb_service` и класс `NavCB` (никто не отправляет), `cb_noop` (`"noop"` никто не отправляет).
- **Проверка:** `rg 'NavCB|"noop"'` пусто; «Сервис» → «Журнал б/у» работает.

#### 9.30 README
- **Файлы:** `README.md`.
- **Делаем:** общее фото и фото цвета (когда что видит покупатель); «Скрыть» и «Удалить»; системные категории и как включить вратарские; карусель заявок; `SHOP_TZ`; «импорт — снимок: продажи надо вносить в таблицу».

#### 9.31 Приёмка фазы 9 (без правок кода)
- владелец: карточки категорий, скрыть/показать, удалить пустую (не воскресает), «Вратарские клюшки» скрыта и не удаляется; общее фото и фото цвета;
- покупатель: порядок клюшек; модель без цветов — фото после модели; с цветами — после цвета; оформление с подтверждением и шаблоном в клюшках, форме, аксессуарах; б/у — тот же финал;
- админ: карусель, закрытие с отметкой, push у второго админа, перезапуск не ломает карусель.

Найденное — в «Хвосты».

### Блок Ж. По желанию, после 9.31

- **9.О1 «Мои заявки» у покупателя.** (а) `repositories/orders.py` + тест: `customer_waiting(telegram_id)`, `cancel_by_customer(order_key, telegram_id)` через тот же условный `UPDATE`. (б) `handlers/catalog.py` + `keyboards/menu.py`: кнопка в `buyer_menu`, список карточками, «Отменить» с отметкой админам через `NoticeUpdater`.
- **9.О2 Тупики после перезапуска.** `handlers/catalog.py`, `handlers/used.py`: при пустом FSM вместо алерта «Начни сначала» сообщение «Выбор устарел, откройте раздел заново» + `buyer_menu`; кнопки колоды б/у («‹», «›», «Забронировать») без `deck_stage` сейчас молчат — отвечать так же.
- **9.О3 Импорт без ложных ошибок.** (а) `utils/sheet.py` + тест: количество `0` допустимо. (б) `services/import_schema.py`, `repositories/catalog_writer.py`: строка с 0 не создаёт партию (constraint `quantity_in > 0`), существующую обнуляет. (в) `handlers/owner.py`: при ошибках в превью кнопка «Применить, N строк с ошибками будут обнулены» вместо обычной.
- **9.О4 После импорта — модели без фото.** `services/sheet_import.py` + тест: счётчик новых моделей без фото в `ImportPreview`; `handlers/owner.py`: строка в отчёте и кнопка «Привязать фото».

---

## Зависимости шагов

- Фаза 1 целиком до любой другой (после 1.4 `session` в хендлерах — уже `shop.db`).
- 2.1 → 2.3 → 2.4 → 3.x и 4.x.
- 4.1 → 4.2, 4.6, 7.10. 4.3 → 4.4. 4.5 → 4.6 → 4.7.
- 5.1 → 5.2 → 5.3 → 5.4 → 5.5 → 5.6. 3.4 → 5.6, 6.2, 6.3.
- 2.1 (`is_hidden`, `section`) → 7.1. 6.3 до 7.9, чтобы было что показать в карточке.
- 7.1 → 7.2 → 7.3 → 7.4 → 7.5 → 7.9; 7.6 и 7.7 — до 7.9/7.10; 7.11 только после 7.10.
- **Фаза 9:** 9.1 → всё остальное; 9.2 сразу после 9.1.
  - 9.3 → 9.21. 9.4 → 9.5 → 9.24 → 9.26. 9.4 → 9.28.
  - 9.6, 9.7 — до 9.12 и 9.21.
  - 9.8 → 9.9 → 9.12. 9.10 → 9.11 → 9.12.
  - 9.13 → 9.15 → 9.16. 9.14 → 9.15 → 9.17.
  - 9.18 → 9.19, 9.21. 9.20 → 9.21.
  - 9.22 → 9.23 → 9.26, 9.28. 9.25 → 9.26. 9.27 → 9.28.
  - 9.29 → 9.30 → 9.31. Блок Ж — только после 9.31.
  - Блоки Б, В, Г можно вести параллельно после блока А; блок Д — после 9.21 (номер заявки в карусели и у покупателя должен совпасть).

## Хвосты

Сюда — замечания, найденные по ходу, с номером шага, где заметили. Не чинить внутри чужого шага.

- `ADMIN_CHAT` и `DirectTopic` (чек в личку канала) после фазы 4 остаются как есть; решить отдельно, нужны ли.
- ~~Вратарские клюшки — заглушка «Пока нет» и в новом пайплайне.~~ Закрывается в 9.2 + 9.8: скрытая системная категория, заглушки удалены.
- Ручное добавление в карусель — только б/у клюшки. Другие товары «поштучно с фото» — отдельная задача после приёмки.
- (аудит 9) FSM в `MemoryStorage`: после перезапуска теряются выбор в каталоге, колода б/у, мастер «Добавить б/у», превью импорта. Карусель заявок от этого не зависит (9.26), тупики смягчает 9.О2. Полное решение — `RedisStorage` или хранилище в `shop.db`, отдельная задача.
- (аудит 9) Брони `waiting` не истекают и держат остаток, пока админ их не закроет. Решить: автоотмена через N часов или ежедневное напоминание админам о заявках старше суток.
- (аудит 9) Перед включением вратарских: лист «Клюшки» пишет только в категорию «Клюшки», а `SheetImporter._zero_missing` обнуляет **весь раздел** `sticks`, то есть импорт полевых обнулит вратарский остаток. Нужна колонка «тип» в листе (или свой лист) и обнуление по категориям листа.
- (аудит 9) Импорт — снимок: если продажу не внесли в таблицу, повторный импорт вернёт проданную штуку в каталог. Это процесс владельца, описать в README (9.30).
- (аудит 9) Переименование модели в таблице создаёт новую модель: общее фото и фото цветов остаются у старой.
- (аудит 9) `handlers/used.py` открывает свои сессии через `shop_session_maker` мимо middleware. Работает, но стиль расходится с остальными хендлерами; привести при следующей большой правке колоды.
- (аудит 9) У б/у с несколькими фото кнопки уходят отдельным сообщением «Продажа или отмена.», поэтому отметка закрытия попадает в него, а не под альбом. Терпимо, карусель (9.26) показывает первое фото с отметкой.
