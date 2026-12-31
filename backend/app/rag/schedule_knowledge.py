"""Knowledge generated from the service schedule (``app.service_hours``), so the
answers about service times and each service's dishes can never drift from the
hours the kitchen enforces.

Only the schedule is used: no prices, stock or waiting times. What is served at
this very moment is not knowledge: the assistant reads the server's clock for it.
"""

from app.rag.menu_knowledge import GeneratedSection
from app.seed import MENU_SEED, MenuSeed
from app.service_hours import ServicePeriod, ServiceSchedule, clock_text

SCHEDULE_DOC_ID = "service_hours"
SCHEDULE_DOC_TITLE = "Service hours"
_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}


def _names(items: list[MenuSeed]) -> str:
    names = [item.name for item in items]
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _times(schedule: ServiceSchedule) -> str:
    parts = [
        f"the {period.label.lower()} menu from {period.start_text} to {period.until_text}"
        for period in schedule.periods
    ]
    return f"{', '.join(parts[:-1])} and {parts[-1]}" if len(parts) > 1 else parts[0]


def _source_of(schedule: ServiceSchedule, period: ServicePeriod) -> str:
    """The service whose dishes a demo service repeats exactly ("night")."""
    dishes = schedule.served_in(period.id)
    for other in schedule.periods:
        if other.id != period.id and schedule.served_in(other.id) == dishes:
            return other.label.lower()
    return "regular"


def schedule_sections(
    schedule: ServiceSchedule, menu: tuple[MenuSeed, ...] = MENU_SEED
) -> tuple[GeneratedSection, ...]:
    by_id = {item.id: item for item in menu}
    every = [by_id[food_id] for food_id in schedule.every_service() if food_id in by_id]
    first, last = clock_text(schedule.first_order), clock_text(schedule.last_order)
    count = _WORDS.get(len(schedule.periods), str(len(schedule.periods)))
    demo = [period for period in schedule.periods if period.demo]
    if schedule.always_open:
        hours = "The kitchen takes orders around the clock and the dining room never closes."
        if demo:
            hours += " " + " ".join(
                f"The {period.label.lower()} menu is demo hours: it serves exactly the "
                f"{_source_of(schedule, period)} menu, so the demo can be tried at any time "
                "of day."
                for period in demo
            )
        span = "around the clock"
    else:
        hours = (
            f"The kitchen takes its last orders at {last} and the dining room closes at "
            f"{clock_text(schedule.dining_closes)}."
        )
        span = f"from {first} to {last}"
    sections = [
        GeneratedSection(
            doc_id=SCHEDULE_DOC_ID,
            doc_title=SCHEDULE_DOC_TITLE,
            anchor="service-times",
            heading="Service times and menus of the day",
            text=(
                f"Baratie serves {count} menus a day, in India Standard Time (IST): "
                f"{_times(schedule)}. {hours} A dish can be ordered only while a menu that "
                "has it is being served. Aaru checks the restaurant's own clock for every "
                "order, so the time on your phone does not change what you can order."
            ),
            topic="policy",
        ),
        GeneratedSection(
            doc_id=SCHEDULE_DOC_ID,
            doc_title=SCHEDULE_DOC_TITLE,
            anchor="every-service",
            heading="Dishes served at every service, all day",
            text=(
                f"These dishes are on every menu, {span}: {_names(every)}. "
                "Every drink and every dessert is served all day."
            ),
            topic="policy",
            food_ids=tuple(item.id for item in every),
        ),
    ]
    for period in schedule.periods:
        items = [by_id[food_id] for food_id in schedule.served_in(period.id) if food_id in by_id]
        only = [item for item in items if schedule.dishes[item.id] == (period.id,)]
        text = (
            f"The {period.label.lower()} menu ({period.start_text} to {period.until_text}) is "
            f"{period.description}. It has {_names(items)}."
        )
        if only:
            text += f" Only the {period.label.lower()} menu has {_names(only)}."
        sections.append(
            GeneratedSection(
                doc_id=SCHEDULE_DOC_ID,
                doc_title=SCHEDULE_DOC_TITLE,
                anchor=f"{period.id}-menu",
                heading=f"{period.label} menu",
                text=text,
                topic="policy",
                food_ids=tuple(item.id for item in items),
            )
        )
    return tuple(sections)
