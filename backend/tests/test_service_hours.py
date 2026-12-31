"""Service hours (app.service_hours): the schedule, boundaries, midnight, the default clock,
and the kitchen engine combining hours with stock. Pure: no database, no network."""

import dataclasses
import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.kitchen import DishStock, LineStatus, review
from app.seed import MENU_SEED
from app.service_hours import (
    ALL_DAY_SCHEDULE,
    MINUTES_PER_DAY,
    RESTAURANT_TZ,
    SERVICE_SCHEDULE,
    ServiceHours,
    ServicePeriod,
    ServiceSchedule,
    clock_data,
    default_service_hours,
    dish_hours,
    minute,
    not_served_text,
    resolve,
)

from .hours_support import DAY_ONLY_SCHEDULE
from .support import quote_for, seed_kitchen

pytestmark = pytest.mark.service_hours  # the real schedule is the default here

DAY = (2026, 12, 30)  # a Wednesday
ALL = {"morning", "afternoon", "evening", "night", "overnight"}
STAPLES = {"idli", "masala-dosa", "medu-vada"}
DRINKS_AND_DESSERTS = {item.id for item in MENU_SEED if item.category in ("beverages", "desserts")}


def ist(hour: int, minutes: int = 0, seconds: int = 0, *, day: int = DAY[2]) -> datetime:
    """A restaurant-time instant, as the server's UTC clock would read it."""
    local = datetime(DAY[0], DAY[1], day, hour, minutes, seconds, tzinfo=RESTAURANT_TZ)
    return local.astimezone(UTC)


class Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now
        self.reads = 0
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            self.reads += 1
            return self.now


HOURS = ServiceHours()
DAY_ONLY = ServiceHours(DAY_ONLY_SCHEDULE)  # test-only: a kitchen that closes at night


# --- The schedule ---------------------------------------------------------------------------


def test_every_dish_has_hours_and_the_staples_are_served_at_every_service() -> None:
    schedule = SERVICE_SCHEDULE
    assert [period.id for period in schedule.periods] == [
        "morning", "afternoon", "evening", "night", "overnight",
    ]  # fmt: skip
    assert set(schedule.dishes) == {item.id for item in MENU_SEED} and len(schedule.dishes) == 36
    for food_id in STAPLES | DRINKS_AND_DESSERTS:
        assert set(schedule.dishes[food_id]) == ALL, food_id
    assert set(schedule.every_service()) == STAPLES | DRINKS_AND_DESSERTS
    assert schedule.always_open and schedule.dining_all_day


def test_the_overnight_service_is_demo_hours_with_exactly_the_night_menu() -> None:
    overnight = SERVICE_SCHEDULE.by_id["overnight"]
    assert (overnight.start, overnight.end) == (minute(22, 30), MINUTES_PER_DAY + minute(7))
    assert overnight.demo and overnight.crosses_midnight and overnight.label == "Overnight"
    assert (overnight.start_text, overnight.until_text) == ("10:30 PM", "7:00 AM")
    assert overnight.last_order_minute == minute(6, 59)
    night = set(SERVICE_SCHEDULE.served_in("night"))
    assert set(SERVICE_SCHEDULE.served_in("overnight")) == night
    for food_id, served in SERVICE_SCHEDULE.dishes.items():
        assert ("overnight" in served) is ("night" in served), food_id
    # No other service is demo hours, and none of them crosses midnight.
    assert [p.id for p in SERVICE_SCHEDULE.periods if p.demo or p.crosses_midnight] == ["overnight"]
    assert SERVICE_SCHEDULE.by_id["night"].end == minute(22, 30)


@pytest.mark.parametrize(
    ("food_ids", "periods"),
    [
        (("pongal", "poori-masala"), {"morning"}),
        (("veg-meals", "chicken-meals", "fish-curry-meals"), {"afternoon"}),
        (
            ("veg-biryani", "chicken-biryani", "mutton-biryani", "egg-biryani"),
            {"afternoon", "night", "overnight"},
        ),
        (
            ("gobi-65", "chicken-65", "gobi-manchurian"),
            {"afternoon", "evening", "night", "overnight"},
        ),
        (
            ("plain-dosa", "ghee-roast", "onion-uttapam"),
            {"morning", "evening", "night", "overnight"},
        ),
        (("parotta",), {"evening", "night", "overnight"}),
    ],
)
def test_dishes_are_served_at_sensible_services(
    food_ids: tuple[str, ...], periods: set[str]
) -> None:
    for food_id in food_ids:
        assert set(SERVICE_SCHEDULE.dishes[food_id]) == periods, food_id


def test_every_service_offers_vegetarian_dishes_and_the_menus_overlap() -> None:
    veg = {item.id for item in MENU_SEED if item.food_type == "veg"}
    served = {
        period.id: set(SERVICE_SCHEDULE.served_in(period.id)) for period in SERVICE_SCHEDULE.periods
    }
    for period, dishes in served.items():
        mains = dishes - DRINKS_AND_DESSERTS
        assert mains & veg, period
        assert dishes >= STAPLES
    # Non-vegetarian food starts at lunch; the morning is breakfast.
    assert not (served["morning"] - veg)
    assert served["afternoon"] - veg and served["night"] - veg


def test_a_schedule_is_validated() -> None:
    morning = ServicePeriod("morning", "Morning", minute(7), minute(11))
    overlapping = ServicePeriod("late", "Late", minute(10), minute(12))
    with pytest.raises(ValueError, match="overlap"):
        ServiceSchedule("x", (morning, overlapping), minute(7), minute(23), {"idli": ("morning",)})
    with pytest.raises(ValueError, match="unknown"):
        ServiceSchedule("x", (morning,), minute(7), minute(23), {"idli": ("night",)})
    with pytest.raises(ValueError, match="dining room"):
        ServiceSchedule("x", (morning,), minute(8), minute(23), {"idli": ("morning",)})
    with pytest.raises(ValueError, match="start must be"):
        ServicePeriod("bad", "Bad", minute(11), minute(7))
    with pytest.raises(ValueError, match="at most one day"):
        ServicePeriod("long", "Long", minute(7), MINUTES_PER_DAY + minute(8))
    # A service across midnight must end before the first one of the day starts...
    late = ServicePeriod("late", "Late", minute(22), MINUTES_PER_DAY + minute(7, 1))
    with pytest.raises(ValueError, match="late and morning overlap"):
        ServiceSchedule("x", (morning, late), 0, MINUTES_PER_DAY, {"idli": ("morning",)})
    # ...and needs a dining room that never closes.
    late = ServicePeriod("late", "Late", minute(22), MINUTES_PER_DAY + minute(7))
    with pytest.raises(ValueError, match="dining room"):
        ServiceSchedule("x", (morning, late), minute(7), minute(23), {"idli": ("morning",)})
    partial = ServiceSchedule("x", (morning,), minute(7), minute(23), {"idli": ("morning",)})
    with pytest.raises(ValueError, match="missing"):
        partial.check_menu(item.id for item in MENU_SEED)
    assert not partial.always_open and not DAY_ONLY_SCHEDULE.always_open


# --- Boundaries -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hour", "minutes", "seconds", "day", "period"),
    [
        (0, 0, 0, 30, "overnight"),  # midnight: still the overnight service of the 29th
        (6, 59, 59, 30, "overnight"),
        (7, 0, 0, 30, "morning"),
        (10, 59, 59, 30, "morning"),
        (11, 0, 0, 30, "afternoon"),
        (15, 59, 59, 30, "afternoon"),
        (16, 0, 0, 30, "evening"),
        (18, 59, 59, 30, "evening"),
        (19, 0, 0, 30, "night"),
        (22, 29, 59, 30, "night"),  # the night service ends just before 10:30 PM...
        (22, 30, 0, 30, "overnight"),  # ...where the overnight service starts
        (23, 59, 59, 30, "overnight"),
        (0, 0, 0, 31, "overnight"),
        (6, 59, 59, 31, "overnight"),
        (7, 0, 0, 31, "morning"),
    ],
)
def test_service_boundaries_around_the_clock(
    hour: int, minutes: int, seconds: int, day: int, period: str
) -> None:
    moment = HOURS.at(ist(hour, minutes, seconds, day=day))

    assert moment.period is not None and moment.period.id == period
    assert (moment.phase, moment.ordering_open, moment.dining_open) == ("ordering", True, True)
    assert moment.next_opening() is None
    assert moment.served("idli") is True
    assert moment.served("pongal") is (period == "morning")
    assert moment.served("chicken-biryani") is (period in ("afternoon", "night", "overnight"))
    assert moment.served("veg-meals") is (period == "afternoon")


@pytest.mark.parametrize(
    ("hour", "minutes", "seconds", "period", "phase"),
    [
        (0, 0, 0, None, "closed"),
        (6, 59, 59, None, "closed"),
        (7, 0, 0, "morning", "ordering"),
        (19, 0, 0, "night", "ordering"),
        (22, 30, 0, "night", "ordering"),  # the last order minute is included...
        (22, 30, 59, "night", "ordering"),  # ...to its last second
        (22, 31, 0, None, "last_orders_passed"),
        (22, 59, 59, None, "last_orders_passed"),
        (23, 0, 0, None, "closed"),
        (23, 59, 59, None, "closed"),
    ],
)
def test_a_schedule_with_a_closed_kitchen_still_closes(
    hour: int, minutes: int, seconds: int, period: str | None, phase: str
) -> None:
    """The test-only day-only schedule (no overnight demo hours) keeps the closing paths."""
    moment = DAY_ONLY.at(ist(hour, minutes, seconds))

    assert (moment.period.id if moment.period else None, moment.phase) == (period, phase)
    assert moment.ordering_open is (period is not None)
    assert moment.dining_open is (minute(7) <= hour * 60 + minutes < minute(23))
    assert moment.served("idli") is (period is not None)


def test_server_time_is_converted_to_india_standard_time() -> None:
    # 01:29:59 UTC is 06:59:59 IST (overnight); 01:30:00 UTC is 07:00 IST (breakfast).
    before = HOURS.at(datetime(2026, 12, 30, 1, 29, 59, tzinfo=UTC))
    assert before.period is not None and before.period.id == "overnight"
    opening = HOURS.at(datetime(2026, 12, 30, 1, 30, tzinfo=UTC))
    assert opening.period is not None and opening.period.id == "morning"
    assert opening.local.utcoffset() == timedelta(hours=5, minutes=30)
    # 17:00 UTC is 10:30 PM IST: the overnight demo hours begin.
    late = HOURS.at(datetime(2026, 12, 30, 17, 0, tzinfo=UTC))
    assert late.period is not None and late.period.id == "overnight"
    # An instant read with another offset is the same instant: 15:00 in New York is
    # 20:00 UTC, 1:30 AM in India.
    other = datetime(2026, 12, 29, 15, 0, tzinfo=ZoneInfo("America/New_York"))
    assert (HOURS.at(other).local.hour, HOURS.at(other).local.minute) == (1, 30)
    with pytest.raises(ValueError, match="timezone-aware"):
        HOURS.at(datetime(2026, 12, 30, 9, 0))


# --- Midnight and the next window -----------------------------------------------------------


def test_the_overnight_window_crosses_midnight_and_the_morning_follows() -> None:
    before_midnight = HOURS.at(ist(23, 30))
    window = before_midnight.current_window()
    assert window is not None and window.period.id == "overnight"
    assert window.starts_at == datetime(2026, 12, 30, 22, 30, tzinfo=RESTAURANT_TZ)
    assert window.ends_at == datetime(2026, 12, 31, 7, 0, tzinfo=RESTAURANT_TZ)
    data = clock_data(before_midnight)
    assert data["period_until"] == "7:00 AM tomorrow" and data["period_demo"] is True
    assert data["period_ends_at"] == "2026-12-31T07:00:00+05:30"

    after_midnight = HOURS.at(ist(0, 30, day=31))
    same = after_midnight.current_window()
    assert same is not None and (same.starts_at, same.ends_at) == (window.starts_at, window.ends_at)
    assert clock_data(after_midnight)["period_until"] == "7:00 AM"
    morning = after_midnight.period_window("morning")
    assert morning is not None and after_midnight.when(morning.starts_at) == "7:00 AM today"
    assert before_midnight.when(morning.starts_at) == "7:00 AM tomorrow"


def test_after_closing_the_next_opening_is_tomorrow_morning_across_midnight() -> None:
    late = DAY_ONLY.at(ist(23, 30))
    opening = late.next_opening()
    assert opening is not None and opening.period.id == "morning"
    assert opening.starts_at == datetime(2026, 12, 31, 7, 0, tzinfo=RESTAURANT_TZ)
    assert late.when(opening.starts_at) == "7:00 AM tomorrow"

    after_midnight = DAY_ONLY.at(ist(0, 30, day=31))
    again = after_midnight.next_opening()
    assert again is not None and again.starts_at == opening.starts_at
    assert after_midnight.when(again.starts_at) == "7:00 AM today"
    assert clock_data(after_midnight)["next_opening_text"] == "7:00 AM today"
    assert DAY_ONLY.at(ist(14, 0)).next_opening() is None  # orders are being taken


@pytest.mark.parametrize(
    ("when", "food_id", "starts", "text", "current"),
    [
        (ist(14, 30), "pongal", datetime(2026, 12, 31, 7, 0, tzinfo=RESTAURANT_TZ),
         "7:00 AM tomorrow", False),
        (ist(23, 59, 59), "pongal", datetime(2026, 12, 31, 7, 0, tzinfo=RESTAURANT_TZ),
         "7:00 AM tomorrow", False),
        (ist(0, 1, day=31), "pongal", datetime(2026, 12, 31, 7, 0, tzinfo=RESTAURANT_TZ),
         "7:00 AM today", False),
        (ist(6, 59, 59, day=31), "pongal", datetime(2026, 12, 31, 7, 0, tzinfo=RESTAURANT_TZ),
         "7:00 AM today", False),
        (ist(9, 0), "chicken-biryani", datetime(2026, 12, 30, 11, 0, tzinfo=RESTAURANT_TZ),
         "11:00 AM today", False),
        (ist(17, 0), "chicken-biryani", datetime(2026, 12, 30, 19, 0, tzinfo=RESTAURANT_TZ),
         "7:00 PM today", False),
        (ist(22, 0), "veg-meals", datetime(2026, 12, 31, 11, 0, tzinfo=RESTAURANT_TZ),
         "11:00 AM tomorrow", False),
        (ist(1, 0, day=31), "veg-meals", datetime(2026, 12, 31, 11, 0, tzinfo=RESTAURANT_TZ),
         "11:00 AM today", False),
        (ist(12, 0), "chicken-biryani", datetime(2026, 12, 30, 11, 0, tzinfo=RESTAURANT_TZ),
         None, True),
    ],
)  # fmt: skip
def test_the_next_window_of_a_dish(
    when: datetime, food_id: str, starts: datetime, text: str | None, current: bool
) -> None:
    moment = HOURS.at(when)
    window = moment.window(food_id)
    hours = dish_hours(moment, food_id)

    assert window is not None and window.starts_at == starts and window.current is current
    assert hours["served_now"] is current and hours["next_text"] == text
    if current:
        assert hours["served_until"] == "2026-12-30T16:00:00+05:30"
        assert hours["next_served_at"] is None


@pytest.mark.parametrize(
    ("when", "until"),
    [
        (ist(20, 0), "2026-12-31T07:00:00+05:30"),  # night, then overnight without a break
        (ist(22, 29, 59), "2026-12-31T07:00:00+05:30"),
        (ist(22, 30), "2026-12-31T07:00:00+05:30"),
        (ist(0, 0, day=31), "2026-12-31T07:00:00+05:30"),
        (ist(6, 59, 59, day=31), "2026-12-31T07:00:00+05:30"),
    ],
)
def test_a_night_dish_is_served_until_the_morning_without_a_break(
    when: datetime, until: str
) -> None:
    hours = dish_hours(HOURS.at(when), "chicken-biryani")
    assert hours["served_now"] is True and hours["served_until"] == until
    assert dish_hours(HOURS.at(when), "idli")["served_until"] is None  # around the clock


def test_dish_hours_and_refusals_are_fixed_text_from_the_schedule() -> None:
    afternoon = HOURS.at(ist(14, 30))
    assert dish_hours(afternoon, "pongal")["hours_text"] == "the morning menu (7:00 AM to 11:00 AM)"
    assert dish_hours(afternoon, "idli")["hours_text"] == "every menu (open 24 hours)"
    assert dish_hours(afternoon, "chicken-biryani")["hours_text"] == (
        "the afternoon, night and overnight menus (11:00 AM to 4:00 PM and 7:00 PM to 7:00 AM)"
    )
    # Back-to-back services read as one span, also across midnight.
    assert dish_hours(afternoon, "plain-dosa")["hours_text"] == (
        "the morning, evening, night and overnight menus (4:00 PM to 11:00 AM)"
    )
    assert not_served_text(afternoon, "pongal", "Ven Pongal") == (
        "Ven Pongal is on the morning menu (7:00 AM to 11:00 AM), and it's 2:30 PM now. "
        "It's next served from 7:00 AM tomorrow."
    )
    overnight = HOURS.at(ist(23, 15))
    assert not_served_text(overnight, "pongal", "Ven Pongal") == (
        "Ven Pongal is on the morning menu (7:00 AM to 11:00 AM), and it's 11:15 PM now. "
        "It's next served from 7:00 AM tomorrow."
    )
    closed = DAY_ONLY.at(ist(22, 45))
    assert not_served_text(closed, "idli", "Idli") == (
        "It's 10:45 PM at Baratie and the kitchen has stopped taking orders (last orders "
        "10:30 PM). Orders start again at 7:00 AM tomorrow."
    )
    data = clock_data(afternoon)
    assert data == {
        "timezone": "Asia/Kolkata",
        "instant": "2026-12-30T09:00:00Z",
        "local_time": "2026-12-30T14:30:00+05:30",
        "time_text": "2:30 PM",
        "day_text": "Wednesday 30 December",
        "phase": "ordering",
        "period": "afternoon",
        "period_label": "Afternoon",
        "period_until": "4:00 PM",
        "period_ends_at": "2026-12-30T16:00:00+05:30",
        "period_demo": False,
        "always_open": True,
        "ordering_open": True,
        "dining_open": True,
        "first_order": "7:00 AM",
        "last_orders": "6:59 AM",
        "dining_closes": "12:00 AM",
        "next_period": None,
        "next_opening": None,
        "next_opening_text": None,
    }
    assert clock_data(HOURS.at(ist(20, 0)))["period_until"] == "10:30 PM"
    assert clock_data(DAY_ONLY.at(ist(20, 0)))["always_open"] is False


# --- The clock ------------------------------------------------------------------------------


def test_now_reads_the_injected_clock_afresh_every_time() -> None:
    clock = Clock(ist(10, 59, 59))
    hours = ServiceHours(clock=clock)

    assert hours.now().served("pongal") is True
    clock.now = ist(11, 0)
    assert hours.now().served("pongal") is False
    assert clock.reads == 2


def test_the_default_is_the_real_clock_in_india_standard_time() -> None:
    hours = default_service_hours()
    assert resolve(None).schedule is SERVICE_SCHEDULE  # marked: the real default
    before = datetime.now(UTC)
    moment = hours.now()
    after = datetime.now(UTC)

    assert hours.schedule is SERVICE_SCHEDULE
    assert before <= moment.instant <= after
    assert moment.local.utcoffset() == timedelta(hours=5, minutes=30)
    assert moment.local.tzname() in ("IST", "+0530")


def test_the_all_day_schedule_never_closes() -> None:
    hours = ServiceHours(ALL_DAY_SCHEDULE)
    for hour in range(24):
        moment = hours.at(ist(hour, 59, 59))
        assert moment.ordering_open and moment.dining_open
        assert len(moment.served_now()) == 36
    assert ALL_DAY_SCHEDULE.periods[0].end == MINUTES_PER_DAY


# --- The kitchen engine: hours and stock together -------------------------------------------


def _kitchen_at(when: datetime) -> dict[str, DishStock]:
    moment = HOURS.at(when)
    return {
        food_id: dataclasses.replace(dish, in_service=moment.served(food_id))
        for food_id, dish in seed_kitchen().items()
    }


def test_a_dish_outside_its_hours_reviews_as_temporarily_unavailable() -> None:
    kitchen = _kitchen_at(ist(14, 30))

    result = review(quote_for(kitchen, {"pongal": 1, "idli": 1}), kitchen)

    pongal, idli = result.line("pongal"), result.line("idli")
    assert pongal.status is LineStatus.TEMPORARILY_UNAVAILABLE and pongal.out_of_service
    assert pongal.max_servings == 0 and pongal.minutes is None
    assert idli.servable and not idli.out_of_service
    assert result.outcome.value == "unavailable" and not result.can_commit
    replacements = next(c for c in pongal.choices if c.kind == "replace").replacements
    moment = HOURS.at(ist(14, 30))
    assert replacements and all(moment.served(r.food_id) for r in replacements)
    assert all(r.food_type == "veg" for r in replacements)  # vegetarian for vegetarian


def test_hours_change_the_fingerprint_so_a_plan_from_another_service_is_not_confirmed() -> None:
    morning, lunch = _kitchen_at(ist(10, 59)), _kitchen_at(ist(11, 0))
    before = review(quote_for(morning, {"pongal": 1}), morning)
    after = review(quote_for(lunch, {"pongal": 1}), lunch)

    assert before.can_commit and not after.can_commit
    assert before.fingerprint != after.fingerprint


def test_stock_still_counts_while_a_dish_is_served() -> None:
    kitchen = _kitchen_at(ist(8, 0))
    kitchen["pongal"] = dataclasses.replace(kitchen["pongal"], ready_pieces=0, makeable_pieces=0)

    line = review(quote_for(kitchen, {"pongal": 1}), kitchen).lines[0]

    assert line.status is LineStatus.SOLD_OUT and not line.out_of_service
