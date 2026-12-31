/**
 * Real menu and cart quote adapter (`GET /api/menu`, `POST /api/cart/quote`).
 * Neither needs a session. Prices arrive as integer paise and become rupees
 * here; the server is the only source of prices and totals.
 */
import type { CartQuoteService, MenuService, RequestOptions } from "@/services/contracts";
import { FOOD_CATEGORIES, type FoodItem } from "@/types/menu";
import type { CartItem } from "@/types/order";
import type { CartQuote, CartQuoteLine } from "@/types/orderReview";
import { array, boolean, count, integer, literal, map, object, string, type Decoder } from "./decode";
import { rupeesFromPaise } from "./convert";
import type { HttpClient } from "./http";
import { validateOrderItems } from "./orders";
import { foodType, inr, pieceName } from "./wireOrders";

export interface MenuTimeouts {
  /** The menu is often the first request, so it allows for a cold start. */
  menuMs: number;
  requestMs: number;
}

const foodItem: Decoder<FoodItem> = map(
  object({
    id: string,
    name: string,
    description: string,
    pricePaise: rupeesFromPaise,
    category: literal(...FOOD_CATEGORIES),
    foodType,
    image: string,
    thumbnail: string,
    preparationTime: integer(0, 1000),
    servingUnit: string,
    piecesPerServing: integer(1, 1000),
    pieceName,
    isBestSeller: boolean,
    isAvailable: boolean,
    tags: array(string, 100),
    spiceLevel: literal(0, 1, 2, 3),
  }),
  ({ pricePaise, ...item }) => ({ ...item, price: pricePaise }),
);

export interface MenuCatalog {
  /** Changes whenever any price or menu field changes. */
  catalogVersion: string;
  items: FoodItem[];
}

const menuResponse: Decoder<MenuCatalog> = inr(object({ catalogVersion: string, items: array(foodItem, 500) }));

const quoteLine: Decoder<CartQuoteLine> = map(
  object({
    foodId: string,
    name: string,
    thumbnail: string,
    foodType,
    servingUnit: string,
    piecesPerServing: integer(1, 1000),
    pieceName,
    quantity: integer(1),
    pieces: count,
    unitPricePaise: rupeesFromPaise,
    subtotalPaise: rupeesFromPaise,
  }),
  ({ unitPricePaise, subtotalPaise, ...line }) => ({ ...line, unitPrice: unitPricePaise, subtotal: subtotalPaise }),
);

const quoteBody: Decoder<CartQuote> = map(
  object({
    catalogVersion: string,
    lines: array(quoteLine, 100),
    totalServings: count,
    totalPaise: rupeesFromPaise,
  }),
  ({ catalogVersion, lines, totalServings, totalPaise }) => ({ catalogVersion, lines, totalServings, total: totalPaise }),
);

const quoteResponse: Decoder<CartQuote> = inr(quoteBody);

export class ApiMenuService implements MenuService, CartQuoteService {
  constructor(
    private readonly http: HttpClient,
    private readonly timeouts: MenuTimeouts,
  ) {}

  async getCatalog(options: RequestOptions = {}): Promise<MenuCatalog> {
    const { data } = await this.http.json({
      method: "GET",
      path: "/menu",
      okStatuses: [200],
      decode: menuResponse,
      timeoutMs: this.timeouts.menuMs,
      signal: options.signal,
    });
    return data;
  }

  async getMenu(options: RequestOptions = {}): Promise<FoodItem[]> {
    return (await this.getCatalog(options)).items;
  }

  /** Server prices for dishes and serving counts. Read-only; nothing is reserved. */
  async quoteCart(items: readonly CartItem[], options: RequestOptions = {}): Promise<CartQuote> {
    const { data } = await this.http.json({
      method: "POST",
      path: "/cart/quote",
      body: { items: validateOrderItems(items) },
      okStatuses: [200],
      decode: quoteResponse,
      timeoutMs: this.timeouts.requestMs,
      signal: options.signal,
    });
    return data;
  }
}
