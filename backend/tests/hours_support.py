"""Test-only service schedules. The server never uses them.

``DAY_ONLY_SCHEDULE`` is Baratie's schedule without the overnight demo hours, so the
kitchen closes at night: the night menu runs to 10:30 PM inclusive (last orders), the
dining room stays open until 11:00 PM and is closed from then until 7:00 AM. It keeps
the closed-kitchen paths covered (``last_orders_passed``, ``closed``, ``ordering_closed``,
the next opening across midnight) now that the real schedule takes orders around the
clock. The browser journeys' backend offers it as ``day_only`` (scripts/e2e_server.py).
"""

from app.service_hours import (
    AFTERNOON,
    EVENING,
    MORNING,
    SERVICE_SCHEDULE,
    ServicePeriod,
    ServiceSchedule,
    minute,
)

# 10:30 PM is the last order minute, so the service ends just after it.
DAY_ONLY_NIGHT = ServicePeriod(
    "night", "Night", minute(19), minute(22, 31), "dinner: biryani, parotta and curries"
)

DAY_ONLY_SCHEDULE = ServiceSchedule(
    name="day_only",
    periods=(MORNING, AFTERNOON, EVENING, DAY_ONLY_NIGHT),
    dining_opens=minute(7),
    dining_closes=minute(23),
    dishes={
        food_id: tuple(period for period in served if period != "overnight")
        for food_id, served in SERVICE_SCHEDULE.dishes.items()
    },
)
