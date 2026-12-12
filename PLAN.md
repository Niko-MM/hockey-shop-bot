# Фаза 13. Аудит перед продом, два режима импорта, откат поступлений, свободное удаление категорий

Ветка `v2`. Базовая точка: `7a4db27`, `.venv/bin/pytest -q` → 238 passed.

## Правила выполнения шагов

- Один шаг — строго 1–2 файла (тест — отдельный файл). Чужие файлы не трогать; найденное по ходу — в «Хвосты» с номером шага.
- После каждого шага: `.venv/bin/python -c "import bot"` и `.venv/bin/pytest -q`.
- **Никаких `git commit` / `git push` внутри Cursor.** Коммитит владелец вручную.
- Репозитории и сервисы сессию не коммитят (коммит — middleware или хендлер).
- **Правило уведомлений:** любой вызов Telegram (`NoticeUpdater.close`, `send_*`, `edit_*`) после записи в БД — только после `await session.commit()`. Иначе SQLite держит блокировку записи на время сетевого запроса.
- Миграции — только в `db/shop_engine.py::_migrate_shop_schema`, идемпотентно; перед миграцией — бэкап `data/shop.db`, прогон на копии в `/tmp`, `init_shop_db` дважды.
- Колбэки: кабинет — `OwnerCB(action, item_id, extra)`, сервис/админка — `ShopCB(action, item_id)`. Новые action — короткие, без пересечений.

---

## Результаты аудита

Severity: **P0** — потеря/искажение остатков или денег, падение в проде; **P1** — гонки и неверное поведение под нагрузкой; **P2** — UX, утечки памяти, косметика.

### Импорт из Google Sheets

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 1 | P0 | `services/sheet_import.py:105-108`, `:160`, `:322-323` | Лист только с шапкой: `rows=[]`, `seen` пуст, фильтр `notin_(seen)` не применяется — `_zero_missing` **обнуляет весь раздел** (кроме броней). То же, если все строки листа с ошибками и модель по ним не определить (пустая «фирма»). Защищён только совсем пустой файл (`utils/sheet.py:168-170`). |
| 2 | P0 | `handlers/owner.py:698-729` | Двойной тап «Применить»: состояние читается в `:704`, а `state.clear()` — только в `:729`, после `await importer.apply(...)`. Оба апдейта проходят `SheetImport.confirm`, импорт применяется дважды (две записи истории). Для будущего режима «Поступление» это **удвоение склада**. |
| 3 | P1 | `handlers/owner.py:692-693` | CSV превью лежит в FSM без срока годности: «Применить» на превью недельной давности применит устаревший лист. Весь CSV держится в `MemoryStorage`, пока владелец не нажмёт кнопку. |
| 4 | P1 | `repositories/catalog_writer.py:266-272`, `services/sheet_import.py:354-359` | Код рассчитан на одну партию на (вариант, город): `scalar(select(ShopBatch)…)` без `order_by` берёт произвольную первую. Режим «Поступление» с новой ценой создаёт вторую партию варианта; после этого «Синхронизация» перепишет случайную партию, а вторую не обнулит (вариант есть в `seen`, `_zero_missing` её пропустит). |
| 5 | P2 | `services/sheet_import.py:70-74` | Превью через `begin_nested()` на pysqlite: SAVEPOINT открывает транзакцию, RESERVED-блокировка держится до коммита middleware, в том числе во время `_show_text` в Telegram. В тестах работает, но лучше явный откат/коммит до ответа. |
| 6 | P2 | `services/sheet_import.py` (нет кода) | В превью нет предупреждения о новых категориях и опечатках: `ensure_category` молча создаёт «Шлем» рядом с «Шлемы». |

### История и откат импортов

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 7 | P0 | `services/import_history.py:92-112` | Откат **абсолютный**: остаток ставится в `old_qty`. Пример: импорт 3→5, продали 2 (остаток 3), откат → 3, хотя правильно 1. Фантомные штуки → перепродажа. Откат старого импорта после нового (`imp_pick` у любого из 5) тоже затирает свежие данные. В снимке нет `new_qty`/`new_price`, дельту сейчас не посчитать. |
| 8 | P1 | `services/import_history.py:81-83`, `:114` | Двойной тап «Да, отменить»: `reverted_at` проверяется чтением, а не условным UPDATE. pysqlite выполняет SELECT в autocommit, второй апдейт видит `reverted_at IS NULL` и откатывает повторно. При дельта-откате это даст двойное вычитание. |
| 9 | P2 | `services/import_history.py:92-100` | Созданная импортом партия при откате не удаляется, а только обнуляется — тестовые заливки засоряют базу. |
| 10 | P2 | `handlers/owner.py:208`, `:222` | В списке и карточке истории «Применил: <id>», хотя импорт доступен только владельцу (требование 3 — убрать). |
| 11 | P2 | `services/import_history.py:15` | Хранится всего 5 записей; с двумя режимами история быстро вытесняется (см. развилки). |

### Списание («Сервис»), заявки, б/у

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 12 | P0 | `handlers/service.py:144-160`, `keyboards/service.py:22` | `confirm_writeoff` игнорирует вид цели из кнопки (`wo_used`/`wo_order`/`wo_batch`) и заново зовёт `find(item_id)` с приоритетом б/у → заявка → партия. Карточка показала «Партия #0012», за это время появилась заявка #0012 — спишется (продастся) **заявка**. |
| 13 | P1 | `repositories/writeoff.py:89-101` | id партий и номера заказов — разные счётчики. Партия N не находится в «Сервисе», пока жива заявка или б/у с номером N. |
| 14 | P1 | `handlers/service.py:160-168`, `handlers/orders.py:402-414`, `handlers/used.py:740-753` (+`:779`, `:795`), `handlers/used.py:984-998` | `NoticeUpdater.close(...)` **до коммита**: блокировка записи SQLite держится на время N сетевых правок, параллельная бронь получит `database is locked` (таймаут по умолчанию 5 с). Если Telegram упадёт не BadRequest/Forbidden (RetryAfter, NetworkError), закрытие заявки откатится, а часть карточек уже с пометкой. |
| 15 | P1 | `db/shop_engine.py:21-26` | Нет `PRAGMA busy_timeout` и WAL (`journal_mode=delete`): чтение и запись блокируют друг друга, `database is locked` под нагрузкой не перехватывается. |
| 16 | P2 | `handlers/orders.py:96` | Карточка заявки показывает `reservation.quantity` первой брони, а сумму — по всему заказу (`view.amount`): для заказа из нескольких партий количество неверное. |
| 17 | P2 | `handlers/orders.py:72`, `:76` | «Отзывов: N» берётся из `list_pending(limit=50)` — больше 50 не показать. |

### Витрина и брони

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 18 | P1 | `handlers/catalog.py:462-468` | `stage="reserving"` выставляется до работы с БД. При любом исключении (например, `database is locked`) стадия навсегда «Заявка уже оформляется», пока покупатель заново не откроет раздел. |
| 19 | P1 | `handlers/catalog.py:185-195`, `services/catalog/card.py:122-126`, `:232` | Битый `file_id` в альбоме/фото: `send_media_group`/`answer_photo` не обёрнуты, `TelegramBadRequest` пробрасывается (`catalog.py:226-228` ловит только «not modified») — раздел у покупателя не открывается. |
| 20 | P1 | `handlers/used.py:205`, `:350-357`, `:487-502`, `:561-568`, `:884`, `handlers/service.py:135-140` | То же для б/у: колода, карточка заявки, журнал, карточка списания. `used.py:649` вызывается уже после коммита брони — покупатель получит ошибку при записанной брони. |
| 21 | P2 | `services/catalog/reservation.py:71-88` | От перепродажи защищает пост-проверка `_overdrawn` (корректно), но под конкуренцией без busy_timeout/WAL вторая бронь падает исключением вместо «Столько сейчас нельзя» (связано с #15, #18). |
| 22 | P2 | `keyboards/catalog.py:18-27` | Нет ограничения в 100 кнопок (лимит Telegram): >100 моделей у категории аксессуаров уронят шаг «reply markup is too long». |

### Права доступа и фильтры роутеров

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 23 | P1 | `handlers/owner.py:595` (`AddAdmin.waiting`), `:1161` (`photo_required`) | Обработчики без текстовых фильтров. Owner-роутер подключён раньше `orders`/`service`/`used` (`bot.py:34-46`), поэтому в этих состояниях «Заявки», «Сервис», «Добавить б/у» проглатываются («Нужен числовой ID», «Пришли снимки»). |
| 24 | P2 | `utils/access.py:36-53`, `bot.py:34-46` | На каждый апдейт `RoleResolver` ходит в БД несколько раз (owner, orders, service, reviews…). Не баг — лишняя нагрузка. |

### Отзывы

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 25 | P1 | `repositories/reviews.py:110-118` | `moderate` — read-modify-write. Два модератора одновременно: оба читают pending, оба пишут, последний побеждает (approved → rejected), на карточках два штампа. Нужен условный `UPDATE … WHERE status='pending'`. |
| 26 | P1 | `handlers/reviews.py:1068-1091` | Двойной тап «Отправить»: оба проходят `has_pending` до коммита — два pending-отзыва. |

### Утечки состояния (память процесса)

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 27 | P2 | `handlers/orders.py:39` | `_REVIEW_ALBUMS` чистится только по «« Заявки»; брошенная карточка живёт до рестарта. |
| 28 | P2 | `handlers/reviews.py:158` | `_NOTICES` никогда не очищается (`moderation_notices` только читает). |
| 29 | P2 | `services/catalog/card.py:89` | `CardPresenter._album_photos` — запись на каждый чат покупателя навсегда. |
| 30 | P2 | `handlers/reviews.py:156`, `handlers/owner.py:80` | Глобальные `asyncio.Lock` сериализуют альбомы **всех** пользователей (не баг, узкое место). |

### Категории

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 31 | P1 | `repositories/catalog_admin.py:49-55`, `:181-182`, `:274-275`, `keyboards/owner.py:230` | Системные категории («Клюшки», «Вратарские клюшки», «Аксессуары») удалить нельзя (требование 4 — снять запрет). |
| 32 | P1 | `db/shop_seed.py:33-36` | `seed_shop_categories` при **каждом старте** пересоздаёт отсутствующие системные категории: удалённая «Клюшки» воскреснет после рестарта. |
| 33 | P1 | `repositories/catalog_admin.py:183`, `:517-527` | Удаление запрещено при **любой** брони (в т.ч. sold/cancelled). Партии с историей физически удалить нельзя: `reservations.batch_id` ссылается на них, `foreign_keys=ON`. «Запрещать только при waiting» выполнимо лишь через архивирование (мягкое удаление). |
| 34 | P2 | `db/shop_engine.py:36-62` | Бэкап перед миграцией привязан к одной таблице `import_history` — новая колонка пройдёт без бэкапа; `shutil.copy2` неверно копирует базу в WAL-режиме. |

### Номера заказов (требование 5)

| # | Sev | Где | Проблема |
|---|-----|-----|----------|
| 35 | OK | `services/order_code.py:10-12` | `f"#{n:04d}"` даёт `#0001…#9999`, затем `#10000` без обрезки. |
| 36 | OK | `db/shop_models.py:313-327` | `order_numbers` — `INTEGER PRIMARY KEY AUTOINCREMENT`: монотонный счётчик без потолка и без повторов после удаления. |
| 37 | OK | `repositories/writeoff.py:38-46` | `parse_number` — `isdigit()` без ограничения длины. Регулярок `\d{4}` в проекте **нет** (проверено поиском по `*.py`). |
| 38 | P2 | `tests/test_order_code.py`, `tests/test_writeoff.py` | Нет регрессионных тестов: переход 9999 → 10000 через `sqlite_sequence`, `parse_number("#10000")`, поиск в «Сервисе» по пятизначному номеру. |

---

## Пошаговый план

Порядок: **А** (критические баги) → **Б** (номера) → **К** (категории, нужны импорту) → **И** (история) → **В** (два режима импорта) → **Е** (хвосты).

### Блок А. Критические баги

#### А1. SQLite: busy_timeout и WAL
```text
Файлы (только они): db/shop_engine.py, tests/test_shop_engine.py
Задача:
1) В db/shop_engine.py::_enable_sqlite_fk после foreign_keys=ON выполнить
   "PRAGMA busy_timeout=10000" и "PRAGMA journal_mode=WAL".
2) _backup_shop_db: копировать не shutil.copy2, а через sqlite3 backup API
   (src=sqlite3.connect(SHOP_DB_PATH); dst=sqlite3.connect(target); src.backup(dst); закрыть оба),
   чтобы в копию попали данные из -wal.
Тест в tests/test_shop_engine.py: свой async engine на файле в tmp_path, повесить на него
_enable_sqlite_fk через event.listen → PRAGMA journal_mode == "wal", PRAGMA busy_timeout == 10000.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q.
Не делать git commit.
```

#### А2. Пустой лист не обнуляет раздел
```text
Файлы: services/sheet_import.py, tests/test_sheet_import.py
Задача в SheetImporter._snapshot:
- если после iter_sheet_rows rows == [] → вернуть ImportPreview(0, 0, 0,
  [RowError(1, "лист пустой: только заголовок — раздел не трогаю")], []) БЕЗ _zero_missing;
- если seen пуст (ни одна строка не записалась), а errors не пуст → _zero_missing НЕ вызывать,
  добавить RowError(0, "ни одна строка не прочиталась — обнуление пропущено").
Тесты: CSV только с шапкой → zeroed_count == 0, остатки не изменились, есть ошибка;
все строки с пустой «фирма» → zeroed_count == 0; нормальный лист → прежнее поведение.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### А3. Применение импорта: двойной тап и устаревшее превью
```text
Файл: handlers/owner.py
Задача:
1) preview_sheet: в state.update_data добавить previewed_at=time.time().
2) apply_sheet: сразу после data = await state.get_data() вызвать await state.clear()
   (до любых await с I/O), дальше работать с локальной data.
   Если time.time() - data.get("previewed_at", 0) > 900 → alert "Превью устарело, открой лист заново"
   и экран import_sections_keyboard().
3) После importer.apply(...) — await session.commit() ДО _show_text.
4) revert_import_history: после успешного revert_import — await session.commit() до _show_text.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### А4. Откат импорта: атомарный захват записи
```text
Файлы: services/import_history.py, tests/test_import_history.py
Задача в revert_import: перед любыми изменениями партий выполнить
  update(ImportHistory).where(ImportHistory.id == history_id, ImportHistory.reverted_at.is_(None))
  .values(reverted_at=now).execution_options(synchronize_session=False);
  rowcount != 1 → ValueError(_NOT_REVERTABLE).
Затем прочитать запись (get_by_id) и снимок. Финальное присваивание history.reverted_at убрать.
Тест: две сессии на одном файловом движке (tmp_path); первая откатила и закоммитила,
вторая revert того же id → ValueError; остатки откатились один раз.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### А5. Списание: точный поиск по виду цели
```text
Файлы: repositories/writeoff.py, tests/test_writeoff.py
Задача: добавить WriteoffRepository.find_exact(kind: str, key: int) -> WriteoffTarget | None:
"used" → _find_used, "order" → _find_order, "batch" → _find_batch, иное → None. find() не менять.
Тесты: есть waiting-заявка #N и партия id=N → find_exact("batch", N) отдаёт партию,
find_exact("order", N) — заявку; неизвестный kind → None.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### А6. Списание: хендлер подтверждения
```text
Файл: handlers/service.py
Задача в confirm_writeoff:
- kind = callback_data.action.removeprefix("wo_"); target = await repo.find_exact(kind, callback_data.item_id);
- при result.done → await session.commit() ДО NoticeUpdater.close и _mark_written_off.
enter_writeoff_number: answer_photo обернуть try/except TelegramBadRequest → message.answer(text, reply_markup=markup).
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### А7. Заявки: коммит до правки карточек, верное количество
```text
Файл: handlers/orders.py
Задача:
1) close_reservation: после успешного OrdersRepository.close_reservation → await session.commit()
   до NoticeUpdater.close.
2) _card_text: «Количество» брать из view.quantity, если view не None.
3) _orders_screen: число отзывов в заголовке — ReviewRepository(session).count_pending(),
   список — list_pending(limit=_ORDERS_LIMIT).
4) _remember_review_album: если len(_REVIEW_ALBUMS) > 200 — удалить самый старый ключ (next(iter(...))).
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### А8. Б/у: коммит до уведомлений и битые file_id
```text
Файл: handlers/used.py
Задача:
1) _apply_used_close: убрать NoticeUpdater.close, возвращать UsedClose | None (None — уже закрыто).
   close_used / close_order: при успехе await session.commit(), затем NoticeUpdater.close(...).
2) undo_sale: собрать notices, await session.commit(), затем NoticeUpdater.close.
3) Обернуть в try/except TelegramBadRequest с фолбэком на текст:
   preview_used (answer_photo), _publish_deck (send_photo/send_media_group),
   _send_client_card (answer_photo/answer_media_group), _send_order (send_media_group/send_photo),
   _send_journal_card (answer_photo).
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### А9. Витрина: стадия брони и битые file_id
```text
Файл: handlers/catalog.py
Задача:
1) confirm_order: код после state.update_data(stage="reserving") до первого session.commit()
   обернуть в try/except Exception: await state.update_data(stage="confirm"); raise.
2) _start_message: send_media_group и answer_photo в try/except TelegramBadRequest →
   message.answer(text, reply_markup=markup), album не писать.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### А10. CardPresenter: битый альбом и утечка кэша
```text
Файлы: services/catalog/card.py, tests/test_card.py
Задача в CardPresenter.show:
- ветка len(file_ids) >= 2: send_media_group в try/except TelegramBadRequest →
  await _show_single(message, text, markup, None); return ();
- _replace: answer_photo в try/except TelegramBadRequest → message.answer(text, reply_markup=markup);
- перед записью в _album_photos: если len > 1000 — удалить самый старый ключ.
Тест: фейковый bot, send_media_group бросает TelegramBadRequest → ушёл текст, вернулось ().
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### А11. Кабинет: состояния не глотают кнопки меню
```text
Файл: handlers/owner.py
Задача: импортировать BTN_ORDERS, BTN_SERVICE, BTN_ADD_USED из keyboards.menu;
_MENU = frozenset({BTN_CABINET, BTN_ORDERS, BTN_SERVICE, BTN_ADD_USED}).
- save_new_admin: @router.message(AddAdmin.waiting, ~F.text.in_(_MENU)).
- photo_required: @router.message(AttachPhoto.photo, ~F.text.in_(_MENU)).
Такие апдейты уйдут дальше по роутерам (orders/service/used).
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### А12. Модерация отзыва — условный UPDATE
```text
Файлы: repositories/reviews.py, tests/test_reviews_repo.py
Задача в ReviewRepository.moderate:
  res = await session.execute(update(Review).where(Review.id == review_id, Review.status == "pending")
        .values(status=status, moderated_at=now, moderated_by=moderator_id)
        .execution_options(synchronize_session=False));
  rowcount != 1 → None; иначе вернуть свежий отзыв (select ... .execution_options(populate_existing=True)
  с selectinload(Review.photos)).
Тест: второй moderate того же id другим статусом → None, статус остался первым.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### А13. Отзыв: двойная отправка и очистка _NOTICES
```text
Файл: handlers/reviews.py
Задача:
1) send_review: сразу после проверки user/payload вызвать await state.set_state(None)
   (данные не трогать) ДО has_pending; при выходе по _PENDING вернуть
   await state.set_state(ReviewForm.confirm).
2) moderate_review: после NoticeUpdater.close(...) → _NOTICES.pop(review_id, None).
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q (test_reviews_flow должен пройти).
Не делать git commit.
```

### Блок Б. Номера заказов 0001..9999 → 10000+

#### Б1. Регрессионные тесты счётчика
```text
Файлы: tests/test_order_code.py, tests/test_writeoff.py
Задача (код не менять, если тесты зелёные):
- test_order_code: order_code(1)=="#0001", (9999)=="#9999", (10000)=="#10000", (10001)=="#10001".
- один allocate (чтобы строка в sqlite_sequence появилась), затем
  "UPDATE sqlite_sequence SET seq=9999 WHERE name='order_numbers'" → allocate == 10000, следующий 10001.
- test_writeoff: parse_number("#10000")==10000, "10000"==10000, "#010000"==10000;
  бронь waiting с order_no=10000 → find(10000).kind == "order".
Если что-то красное — чинить отдельным шагом только services/order_code.py или repositories/writeoff.py.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

### Блок К. Свободное удаление категорий

#### К1. Сид не воскрешает удалённые категории
```text
Файлы: db/shop_seed.py, tests/test_seed.py
Задача: seed_shop_categories создаёт категории ТОЛЬКО если таблица categories пуста (total == 0);
иначе ничего не делает (атрибуты существующих не трогать). Обновить докстринг.
Тесты: test_missing_system_category_is_created заменить на test_deleted_system_category_is_not_restored
(удалили «Клюшки», повторный сид → её нет); пустая база → все 11 категорий, как раньше.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### К2. Колонка архива категории + миграция
```text
Файлы: db/shop_models.py, db/shop_engine.py
Задача:
1) Category.archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True).
2) _migrate_shop_schema: если "archived_at" нет в колонках categories →
   ALTER TABLE categories ADD COLUMN archived_at DATETIME.
3) _backup_shop_db: бэкап, если нет таблицы import_history ИЛИ нет колонки categories.archived_at
   (PRAGMA table_info(categories)).
Ручная проверка: копия data/shop.db в /tmp, init_shop_db дважды без ошибок.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### К3. Правила удаления в CatalogAdmin
```text
Файлы: repositories/catalog_admin.py, tests/test_catalog_admin.py
Задача:
- Убрать запрет по SYSTEM_CATEGORIES (класс CategoryProtectedError удалить; в тесте убрать его импорт и проверку).
- delete_category(category_id) -> str | None:
  есть waiting-брони → CategoryInUseError (текст "есть живые брони: N — закрой их");
  броней нет вообще → прежнее физическое удаление, вернуть "deleted";
  только sold/cancelled → архив: remaining_quantity=0 у партий категории, is_hidden=True,
  archived_at=now(UTC), вернуть "archived".
- categories(): фильтр Category.archived_at.is_(None). category_card для архивной → None.
- CategoryCard: can_delete = held_count == 0; delete_block = None или "есть живые брони: N";
  новое поле will_archive = reservation_count > 0.
Тесты: «Клюшки» без броней → deleted; с sold → archived и пропала из categories();
с waiting → CategoryInUseError; партии другой категории не тронуты.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### К4. Импорт возвращает архивную категорию
```text
Файлы: repositories/catalog_writer.py, tests/test_catalog_writer.py
Задача: ensure_category — если find_category нашла категорию с archived_at не None:
archived_at=None, is_hidden=False; раздел проверять как обычно. find_category архивные НЕ исключает
(иначе UNIQUE(name) упадёт при создании).
Тест: архивная «Шлемы» + строка импорта «Шлемы» → тот же id, archived_at None, is_hidden False.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### К5. UI удаления категорий
```text
Файлы: handlers/owner.py, keyboards/owner.py
Задача:
- keyboards/owner.py::category_card_keyboard: кнопка «Удалить» при card.can_delete (без is_system).
- handlers/owner.py: убрать импорт CategoryProtectedError; _CATEGORY_NOTE =
  "Удалить — без истории продаж стирает навсегда; с историей — архивирует (скрыта, остаток 0).
   Нельзя, пока есть живые брони."
  _delete_text: при card.will_archive добавить "Есть история продаж — категория уйдёт в архив."
  confirm_delete_category: alert "Удалил" / "В архиве" по результату delete_category.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

### Блок И. История импортов: дельта-откат, удаление тестовых партий, поступления

#### И1. Снимок v2 и дельта-откат синхронизации
```text
Файлы: services/import_history.py, tests/test_import_history.py
Задача:
- record_import(..., mode: str = "sync", added_batches: list[dict] | None = None): snapshot_json =
  {"version": 2, "mode": mode, "created_batch_ids": [...],
   "updated_batches": [{"batch_id","old_qty","old_price","new_qty","new_price"}],
   "added_batches": [{"batch_id","qty"}]}.
  _snapshot_parts/_load_snapshot принимают необязательные new_qty/new_price/added_batches;
  снимки v1 без них остаются валидными.
- revert, updated: если new_qty есть → target = max(held, current_remaining - (new_qty - old_qty), 0);
  иначе прежнее max(old_qty, held). Цену вернуть в old_price, только если текущая == new_price
  (или new_price нет).
- revert, created: если по партии НЕТ ни одной брони любого статуса → session.delete(batch);
  затем удалить VariantValue + Variant, если у варианта не осталось партий. Иначе remaining = held.
- Результат: {"restored_batches", "deleted_batches", "protected_reservations"}.
Тесты: импорт 3→5, продажа 2, откат → 1; созданная партия без броней удалена; с sold — осталась с held;
снимок v1 откатывается по-старому.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### И2. SheetImporter пишет new_qty/new_price
```text
Файлы: services/sheet_import.py, tests/test_import_history.py
Задача: _note_upsert кладёт в updated_batches new_qty=result.new_qty, new_price=result.new_price;
_note_zero — new_qty=0, new_price=old_price. record_import вызывать с mode="sync".
Интеграционный тест: apply листа → бронь закрыта sold → revert → остаток с учётом продажи.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### И3. Откат поступления
```text
Файлы: services/import_history.py, tests/test_import_history.py
Задача: record_supply(applied_by, sheet_name, summary, created_batch_ids, added_batches)
→ record_import(..., mode="supply", added_batches=...). В revert для added_batches:
  held = waiting-штуки партии; new_remaining = max(held, remaining - qty);
  quantity_in = max(quantity_in - qty, new_remaining, 1);
  shortfall += qty - (remaining - new_remaining).
created — как в И1. В результат добавить "shortfall".
Тесты: +4 к партии с 3 → откат → 3; +4, затем бронь waiting 6 → откат → 6, shortfall 1;
созданная поступлением партия без броней удалена.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

### Блок В. Два режима импорта

#### В1. Предупреждения превью: новые категории и опечатки
```text
Файлы: services/sheet_import.py, tests/test_sheet_import.py
Задача:
- ImportPreview: добавить в конец new_categories: list[str] = field(default_factory=list),
  typo_hints: list[tuple[str, str]] = field(default_factory=list).
- Модульная async-функция category_warnings(writer, names) -> tuple[list[str], list[tuple[str, str]]]:
  имя «новое», если writer.find_category(name) is None или у найденной archived_at не None;
  подсказка: difflib.get_close_matches(normalize_name(name), [normalize_name(c.name) активных категорий],
  n=1, cutoff=0.75) → (name, исходное имя найденной категории).
- В _snapshot собрать уникальные row.category ДО ensure_category и вызвать category_warnings.
Тесты: «Шлем» при существующих «Шлемы» → new == ["Шлем"], hints == [("Шлем", "Шлемы")];
известная категория → пусто.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### В2. Синхронизация при нескольких партиях варианта
```text
Файлы: repositories/catalog_writer.py, tests/test_catalog_writer.py
Задача:
- _batch: при нескольких партиях (variant, city) брать партию с sell_price == price, иначе самую новую
  (order_by(ShopBatch.id.desc())).
- upsert: после записи целевой партии остальные партии того же варианта в городе привести к
  remaining = min(remaining, waiting-штуки партии). Change дополнить полями
  batch_id: int = 0 и siblings: tuple[tuple[int, int, int, int], ...] = () — (batch_id, old_qty, new_qty, price).
Тесты: две партии (5×1000, 3×1200), лист 4×1200 → партия 1200 = 4, партия 1000 = 0;
с waiting 2 на партии 1000 → она = 2.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### В3. SheetImporter учитывает siblings
```text
Файлы: services/sheet_import.py, tests/test_sheet_import.py
Задача: _note_upsert брать batch_id из result.batch_id (вместо scalar по variant); siblings класть
в updated_batches (old_qty, new_qty, old_price=new_price=price) и в changes "<label>: N → M шт".
Тест: apply при двух партиях варианта → в истории обе; revert возвращает обе.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### В4. Поступление: запись партий
```text
Файлы: repositories/catalog_writer.py, tests/test_catalog_writer.py
Задача: CatalogWriter.add_supply(row: ImportRow) -> SupplyChange | RowError;
@dataclass(frozen=True) SupplyChange(batch_id, created, added_qty, old_qty, new_qty, price).
Бренд/модель/значения/вариант — как в upsert. Партия: (variant, city, sell_price == row.price),
самая новая; есть → quantity_in += qty, remaining += qty; нет → новая ShopBatch(quantity_in=qty, remaining=qty).
Другие партии не трогает, ничего не обнуляет.
Тесты: прибавление к партии той же цены; новая цена → вторая партия; новый товар → новая партия.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### В5. SupplyImporter
```text
Файлы: services/supply_import.py (новый), tests/test_supply_import.py (новый)
Задача: class SupplyImporter(schema, writer): preview(csv_text) (begin_nested + rollback + expire_all,
как SheetImporter.preview) и apply(csv_text, applied_by).
Разбор: iter_sheet_rows + schema.parse_row; _standard_color_conflicts, category_warnings, _SHEET_TITLES,
ImportPreview — импортировать из services.sheet_import.
Повторы (вариант, цена) внутри листа суммировать до записи.
Пустой лист / только шапка / ни одной валидной строки → ImportPreview с ошибкой, без записи и без истории.
ImportPreview: created_count = новых партий, updated_count = пополненных, zeroed_count = 0;
changes "<label>: +N шт (было A → стало B), P ₽".
apply → ImportHistoryService.record_supply(..., sheet_name=_SHEET_TITLES[section],
summary="📥 +N шт / новых партий M").
Тесты: превью не меняет БД; apply прибавляет; пустой лист — без изменений; revert через историю
возвращает исходное.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### В6. Клавиатуры импорта
```text
Файл: keyboards/owner.py
Задача:
- import_sections_keyboard(): «🔄 Синхронизация склада» → OwnerCB(action="imp_mode", item_id=0),
  «📥 Поступление из таблицы» → OwnerCB(action="imp_mode", item_id=1), «↩️ Отменить импорт», «« Кабинет».
- новая import_sheets_keyboard(mode: int): три листа OwnerCB(action="sheet", item_id=mode, extra=key)
  + «⬅️ Назад» (action="import").
- import_confirm_keyboard(): в одном ряду «❌ Отменить» (action="import") и «✅ Подтвердить» (action="apply").
- Обновить докстринг модуля (imp_mode; sheet item_id = режим 0/1).
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### В7. Хендлеры импорта: режимы и превью
```text
Файл: handlers/owner.py
Задача:
- @router.callback_query(OwnerCB.filter(F.action == "imp_mode")) → state.clear(), экран
  "🔄 Синхронизация склада: лист целиком, пропавшее обнулится" или
  "📥 Поступление: прибавлю к складу, ничего не обнулю" + import_sheets_keyboard(item_id).
- preview_sheet: mode = 1 if callback_data.item_id == 1 else 0; импортёр SupplyImporter или SheetImporter;
  в state: section, csv_text, mode, previewed_at.
- _import_report(title, preview, *, applied, mode): для supply строки «Новых партий / Пополнено»,
  без «Обнулится»; preview.new_categories → "🆕 Новые категории: a, b";
  typo_hints → "⚠️ Возможна опечатка: «Шлем» → «Шлемы»?".
  Заголовок: "Превью · 🔄 Синхронизация · Клюшки" / "Превью · 📥 Поступление · Клюшки".
- apply_sheet: импортёр по data["mode"].
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

#### В8. UI истории без «Применил»
```text
Файл: handlers/owner.py
Задача: _import_history_text и _import_revert_text — убрать строки "Применил: …".
_import_revert_text: если json.loads(row.snapshot_json).get("mode") == "supply" — строка
"Пришедшие штуки будут сняты; проданные и забронированные останутся."
_revert_done_text: "Удалено пустых партий: N" и "Не снято (уже продано/в брони): N", если > 0.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```

### Блок Е. Хвосты (P2, по желанию)

#### Е1. Лимит кнопок шага витрины
```text
Файл: keyboards/catalog.py
Задача: step_keyboard — не больше 98 вариантов (+ «Назад»); при обрезке logging.warning.
Проверка: .venv/bin/pytest -q. Не делать git commit.
```

#### Е2. Тема «Сообщение»: get_chat без падения
```text
Файл: handlers/shop.py
Задача: remember_direct_topic — bot.get_chat в try/except (TelegramBadRequest, TelegramForbiddenError): return.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.
```
#### Е3. Кнопка «Выйти» из карусели после рестарта бота
Файлы: handlers/reviews.py, handlers/used.py
Задача: убедиться, что нажатие Reply-кнопки `BTN_DECK_EXIT` («Выйти») в состоянии `StateFilter("*")` (когда память `MemoryStorage` сбросилась после перезапуска бота, а старая кнопка осталась на экране телефона) всегда возвращает главное меню покупателя.
Проверка: .venv/bin/python -c "import bot" и .venv/bin/pytest -q. Не делать git commit.

---

## Хвосты

_(заполняется по ходу шагов: «шаг N: что нашли, где»)_
