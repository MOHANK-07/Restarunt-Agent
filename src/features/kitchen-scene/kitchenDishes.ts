import type { StationId } from "./kitchenLayout";

/** How a dish is drawn on its plate (and in its pan while it cooks). */
export type DishArt =
  | "idli"
  | "dosa"
  | "masala-dosa"
  | "ghee-roast"
  | "uttapam"
  | "parotta"
  | "chapati"
  | "pongal"
  | "poori"
  | "vada"
  | "fritters"
  | "fish"
  | "prawns"
  | "meals"
  | "fried-rice"
  | "biryani"
  | "curry"
  | "coffee"
  | "tea"
  | "glass"
  | "ice-cream"
  | "jamun"
  | "payasam";

export interface DishSpec {
  station: StationId;
  art: DishArt;
  /** Main food colour. */
  color: string;
  /** Garnish, filling or topping colour. */
  accent: string;
  /** Hot dishes steam on the serving counter. */
  hot: boolean;
  /** At the stove: the deep pot or the wok. */
  vessel?: "pot" | "wok";
  /** In captions, for one piece and for several. */
  noun: [string, string];
  /** In captions: "steaming 6 idlis". */
  verb: string;
}

const spec = (station: StationId, art: DishArt, verb: string, noun: [string, string], color: string, accent: string, extra: Partial<DishSpec> = {}): DishSpec => ({
  station,
  art,
  verb,
  noun,
  color,
  accent,
  hot: true,
  ...extra,
});

/** Every dish on Baratie's menu, by id. */
export const DISH_SPECS: Readonly<Record<string, DishSpec>> = {
  // Steamer
  idli: spec("steamer", "idli", "steaming", ["idli", "idlis"], "#FFFAF0", "#E9C46A"),
  // Dosa griddle
  "plain-dosa": spec("tawa", "dosa", "roasting", ["plain dosa", "plain dosas"], "#E7A94B", "#C9822E"),
  "masala-dosa": spec("tawa", "masala-dosa", "roasting", ["masala dosa", "masala dosas"], "#E2A044", "#F2C94C"),
  "ghee-roast": spec("tawa", "ghee-roast", "roasting", ["ghee roast dosa", "ghee roast dosas"], "#D88A2E", "#F6C35B"),
  "onion-uttapam": spec("tawa", "uttapam", "cooking", ["onion uttapam", "onion uttapams"], "#EDC27A", "#B94A8C"),
  parotta: spec("tawa", "parotta", "cooking", ["parotta", "parottas"], "#E9BE73", "#C98D3E"),
  chapati: spec("tawa", "chapati", "cooking", ["chapati", "chapatis"], "#E8C58A", "#A86B32"),
  // Fryer
  "poori-masala": spec("fryer", "poori", "frying", ["poori", "pooris"], "#E9AE4E", "#F2CF5B"),
  "medu-vada": spec("fryer", "vada", "frying", ["medu vada", "medu vadas"], "#C9812F", "#A8641F"),
  "gobi-65": spec("fryer", "fritters", "frying", ["plate of gobi 65", "plates of gobi 65"], "#D9542E", "#5FA36C"),
  "fish-fry": spec("fryer", "fish", "frying", ["slice of fish fry", "slices of fish fry"], "#B8471F", "#F4E36A"),
  "chicken-65": spec("fryer", "fritters", "frying", ["plate of chicken 65", "plates of chicken 65"], "#C2361E", "#F4E36A"),
  "gobi-manchurian": spec("fryer", "fritters", "frying", ["plate of gobi manchurian", "plates of gobi manchurian"], "#8A3E1C", "#5FA36C"),
  // Stove: wok
  "prawn-pepper-fry": spec("stove", "prawns", "tossing", ["plate of prawn pepper fry", "plates of prawn pepper fry"], "#E8743B", "#3B2A20", { vessel: "wok" }),
  "veg-fried-rice": spec("stove", "fried-rice", "tossing", ["plate of veg fried rice", "plates of veg fried rice"], "#F1DDA0", "#5FA36C", { vessel: "wok" }),
  "chicken-fried-rice": spec("stove", "fried-rice", "tossing", ["plate of chicken fried rice", "plates of chicken fried rice"], "#EBCB86", "#B5652E", { vessel: "wok" }),
  "chilli-chicken": spec("stove", "fritters", "tossing", ["plate of chilli chicken", "plates of chilli chicken"], "#9E2E1A", "#3E9A5E", { vessel: "wok" }),
  "pepper-chicken": spec("stove", "fritters", "tossing", ["plate of pepper chicken", "plates of pepper chicken"], "#6B3A22", "#2A1E18", { vessel: "wok" }),
  // Stove: pot
  pongal: spec("stove", "pongal", "simmering", ["bowl of ven pongal", "bowls of ven pongal"], "#F1DC9A", "#C98D3E", { vessel: "pot" }),
  "veg-meals": spec("stove", "meals", "cooking", ["veg meal", "veg meals"], "#E0912F", "#4E9160", { vessel: "pot" }),
  "chicken-meals": spec("stove", "meals", "cooking", ["chicken meal", "chicken meals"], "#B8471F", "#4E9160", { vessel: "pot" }),
  "fish-curry-meals": spec("stove", "meals", "cooking", ["fish curry meal", "fish curry meals"], "#C8552B", "#4E9160", { vessel: "pot" }),
  "veg-biryani": spec("stove", "biryani", "cooking", ["plate of veg biryani", "plates of veg biryani"], "#F2C766", "#E8743B", { vessel: "pot" }),
  "chicken-biryani": spec("stove", "biryani", "cooking", ["plate of chicken biryani", "plates of chicken biryani"], "#F0BE5A", "#A8521F", { vessel: "pot" }),
  "mutton-biryani": spec("stove", "biryani", "cooking", ["plate of mutton biryani", "plates of mutton biryani"], "#EDB653", "#6B3A22", { vessel: "pot" }),
  "egg-biryani": spec("stove", "biryani", "cooking", ["plate of egg biryani", "plates of egg biryani"], "#F2C766", "#FFFDF6", { vessel: "pot" }),
  "paneer-butter-masala": spec("stove", "curry", "simmering", ["bowl of paneer butter masala", "bowls of paneer butter masala"], "#E2793A", "#FFF4DC", { vessel: "pot" }),
  "mushroom-masala": spec("stove", "curry", "simmering", ["bowl of mushroom masala", "bowls of mushroom masala"], "#9A5A2E", "#E9D9BF", { vessel: "pot" }),
  // Drinks and desserts
  "filter-coffee": spec("drinks", "coffee", "brewing", ["filter coffee", "filter coffees"], "#B9784A", "#F4E2C8"),
  tea: spec("drinks", "tea", "brewing", ["tea", "teas"], "#C08048", "#F4E2C8"),
  "fresh-lime-juice": spec("drinks", "glass", "pouring", ["fresh lime juice", "fresh lime juices"], "#E6EFA0", "#7DBB4C", { hot: false }),
  "rose-milk": spec("drinks", "glass", "pouring", ["rose milk", "rose milks"], "#F4A9BC", "#E0607E", { hot: false }),
  "badam-milk": spec("drinks", "glass", "pouring", ["badam milk", "badam milks"], "#F2D37E", "#D9822B", { hot: false }),
  "gulab-jamun": spec("drinks", "jamun", "serving", ["gulab jamun", "gulab jamuns"], "#7A3416", "#E9A53A"),
  payasam: spec("drinks", "payasam", "ladling", ["bowl of payasam", "bowls of payasam"], "#F3E3BF", "#C98D3E"),
  "ice-cream": spec("drinks", "ice-cream", "scooping", ["ice cream", "ice creams"], "#FFF3DA", "#F4A9BC", { hot: false }),
};

/** A dish the menu does not know (a newer server menu): a bowl from the stove, named as served. */
export function dishSpecFor(foodId: string, name: string): DishSpec {
  const known = DISH_SPECS[foodId];
  if (known) return known;
  const lower = name.trim().toLowerCase() || "dish";
  return spec("stove", "curry", "cooking", [lower, lower], "#D8A04A", "#FFF4DC", { vessel: "pot" });
}

/** Most pieces drawn on one plate; more are shown as "+N". */
export const PIECE_LIMIT: Partial<Record<DishArt, number>> = {
  idli: 8,
  chapati: 6,
  parotta: 4,
  poori: 6,
  vada: 6,
  fish: 6,
  jamun: 6,
};

/** Dishes drawn piece by piece on one plate (six idlis on one platter). */
export function countsPieces(art: DishArt): boolean {
  return PIECE_LIMIT[art] !== undefined;
}
