# Фаза 12. Улучшения админки, альбомы фото, универсальное списание и обнуление категорий

## Правила выполнения шагов

- Один шаг — строго 1–2 файла. Тест считается файлом.
- Миграции — только в `db/shop_engine.py::_migrate_shop_schema`, идемпотентно (`inspect(...).has_table` / `get_columns`, `NOT EXISTS`). Перед миграцией — бэкап `data/shop.db` в `data/backup/shop-YYYYMMDD-HHMM.db`; прогон сначала на копии в `/tmp`, `init_shop_db` дважды.
- После каждого шага: `.venv/bin/python -c "import bot"` и `.venv/bin/pytest -q`.
- Найденное по ходу — в «Хвосты» с номером шага. Не чинить внутри чужого шага.
- Колбэки: админка — `ShopCB(action, item_id)`, кабинет — `OwnerCB(action, item_id, extra)`. Новые action — короткие, не пересекаются с существующими.

---

### Блок А. Заявки и меню

#### 12.1 Категория в заголовке заявки каталога
- **Файлы:** `repositories/orders.py`, `tests/test_orders.py`.
- **Делаем:** в `_shop_waiting` добавить `join(Category, Category.id == ProductModel.category_id)` и `Category.name` в выборку; `_shop_title(category, brand, model, values)` → «Клюшки · Bauer · Vapor · Левый · …» (категория первой, правила «Стандарт» прежние). `_used_title` не трогать — «Б/у · Полевая · Левый».
- **Проверка:** тесты: бронь клюшки → `title` начинается с «Клюшки · Bauer»; перчатки → «Перчатки · Bauer · …»; б/у → «Б/у · Полевая · Левый». Вручную: список «Заявки» → «#0012 · Клюшки · Bauer · … · 2 ч».

#### 12.2 Раскладка меню админа и владельца
- **Файлы:** `keyboards/menu.py`, `tests/test_menu.py` (новый).
- **Делаем:** `staff_menu()`: ряд 1 — `[BTN_SERVICE, BTN_ADD_USED]`, ряд 2 — `[BTN_ORDERS]`. `owner_menu()` без изменений (сверху `BTN_CABINET` + ряды `staff_menu`).
- **Проверка:** тест: тексты рядов `staff_menu` = `[["Сервис", "Добавить б/у"], ["Заявки"]]`; `owner_menu` = `[["Кабинет"], ["Сервис", "Добавить б/у"], ["Заявки"]]`.

---

### Блок Б. Админы

#### 12.3 Имя и ник работника при добавлении по ID
- **Файлы:** `handlers/owner.py`.
- **Делаем:** в `save_new_admin` (параметр `bot: Bot`): если человек пришёл числовым ID (не пересылкой) — `chat = await bot.get_chat(telegram_id)` в `try/except (TelegramBadRequest, TelegramForbiddenError)`; при успехе `name = chat.full_name.strip()[:200] or str(telegram_id)`, `username = chat.username or None`; при ошибке — прежний фолбэк на ID. Дальше `AdminRepository.add(telegram_id, name, username, actor.id)`. `_admin_label` уже показывает «Имя (@ник)».
- **Проверка:** ID работника, который писал боту → кнопка «Иван (@ivan)»; ID, которого бот не знает → «12345 · 12345», без падения.

---

### Блок В. Кабинет: дубль «Фото моделей» и обнуление категории

#### 12.4 Убрать «Фото моделей» из корня кабинета
- **Файлы:** `keyboards/owner.py`.
- **Делаем:** из `cabinet_menu()` убрать кнопку `photos`; поправить докстринги. Хендлер `photos` без `item_id` в `handlers/owner.py` оставить (старые сообщения с кнопкой не ломаются). В карточке категории кнопка «Фото моделей» остаётся.
- **Проверка:** «Кабинет» → три кнопки: «Админы», «Импорт», «Категории»; карточка категории → «Фото моделей» работает.

#### 12.5 Обнуление остатков категории: репозиторий
- **Файлы:** `repositories/catalog_admin.py`, `tests/test_catalog_admin.py`.
- **Делаем:** `CatalogAdmin.reset_stock(category_id) -> int`: для партий моделей категории `UPDATE batches SET remaining_quantity = MIN(remaining_quantity, COALESCE(held, 0))`, где `held` — `SUM(quantity)` броней `waiting` партии (подзапрос); возвращает число обнулённых свободных штук (сумма `free` до обновления, как в `_free_counts`). Свободный остаток для экрана подтверждения — `CategoryCard.free_count`.
- **Проверка:** тесты: партия 5 + бронь `waiting` 2 → `remaining=2`, вернуло 3; партия без броней → 0; брони `sold`/`cancelled` не считаются; партии другой категории не тронуты; повторный вызов → 0.

#### 12.6 Обнуление: клавиатуры
- **Файлы:** `keyboards/owner.py`.
- **Делаем:** в `category_card_keyboard` кнопка «Обнулить остатки» (`OwnerCB(action="cat_zero", item_id=id)`), только при `card.free_count > 0`. Новая `category_reset_keyboard(category_id)`: «Да, обнулить» (`cat_zero_ok`) и «Отмена» (`cat`). Докстринг модуля — новые action.
- **Проверка:** `import bot`; категория без свободного остатка — кнопки нет.

#### 12.7 Обнуление: хендлеры
- **Файлы:** `handlers/owner.py`.
- **Делаем:** `cat_zero` → экран «Обнулить свободный остаток «Клюшки»? Обнулится: N шт. В бронях останется: M шт.» + `category_reset_keyboard`. `cat_zero_ok` → `reset_stock`, коммит через middleware, алерт «Обнулено N шт», обновлённая карточка категории (`_card_view`).
- **Проверка:** категория 10 свободных + 2 в брони → подтверждение «10 / 2» → карточка «Свободно: 0, В бронях: 2»; заявка закрывается «Продано» без ошибки; у покупателя категория «Пока нет».

---

### Блок Г. Альбомы фото: база и чтение

#### 12.8 Таблица `model_photos` и перенос старых фото
- **Файлы:** `db/shop_models.py`, `db/shop_engine.py`.
- **Делаем:**
  - `ModelPhoto` (`model_photos`): `id`, `model_id` (FK `models.id`, `ondelete="CASCADE"`), `value_id` (FK `attribute_values.id`, nullable; NULL — общее фото модели), `file_id String(512)`, `position Integer`; индекс `(model_id, value_id, position)`.
  - `_migrate_shop_schema`: **до** `create_all` запомнить `fresh = not inspect(sync_conn).has_table("model_photos")`; после — только при `fresh` перенести `INSERT INTO model_photos (model_id, value_id, file_id, position) SELECT id, NULL, photo_file_id, 0 FROM models WHERE photo_file_id IS NOT NULL` и `SELECT model_id, value_id, file_id, 0 FROM model_color_photos`. Повторный запуск ничего не переносит (иначе очищенные фото вернулись бы). `models.photo_file_id` и `model_color_photos` не удалять.
- **Проверка:** бэкап `data/shop.db`; на копии в `/tmp` `init_shop_db` дважды → число строк `model_photos` = фото моделей + фото цветов, второй запуск не меняет.

#### 12.9 Тест миграции фото
- **Файлы:** `tests/test_shop_engine.py` (новый).
- **Делаем:** sync-движок SQLite в `tmp_path`: старая схема (без `model_photos`) с моделью с `photo_file_id` и одним `model_color_photos` → `_migrate_shop_schema` → 2 строки (`value_id` NULL и id цвета); второй вызов → всё ещё 2; удалить строки `model_photos` → третий вызов их не возвращает.
- **Проверка:** `.venv/bin/pytest -q tests/test_shop_engine.py`.

#### 12.10 Репозиторий фото кабинета
- **Файлы:** `repositories/catalog_admin.py`, `tests/test_catalog_admin.py`.
- **Делаем:**
  - `photos(model_id, value_id) -> list[str]` (по `position, id`; `value_id=0` → `IS NULL`), `add_photo(model_id, value_id, file_id) -> int` (позиция `max+1`, лимит 10 — предел `send_media_group`; возвращает новое число фото, при лимите — не добавляет), `clear_photos(model_id, value_id)`.
  - Старые колонки — зеркало первого фото: `add_photo`/`clear_photos` пишут первый `file_id` в `models.photo_file_id` / `model_color_photos` (или очищают). `set_photo`, `set_color_photo`, `clear_photo`, `clear_color_photo` — обёртки «очистить + добавить» / «очистить» (старые хендлеры работают до 12.17–12.18).
  - `models()`, `colors()`, `category_card().models_with_photo` считают по `model_photos`; `delete_category` удаляет строки `model_photos` моделей категории.
- **Проверка:** тесты: 3 фото → `photos` в порядке добавления; 11-е не добавилось; `clear_photos` цвета не трогает общие; `ModelView.has_photo`/`colors_with_photo` по новой таблице; удаление категории чистит `model_photos`; старые `test_set_and_clear_photo`, `test_color_photos` зелёные.

#### 12.11 Фото заявок из `model_photos`
- **Файлы:** `repositories/orders.py`, `tests/test_orders.py`.
- **Делаем:** `_color_photos` и общее фото модели в `_shop_waiting` берутся из `ModelPhoto` (первое по `position`): фото цвета варианта, иначе общее (`value_id IS NULL`). `ProductModel.photo_file_id` и `ModelColorPhoto` в модуле больше не читаются.
- **Проверка:** тесты: у цвета 2 фото → `photo_file_id` = первое; цвета без фото → общее фото модели; без фото → None.

---

### Блок Д. Универсальное списание по номеру

#### 12.12 Поиск товара по номеру
- **Файлы:** `repositories/writeoff.py` (новый), `tests/test_writeoff.py` (новый).
- **Делаем:**
  - `parse_number(text) -> int | None`: «#0012», «0012», «12» → 12; пусто, буквы, 0 → None.
  - `WriteoffTarget` (frozen): `kind: "used" | "order" | "batch"`, `key`, `title`, `lines`, `price`, `quantity`, `photo_file_id`, `order_id` (для б/у в брони — id `used_orders`).
  - `WriteoffRepository(session).find(n) -> WriteoffTarget | None`, порядок:
    1. `used_sticks.id == n` со статусом `available` или `reserved` (у `reserved` — `order_id` waiting-заявки); `sold`/`written_off` → None. Фото — первое `used_photos`.
    2. `reservations.order_no == n` со статусом `waiting` → `kind="order"`, `key=n`, текст/фото как у `OrderView` (переиспользовать `OrdersRepository.waiting()` с фильтром по `key`, без копирования SQL).
    3. `batches.id == n`, свободно (`remaining - held`) > 0 → `kind="batch"`: «Категория · Фирма · Модель», строки полей, цена, «Свободно: N», фото из `model_photos` (цвет → общее).
  - Номера б/у и `order_no` из одной последовательности (`order_numbers`) — не пересекаются; совпадение с id партии решает приоритет (б/у → заявка → партия), вид всегда указан в карточке.
- **Проверка:** тесты на каждый вид, на проданную/списанную б/у (None), на партию без свободного остатка (None), на приоритет заявки над партией с тем же номером.

#### 12.13 Атомарное списание
- **Файлы:** `repositories/writeoff.py`, `tests/test_writeoff.py`.
- **Делаем:** `apply(kind, key, closed_by) -> WriteoffResult(done, notices, closed_at, text)`:
  - `used` + `available` → `UPDATE used_sticks SET status='written_off' WHERE id=:n AND status='available'`;
  - `used` + `reserved` → `OrdersRepository.close_used(order_id, sold=True, …)`;
  - `order` → `OrdersRepository.close_reservation(<id первой брони order_no>, sold=True, …)`;
  - `batch` → один `UPDATE batches SET remaining_quantity = remaining_quantity - 1 WHERE id=:n AND remaining_quantity - (SELECT COALESCE(SUM(quantity),0) FROM reservations WHERE batch_id=:n AND status='waiting') > 0`.
  - Пустой UPDATE / `already_closed` → `done=False`. Сессию не коммитит.
- **Проверка:** тесты: каждый вид меняет ровно то, что нужно; повторный `apply` → `done=False`; партия 3 с бронью 3 → `done=False`, остаток не тронут; `notices` заявки вернулись.

#### 12.14 Клавиатуры «Сервиса»
- **Файлы:** `keyboards/service.py`.
- **Делаем:** `service_menu()`: «Журнал б/у» (`uj`) и «Списать по номеру» (`woff`) в одном ряду (`adjust(2)`). `writeoff_confirm_keyboard(kind, key)`: «✅ Списать» (`ShopCB(action=f"wo_{kind}", item_id=key)`) и «❌ Отмена» (`wo_no`).
- **Проверка:** `import bot`; «Сервис» → две кнопки в ряд.

#### 12.15 Роутер списания
- **Файлы:** `handlers/service.py` (новый), `bot.py`.
- **Делаем:**
  - Роутер с `IsStaff` на `message` и `callback_query` (как `handlers/orders.py`), сессия из `DbSessionMiddleware`. Подключить в `bot.py` **до** `used_router`.
  - `woff` → `UsedWriteoff.number`, «Номер товара или заявки, например #0012.»
  - Ввод номера (фильтры как у `take_writeoff_number`: не кнопки меню, не `/`) → `parse_number` → `find`; нет — «Не нашёл #0012. Проданное и списанное не показываю.», состояние не сбрасывать. Найдено → `state.clear()`, карточка: фото + подпись или текст (вид, `order_code(key)`, заголовок, строки, цена/сумма, для партии «Спишется 1 шт из N») + `writeoff_confirm_keyboard`.
  - `wo_used` / `wo_order` / `wo_batch` → `find` заново (актуальный вид, напр. б/у успела уйти в бронь) → `apply` → при `done` `NoticeUpdater(bot).close(notices, closed_stamp(True, имя, closed_at))`, подпись карточки «Списано: …», кнопки убрать; иначе алерт «Уже списано или закрыто».
  - `wo_no` → «Не списал.» и `service_menu()` (как `cancel_used_writeoff`).
- **Проверка:** «Сервис» → «Списать по номеру» → номер б/у → карточка с фото → «✅ Списать» → в колоде нет; номер заявки каталога → заявка исчезла из «Заявки», карточки у админов с отметкой; id партии → свободный остаток −1; «❌ Отмена» → ничего не изменилось; двойной тап «✅» → второй — алерт.

#### 12.16 Убрать старое списание б/у
- **Файлы:** `handlers/used.py`.
- **Делаем:** удалить `ask_used_writeoff`, `take_writeoff_number`, `confirm_used_writeoff`, `cancel_used_writeoff`, `_writeoff_keyboard` (колбэки `woff`, `woff_yes`, `woff_no`) и ставшие лишними импорты. `UsedWriteoff` из `states/used.py` использует `handlers/service.py`.
- **Проверка:** `import bot`, `pytest -q`; сценарий 12.15 повторно.

---

### Блок Е. Альбомы фото в кабинете

#### 12.17 Клавиатуры и состояние альбома
- **Файлы:** `keyboards/owner.py`, `states/owner.py`.
- **Делаем:**
  - `photo_actions_keyboard(model_id, category_id, value_id)`: «Добавить фото» (`photo_new`), «Очистить все фото» (`photo_clear`), «« Модели», «« Кабинет».
  - `photo_collect_keyboard(model_id, value_id)`: «Готово» (`photo_done`), «Очистить все фото» (`photo_clear`).
  - `AttachPhoto.photo` — докстринг: в данных `model_id`, `value_id`, `group_id` (последний `media_group_id`, на который уже ответили).
- **Проверка:** `import bot`.

#### 12.18 Приём нескольких фото, «Готово», «Очистить все фото»
- **Файлы:** `handlers/owner.py`.
- **Делаем:**
  - `_open_photo_slot`: фото из `CatalogAdmin.photos(model_id, value_id)`; 0 → «Пришли снимки (до 10), можно альбомом» + `photo_collect_keyboard`; 1 → `answer_photo` с подписью и `photo_actions_keyboard`; 2+ → `send_media_group`, ниже текст «Bauer Vapor · Чёрный · 3 фото» с `photo_actions_keyboard`. `_color_file_id` и чтение `model.photo_file_id` убрать.
  - `photo_new` → состояние `AttachPhoto.photo` + текст с `photo_collect_keyboard`.
  - `save_model_photo`: `add_photo` с самым большим `message.photo[-1]`; ответ «Добавлено, всего N. Ещё или «Готово».» + `photo_collect_keyboard` — один раз на `media_group_id` (остальные фото альбома молча); при лимите 10 — «Больше 10 нельзя».
  - `photo_done` → `state.clear()` + `_open_photo_slot`. `photo_clear` → `clear_photos`, алерт «Фото убраны», экран «Пришли снимки…».
- **Проверка:** альбом из 3 фото → один ответ «всего 3» → «Готово» → альбом + подпись с кнопками; ещё 1 фото поштучно → 4; «Очистить все фото» → 0; общие фото и фото цвета не мешают друг другу; список моделей показывает ✓ / «2/3».

---

### Блок Ж. Альбомы у покупателя

#### 12.19 Все фото позиции в остатке
- **Файлы:** `services/catalog/stock.py`, `tests/test_catalog_stock.py`.
- **Делаем:** `StockItem.photo_file_ids: tuple[str, ...] = ()` (фото цвета партии из `model_photos`, иначе общие фото модели, по `position`); `photo_file_id` остаётся первым из них (старые тесты и вызовы не меняются). `_color_photos` → `_model_photos(session, section) -> dict[(model_id, value_id | None), list[str]]`, `ProductModel.photo_file_id` из выборки убрать.
- **Проверка:** тесты: у цвета 2 фото → `photo_file_ids` из двух, `photo_file_id` — первое; цвет без фото → общие фото модели; без фото → `()` и None.

#### 12.20 `photos_for` в витрине
- **Файлы:** `services/catalog/photo.py`, `tests/test_photo.py`.
- **Делаем:** `photos_for(items, selection) -> tuple[str, ...]` — те же правила, что у `photo_for` (нет модели или несколько цветов без выбора → `()`), но все фото первой подходящей позиции. `photo_for` = первое из `photos_for` или None.
- **Проверка:** старые тесты зелёные; новый: позиция с 3 фото → кортеж из 3.

#### 12.21 Карточка и презентер альбома
- **Файлы:** `services/catalog/card.py`, `tests/test_card.py`.
- **Делаем:**
  - `ProductCard.photo_file_ids` (из выбранных позиций), `photo_file_id` — первое.
  - `CardPresenter.show(callback, text, markup, photo=None, *, photos=(), album=()) -> tuple[int, ...]`: `album` — id сообщений прошлого альбома, всегда удаляются (`bot.delete_messages`, ошибки глотаются). 0–1 фото — прежняя логика. 2+ — удалить текущее сообщение, `send_media_group`, затем `answer(text, reply_markup=markup)`; вернуть id нового альбома (иначе `()`). Тот же альбом, что уже стоит (те же `photos` и прошлый альбом жив) — только `edit_text` текстового сообщения, без пересылки.
- **Проверка:** тесты на фейковом боте: 1 фото — как раньше; 2 фото → один `send_media_group` + текст с кнопками, вернулись id альбома; переход с альбома на вопрос без фото → альбом удалён, текст на месте; тот же альбом → только правка текста.

#### 12.22 Альбом в хендлерах витрины
- **Файлы:** `handlers/catalog.py`.
- **Делаем:**
  - `_show` / `_show_card` / `_show_next` передают `photos_for(...)` и id прошлого альбома из FSM (ключ `album`), новые id пишут обратно. `state.set_data(selection.to_state())` сохраняет `album` (merge), чтобы «Назад» и следующий шаг удаляли старый альбом.
  - Первый экран (`Message`): 2+ фото → `send_media_group` + текст с кнопками.
  - `open_section`, `checkout`/`confirm_order` и выход из витрины удаляют альбом из `album`.
  - `_notify_staff` шлёт `card.photo_file_ids` (`StaffNotifier` уже умеет альбом).
- **Проверка:** модель с 3 фото → альбом + карточка с кнопками под ним; «Назад» → альбом удалён, вопрос на месте; смена цвета на цвет с 1 фото → одно сообщение с фото; модель с 1 фото — как раньше; оформление → у админов альбом и текст заявки; в чате нет «висящих» альбомов.

---

### Блок З. Приёмка

#### 12.23 Приёмка фазы 12 (без правок кода)
- админ: меню «Сервис | Добавить б/у» / «Заявки»; список «#0012 · Клюшки · Bauer · … · 2 ч», б/у «Б/у · Полевая · Левый»; «Списать по номеру» для б/у, заявки каталога и партии, «Отмена», двойной тап;
- владелец: в кабинете нет «Фото моделей»; обнуление категории с бронями и без; альбом для модели и цвета, «Готово», «Очистить все фото»; админ по ID показан с именем и @ником;
- покупатель: позиция с 1 фото и с альбомом, «Назад» и смена цвета без мусора в чате;
- база: `model_photos` перенесена один раз, старые колонки на месте, бэкап в `data/backup/`.

Найденное — в «Хвосты».

---

## Зависимости шагов

- 12.1, 12.2, 12.3, 12.4 независимы.
- 12.5 → 12.6 → 12.7.
- 12.8 → 12.9, 12.10, 12.11. 12.10 → 12.17 → 12.18.
- 12.8 → 12.12 → 12.13 → 12.14 → 12.15 → 12.16.
- 12.8 → 12.19 → 12.20 → 12.21 → 12.22.
- 12.23 — последним.

## Хвосты

- Номер партии (`batches.id`) может совпасть с номером заявки: списание отдаёт приоритет заявке. Если путает — отдельный префикс для партий.
- Обнуление категории — до следующего импорта: импорт снова запишет остаток из таблицы.
- Админы, добавленные по ID до 12.3, остаются «12345 · 12345» — обновить вручную (удалить и добавить снова) или сделать обновление имени при открытии списка.
- `models.photo_file_id` и `model_color_photos` — зеркало первого фото; удалить после фазы, когда откат не понадобится.
- FSM в `MemoryStorage`: id альбома витрины теряются при перезапуске — старый альбом останется в чате.
