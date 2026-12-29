import { CATEGORY_LABELS, FOOD_CATEGORIES, type FoodCategory, type FoodItem, type MenuFilters } from "@/types/menu";

function normalize(text: string): string {
  return text
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9\s]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function searchableText(item: FoodItem): string {
  return normalize(
    [item.name, CATEGORY_LABELS[item.category], item.description, item.foodType === "veg" ? "veg vegetarian" : "non veg", ...item.tags].join(" "),
  );
}

/** Every word of the query must appear somewhere in the dish's searchable text. */
export function matchesSearch(item: FoodItem, query: string): boolean {
  const words = normalize(query).split(" ").filter(Boolean);
  if (words.length === 0) return true;
  const haystack = searchableText(item);
  return words.every((word) => haystack.includes(word));
}

export function matchesFilters(item: FoodItem, filters: MenuFilters): boolean {
  if (filters.diet !== "all" && item.foodType !== filters.diet) return false;
  if (filters.categories.length > 0 && !filters.categories.includes(item.category)) return false;
  if (filters.bestSellersOnly && !item.isBestSeller) return false;
  return true;
}

export function filterMenu(menu: readonly FoodItem[], filters: MenuFilters, query: string): FoodItem[] {
  return menu.filter((item) => matchesFilters(item, filters) && matchesSearch(item, query));
}

export function groupByCategory(items: readonly FoodItem[]): { category: FoodCategory; items: FoodItem[] }[] {
  return FOOD_CATEGORIES.map((category) => ({
    category,
    items: items.filter((item) => item.category === category),
  })).filter((group) => group.items.length > 0);
}

export function hasActiveFilters(filters: MenuFilters): boolean {
  return filters.diet !== "all" || filters.categories.length > 0 || filters.bestSellersOnly;
}
