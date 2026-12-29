export type FoodType = "veg" | "non-veg";

export const FOOD_CATEGORIES = [
  "breakfast",
  "starters",
  "main-course",
  "biryani",
  "side-dishes",
  "beverages",
  "desserts",
] as const;

export type FoodCategory = (typeof FOOD_CATEGORIES)[number];

export const CATEGORY_LABELS: Record<FoodCategory, string> = {
  breakfast: "Breakfast",
  starters: "Starters",
  "main-course": "Main Course",
  biryani: "Biryani",
  "side-dishes": "Side Dishes",
  beverages: "Beverages",
  desserts: "Desserts",
};

export interface FoodItem {
  id: string;
  name: string;
  description: string;
  /** Price in Indian Rupees for one serving. */
  price: number;
  category: FoodCategory;
  foodType: FoodType;
  /** Path to an 800x600 image under /public. */
  image: string;
  /** Path to a square thumbnail under /public. */
  thumbnail: string;
  /** Typical preparation time in minutes. */
  preparationTime: number;
  /** Human readable serving, e.g. "Plate of 2". */
  servingUnit: string;
  /** Individual pieces in one serving, e.g. 2 idlis per plate. */
  piecesPerServing: number;
  /** Singular / plural name for one piece, used for partial availability copy. */
  pieceName: { one: string; many: string };
  isBestSeller: boolean;
  /** Menu-level availability. Kitchen checks can still report items as sold out. */
  isAvailable: boolean;
  /** Extra search terms. */
  tags: string[];
  spiceLevel: 0 | 1 | 2 | 3;
}

export type DietFilter = "all" | "veg" | "non-veg";

export interface MenuFilters {
  diet: DietFilter;
  categories: FoodCategory[];
  bestSellersOnly: boolean;
}

export const EMPTY_FILTERS: MenuFilters = {
  diet: "all",
  categories: [],
  bestSellersOnly: false,
};
