import { describe, expect, it } from "vitest";
import { MENU } from "@/data/menu";
import { createApiServices } from "./client";
import { createFakeFetch, json } from "./testing/fakeBackend";

const TIMEOUTS = { startMs: 1000, menuMs: 1000, requestMs: 1000, turnMs: 1000, streamConnectMs: 1000, streamIdleMs: 1000 };

/** The menu as the backend serves it: the frontend fields, with the price in paise. */
function wireMenu() {
  return {
    catalogVersion: "d1782108297f45dc",
    currency: "INR",
    items: MENU.map(({ price, ...item }) => ({ ...item, pricePaise: price * 100 })),
  };
}

function setup() {
  const fake = createFakeFetch();
  return { fake, ...createApiServices({ fetch: fake.fetch, timeouts: TIMEOUTS }) };
}

describe("menu adapter", () => {
  it("returns the frontend's FoodItem shape with rupee prices, without a session", async () => {
    const { fake, menu } = setup();
    fake.on("GET /api/menu", () => json(200, wireMenu()));
    expect(await menu.getMenu()).toEqual(MENU);
    expect(fake.calls.map((call) => call.url)).toEqual(["/api/menu"]);
  });

  it("refuses a menu with a fractional or negative paise price", async () => {
    const { fake, menu } = setup();
    for (const pricePaise of [3000.5, -100, "3000"]) {
      const body = wireMenu();
      body.items[0] = { ...body.items[0], pricePaise: pricePaise as number };
      fake.on("GET /api/menu", () => json(200, body));
      await expect(menu.getMenu()).rejects.toMatchObject({ kind: "protocol", code: "invalid_response" });
    }
  });

  it("quotes a cart with dishes and servings only and returns server totals in rupees", async () => {
    const { fake, menu } = setup();
    fake.on("POST /api/cart/quote", () =>
      json(200, {
        catalogVersion: "d1782108297f45dc",
        currency: "INR",
        lines: [
          {
            foodId: "idli",
            name: "Idli",
            thumbnail: "/food/thumb/idli.webp",
            foodType: "veg",
            servingUnit: "Plate of 2",
            piecesPerServing: 2,
            pieceName: { one: "idli", many: "idlis" },
            quantity: 3,
            pieces: 6,
            unitPricePaise: 3000,
            subtotalPaise: 9000,
          },
        ],
        totalServings: 3,
        totalPaise: 9000,
      }),
    );
    const quote = await menu.quoteCart([{ foodId: "idli", quantity: 3 }]);
    expect(fake.bodies("POST /api/cart/quote")).toEqual([{ items: [{ foodId: "idli", quantity: 3 }] }]);
    expect(quote).toMatchObject({ total: 90, totalServings: 3, lines: [{ unitPrice: 30, subtotal: 90, pieces: 6 }] });
  });
});
