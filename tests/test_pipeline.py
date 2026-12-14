"""Пайплайн навигации: категория → фирма → модель. Единственный вариант выбирается сам."""

from services.catalog.pipeline import Pipeline
from services.catalog.sections import SectionSpec
from services.catalog.selection import Selection
from services.catalog.steps import BrandStep, CategoryStep, ModelStep
from services.catalog.stock import StockItem
from services.import_schema import STANDARD


def _spec() -> SectionSpec:
    return SectionSpec(
        section="sticks",
        title="Клюшки",
        steps=(CategoryStep(), BrandStep(), ModelStep()),
        max_qty=3,
    )


def _item(
    *,
    batch_id: int,
    brand_id: int = 4,
    brand_name: str = "Bauer",
    model_id: int = 8,
    model_name: str = "Flylite",
    category_id: int = 1,
    category_name: str = "Клюшки",
) -> StockItem:
    return StockItem(
        batch_id=batch_id,
        category_id=category_id,
        category_name=category_name,
        brand_id=brand_id,
        brand_name=brand_name,
        model_id=model_id,
        model_name=model_name,
        photo_file_id=None,
        values={},
        free=1,
        price=15000,
    )


def test_single_category_is_selected_automatically():
    """Одна категория выбирается сама. Первый вопрос — фирма."""
    items = [
        _item(batch_id=1, brand_id=4, brand_name="Bauer", model_id=8, model_name="Flylite"),
        _item(batch_id=2, brand_id=5, brand_name="CCM", model_id=9, model_name="JetSpeed"),
    ]
    selection = Selection(section="sticks")

    step = Pipeline(_spec()).next_step(items, selection)

    assert isinstance(step, BrandStep)
    assert selection.category_id == 1
    assert selection.brand_id is None
    assert selection.model_id is None
    assert selection.auto == {"category"}


def test_single_brand_is_selected_automatically():
    """Одна фирма выбирается сама. Пайплайн останавливается на модели."""
    items = [
        _item(batch_id=1, model_id=8, model_name="Flylite"),
        _item(batch_id=2, model_id=9, model_name="JetSpeed"),
    ]
    selection = Selection(section="sticks")

    step = Pipeline(_spec()).next_step(items, selection)

    assert isinstance(step, ModelStep)
    assert selection.category_id == 1
    assert selection.brand_id == 4
    assert selection.model_id is None
    assert selection.auto == {"category", "brand"}


def test_single_standard_model_finishes_navigation():
    """Модель «Стандарт» одна у фирмы — выбирается сама, next_step возвращает None."""
    items = [
        _item(batch_id=1, model_id=8, model_name=STANDARD),
        _item(batch_id=2, model_id=8, model_name=STANDARD),
        _item(
            batch_id=3,
            brand_id=5,
            brand_name="CCM",
            model_id=9,
            model_name="JetSpeed",
        ),
    ]
    selection = Selection(section="sticks")
    selection.pick("category", 1)
    selection.pick("brand", 4)

    step = Pipeline(_spec()).next_step(items, selection)

    assert step is None
    assert selection.model_id == 8
    assert selection.auto == {"model"}
    assert selection.category_id == 1
    assert selection.brand_id == 4


def test_back_from_model_returns_to_brand():
    """«Назад» с модели «Стандарт» снова спрашивает фирму и оставляет авто-категорию."""
    items = [
        _item(batch_id=1, brand_id=4, brand_name="Bauer", model_id=8, model_name=STANDARD),
        _item(batch_id=2, brand_id=5, brand_name="CCM", model_id=9, model_name="JetSpeed"),
        _item(batch_id=3, brand_id=5, brand_name="CCM", model_id=10, model_name="Tacks"),
    ]
    pipeline = Pipeline(_spec())
    selection = Selection(section="sticks")

    brand = pipeline.next_step(items, selection)
    assert isinstance(brand, BrandStep)
    brand.apply(selection, 4)

    assert pipeline.next_step(items, selection) is None
    assert selection.model_id == 8
    assert selection.brand_id == 4
    assert selection.auto == {"category", "model"}

    pipeline.back(selection)

    assert selection.category_id == 1
    assert selection.auto == {"category"}
    assert selection.brand_id is None
    assert selection.model_id is None

    again = pipeline.next_step(items, selection)

    assert isinstance(again, BrandStep)
    assert selection.category_id == 1
    assert selection.auto == {"category"}
    assert selection.brand_id is None


def test_empty_stock_says_nothing_yet():
    """Пустой остаток оставляет шаг категории с вопросом «Пока нет»."""
    pipeline = Pipeline(_spec())
    selection = Selection(section="sticks")

    step = pipeline.next_step([], selection)

    assert isinstance(step, CategoryStep)
    assert step.question(selection, pipeline.filter([], selection)) == "Клюшки.\n\nПока нет."
    assert selection.category_id is None
    assert selection.brand_id is None
    assert selection.model_id is None
    assert selection.auto == set()


def test_filter_keeps_only_matching_items():
    """Фильтр оставляет партии выбранной фирмы, выбор остаётся."""
    items = [
        _item(batch_id=1, brand_id=4, brand_name="Bauer"),
        _item(batch_id=2, brand_id=5, brand_name="CCM"),
    ]
    selection = Selection(section="sticks")
    selection.pick("brand", 4)

    matched = Pipeline(_spec()).filter(items, selection)

    assert [item.batch_id for item in matched] == [1]
    assert selection.brand_id == 4
