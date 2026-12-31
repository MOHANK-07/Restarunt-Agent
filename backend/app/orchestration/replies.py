"""The decision step: combine branch results into one reply, without a model call.

Every number in a reply (prices, servings, minutes, spice levels) is copied from
a tool result, and every knowledge sentence from the cited answer or a cited
section of the knowledge base. Operations that are not available yet say so;
nothing claims an order, a request or a check that did not happen.

Allergy notices follow ``app.rag.answer``: allergen information is not verified,
so the fixed notice is added whenever the guest has mentioned an allergy and
dishes are shown, and recommendations say which dishes were left out because
their descriptions name the allergen, never that the others are safe. Weather is
always named with its source: live, scripted, an assumed fallback, or the
condition the guest asked about.

Times come from the turn's server clock reading (``app.service_hours.ClockData``)
and each dish's service hours from the kitchen tools that used that reading. A dish
outside its hours is said to be not served now, with the menus it is on, when it is
next served and dishes served now instead (already filtered for the guest's
vegetarian preference and allergies; none are offered for an unverified diet).
While the kitchen is not taking orders, every order-related reply says so first.
"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import cast

from app.kitchen import LineStatus
from app.orchestration.criteria import QUICK_MINUTES
from app.orchestration.recommend import RecommendationData, WeatherUse
from app.orchestration.state import (
    BranchResult,
    Choice,
    Constraints,
    Criteria,
    Intent,
    Plan,
    Reply,
    TurnStatus,
    diets_of,
)
from app.orchestration.supervisor import (
    CLARIFY_UNCLEAR,
    GROUP_NOTE_START,
    SERVICE_LABELS,
    diet_names,
)
from app.orchestration.tools import (
    AvailabilityData,
    DishAvailability,
    DraftData,
    KnowledgeData,
    MenuData,
    OrdersData,
    ServiceData,
    named_in,
)
from app.orchestration.weather import WeatherInfo
from app.rag.answer import SAFETY_NOTICE
from app.rag.corpus import Corpus
from app.rag.menu_knowledge import ALLERGEN_TERMS, SPICE_LABELS
from app.service_hours import ClockData, clock_text

HOURS_SOURCE = "service_hours#service-times"

GREETING = (
    "Hello, I'm Aaru, Baratie's assistant. I can suggest dishes, check whether a dish is "
    "available and how long it takes, show menu dishes and prices, and answer questions "
    "about the restaurant."
)
DEFERRED_TEXT: dict[str, str] = {
    "order": "I can't place orders from the chat, so nothing was ordered. Review your order "
    "and press Confirm when you're ready; your draft is kept for the review.",
    "order_change": "I can't change placed orders from the chat, so nothing was changed.",
}
STAGE_TEXT: dict[str, str] = {
    "received": "received by the kitchen",
    "preparing": "being prepared",
    "almost_ready": "almost ready",
    "ready": "ready",
}
CONVERSATION_TEXT: dict[str, str] = {
    "greeting": GREETING,
    "thanks": "You're welcome! Let me know if you'd like anything else.",
    "goodbye": "Thank you for dining at Baratie. Enjoy your meal!",
    "off_topic": (
        "I can only help with Baratie: suggestions, dishes, your draft order, table service "
        "and questions about the restaurant."
    ),
}
DRAFT_BASIS = (
    "Nothing has been ordered: availability and waiting time are checked when you review the order."
)
SERVICE_PROBLEMS: dict[str, str] = {
    "table_required": "Please choose your table first, so a staff member knows where to come.",
    "limit_reached": (
        "This visit has sent as many service requests as the demo allows. Please ask a staff "
        "member."
    ),
    "key_conflict": "That request could not be recorded. Please try again.",
}
FAILED_TEXT: dict[str, str] = {
    "availability": "I couldn't check the kitchen just now. Please try again.",
    "menu": "I couldn't look up the menu just now. Please try again.",
    "knowledge": "I couldn't look that up in Baratie's information just now.",
    "weather": "I couldn't check the weather just now.",
    "recommendation": "I couldn't put suggestions together just now. Please try again.",
    "draft": "I couldn't update your draft just now. Please try again.",
    "service": "I couldn't send that request just now. Please ask a staff member.",
    "orders": "I couldn't check your order just now. Please try again.",
}
RECOMMENDATION_FOOTER = (
    "Prices are from the menu and times are the kitchen's current estimates, one serving "
    "each. Choose an option to review it before ordering; nothing has been ordered."
)
SPICE_SOURCE = "restaurant_faq#spice-levels"
DIET_SOURCE = "dietary_information#veg-marks"
ALLERGY_SOURCES = ("allergens#not-verified", "allergens#what-to-do")
_ALLERGEN_NAMES = {
    "peanut": "peanuts",
    "tree-nuts": "tree nuts",
    "milk": "milk and dairy",
    "wheat": "wheat (gluten)",
    "egg": "egg",
    "fish": "fish",
    "shellfish": "shellfish",
    "soy": "soy",
    "sesame": "sesame",
    "mustard": "mustard",
    "coconut": "coconut",
}
_COURSE_NAMES = {
    "breakfast": "breakfast",
    "snack": "a snack",
    "main": "a main course",
    "biryani": "biryani",
    "side": "a side dish",
    "drink": "a drink",
    "dessert": "a dessert",
}
_SPICE_TEXT = {
    (None, 0): "not spicy",
    (None, 1): "mild or not spicy",
    (2, None): "spicy",
    (3, None): "very spicy",
    (2, 2): "medium spicy",
}


def _orders_text(data: OrdersData) -> str:
    """Order status from the session's own orders. Simulated, and only what was read."""
    sentences: list[str] = []
    if data["unknown_order"]:
        sentences.append("I can't find that order in this visit.")
    for order in data["orders"]:
        stage = STAGE_TEXT.get(order["stage"], order["stage"])
        left = (
            f", about {_minutes(order['minutes_remaining'])} to go"
            if order["stage"] != "ready"
            else ""
        )
        sentences.append(
            f"Order {order['order_id']} ({_servings(order['total_servings'])}, "
            f"{rupees(order['total_paise'])}) is {stage}{left}."
        )
    if not data["orders"] and not data["unknown_order"]:
        sentences.append("You haven't placed an order in this visit yet.")
    review = data["review"]
    if review is not None:
        waiting = (
            "is ready for you to confirm"
            if review["status"] == "ready_to_confirm"
            else "is waiting for your choices"
        )
        sentences.append(
            f"Your order review ({rupees(review['total_paise'])}) {waiting}; "
            "nothing is ordered until you press Confirm."
        )
    if data["orders"]:
        sentences.append("Kitchen progress is simulated for this demo.")
    return " ".join(sentences)


def rupees(paise: int) -> str:
    whole, part = divmod(paise, 100)
    return f"₹{whole:,}" if part == 0 else f"₹{whole:,}.{part:02d}"


def _servings(count: int) -> str:
    return f"{count} serving" if count == 1 else f"{count} servings"


def _minutes(count: int) -> str:
    return f"{count} minute" if count == 1 else f"{count} minutes"


def _join(items: Sequence[str], word: str = "and") -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} {word} {items[-1]}"


# --- Kitchen and menu ---------------------------------------------------------------------


def _time_of(iso: str | None) -> str | None:
    if not iso:
        return None
    local = datetime.fromisoformat(iso)
    return clock_text(local.hour * 60 + local.minute)


def _not_served(name: str, hours: Mapping[str, object]) -> str:
    text = f"{name}: not served now. It's on {hours['hours_text']}."
    if hours.get("next_text"):
        text += f" Next served from {hours['next_text']}."
    return text


def _dish_availability(dish: DishAvailability, *, diet_checked: bool = True) -> str:
    name, status, asked, minutes = dish["name"], dish["status"], dish["servings"], dish["minutes"]
    hours = dish.get("hours")
    if hours is not None and not hours["served_now"]:
        text = _not_served(name, hours)
        alternatives = [alt["name"] for alt in dish.get("alternatives") or []]
        if alternatives and diet_checked:
            text += f" Served now instead: {_join(alternatives)}."
        return text
    if status == LineStatus.AVAILABLE and minutes is not None:
        return f"{name}: available, {_servings(asked)} in about {_minutes(minutes)}."
    if status == LineStatus.PARTIALLY_READY and minutes is not None:
        return (
            f"{name}: {dish['ready_servings']} of {_servings(asked)} ready now; "
            f"all of them in about {_minutes(minutes)}."
        )
    if status == LineStatus.INSUFFICIENT:
        return f"{name}: only {_servings(dish['max_servings'])} can be served right now."
    if status == LineStatus.SOLD_OUT:
        return f"{name}: sold out right now."
    return f"{name}: not available right now."


def _availability_text(data: AvailabilityData, *, diet_checked: bool = True) -> str:
    return "\n".join(_dish_availability(dish, diet_checked=diet_checked) for dish in data["dishes"])


def _dish_hours_text(data: AvailabilityData) -> str:
    """For "when is it served?": each dish's menus, and whether it is served now."""
    lines = []
    for dish in data["dishes"]:
        hours = dish.get("hours")
        if hours is None or not hours["served_now"]:
            continue  # the availability line says when it is served
        until = _time_of(hours.get("served_until"))
        now = f", and it's being served now (until {until})" if until else ""
        lines.append(f"{dish['name']} is on {hours['hours_text']}{now}.")
    return "\n".join(lines)


def service_text(clock: ClockData) -> str:
    """The service running at the clock reading, or when orders start again."""
    if clock["ordering_open"]:
        label = (clock["period_label"] or "").lower()
        demo = (
            " (demo hours: the night menu, kept open overnight so the demo can be tried at "
            "any time)"
            if clock.get("period_demo")
            else ""
        )
        if clock.get("always_open"):
            return (
                f"The {label} menu{demo} is being served until {clock['period_until']}, and "
                "the kitchen takes orders around the clock."
            )
        return (
            f"The {label} menu is being served until {clock['period_until']}, and the kitchen "
            f"takes orders until {clock['last_orders']}."
        )
    again = (
        f" Orders start again at {clock['next_opening_text']}."
        if clock["next_opening_text"]
        else ""
    )
    if clock["phase"] == "last_orders_passed":
        return (
            f"The kitchen stopped taking orders at {clock['last_orders']}; the dining room is "
            f"open until {clock['dining_closes']}.{again}"
        )
    return (
        f"Baratie is closed now: the dining room opens at {clock['first_order']} and closes "
        f"at {clock['dining_closes']}.{again}"
    )


def hours_answer(question: str, clock: ClockData) -> str:
    """The answer to a time or "are you open" question, from the clock reading alone."""
    now = f"It's {clock['time_text']} on {clock['day_text']} at Baratie (India Standard Time)."
    if question == "open":
        verdict = (
            "Yes, we're open and taking orders."
            if clock["ordering_open"]
            else "We're not taking orders right now."
        )
        return f"{verdict} {now} {service_text(clock)}"
    return f"{now} {service_text(clock)}"


def closed_text(clock: ClockData) -> str:
    """Said first in every order-related reply while the kitchen is not taking orders."""
    return f"It's {clock['time_text']} at Baratie. {service_text(clock)}"


def _menu_text(data: MenuData) -> str:
    dishes = data["dishes"]
    period = (data.get("filters") or {}).get("period")
    if not dishes:
        if data.get("no_service"):
            return "No menu is being served right now, so there is nothing to order yet."
        return "No dishes on the menu match that."
    lines = []
    if period and (label := data.get("period_text")):
        lines.append(f"From {label}:")
    for dish in dishes:
        hours = dish.get("hours")
        if hours is not None and not hours["served_now"]:
            later = f", next from {hours['next_text']}" if hours.get("next_text") else ""
            state = f"not served now{later}"
        else:
            state = "available now" if dish["available"] else "not available right now"
        lines.append(
            f"{dish['name']} ({dish['food_type']}, {dish['serving_unit'].lower()}): "
            f"{rupees(dish['price_paise'])}, {state}."
        )
    if data["total"] > len(dishes):
        lines.append(f"…and {data['total'] - len(dishes)} more.")
    return "\n".join(lines)


_GROUP_LABELS = {group.id: group.label for group in ALLERGEN_TERMS}


def menu_allergy_text(data: MenuData, constraints: Constraints) -> str:
    """Which listed dishes were left out for a stated allergy, and which shown dishes (named
    by the guest) name one. Never says that any dish is safe."""
    parts = []
    excluded = data.get("allergy_excluded") or []
    if excluded:
        allergies = constraints["allergies"]
        names = _join([_ALLERGEN_NAMES[name] for name in allergies])
        parts.append(
            f"Because you told me about an allergy to {names}, I left out "
            f"{_join(excluded)}: {'its' if len(excluded) == 1 else 'their'} menu "
            f"{'description names' if len(excluded) == 1 else 'descriptions name'} "
            f"{'it' if len(allergies) == 1 else 'one of them'}. Menu descriptions are not "
            "complete ingredient lists, so the dishes shown are not confirmed free of it."
        )
    for dish in data["dishes"]:
        if named := dish.get("named_allergens"):
            labels = _join([_GROUP_LABELS.get(group, group) for group in named])
            parts.append(f"{dish['name']}'s menu description names {labels}.")
    return " ".join(parts)


def draft_conflict_text(
    data: DraftData, plan: Plan, constraints: Constraints, corpus: Corpus
) -> str:
    """For dishes the guest added by name: which stated allergens their menu descriptions
    name, and that a stated diet is not verified. The change is kept; nothing is called safe."""
    added = [op["food_id"] for op in plan["draft_ops"] if op["kind"] in ("add", "set")]
    in_draft = {line["food_id"] for line in data["lines"]}
    dishes = [corpus.dishes[food_id] for food_id in dict.fromkeys(added) if food_id in in_draft]
    if not dishes:
        return ""
    parts = []
    allergies = set(constraints["allergies"])
    for dish in dishes:
        named = sorted(allergies & set(named_in(dish.name, dish.description, dish.tags)[0]))
        if named:
            labels = _join([_GROUP_LABELS.get(group, group) for group in named])
            parts.append(
                f"{dish.name}'s menu description names {labels}, which you told me you're "
                "allergic to."
            )
    if diets := diets_of(constraints):
        names = _join([dish.name for dish in dishes])
        parts.append(
            f"Baratie doesn't verify dishes for your {diet_names(diets)} diet, so please check "
            f"{names} with a staff member before you order."
        )
    return " ".join(parts)


def _aspect_text(data: MenuData, aspect: str) -> str:
    lines = []
    for dish in data["dishes"]:
        if aspect == "spice":
            level = dish["spice_level"]
            lines.append(f"{dish['name']}: spice level {level} of 3 ({SPICE_LABELS[level]}).")
        else:
            mark = "vegetarian" if dish["food_type"] == "veg" else "non-vegetarian"
            lines.append(f"{dish['name']} is marked {mark}.")
    return "\n".join(lines)


def _knowledge_text(data: KnowledgeData) -> str:
    text, references = data["text"], data["references"]
    if not text:
        return ""
    return f"{text}\n{references}" if references else text


# --- Weather and recommendations ----------------------------------------------------------


def weather_text(info: WeatherInfo) -> str:
    if info["source"] == "live":
        details = [part for part in (info["description"],) if part]
        if info["temperature_c"] is not None:
            details.append(f"{info['temperature_c']:g} °C")
        observed = info["observed_at"] or ""
        when = f" as of {observed.split('T')[-1]} local time" if observed else ""
        return (
            f"Near the restaurant it is {info['condition']} ({', '.join(details)}){when}, "
            f"according to {info['label']}."
        )
    if info["source"] == "scripted":
        return f"The weather is {info['condition']} ({info['label']})."
    return (
        f"I couldn't get live weather, so I'm assuming {info['condition']} weather. "
        f"This is {info['label']}."
    )


def _weather_intro(use: WeatherUse | None, criteria: Criteria, relaxed: bool) -> str:
    if use is None:
        if criteria["use_current_weather"]:
            return "I couldn't check the weather, so these suggestions don't take it into account."
        return ""
    condition = use["condition"]
    if use["source"] == "request":
        intro = f"For {condition} weather, as you asked."
    elif use["source"] == "fallback":
        intro = (
            f"I couldn't get live weather, so I assumed {condition} weather "
            "(fallback weather, not a reading)."
        )
    else:
        intro = f"The weather is {condition} ({use['label']})."
    if relaxed:
        intro += f" None of the usual picks for {condition} weather fit, so here are other options."
    return intro


def _spice_text(criteria: Criteria) -> str | None:
    low, high = criteria["spice_min"], criteria["spice_max"]
    if low is None and high is None:
        return None
    if (low, high) in _SPICE_TEXT:
        return _SPICE_TEXT[(low, high)]
    if low is None:
        return f"spice level {high} or less"
    if high is None:
        return f"spice level {low} or more"
    return f"spice level {low} to {high}"


def criteria_summary(criteria: Criteria) -> str:
    """What was looked for, in the guest's terms."""
    parts: list[str] = []
    if criteria["courses"]:
        parts.append(_join([_COURSE_NAMES[course] for course in criteria["courses"]], "or"))
    if (spice := _spice_text(criteria)) is not None:
        if "spice" in criteria["preferences"]:
            spice += " (your spice preference)"
        parts.append(spice)
    if criteria["food_type"]:
        diet = "vegetarian" if criteria["food_type"] == "veg" else "non-vegetarian"
        if "veg" in criteria["preferences"]:
            diet += " (as you told me earlier)"
        parts.append(diet)
    if criteria["temperature"]:
        parts.append(f"a {criteria['temperature']} drink or dessert")
    if criteria["ingredients"]:
        parts.append(f"with {_join(criteria['ingredients'], 'or')}")
    if criteria["avoid"]:
        parts.append(f"without {_join(criteria['avoid'], 'or')} in the menu description")
    if (price := criteria["price"]) is not None:
        parts.append(f"{'up to' if price['inclusive'] else 'under'} {rupees(price['value'])}")
    if (time := criteria["time"]) is not None:
        word = "within" if time["inclusive"] else "in under"
        parts.append(f"ready {word} {_minutes(time['value'])}")
    elif criteria["quick"]:
        parts.append(f"quick (ready within {_minutes(QUICK_MINUTES)})")
    if criteria["exclude"]:
        parts.append("different from what I suggested before")
    return ", ".join(parts)


def _choice_text(choice: Choice) -> str:
    names = " with ".join(line["name"] for line in choice["lines"])
    if choice["kind"] == "dish":
        text = f"{choice['id']}. {names}: {rupees(choice['total_paise'])}, about "
        text += f"{_minutes(choice['minutes'])}."
    else:
        text = f"{choice['id']}. {names}: {rupees(choice['total_paise'])} in total, all served "
        text += f"in about {_minutes(choice['minutes'])}."
    if choice["reasons"]:
        reasons = "; ".join(choice["reasons"])
        text += f" {reasons[0].upper()}{reasons[1:]}."
    return text


def _over(criteria: Criteria, kind: str, value: int) -> str:
    """ "costs ₹150, more than ₹100" or "takes about 17 minutes, which is not under 15 minutes"."""
    shown = rupees(value) if kind == "price" else f"about {_minutes(value)}"
    verb = "costs" if kind == "price" else "takes"
    limit = criteria["price"] if kind == "price" else criteria["time"]
    if limit is None:  # "quick" without a number
        return f"{verb} {shown}, longer than {_minutes(QUICK_MINUTES)}"
    bound = rupees(limit["value"]) if kind == "price" else _minutes(limit["value"])
    if limit["inclusive"]:
        return f"{verb} {shown}, more than {bound}"
    return f"{verb} {shown}, which is not under {bound}"


def _misses_text(data: RecommendationData) -> list[str]:
    criteria = data["criteria"]
    lines = []
    for miss in data["near_misses"]:
        value = miss["total_paise"] if miss["misses"] == "price" else miss["minutes"]
        lines.append(
            f"{miss['name']} fits otherwise, but {_over(criteria, miss['misses'], value)}."
        )
    for dish in data["unavailable"]:
        hours = dish.get("hours")
        if hours:
            later = f" (next from {hours['next_text']})" if hours.get("next_text") else ""
            lines.append(
                f"{dish['name']} would fit, but it isn't served now: it's on "
                f"{hours['hours_text']}{later}."
            )
            continue
        state = "sold out" if dish["status"] == "sold_out" else "not available"
        lines.append(f"{dish['name']} would fit, but it is {state} right now.")
    return lines


def _allergy_text(data: RecommendationData, constraints: Constraints) -> str:
    if constraints["allergies"]:
        allergies = constraints["allergies"]
        names = _join([_ALLERGEN_NAMES[name] for name in allergies])
        text = f"Because you told me about an allergy to {names}, I left out dishes whose menu "
        text += f"descriptions name {'it' if len(allergies) == 1 else 'any of them'}"
        excluded = data["allergy_excluded"]
        text += f", such as {_join(excluded)}." if excluded else "."
        return text
    return "You mentioned an allergy but not which one, so I couldn't leave any dish out."


def _recommendation_text(
    data: RecommendationData, constraints: Constraints, clock: ClockData | None = None
) -> str:
    criteria = data["criteria"]
    summary = criteria_summary(criteria)
    parts = [_weather_intro(data["weather"], criteria, data["weather_relaxed"])]
    if clock is not None and clock["ordering_open"] and data["choices"]:
        label = (clock["period_label"] or "").lower()
        parts.append(f"It's {clock['time_text']}, so these are from the {label} menu.")
    if data["choices"]:
        parts.append(
            f"Here are suggestions ({summary}):" if summary else "Here are some suggestions:"
        )
        parts.append("\n".join(_choice_text(choice) for choice in data["choices"]))
        parts.extend(_misses_text(data))
    else:
        what = f": {summary}" if summary else ""
        if data["on_menu"] == 0:
            parts.append(f"Nothing on Baratie's menu matches all of this{what}.")
        else:
            parts.append(f"Nothing on the menu matches all of this right now{what}.")
        parts.extend(_misses_text(data))
        parts.append("Would you like me to try with fewer conditions?")
    if constraints["allergies"] or constraints["allergy_mentioned"]:
        parts.append(_allergy_text(data, constraints))
    if data["choices"]:
        parts.append(RECOMMENDATION_FOOTER)
    return "\n".join(part for part in parts if part)


# --- Composition --------------------------------------------------------------------------


def _citations(corpus: Corpus, chunk_ids: Sequence[str]) -> list[dict[str, object]]:
    return [
        {"id": chunk_id, "label": corpus.by_id[chunk_id].label}
        for chunk_id in chunk_ids
        if chunk_id in corpus.by_id
    ]


def _sources_line(citations: Sequence[Mapping[str, object]]) -> str:
    labels = list(dict.fromkeys(str(citation["label"]) for citation in citations))
    return f"Sources: {'; '.join(labels)}" if labels else ""


def _constraints_text(constraints: Constraints) -> str:
    parts = []
    if constraints["allergies"]:
        names = [_ALLERGEN_NAMES[name] for name in constraints["allergies"]]
        parts.append(f"I've noted your allergy to {', '.join(names)} for this visit.")
    elif constraints["allergy_mentioned"]:
        parts.append("I've noted that you have an allergy for this visit.")
    if constraints["food_type"] == "veg":
        parts.append("I'll suggest vegetarian dishes unless you ask otherwise.")
    if (spice := constraints["spice"]) is not None:
        parts.append(f"I'll keep to {spice.replace('_', ' ')} dishes unless you ask otherwise.")
    if diets := diets_of(constraints):
        parts.append(
            f"I've noted that you follow a {diet_names(diets)} diet for this visit. Baratie "
            "doesn't verify dishes for it, so I won't suggest dishes; a staff member can "
            "check them for you."
        )
    return " ".join(parts)


def _status(operations: Mapping[str, str]) -> TurnStatus:
    # Interpreting a message is how the turn was planned, not something the guest asked for.
    outcomes = {
        value for key, value in operations.items() if key not in ("clarification", "interpretation")
    }
    clarify = "clarification" in operations
    if not outcomes:
        return "needs_clarification" if clarify else "completed"
    if outcomes == {"completed"}:
        return "partial" if clarify else "completed"
    if "completed" in outcomes:
        return "partial"
    if outcomes == {"rejected"}:
        return "rejected"
    if outcomes == {"not_supported"}:
        return "not_supported"
    if outcomes <= {"rejected", "not_supported"}:
        return "rejected"
    return "failed"


def _draft_text(data: DraftData, plan: Plan, guest_count: int) -> str:
    if data["rejected"]:
        return f"{data['message']} Your draft was not changed."
    lines = [f"{line['name']}: {_servings(line['servings'])}, {rupees(line['subtotal_paise'])}"
             for line in data["lines"]]  # fmt: skip
    if data["replayed"]:
        head = "That change was already made."
    elif plan["selection"] is not None:
        head = (
            f"I added suggestion {plan['selection']['choice_id']} to your draft, one serving each."
        )
    elif not data["changed"]:
        head = "Your draft already looks like that."
    elif any(op["kind"] == "clear" for op in plan["draft_ops"]):
        head = "I cleared your draft."
    else:
        head = "I updated your draft."
    if not lines:
        return f"{head} Your draft is empty."
    body = "\n".join(lines)
    total = f"Total: {rupees(data['total_paise'])} for {_servings(data['total_servings'])}."
    parts = [head, f"Your draft:\n{body}\n{total}"]
    if plan["selection"] is not None and guest_count > 1:
        parts.append(
            f"You're seated as {guest_count} guests: tell me if you'd like more servings of "
            "anything."
        )
    parts.append(DRAFT_BASIS)
    return "\n".join(parts)


def _service_text(data: ServiceData) -> str:
    parts = []
    by_table: dict[str, list[str]] = {}
    repeated: list[tuple[str, str]] = []
    for record in data["records"]:
        label = SERVICE_LABELS[record["kind"]]
        table = record["table_id"].replace("T", "Table ")
        if record["already_requested"]:
            repeated.append((label, table))
        else:
            by_table.setdefault(table, []).append(label)
    for table, labels in by_table.items():
        parts.append(f"I've asked for {_join(labels)} at {table}.")
    for label, table in repeated:
        parts.append(f"{label[0].upper()}{label[1:]} was already requested for {table} just now.")
    if by_table:
        parts.append("This demo simulates service requests: no staff member is notified.")
    if data["problem"]:
        parts.append(SERVICE_PROBLEMS[data["problem"]])
    return " ".join(parts)


def _ordering_turn(plan: Plan) -> bool:
    """A turn about ordering food now: lookups, suggestions, additions, placing an order."""
    adds = any(op["kind"] in ("add", "set") for op in plan["draft_ops"])
    return bool(
        {"availability", "menu", "kitchen"} & set(plan["branches"])
        or plan["recommendation"] is not None
        or adds
        or "order" in plan["deferred"]
    )


def _ok(result: BranchResult | None) -> bool:
    return result is not None and result["status"] == "completed" and result["data"] is not None


def compose(
    plan: Plan,
    results: Mapping[str, BranchResult | None],
    constraints: Constraints,
    corpus: Corpus,
    *,
    guest_count: int = 1,
    clock: ClockData | None = None,
) -> Reply:
    """The reply to the guest and the outcome of every operation the plan named."""
    parts: list[str] = []
    operations: dict[str, str] = {}
    citations: list[dict[str, object]] = []  # cited by this reply's own sentences
    knowledge_citations: list[dict[str, object]] = []  # already listed in the answer's text
    shows_dishes = False
    notice_given = False
    hours_question = plan.get("hours")

    if clock is not None and hours_question in ("time", "open"):
        operations["service_hours"] = "completed"
        parts.append(hours_answer(hours_question, clock))
        citations += _citations(corpus, [HOURS_SOURCE])
    elif hours_question in ("time", "open"):
        operations["service_hours"] = "failed"
        parts.append("I couldn't check the time just now. Please try again.")
    elif clock is not None and not clock["ordering_open"] and _ordering_turn(plan):
        parts.append(closed_text(clock))
        citations += _citations(corpus, [HOURS_SOURCE])
    if future := plan.get("future_meal"):
        parts.append(future)
        citations += _citations(corpus, [HOURS_SOURCE])

    if plan["constraints_changed"]:
        parts.append(_constraints_text(constraints))
        operations["constraints"] = "completed"

    recommending = plan["recommendation"] is not None
    if "weather" in plan["branches"] and not recommending:
        weather = results.get("weather")
        operations["weather"] = "completed" if _ok(weather) else "failed"
        parts.append(
            weather_text(cast(WeatherInfo, weather["data"]))  # type: ignore[index]
            if _ok(weather)
            else FAILED_TEXT["weather"]
        )
    if recommending:
        if "weather" in plan["branches"]:
            operations["weather"] = "completed" if _ok(results.get("weather")) else "failed"
        result = results.get("recommendation")
        if _ok(result):
            operations["recommendation"] = "completed"
            data = cast(RecommendationData, result["data"])  # type: ignore[index]
            parts.append(_recommendation_text(data, constraints, clock))
            grouped = any(note.startswith(GROUP_NOTE_START) for note in plan["notes"])
            if data["choices"] and guest_count > 1 and not grouped:
                parts.append(
                    f"You're seated as {guest_count} guests and each suggestion is one serving: "
                    "after adding one, tell me how many servings you'd like."
                )
            shows_dishes = True
            notice_given = bool(constraints["allergies"] or constraints["allergy_mentioned"])
            if notice_given:
                parts.append(SAFETY_NOTICE)
                citations += _citations(corpus, ALLERGY_SOURCES)
            if _spice_text(data["criteria"]) is not None:
                citations += _citations(corpus, [SPICE_SOURCE])
        else:
            operations["recommendation"] = "failed"
            parts.append(FAILED_TEXT["recommendation"])

    for branch in ("availability", "menu", "knowledge"):
        if branch not in plan["branches"]:
            continue
        result = results.get(branch)
        if not _ok(result):
            operations[branch] = "failed"
            parts.append(FAILED_TEXT[branch])
            continue
        operations[branch] = "completed"
        assert result is not None and result["data"] is not None
        if branch == "availability":
            found = cast(AvailabilityData, result["data"])
            if hours_question == "dish" and (when := _dish_hours_text(found)):
                parts.append(when)
            parts.append(_availability_text(found, diet_checked=not diets_of(constraints)))
            shows_dishes = True
            if any(dish.get("hours") and not dish["hours"]["served_now"]  # type: ignore[index]
                   for dish in found["dishes"]) or hours_question == "dish":  # fmt: skip
                citations += _citations(corpus, [HOURS_SOURCE])
        elif branch == "menu":
            menu = cast(MenuData, result["data"])
            if plan["aspect"]:
                parts.append(_aspect_text(menu, plan["aspect"]))
                source = SPICE_SOURCE if plan["aspect"] == "spice" else DIET_SOURCE
                citations += _citations(corpus, [source])
            else:
                parts.append(_menu_text(menu))
                if menu["filters"].get("period"):
                    citations += _citations(corpus, [HOURS_SOURCE])
            if allergy_note := menu_allergy_text(menu, constraints):
                parts.append(allergy_note)
                citations += _citations(corpus, ALLERGY_SOURCES)
            # Leaving dishes out for an allergy is a statement about dishes: the notice follows.
            shows_dishes = bool(menu["dishes"] or menu.get("allergy_excluded"))
        else:
            knowledge = cast(KnowledgeData, result["data"])
            if text := _knowledge_text(knowledge):
                parts.append(text)
            notice_given = notice_given or knowledge["safety_notice"]
            knowledge_citations = [dict(citation) for citation in knowledge["citations"]]

    if plan["rejection"] is not None:
        operations["draft"] = "rejected"
        parts.append(plan["rejection"])
    if "draft" in plan["branches"]:
        result = results.get("draft")
        if _ok(result):
            data_draft = cast(DraftData, result["data"])  # type: ignore[index]
            operations["draft"] = "rejected" if data_draft["rejected"] else "completed"
            parts.append(_draft_text(data_draft, plan, guest_count))
            named = not data_draft["rejected"] and plan["selection"] is None
            if named and (conflict := draft_conflict_text(data_draft, plan, constraints, corpus)):
                parts.append(conflict)
                shows_dishes = True  # the allergen notice follows
                if constraints["allergies"]:
                    citations += _citations(corpus, ALLERGY_SOURCES)
        else:
            operations["draft"] = "failed"
            parts.append(FAILED_TEXT["draft"])
    if "service" in plan["branches"]:
        result = results.get("service")
        if _ok(result):
            data_service = cast(ServiceData, result["data"])  # type: ignore[index]
            recorded = bool(data_service["records"])
            operations["service_request"] = "completed" if recorded else "rejected"
            parts.append(_service_text(data_service))
        else:
            operations["service_request"] = "failed"
            parts.append(FAILED_TEXT["service"])

    if "orders" in plan["branches"]:
        result = results.get("orders")
        if _ok(result):
            operations["order_status"] = "completed"
            parts.append(_orders_text(cast(OrdersData, result["data"])))  # type: ignore[index]
        else:
            operations["order_status"] = "failed"
            parts.append(FAILED_TEXT["orders"])

    for operation in plan["deferred"]:
        operations[operation] = "not_supported"
        parts.append(DEFERRED_TEXT[operation])
    parts.extend(plan["notes"])
    if plan["conversation"] is not None:
        operations["conversation"] = "completed"
        parts.append(CONVERSATION_TEXT[plan["conversation"]])

    if plan["clarify"] is not None:
        operations["clarification"] = "completed"
        parts.append(plan["clarify"])

    if not parts and plan["intent"] == Intent.GENERAL_CONVERSATION:
        operations["conversation"] = "completed"
        parts.append(GREETING)
    if not parts:
        operations["clarification"] = "completed"
        parts.append(CLARIFY_UNCLEAR)

    allergy = bool(constraints["allergies"]) or constraints["allergy_mentioned"]
    if allergy and shows_dishes and not notice_given:
        parts.append(SAFETY_NOTICE)
    unique = list(
        {str(citation["id"]): citation for citation in (*knowledge_citations, *citations)}.values()
    )
    own = [citation for citation in citations if citation not in knowledge_citations]
    if own:
        parts.append(_sources_line(own))
    if plan["source"] == "model" or plan["reason"].startswith("model"):
        operations["interpretation"] = "completed"
    return Reply(
        status=_status(operations),
        text="\n\n".join(part for part in parts if part),
        citations=unique,
        operations=operations,
        suggested=list(plan["suggested"]),
    )


def failure_reply(operations: Sequence[str] = ()) -> Reply:
    """When the turn stopped (budget or time): nothing more is claimed."""
    return Reply(
        status="failed",
        text="Sorry, I couldn't finish that just now. Please try again.",
        citations=[],
        operations=dict.fromkeys(operations, "failed"),
        suggested=[],
    )
