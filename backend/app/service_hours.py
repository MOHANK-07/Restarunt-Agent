"""Service hours: when the kitchen takes orders, and which dishes each service serves.

Baratie runs on India Standard Time (``Asia/Kolkata``), read from the server's own
clock. A client never supplies the time: every check below takes an instant the
server read (``ServiceHours.now``, or the ``now`` of the caller's transaction).

``SERVICE_SCHEDULE`` is the single place to edit. It maps every dish of the menu to
the services that serve it:

======================  =====================  ====================================
Service                 Orders taken           Character
======================  =====================  ====================================
``morning``             7:00 AM to 10:59 AM    tiffin: idli, dosa, pongal, poori
``afternoon``           11:00 AM to 3:59 PM    meals, biryani, curries, fried rice
``evening``             4:00 PM to 6:59 PM     tiffin and snacks: dosa, 65s, parotta
``night``               7:00 PM to 10:29 PM    dinner: biryani, parotta, curries
``overnight`` (demo)    10:30 PM to 6:59 AM    exactly the night menu
======================  =====================  ====================================

Times are whole minutes. A service runs from its start minute up to, not including,
its end minute: 10:29:59 PM is the night service, 10:30 PM the overnight one, 6:59:59
AM still overnight and 7:00 AM the morning. The overnight service crosses midnight
(its ``end`` is past ``MINUTES_PER_DAY``). It is demo hours, so the website can be
reviewed and ordered from at any time of day: it serves exactly the dishes of the
night menu (``OVERNIGHT_FROM``, checked at import), with the same stock and dietary
rules. With it the services cover the whole day, so Baratie takes orders around the
clock (``always_open``) and its dining room never closes. ``last_orders_passed`` and
``closed`` only happen on schedules with a gap (the tests' day-only schedule).

Idli, masala dosa, medu vada, every drink and every dessert are served at every
service. Nothing here reads stock: the kitchen engine (``app.kitchen``) combines a
dish's service hours with the session's stock, so a dish outside its hours reviews
as ``temporarily_unavailable`` and can never be confirmed.

``ALL_DAY_SCHEDULE`` serves every dish at any time. The server never uses it: it
exists for the frozen v2 benchmark (``evaluation``), which predates service hours,
and for the regression tests that are not about hours.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, timezone, tzinfo
from itertools import pairwise
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.seed import MENU_SEED

TIMEZONE_NAME = "Asia/Kolkata"
try:
    RESTAURANT_TZ: tzinfo = ZoneInfo(TIMEZONE_NAME)
except ZoneInfoNotFoundError:  # no tz database on the host: India has one fixed offset
    RESTAURANT_TZ = timezone(timedelta(hours=5, minutes=30), "IST")

MINUTES_PER_DAY = 24 * 60
Clock = Callable[[], datetime]
Phase = Literal["ordering", "last_orders_passed", "closed"]


def utc_now() -> datetime:
    return datetime.now(UTC)


def minute(hour: int, minutes: int = 0) -> int:
    return hour * 60 + minutes


def clock_text(minute_of_day: int) -> str:
    """12-hour time: 420 is "7:00 AM", 1350 "10:30 PM", 720 "12:00 PM" (noon)."""
    hour, minutes = divmod(minute_of_day % MINUTES_PER_DAY, 60)
    suffix = "AM" if hour < 12 else "PM"
    return f"{(hour % 12) or 12}:{minutes:02d} {suffix}"


def _until_text(end: int) -> str:
    """An exclusive end as guests read it: "11:00 AM", or the inclusive last minute when the
    end is not on the hour or half hour ("10:30 PM" for an end of 10:31 PM)."""
    return clock_text(end if end % 30 == 0 else end - 1)


@dataclass(frozen=True, slots=True)
class ServicePeriod:
    """One service. Orders are taken from ``start`` up to, not including, ``end``.

    ``start`` is a minute of the day. ``end`` is later than ``start`` and at most a day
    after it; past ``MINUTES_PER_DAY`` the service crosses midnight (``overnight`` ends
    at ``MINUTES_PER_DAY + 7:00``, 7:00 AM the next morning)."""

    id: str
    label: str
    start: int  # minute of the day
    end: int  # exclusive; past MINUTES_PER_DAY when the service crosses midnight
    # What the service is, for the knowledge base: "breakfast and tiffin".
    description: str = ""
    # Demo hours (the overnight service): shown as such to guests.
    demo: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.start < MINUTES_PER_DAY or not self.start < self.end:
            raise ValueError(f"service {self.id}: start must be a minute of the day before end")
        if self.end - self.start > MINUTES_PER_DAY:
            raise ValueError(f"service {self.id}: a service lasts at most one day")

    @property
    def crosses_midnight(self) -> bool:
        return self.end > MINUTES_PER_DAY

    @property
    def minutes(self) -> int:
        return self.end - self.start

    @property
    def last_order_minute(self) -> int:
        """The last minute of the day an order is taken (6:59 AM for overnight)."""
        return (self.end - 1) % MINUTES_PER_DAY

    @property
    def start_text(self) -> str:
        return clock_text(self.start)

    @property
    def until_text(self) -> str:
        return _until_text(self.end)

    def contains(self, minute_of_day: int) -> bool:
        return self.start <= minute_of_day < self.end or (
            self.start <= minute_of_day + MINUTES_PER_DAY < self.end
        )


@dataclass(frozen=True, slots=True)
class ServiceSchedule:
    """Services, dining room hours and, per dish, the services that serve it."""

    name: str
    periods: tuple[ServicePeriod, ...]
    dining_opens: int  # minute of the day
    dining_closes: int  # minute of the day, exclusive
    dishes: Mapping[str, tuple[str, ...]]
    # Derived: the periods by ID.
    by_id: Mapping[str, ServicePeriod] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.periods:
            raise ValueError("a schedule has at least one service")
        ordered = sorted(self.periods, key=lambda period: period.start)
        if tuple(ordered) != self.periods:
            raise ValueError("services are listed in time order")
        for earlier, later in pairwise(ordered):
            if later.start < earlier.end:
                raise ValueError(f"services {earlier.id} and {later.id} overlap")
        # Across midnight: the last service must end before the first one starts again.
        if len(ordered) > 1 and ordered[-1].end - MINUTES_PER_DAY > ordered[0].start:
            raise ValueError(f"services {ordered[-1].id} and {ordered[0].id} overlap")
        ids = [period.id for period in self.periods]
        if len(set(ids)) != len(ids):
            raise ValueError("service IDs are unique")
        if not 0 <= self.dining_opens < self.dining_closes <= MINUTES_PER_DAY:
            raise ValueError("the dining room opens before it closes within one day")
        if not self.dining_all_day and any(
            period.crosses_midnight
            or period.start < self.dining_opens
            or period.end > self.dining_closes
            for period in self.periods
        ):
            raise ValueError("orders are only taken while the dining room is open")
        for food_id, served in self.dishes.items():
            if not served:
                raise ValueError(f"{food_id}: served at no service")
            if not set(served) <= set(ids) or len(set(served)) != len(served):
                raise ValueError(f"{food_id}: unknown or repeated service")
        object.__setattr__(self, "by_id", {period.id: period for period in self.periods})

    def check_menu(self, food_ids: Iterable[str]) -> None:
        """Every dish of the menu has hours and no other dish does."""
        menu = set(food_ids)
        missing, extra = menu - set(self.dishes), set(self.dishes) - menu
        if missing or extra:
            raise ValueError(
                f"schedule {self.name}: missing {sorted(missing)}, not on the menu {sorted(extra)}"
            )

    def periods_of(self, food_id: str) -> tuple[ServicePeriod, ...]:
        served = set(self.dishes.get(food_id, ()))
        return tuple(period for period in self.periods if period.id in served)

    def served_in(self, period_id: str) -> tuple[str, ...]:
        """The dishes a service serves, in menu order."""
        return tuple(item.id for item in MENU_SEED if period_id in self.dishes.get(item.id, ()))

    def every_service(self) -> tuple[str, ...]:
        """Dishes served at every service, in menu order."""
        ids = {period.id for period in self.periods}
        return tuple(item.id for item in MENU_SEED if set(self.dishes.get(item.id, ())) == ids)

    @property
    def first_order(self) -> int:
        return self.periods[0].start

    @property
    def last_order(self) -> int:
        return self.periods[-1].last_order_minute

    @property
    def dining_all_day(self) -> bool:
        return self.dining_opens == 0 and self.dining_closes == MINUTES_PER_DAY

    @property
    def always_open(self) -> bool:
        """The services cover every minute of the day: orders are taken around the clock."""
        return sum(period.minutes for period in self.periods) == MINUTES_PER_DAY


MORNING = ServicePeriod(
    "morning", "Morning", minute(7), minute(11), "breakfast: idli, dosa, pongal and poori"
)
AFTERNOON = ServicePeriod(
    "afternoon", "Afternoon", minute(11), minute(16), "lunch: meals, biryani and curries"
)
EVENING = ServicePeriod(
    "evening", "Evening", minute(16), minute(19), "evening tiffin and snacks with coffee"
)
NIGHT = ServicePeriod(
    "night", "Night", minute(19), minute(22, 30), "dinner: biryani, parotta and curries"
)
# Demo hours across midnight, so the website can be reviewed at any time of day.
OVERNIGHT = ServicePeriod(
    "overnight",
    "Overnight",
    minute(22, 30),
    MINUTES_PER_DAY + minute(7),
    "demo hours: exactly the night menu, served through the night so the demo can be "
    "tried at any time",
    demo=True,
)
# The overnight service serves exactly the dishes of this one.
OVERNIGHT_FROM = "night"

_ALL = ("morning", "afternoon", "evening", "night")
_TIFFIN = ("morning", "evening", "night")  # dosa and uttapam come back after the meals
_MAINS = ("afternoon", "night")
_SNACKS = ("afternoon", "evening", "night")


def _with_overnight(dishes: Mapping[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """Every dish of the night menu is on the overnight menu too, and no other dish."""
    return {
        food_id: (*served, "overnight") if OVERNIGHT_FROM in served else tuple(served)
        for food_id, served in dishes.items()
    }


# Edit here. Every dish of the menu appears once, in menu order. The overnight service
# is added from the night one (``_with_overnight``): edit the night menu to change both.
SERVICE_SCHEDULE = ServiceSchedule(
    name="baratie",
    periods=(MORNING, AFTERNOON, EVENING, NIGHT, OVERNIGHT),
    dining_opens=0,
    dining_closes=MINUTES_PER_DAY,
    dishes=_with_overnight(
        {
            # Breakfast and tiffin. The signature idli, masala dosa and medu vada never stop.
            "idli": _ALL,
            "plain-dosa": _TIFFIN,
            "masala-dosa": _ALL,
            "ghee-roast": _TIFFIN,
            "pongal": ("morning",),
            "poori-masala": ("morning",),
            "medu-vada": _ALL,
            "onion-uttapam": _TIFFIN,
            # Starters
            "gobi-65": _SNACKS,
            "fish-fry": _MAINS,
            "prawn-pepper-fry": _MAINS,
            # Main course: meals at lunch, breads and fried rice for lunch and dinner
            "parotta": ("evening", "night"),
            "chapati": _MAINS,
            "veg-meals": ("afternoon",),
            "chicken-meals": ("afternoon",),
            "fish-curry-meals": ("afternoon",),
            "veg-fried-rice": _MAINS,
            "chicken-fried-rice": _MAINS,
            # Biryani: lunch and dinner
            "veg-biryani": _MAINS,
            "chicken-biryani": _MAINS,
            "mutton-biryani": _MAINS,
            "egg-biryani": _MAINS,
            # Side dishes
            "chicken-65": _SNACKS,
            "chilli-chicken": _MAINS,
            "pepper-chicken": _MAINS,
            "gobi-manchurian": _SNACKS,
            "paneer-butter-masala": _MAINS,
            "mushroom-masala": _MAINS,
            # Drinks and desserts: every service
            "filter-coffee": _ALL,
            "tea": _ALL,
            "fresh-lime-juice": _ALL,
            "rose-milk": _ALL,
            "badam-milk": _ALL,
            "gulab-jamun": _ALL,
            "payasam": _ALL,
            "ice-cream": _ALL,
        }
    ),
)
SERVICE_SCHEDULE.check_menu(item.id for item in MENU_SEED)
if SERVICE_SCHEDULE.served_in("overnight") != SERVICE_SCHEDULE.served_in(OVERNIGHT_FROM):
    raise ValueError("the overnight menu must be exactly the night menu")

ALL_DAY = ServicePeriod("all_day", "All day", 0, MINUTES_PER_DAY)
ALL_DAY_SCHEDULE = ServiceSchedule(
    name="all_day",
    periods=(ALL_DAY,),
    dining_opens=0,
    dining_closes=MINUTES_PER_DAY,
    dishes={item.id: ("all_day",) for item in MENU_SEED},
)


@dataclass(frozen=True, slots=True)
class Window:
    """One service on one day, in restaurant time."""

    period: ServicePeriod
    starts_at: datetime
    ends_at: datetime  # exclusive
    current: bool  # the instant asked about is inside it


def _relative_day(day: date, today: date) -> str:
    if day == today:
        return "today"
    if day == today + timedelta(days=1):
        return "tomorrow"
    return day.strftime("%A")


@dataclass(frozen=True, slots=True)
class ServiceMoment:
    """The schedule at one instant read from the server's clock."""

    schedule: ServiceSchedule
    instant: datetime  # UTC
    local: datetime  # restaurant time

    @property
    def minute_of_day(self) -> int:
        return self.local.hour * 60 + self.local.minute

    @property
    def period(self) -> ServicePeriod | None:
        return next((p for p in self.schedule.periods if p.contains(self.minute_of_day)), None)

    @property
    def ordering_open(self) -> bool:
        return self.period is not None

    @property
    def dining_open(self) -> bool:
        if self.schedule.dining_all_day:
            return True
        return self.schedule.dining_opens <= self.minute_of_day < self.schedule.dining_closes

    @property
    def phase(self) -> Phase:
        if self.ordering_open:
            return "ordering"
        if self.dining_open and self.minute_of_day > self.schedule.last_order:
            return "last_orders_passed"
        return "closed"

    def served(self, food_id: str) -> bool:
        period = self.period
        return period is not None and period.id in self.schedule.dishes.get(food_id, ())

    def served_now(self) -> tuple[str, ...]:
        period = self.period
        return self.schedule.served_in(period.id) if period is not None else ()

    def _windows(self, periods: Iterable[ServicePeriod]) -> list[Window]:
        """Windows of ``periods`` from yesterday to two days ahead that have not ended."""
        midnight = datetime.combine(self.local.date(), time(0), tzinfo=self.local.tzinfo)
        found = []
        for offset in (-1, 0, 1, 2):
            day = midnight + timedelta(days=offset)
            for period in periods:
                start = day + timedelta(minutes=period.start)
                end = day + timedelta(minutes=period.end)
                if end > self.local:
                    found.append(Window(period, start, end, start <= self.local < end))
        return sorted(found, key=lambda window: window.starts_at)

    def window(self, food_id: str) -> Window | None:
        """The dish's current service, or its next one. None for a dish without hours."""
        windows = self._windows(self.schedule.periods_of(food_id))
        return windows[0] if windows else None

    def period_window(self, period_id: str) -> Window | None:
        """A service's current window, or its next one."""
        period = self.schedule.by_id.get(period_id)
        if period is None:
            return None
        windows = self._windows((period,))
        return windows[0] if windows else None

    def current_window(self) -> Window | None:
        period = self.period
        if period is None:
            return None
        return next(w for w in self._windows((period,)) if w.current)

    def served_until(self, food_id: str) -> datetime | None:
        """While the dish is served: when it stops being served, across back-to-back
        services (a night dish served on through the overnight service stops at 7:00 AM).
        None while it is not served now, or when it is served without a break for a day."""
        if not self.served(food_id):
            return None
        windows = self._windows(self.schedule.periods_of(food_id))
        current = next(window for window in windows if window.current)
        end = current.ends_at
        for window in windows:
            if window.starts_at == end:
                end = window.ends_at
        if end - self.local >= timedelta(days=1):
            return None
        return end

    def next_opening(self) -> Window | None:
        """When orders are taken again, while they are not."""
        if self.ordering_open:
            return None
        return self._windows(self.schedule.periods)[0]

    def when(self, at: datetime) -> str:
        """ "7:00 AM tomorrow", "4:00 PM today"."""
        local = at.astimezone(self.local.tzinfo)
        when = clock_text(local.hour * 60 + local.minute)
        return f"{when} {_relative_day(local.date(), self.local.date())}"


class ServiceHours:
    """Reads the server's clock and applies a schedule. Injectable for tests."""

    def __init__(
        self,
        schedule: ServiceSchedule = SERVICE_SCHEDULE,
        *,
        clock: Clock = utc_now,
        tz: tzinfo = RESTAURANT_TZ,
    ) -> None:
        self.schedule = schedule
        self._clock = clock
        self._tz = tz

    def now(self) -> ServiceMoment:
        """The schedule at the server's current time, read afresh on every call."""
        return self.at(self._clock())

    def at(self, instant: datetime) -> ServiceMoment:
        """The schedule at ``instant``, a timezone-aware time the server read."""
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ValueError("service hours need a timezone-aware time")
        return ServiceMoment(
            schedule=self.schedule,
            instant=instant.astimezone(UTC),
            local=instant.astimezone(self._tz),
        )


def default_service_hours(clock: Clock = utc_now) -> ServiceHours:
    """What the server uses when nothing else is injected: Baratie's schedule on the
    real clock in India Standard Time. Tests that are not about hours replace it
    (``tests/conftest.py``); a component handed ``ServiceHours`` explicitly keeps it."""
    return ServiceHours(SERVICE_SCHEDULE, clock=clock)


def resolve(hours: ServiceHours | None) -> ServiceHours:
    """``hours``, or the default, looked up at call time (see ``default_service_hours``)."""
    # The global is looked up when called, so a test can replace ``default_service_hours``.
    return hours if hours is not None else default_service_hours()


# --- Plain data for tool results, the graph state and responses ----------------------------


class DishHours(TypedDict):
    periods: list[str]  # service IDs that serve the dish
    served_now: bool
    hours_text: str  # "the morning menu (7:00 AM to 11:00 AM)"
    next_period: str | None  # the service it is next served at, when not now
    next_served_at: str | None  # ISO 8601, restaurant time
    next_text: str | None  # "7:00 AM tomorrow"
    # ISO 8601, restaurant time: when it stops being served (back-to-back services
    # count as one); None while not served, or when it is served around the clock.
    served_until: str | None


class ClockData(TypedDict):
    timezone: str
    instant: str  # ISO 8601, UTC
    local_time: str  # ISO 8601 with the +05:30 offset
    time_text: str  # "2:30 PM"
    day_text: str  # "Wednesday 30 December"
    phase: str  # Phase
    period: str | None
    period_label: str | None
    period_until: str | None  # "4:00 PM", or "7:00 AM tomorrow" across midnight
    period_ends_at: str | None  # ISO 8601, restaurant time: the running service's end
    period_demo: bool  # the running service is demo hours (overnight)
    always_open: bool  # the services cover the whole day: orders around the clock
    ordering_open: bool
    dining_open: bool
    first_order: str  # "7:00 AM"
    last_orders: str  # "10:30 PM"
    dining_closes: str  # "11:00 PM"
    next_period: str | None  # when ordering is closed: the service that opens next
    next_opening: str | None  # ISO 8601, restaurant time
    next_opening_text: str | None  # "7:00 AM tomorrow"


def _spans(periods: list[ServicePeriod]) -> list[tuple[int, int]]:
    """The periods' times with back-to-back services joined, also across midnight:
    night and overnight are one span, 7:00 PM to 7:00 AM."""
    spans: list[list[int]] = []
    for period in sorted(periods, key=lambda item: item.start):
        if spans and spans[-1][1] == period.start:
            spans[-1][1] = period.end
        else:
            spans.append([period.start, period.end])
    if len(spans) > 1 and spans[-1][1] - MINUTES_PER_DAY == spans[0][0]:
        first = spans.pop(0)
        spans[-1][1] = first[1] + MINUTES_PER_DAY
    return [(start, end) for start, end in spans]


def period_phrase(schedule: ServiceSchedule, period_ids: Iterable[str]) -> str:
    """ "the morning menu (7:00 AM to 11:00 AM)", "the afternoon, night and overnight menus
    (11:00 AM to 4:00 PM and 7:00 PM to 7:00 AM)" or "every menu (open 24 hours)"."""
    wanted = set(period_ids)
    periods = [period for period in schedule.periods if period.id in wanted]
    if not periods:
        return "no menu"
    if len(schedule.periods) == 1:
        return "the menu all day"
    if len(periods) == len(schedule.periods):
        if schedule.always_open:
            return "every menu (open 24 hours)"
        first, last = clock_text(schedule.first_order), clock_text(schedule.last_order)
        return f"every menu ({first} to {last})"

    def joined(items: list[str]) -> str:
        return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"

    names = joined([period.label.lower() for period in periods])
    times = joined([f"{clock_text(start)} to {_until_text(end)}" for start, end in _spans(periods)])
    return f"the {names} {'menu' if len(periods) == 1 else 'menus'} ({times})"


def dish_hours(moment: ServiceMoment, food_id: str) -> DishHours:
    schedule = moment.schedule
    periods = [period.id for period in schedule.periods_of(food_id)]
    window = moment.window(food_id)
    served = moment.served(food_id)
    upcoming = window if window is not None and not served else None
    until = moment.served_until(food_id)
    return DishHours(
        periods=periods,
        served_now=served,
        hours_text=period_phrase(schedule, periods),
        next_period=upcoming.period.id if upcoming else None,
        next_served_at=upcoming.starts_at.isoformat() if upcoming else None,
        next_text=moment.when(upcoming.starts_at) if upcoming else None,
        served_until=until.isoformat() if until else None,
    )


def clock_data(moment: ServiceMoment) -> ClockData:
    schedule = moment.schedule
    period = moment.period
    opening = moment.next_opening()
    current = moment.current_window()
    until = None
    if period is not None and current is not None:
        tomorrow = current.ends_at.date() != moment.local.date()
        until = f"{period.until_text} tomorrow" if tomorrow else period.until_text
    return ClockData(
        timezone=TIMEZONE_NAME,
        instant=moment.instant.isoformat().replace("+00:00", "Z"),
        local_time=moment.local.isoformat(),
        time_text=clock_text(moment.minute_of_day),
        day_text=f"{moment.local:%A} {moment.local.day} {moment.local:%B}",
        phase=moment.phase,
        period=period.id if period else None,
        period_label=period.label if period else None,
        period_until=until,
        period_ends_at=current.ends_at.isoformat() if current is not None else None,
        period_demo=bool(period and period.demo),
        always_open=schedule.always_open,
        ordering_open=moment.ordering_open,
        dining_open=moment.dining_open,
        first_order=clock_text(schedule.first_order),
        last_orders=clock_text(schedule.last_order),
        dining_closes=clock_text(schedule.dining_closes),
        next_period=opening.period.id if opening else None,
        next_opening=opening.starts_at.isoformat() if opening else None,
        next_opening_text=moment.when(opening.starts_at) if opening else None,
    )


def clock_summary(clock: Mapping[str, object]) -> str:
    """The workflow history's code-written summary of a clock reading (no customer text)."""
    local = str(clock.get("local_time", ""))
    hhmm = local[11:16] if len(local) >= 16 else "?"
    service = clock.get("period") or clock.get("phase") or "unknown"
    state = "ordering open" if clock.get("ordering_open") else "ordering closed"
    return f"server clock {hhmm} {TIMEZONE_NAME}: {service}, {state}"


def not_served_text(moment: ServiceMoment, food_id: str, name: str) -> str:
    """Why a dish cannot be ordered now, and when it can: fixed text from the schedule."""
    hours = dish_hours(moment, food_id)
    now = clock_text(moment.minute_of_day)
    if not moment.ordering_open:
        opening = moment.next_opening()
        again = f" Orders start again at {moment.when(opening.starts_at)}." if opening else ""
        return (
            f"It's {now} at Baratie and the kitchen has stopped taking orders "
            f"(last orders {clock_text(moment.schedule.last_order)}).{again}"
        )
    later = f" It's next served from {hours['next_text']}." if hours["next_text"] else ""
    return f"{name} is on {hours['hours_text']}, and it's {now} now.{later}"
