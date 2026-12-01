from aiogram.fsm.state import State, StatesGroup


class UsedWriteoff(StatesGroup):
    number = State()


class UsedStickForm(StatesGroup):
    kind = State()
    grip = State()
    description = State()
    photos = State()
    preview = State()
