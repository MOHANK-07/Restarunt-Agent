"""Cart quotes: server-side prices for dishes and serving counts."""

from fastapi import APIRouter

from app.api.deps import DatabaseDep
from app.errors import VALIDATION_ERROR_MESSAGE, ApiError
from app.pricing import CartRequestLine, UnknownMenuItems, quote_cart
from app.schemas import (
    CartQuoteRequest,
    CartQuoteResponse,
    ErrorDetail,
    ErrorResponse,
    PieceName,
    QuoteLineResponse,
)
from app.seed import CATALOG_VERSION

router = APIRouter(prefix="/cart", tags=["cart"])


@router.post(
    "/quote",
    summary="Price a cart from the menu: pieces, subtotals and total in paise",
    description=(
        "Send only `foodId` and `quantity` (servings, 1 to 20) per dish, each dish once. "
        "Any price, total or time in the request is rejected with 422. Read-only: "
        "nothing is reserved and no session is needed."
    ),
    responses={422: {"model": ErrorResponse, "description": "Invalid or unknown items"}},
)
def quote(body: CartQuoteRequest, database: DatabaseDep) -> CartQuoteResponse:
    lines = [CartRequestLine(food_id=item.food_id, servings=item.quantity) for item in body.items]
    try:
        with database.read() as db:
            result = quote_cart(db, lines)
    except UnknownMenuItems as exc:
        raise ApiError(
            422,
            "validation_error",
            VALIDATION_ERROR_MESSAGE,
            details=[
                ErrorDetail(
                    location=["body", "items", position, "foodId"],
                    message="Not on the menu.",
                    type="unknown_menu_item",
                )
                for position in exc.positions
            ],
        ) from None
    return CartQuoteResponse(
        catalog_version=CATALOG_VERSION,
        currency="INR",
        lines=[
            QuoteLineResponse(
                food_id=line.food_id,
                name=line.name,
                thumbnail=line.thumbnail,
                food_type=line.food_type,
                serving_unit=line.serving_unit,
                pieces_per_serving=line.pieces_per_serving,
                piece_name=PieceName(one=line.piece_name[0], many=line.piece_name[1]),
                quantity=line.servings,
                pieces=line.pieces,
                unit_price_paise=line.unit_price_paise,
                subtotal_paise=line.subtotal_paise,
            )
            for line in result.lines
        ],
        total_servings=result.total_servings,
        total_paise=result.total_paise,
    )
