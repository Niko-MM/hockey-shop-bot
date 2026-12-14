"""Заглушка бота и остаток витрины для прямого вызова хендлеров."""

from collections.abc import Callable
from datetime import datetime, timezone
from decimal import Decimal

from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    DeleteMessages,
    EditMessageCaption,
    EditMessageMedia,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMediaGroup,
    SendMessage,
    SendPhoto,
)
from aiogram.types import CallbackQuery, Chat, Message, PhotoSize, User
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ModelPhoto,
    ProductModel,
    ShopBatch,
    ShopCity,
    Variant,
    VariantValue,
)


def _size(file_id: str) -> PhotoSize:
    return PhotoSize(file_id=file_id, file_unique_id="u", width=1, height=1)


class RecordingBot(Bot):
    """Бот без сети: запоминает вызовы и отвечает заглушками.

    Первое отправленное сообщение получает message_id 1000.
    """

    def __init__(self) -> None:
        super().__init__("42:TEST")
        self.calls: list = []
        self.failures: list[tuple[type, Callable[[object], bool], Exception]] = []
        self._message_id = 1000

    async def __call__(self, method, request_timeout=None):
        """Кладёт метод в calls. Подходящее правило поднимает исключение и не снимается."""
        self.calls.append(method)
        for kind, predicate, exc in self.failures:
            if isinstance(method, kind) and predicate(method):
                raise exc
        return self._reply(method)

    def of(self, kind) -> list:
        """Вызовы этого типа метода."""
        return [call for call in self.calls if isinstance(call, kind)]

    def alerts(self) -> list[str]:
        """Тексты AnswerCallbackQuery с show_alert."""
        return [
            call.text
            for call in self.of(AnswerCallbackQuery)
            if call.show_alert and isinstance(call.text, str)
        ]

    def fail(self, kind, exc: Exception, when: Callable[[object], bool] = lambda m: True) -> None:
        """Правило: тип метода и предикат. После срабатывания остаётся."""
        self.failures.append((kind, when, exc))

    def _next_message_id(self) -> int:
        current = self._message_id
        self._message_id += 1
        return current

    def _message(self, message_id: int | None = None, **kwargs) -> Message:
        return Message(
            message_id=self._next_message_id() if message_id is None else message_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=7, type="private"),
            **kwargs,
        ).as_(self)

    def _reply(self, method):
        if isinstance(method, SendMessage):
            return self._message(text=method.text, reply_markup=method.reply_markup)
        if isinstance(method, SendPhoto):
            return self._message(
                photo=[_size(f"sent:{method.photo}")],
                caption=method.caption,
                reply_markup=method.reply_markup,
            )
        if isinstance(method, SendMediaGroup):
            return [
                self._message(
                    photo=[_size(item.media if isinstance(item.media, str) else str(item.media))],
                    caption=getattr(item, "caption", None),
                )
                for item in method.media
            ]
        if isinstance(method, EditMessageText):
            return self._message(
                message_id=method.message_id,
                text=method.text,
                reply_markup=method.reply_markup,
            )
        if isinstance(method, EditMessageCaption):
            return self._message(
                message_id=method.message_id,
                photo=[_size("photo")],
                caption=method.caption,
                reply_markup=method.reply_markup,
            )
        if isinstance(method, EditMessageMedia):
            media = method.media.media
            return self._message(
                message_id=method.message_id,
                photo=[_size(media if isinstance(media, str) else str(media))],
                caption=getattr(method.media, "caption", None),
                reply_markup=method.reply_markup,
            )
        if isinstance(
            method,
            (EditMessageReplyMarkup, DeleteMessage, DeleteMessages, AnswerCallbackQuery),
        ):
            return True
        raise AssertionError(f"Неожиданный вызов {type(method).__name__}")


def buyer(user_id: int = 7) -> User:
    """Покупатель в личном чате."""
    return User(id=user_id, is_bot=False, first_name="Покупатель", username="buyer")


def text_message(bot: Bot, text: str, *, message_id: int = 1) -> Message:
    """Текстовое сообщение покупателя, привязанное к боту."""
    return Message(
        message_id=message_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=7, type="private"),
        from_user=buyer(),
        text=text,
    ).as_(bot)


def photo_message(bot: Bot, file_id: str, caption: str, *, message_id: int = 1) -> Message:
    """Фото покупателя с подписью, привязанное к боту."""
    return Message(
        message_id=message_id,
        date=datetime.now(timezone.utc),
        chat=Chat(id=7, type="private"),
        from_user=buyer(),
        caption=caption,
        photo=[_size(file_id)],
    ).as_(bot)


def callback(bot: Bot, message: Message, data: str) -> CallbackQuery:
    """Нажатие кнопки на уже отправленном сообщении."""
    return CallbackQuery(
        id="1",
        chat_instance="ci",
        from_user=buyer(),
        message=message,
        data=data,
    ).as_(bot)


def fsm() -> FSMContext:
    """Пустой контекст покупателя: бот 42, чат 7, пользователь 7."""
    return FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=42, chat_id=7, user_id=7),
    )


async def _city(session: AsyncSession) -> ShopCity:
    row = await session.scalar(select(ShopCity).where(ShopCity.name == "Казань"))
    if row is None:
        row = ShopCity(name="Казань")
        session.add(row)
        await session.flush()
    return row


async def _brand(session: AsyncSession, name: str) -> Brand:
    row = await session.scalar(select(Brand).where(Brand.name == name))
    if row is None:
        row = Brand(name=name)
        session.add(row)
        await session.flush()
    return row


async def _model(session: AsyncSession, category_id: int, brand_id: int, name: str) -> ProductModel:
    row = await session.scalar(
        select(ProductModel).where(
            ProductModel.category_id == category_id,
            ProductModel.brand_id == brand_id,
            ProductModel.name == name,
        )
    )
    if row is None:
        row = ProductModel(category_id=category_id, brand_id=brand_id, name=name)
        session.add(row)
        await session.flush()
    return row


async def _attribute(session: AsyncSession, category_id: int, name: str) -> CategoryAttribute:
    row = await session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category_id,
            CategoryAttribute.name == name,
        )
    )
    if row is not None:
        return row
    last = await session.scalar(
        select(func.max(CategoryAttribute.position)).where(
            CategoryAttribute.category_id == category_id
        )
    )
    row = CategoryAttribute(
        category_id=category_id,
        name=name,
        position=0 if last is None else int(last) + 1,
    )
    session.add(row)
    await session.flush()
    return row


async def _value(session: AsyncSession, attribute_id: int, raw: str) -> AttributeValue:
    row = await session.scalar(
        select(AttributeValue).where(
            AttributeValue.attribute_id == attribute_id,
            AttributeValue.value == raw,
        )
    )
    if row is None:
        row = AttributeValue(attribute_id=attribute_id, value=raw)
        session.add(row)
        await session.flush()
    return row


async def stock(
    session: AsyncSession,
    category: str,
    brand: str,
    model: str,
    fields: dict[str, str],
    qty: int,
    price: int,
    *,
    photos: tuple[str, ...] = (),
    color_photos: tuple[str, ...] = (),
) -> dict:
    """Партия в «Казани». Повторный вызов находит город, фирму, модель и значения.

    Общие фото пишутся один раз. Цветные — на значение «Цвет».
    Поля вешаются на вариант: без variant_values остаток их не увидит.
    """
    category_row = await session.scalar(select(Category).where(Category.name == category))
    assert category_row is not None
    city = await _city(session)
    brand_row = await _brand(session, brand)
    model_row = await _model(session, category_row.id, brand_row.id, model)
    values: dict[str, tuple[int, int]] = {}
    for name, raw in fields.items():
        attribute = await _attribute(session, category_row.id, name)
        value = await _value(session, attribute.id, raw)
        values[name] = (attribute.id, value.id)
    pairs = sorted(values.values())
    signature = "|".join(f"{attr_id}:{value_id}" for attr_id, value_id in pairs)
    variant = await session.scalar(
        select(Variant).where(Variant.model_id == model_row.id, Variant.signature == signature)
    )
    if variant is None:
        variant = Variant(model_id=model_row.id, signature=signature)
        session.add(variant)
        await session.flush()
        session.add_all(
            VariantValue(variant_id=variant.id, attribute_id=attr_id, value_id=value_id)
            for attr_id, value_id in pairs
        )
    batch = ShopBatch(
        variant_id=variant.id,
        city_id=city.id,
        sell_price=Decimal(price),
        quantity_in=qty,
        remaining_quantity=qty,
    )
    session.add(batch)
    has_general = await session.scalar(
        select(ModelPhoto.id).where(
            ModelPhoto.model_id == model_row.id,
            ModelPhoto.value_id.is_(None),
        )
    )
    if photos and has_general is None:
        session.add_all(
            ModelPhoto(model_id=model_row.id, value_id=None, file_id=file_id, position=position)
            for position, file_id in enumerate(photos)
        )
    color = values.get("Цвет")
    if color_photos and color is not None:
        _attr_id, color_id = color
        session.add_all(
            ModelPhoto(
                model_id=model_row.id,
                value_id=color_id,
                file_id=file_id,
                position=position,
            )
            for position, file_id in enumerate(color_photos)
        )
    await session.flush()
    return {"model_id": model_row.id, "batch_id": batch.id, "values": values}
