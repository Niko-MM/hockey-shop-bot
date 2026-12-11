from aiogram.fsm.state import State, StatesGroup


class AddAdmin(StatesGroup):
    """Ожидание ID или пересланного сообщения нового админа."""

    waiting = State()


class SheetImport(StatesGroup):
    """Подтверждение импорта."""

    confirm = State()


class AttachPhoto(StatesGroup):
    """Ожидание фото. В данных: model_id, value_id (0 — общее фото), group_id (последний media_group_id, на который уже ответили)."""

    photo = State()
