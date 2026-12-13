from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class ShopBase(DeclarativeBase):
    """Общая основа таблиц магазина. К демо-боту и bot.db не относится."""


class ReservationStatus(str, Enum):
    """Жизнь брони: ждёт оплату, продано, отмена."""

    WAITING = "waiting"
    SOLD = "sold"
    CANCELLED = "cancelled"


class ShopCity(ShopBase):
    """Точка продажи. Сейчас будет одна, вторая добавляется новой строкой."""

    __tablename__ = "cities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)

    batches: Mapped[list["ShopBatch"]] = relationship(back_populates="city")


class Brand(ShopBase):
    """Фирма: CCM, Bauer, True. Общая для всех категорий."""

    __tablename__ = "brands"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)

    models: Mapped[list["ProductModel"]] = relationship(back_populates="brand")


class Category(ShopBase):
    """Тип товара: клюшки, перчатки, шлемы. position задаёт порядок кнопок.

    section — раздел витрины: sticks, gear или accessories. is_hidden прячет категорию от покупателя.
    archived_at — когда категорию убрали в архив. Пустое значение значит, что она на витрине.
    """

    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    is_hidden: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("0"),
    )
    section: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="gear",
        server_default=text("'gear'"),
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    attributes: Mapped[list["CategoryAttribute"]] = relationship(
        back_populates="category",
        order_by="CategoryAttribute.position",
    )
    models: Mapped[list["ProductModel"]] = relationship(back_populates="category")


class CategoryAttribute(ShopBase):
    """Вопрос, который делит остаток внутри категории: флекс, размер, цвет."""

    __tablename__ = "category_attributes"
    __table_args__ = (UniqueConstraint("category_id", "name", name="uq_attribute_per_category"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    category: Mapped[Category] = relationship(back_populates="attributes")
    values: Mapped[list["AttributeValue"]] = relationship(back_populates="attribute")


class AttributeValue(ShopBase):
    """Конкретный ответ на вопрос категории: флекс 70, размер M. Владелец добавляет сам."""

    __tablename__ = "attribute_values"
    __table_args__ = (UniqueConstraint("attribute_id", "value", name="uq_value_per_attribute"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attribute_id: Mapped[int] = mapped_column(ForeignKey("category_attributes.id"), nullable=False)
    value: Mapped[str] = mapped_column(String(100), nullable=False)

    attribute: Mapped[CategoryAttribute] = relationship(back_populates="values")


class ProductModel(ShopBase):
    """Модель внутри фирмы и категории. photo_file_id — снимок, который прислал владелец."""

    __tablename__ = "models"
    __table_args__ = (
        UniqueConstraint("category_id", "brand_id", "name", name="uq_model_per_brand"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), nullable=False)
    brand_id: Mapped[int] = mapped_column(ForeignKey("brands.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    photo_file_id: Mapped[str | None] = mapped_column(String(512), nullable=True)

    category: Mapped[Category] = relationship(back_populates="models")
    brand: Mapped[Brand] = relationship(back_populates="models")
    variants: Mapped[list["Variant"]] = relationship(back_populates="model")


class ModelColorPhoto(ShopBase):
    """Фото одного цвета модели. Пара модель + значение уникальна."""

    __tablename__ = "model_color_photos"
    __table_args__ = (UniqueConstraint("model_id", "value_id", name="uq_model_color_photo"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"), nullable=False)
    value_id: Mapped[int] = mapped_column(ForeignKey("attribute_values.id"), nullable=False)
    file_id: Mapped[str] = mapped_column(String(512), nullable=False)


class ModelPhoto(ShopBase):
    """Снимок в альбоме модели. Пустой value_id — общее фото, иначе фото этого значения."""

    __tablename__ = "model_photos"
    __table_args__ = (
        Index("ix_model_photos_model_value_position", "model_id", "value_id", "position"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_id: Mapped[int] = mapped_column(
        ForeignKey("models.id", ondelete="CASCADE"),
        nullable=False,
    )
    value_id: Mapped[int | None] = mapped_column(
        ForeignKey("attribute_values.id"),
        nullable=True,
    )
    file_id: Mapped[str] = mapped_column(String(512), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class Variant(ShopBase):
    """Одна покупаемая комбинация: клюшка 70 / загиб 28 / красный. signature не даёт создать её дважды."""

    __tablename__ = "variants"
    __table_args__ = (UniqueConstraint("model_id", "signature", name="uq_variant_signature"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"), nullable=False)
    signature: Mapped[str] = mapped_column(String(400), nullable=False, default="")

    model: Mapped[ProductModel] = relationship(back_populates="variants")
    values: Mapped[list["VariantValue"]] = relationship(back_populates="variant")
    batches: Mapped[list["ShopBatch"]] = relationship(back_populates="variant")


class VariantValue(ShopBase):
    """Одно поле комбинации: у этой клюшки флекс именно 70."""

    __tablename__ = "variant_values"
    __table_args__ = (UniqueConstraint("variant_id", "attribute_id", name="uq_one_value_per_attribute"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variants.id"), nullable=False)
    attribute_id: Mapped[int] = mapped_column(ForeignKey("category_attributes.id"), nullable=False)
    value_id: Mapped[int] = mapped_column(ForeignKey("attribute_values.id"), nullable=False)

    variant: Mapped[Variant] = relationship(back_populates="values")
    attribute: Mapped[CategoryAttribute] = relationship()
    value: Mapped[AttributeValue] = relationship()


class ShopBatch(ShopBase):
    """Партия на точке: сколько пришло, сколько лежит, по какой цене продаём."""

    __tablename__ = "batches"
    __table_args__ = (
        CheckConstraint("quantity_in > 0", name="ck_shop_batch_quantity_in_positive"),
        CheckConstraint("remaining_quantity >= 0", name="ck_shop_batch_remaining_non_negative"),
        CheckConstraint(
            "remaining_quantity <= quantity_in",
            name="ck_shop_batch_remaining_not_above_in",
        ),
        CheckConstraint("sell_price >= 0", name="ck_shop_batch_sell_price_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variants.id"), nullable=False)
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id"), nullable=False)
    sell_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    quantity_in: Mapped[int] = mapped_column(Integer, nullable=False)
    remaining_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    variant: Mapped[Variant] = relationship(back_populates="batches")
    city: Mapped[ShopCity] = relationship(back_populates="batches")
    reservations: Mapped[list["ShopReservation"]] = relationship(back_populates="batch")


class ShopAdmin(ShopBase):
    """Админ магазина. Узнаём по telegram_id; владельца из OWNER_IDS сюда не пишем."""

    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    added_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class BotUser(ShopBase):
    """Кто открывал бота. Ключ — telegram_id, даже если покупки ещё не было."""

    __tablename__ = "bot_users"

    telegram_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    username: Mapped[str | None] = mapped_column(String(128), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class Customer(ShopBase):
    """Покупатель. Узнаём по telegram_id, когда он нажал /start."""

    __tablename__ = "customers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    username: Mapped[str | None] = mapped_column(String(100), nullable=True)

    reservations: Mapped[list["ShopReservation"]] = relationship(back_populates="customer")


class ShopReservation(ShopBase):
    """Бронь. unit_price фиксирует цену на момент брони. admin_chat_id и admin_message_id — карточка у админов."""

    __tablename__ = "reservations"
    __table_args__ = (
        CheckConstraint("quantity > 0", name="ck_shop_reservation_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_shop_reservation_price_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), nullable=False)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    status: Mapped[ReservationStatus] = mapped_column(String(20), nullable=False)
    admin_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    admin_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    closed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    batch: Mapped[ShopBatch] = relationship(back_populates="reservations")
    customer: Mapped[Customer] = relationship(back_populates="reservations")
    notices: Mapped[list["ReservationNotice"]] = relationship(back_populates="reservation")


class OrderNumber(ShopBase):
    """Сквозной номер заявки. Каталог — kind shop, б/у клюшка — used.

    id выдаёт сама база и не повторяет его, даже если строку потом удалили.
    """

    __tablename__ = "order_numbers"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class UsedStickStatus(str, Enum):
    """Колода, бронь или продажа одной б/у клюшки."""

    AVAILABLE = "available"
    RESERVED = "reserved"
    SOLD = "sold"
    WRITTEN_OFF = "written_off"


class UsedStick(ShopBase):
    """Одна отремонтированная клюшка. Не партия и не модель каталога.

    created_by — Telegram ID сотрудника, добавившего клюшку; пусто у клюшек, добавленных до появления поля.
    """

    __tablename__ = "used_sticks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    grip: Mapped[str] = mapped_column(String(20), nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    photos: Mapped[list["UsedPhoto"]] = relationship(
        back_populates="stick",
        order_by="UsedPhoto.position",
    )


class UsedPhoto(ShopBase):
    """Снимок б/у клюшки. position задаёт порядок в колонке фото."""

    __tablename__ = "used_photos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stick_id: Mapped[int] = mapped_column(ForeignKey("used_sticks.id"), nullable=False)
    file_id: Mapped[str] = mapped_column(String(512), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)

    stick: Mapped[UsedStick] = relationship(back_populates="photos")


class DirectTopic(ShopBase):
    """Чат «Сообщение» покупателя с каналом. topic_id нужен, чтобы положить туда чек."""

    __tablename__ = "direct_topics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    topic_id: Mapped[int] = mapped_column(Integer, nullable=False)


class ReservationNotice(ShopBase):
    """Куда ушла карточка брони: чек покупателю или кнопки админу."""

    __tablename__ = "reservation_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    reservation_id: Mapped[int] = mapped_column(ForeignKey("reservations.id"), nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    with_buttons: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    body: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    kind: Mapped[str | None] = mapped_column(String(16), nullable=True)

    reservation: Mapped[ShopReservation] = relationship(back_populates="notices")


class UsedOrderStatus(str, Enum):
    """Жизнь заявки на б/у клюшку."""

    WAITING = "waiting"
    SOLD = "sold"
    CANCELLED = "cancelled"
    RETURNED = "returned"


class UsedOrder(ShopBase):
    """Заявка на б/у клюшку. customer_id пустой у броней, сделанных до появления заявок."""

    __tablename__ = "used_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stick_id: Mapped[int] = mapped_column(ForeignKey("used_sticks.id"), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class UsedOrderNotice(ShopBase):
    """Карточка б/у брони у админа. Нужна, чтобы пометка продажи или отмены появилась у всех."""

    __tablename__ = "used_order_notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stick_id: Mapped[int] = mapped_column(ForeignKey("used_sticks.id"), nullable=False)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("used_orders.id"), nullable=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(String(1024), nullable=False)


class Review(ShopBase):
    """Отзыв покупателя. status: pending, approved или rejected."""

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    author_name: Mapped[str] = mapped_column(String(128), nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    moderated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    moderated_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    photos: Mapped[list["ReviewPhoto"]] = relationship(
        back_populates="review",
        cascade="all, delete-orphan",
        order_by="ReviewPhoto.position",
        lazy="selectin",
    )


class ReviewPhoto(ShopBase):
    """Снимок отзыва. position задаёт порядок в колонке фото."""

    __tablename__ = "review_photos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(
        ForeignKey("reviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    file_id: Mapped[str] = mapped_column(String(256), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    review: Mapped["Review"] = relationship(back_populates="photos")


class ImportHistory(ShopBase):
    """Запись импорта прайса. snapshot_json хранит состояние партий до изменений, чтобы откатить."""

    __tablename__ = "import_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    applied_by: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sheet_name: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False)
    reverted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
