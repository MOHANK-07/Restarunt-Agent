"""Knowledge generated from the menu seed, so it can never drift from the catalog.

Only catalog facts that do not change during service are used: name, section,
vegetarian mark, description, serving, spice level, best-seller badge and
search tags. Prices, availability, stock and waiting times are left out on
purpose: they come from the menu, inventory and kitchen tools at question time.

``ALLERGEN_TERMS`` lists ingredients that menu descriptions name and the
allergen group each belongs to. The generated chunks only repeat what the
descriptions say and always state that the information is not verified.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from app.rag.text import raw_tokens
from app.seed import MENU_SEED, MenuSeed

MENU_DOC_ID = "menu_information"
MENU_DOC_TITLE = "Menu"
ALLERGEN_MENTIONS_DOC_ID = "allergens_named_in_menu"
ALLERGEN_MENTIONS_DOC_TITLE = "Allergens named in menu descriptions"

# The frontend's labels (src/types/menu.ts CATEGORY_LABELS).
CATEGORY_LABELS: dict[str, str] = {
    "breakfast": "Breakfast",
    "starters": "Starters",
    "main-course": "Main Course",
    "biryani": "Biryani",
    "side-dishes": "Side Dishes",
    "beverages": "Beverages",
    "desserts": "Desserts",
}
SPICE_LABELS = ("not spicy", "mild", "medium", "hot")


@dataclass(frozen=True, slots=True)
class AllergenGroup:
    id: str
    label: str
    # Description words (folded, before stemming) that name an ingredient of this group.
    words: tuple[str, ...]


ALLERGEN_TERMS: tuple[AllergenGroup, ...] = (
    AllergenGroup("tree-nuts", "tree nuts", ("cashew", "almond", "almonds")),
    AllergenGroup("milk", "milk and dairy", ("milk", "milky", "ghee", "curd", "paneer", "butter")),
    AllergenGroup("wheat", "wheat (gluten)", ("wheat",)),
    AllergenGroup("egg", "egg", ("egg", "eggs")),
    AllergenGroup("fish", "fish", ("fish",)),
    AllergenGroup("shellfish", "shellfish", ("prawn", "prawns")),
    AllergenGroup("soy", "soy", ("soy",)),
    AllergenGroup("coconut", "coconut", ("coconut",)),
)


@dataclass(frozen=True, slots=True)
class GeneratedSection:
    doc_id: str
    doc_title: str
    anchor: str
    heading: str
    text: str
    topic: str
    food_ids: tuple[str, ...] = ()
    category: str | None = None
    food_type: str | None = None
    safety: bool = False


def food_type_label(food_type: str) -> str:
    return "vegetarian" if food_type == "veg" else "non-vegetarian"


def named_allergens(item: MenuSeed) -> dict[str, tuple[str, ...]]:
    """Allergen group id -> the words in the dish's name or description that name it."""
    words = raw_tokens(f"{item.name} {item.description}")
    found: dict[str, tuple[str, ...]] = {}
    for group in ALLERGEN_TERMS:
        hits = tuple(dict.fromkeys(word for word in words if word in group.words))
        if hits:
            found[group.id] = hits
    return found


def _names(items: Iterable[MenuSeed]) -> str:
    names = [item.name for item in items]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def dish_text(item: MenuSeed) -> str:
    spice = item.spice_level
    parts = [
        f"{item.name} is a {food_type_label(item.food_type)} dish in the "
        f"{CATEGORY_LABELS[item.category]} section of the menu.",
        item.description,
        f"One serving: {item.serving_unit}.",
        f"Spice level {spice} of 3 ({SPICE_LABELS[spice]}).",
    ]
    if item.is_best_seller:
        parts.append("It is one of Baratie's best sellers.")
    if item.tags:
        parts.append(f"Also searched as: {', '.join(item.tags)}.")
    return " ".join(parts)


def menu_sections(menu: tuple[MenuSeed, ...] = MENU_SEED) -> tuple[GeneratedSection, ...]:
    sections: list[GeneratedSection] = []
    for item in menu:
        sections.append(
            GeneratedSection(
                doc_id=MENU_DOC_ID,
                doc_title=MENU_DOC_TITLE,
                anchor=item.id,
                heading=item.name,
                text=dish_text(item),
                topic="menu",
                food_ids=(item.id,),
                category=item.category,
                food_type=item.food_type,
            )
        )
    for category, label in CATEGORY_LABELS.items():
        items = [item for item in menu if item.category == category]
        veg = [item for item in items if item.food_type == "veg"]
        non_veg = [item for item in items if item.food_type != "veg"]
        if not non_veg:
            marks = f"All {len(items)} are vegetarian."
        elif not veg:
            marks = f"All {len(items)} are non-vegetarian."
        else:
            marks = f"Vegetarian: {_names(veg)}. Non-vegetarian: {_names(non_veg)}."
        sections.append(
            GeneratedSection(
                doc_id=MENU_DOC_ID,
                doc_title=MENU_DOC_TITLE,
                anchor=f"section-{category}",
                heading=f"{label} section",
                text=(
                    f"The {label} section of the menu has {len(items)} dishes: "
                    f"{_names(items)}. {marks}"
                ),
                topic="menu",
                food_ids=tuple(item.id for item in items),
                category=category,
            )
        )
    for food_type in ("veg", "non-veg"):
        items = [item for item in menu if item.food_type == food_type]
        label = food_type_label(food_type)
        sections.append(
            GeneratedSection(
                doc_id=MENU_DOC_ID,
                doc_title=MENU_DOC_TITLE,
                anchor=f"{food_type}-dishes",
                heading=f"{label.capitalize()} dishes",
                text=f"The menu has {len(items)} {label} dishes: {_names(items)}.",
                topic="menu",
                food_ids=tuple(item.id for item in items),
                food_type=food_type,
            )
        )
    best = [item for item in menu if item.is_best_seller]
    sections.append(
        GeneratedSection(
            doc_id=MENU_DOC_ID,
            doc_title=MENU_DOC_TITLE,
            anchor="best-sellers",
            heading="Best sellers",
            text=f"Dishes marked as best sellers on the menu: {_names(best)}.",
            topic="menu",
            food_ids=tuple(item.id for item in best),
        )
    )
    levels = []
    for level in (3, 2, 1, 0):
        items = [item for item in menu if item.spice_level == level]
        if items:
            levels.append(f"Spice level {level} ({SPICE_LABELS[level]}): {_names(items)}.")
    sections.append(
        GeneratedSection(
            doc_id=MENU_DOC_ID,
            doc_title=MENU_DOC_TITLE,
            anchor="spice-levels",
            heading="Spice levels of the dishes",
            text="Spice levels shown on the menu, from 0 to 3. " + " ".join(levels),
            topic="menu",
        )
    )
    return tuple(sections)


def allergen_mention_sections(
    menu: tuple[MenuSeed, ...] = MENU_SEED,
) -> tuple[GeneratedSection, ...]:
    sections: list[GeneratedSection] = []
    mentions = {item.id: named_allergens(item) for item in menu}
    for group in ALLERGEN_TERMS:
        items = [item for item in menu if group.id in mentions[item.id]]
        if not items:
            continue
        listed = ", ".join(
            f"{item.name} ({', '.join(mentions[item.id][group.id])})" for item in items
        )
        sections.append(
            GeneratedSection(
                doc_id=ALLERGEN_MENTIONS_DOC_ID,
                doc_title=ALLERGEN_MENTIONS_DOC_TITLE,
                anchor=group.id,
                heading=f"Dishes whose descriptions name {group.label}",
                text=(
                    f"Menu descriptions that name {group.label}: {listed}. Other dishes may "
                    f"also contain {group.label}. This list only repeats the menu descriptions; "
                    "it is not verified allergen information, and cross-contact is possible."
                ),
                topic="allergen",
                food_ids=tuple(item.id for item in items),
                safety=True,
            )
        )
    return tuple(sections)
