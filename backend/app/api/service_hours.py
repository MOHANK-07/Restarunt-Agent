"""The restaurant's service hours at the server's clock (``app.service_hours``)."""

from fastapi import APIRouter, Depends

from app.api.deps import ServiceHoursDep, no_store
from app.schemas import (
    ServiceClockResponse,
    ServiceDishResponse,
    ServiceHoursResponse,
    ServicePeriodResponse,
)
from app.seed import MENU_SEED
from app.service_hours import clock_data, dish_hours

router = APIRouter(tags=["service hours"])


def _hhmm(minute_of_day: int) -> str:
    hour, minutes = divmod(minute_of_day, 60)
    return f"{hour:02d}:{minutes:02d}"


@router.get(
    "/service-hours",
    summary="The server's clock (Asia/Kolkata), the services and each dish's hours now",
    description=(
        "Read afresh on every request from the server's own clock; the client's time is "
        "never used. Stock is not included: the session's inventory "
        "(`GET /api/sessions/current/inventory`) combines both in `orderableNow`. Orders "
        "are checked against the same clock when they are reviewed and confirmed."
    ),
    dependencies=[Depends(no_store)],
)
def get_service_hours(hours: ServiceHoursDep) -> ServiceHoursResponse:
    moment = hours.now()
    schedule = moment.schedule
    return ServiceHoursResponse(
        clock=ServiceClockResponse.model_validate(clock_data(moment)),
        periods=[
            ServicePeriodResponse(
                id=period.id,
                label=period.label,
                starts=_hhmm(period.start),
                ends=_hhmm(period.end % (24 * 60)),
                last_order=_hhmm(period.last_order_minute),
                food_ids=list(schedule.served_in(period.id)),
                demo=period.demo,
            )
            for period in schedule.periods
        ],
        dining_opens=_hhmm(schedule.dining_opens),
        dining_closes=_hhmm(schedule.dining_closes % (24 * 60)),
        items=[
            ServiceDishResponse.model_validate({"food_id": item.id, **dish_hours(moment, item.id)})
            for item in MENU_SEED
        ],
    )
