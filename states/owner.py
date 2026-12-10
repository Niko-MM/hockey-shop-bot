from aiogram.fsm.state import State, StatesGroup


class AddAdmin(StatesGroup):
    """Ожидание ID или пересланного сообщения нового админа."""

    waiting = State()


class SheetImport(StatesGroup):
    """Выбор листа, превью, подтверждение."""

    sheet = State()
    preview = State()
    confirm = State()


class AttachPhoto(StatesGroup):
    """Ожидание фото для выбранной модели."""

    photo = State()
