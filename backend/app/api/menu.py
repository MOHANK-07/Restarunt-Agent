"""The shared menu catalog."""

from fastapi import APIRouter
from sqlalchemy import select

from app.api.deps import DatabaseDep
from app.models import MenuItem
from app.schemas import MenuItemResponse, MenuResponse, PieceName
from app.seed import CATALOG_VERSION

router = APIRouter(tags=["menu"])


@router.get(
    "/menu",
    summary="Every dish, in menu order, with server-authoritative prices in paise",
    responses={503: {"description": "The database is not ready"}},
)
def get_menu(database: DatabaseDep) -> MenuResponse:
    with database.read() as db:
        items = db.scalars(select(MenuItem).order_by(MenuItem.position)).all()
    return MenuResponse(
        catalog_version=CATALOG_VERSION,
        currency="INR",
        items=[
            MenuItemResponse(
                id=item.id,
                name=item.name,
                description=item.description,
                price_paise=item.price_paise,
                category=item.category,
                food_type=item.food_type,
                image=item.image,
                thumbnail=item.thumbnail,
                preparation_time=item.preparation_minutes,
                serving_unit=item.serving_unit,
                pieces_per_serving=item.pieces_per_serving,
                piece_name=PieceName(one=item.piece_name_one, many=item.piece_name_many),
                is_best_seller=item.is_best_seller,
                is_available=item.is_available,
                tags=list(item.tags),
                spice_level=item.spice_level,
            )
            for item in items
        ],
    )
