import { describe, expect, it } from "vitest";
import { DISH_SPECS } from "@/features/kitchen-scene/kitchenDishes";
import { WaiterDirector } from "./WaiterDirector";
import { CARRY_IDS, planDelivery, planService, TABLE_ITEM_IDS } from "./waiterPlan";

function fakeElement() {
  const props: Record<string, string> = {};
  return {
    dataset: {} as Record<string, string>,
    textContent: "",
    style: {
      transform: "",
      zIndex: "",
      setProperty: (key: string, value: string) => {
        props[key] = value;
      },
      getPropertyValue: (key: string) => props[key] ?? "",
    },
  } as unknown as HTMLElement;
}

function frames() {
  let queue: FrameRequestCallback[] = [];
  let now = 0;
  return {
    raf: (callback: FrameRequestCallback) => {
      queue.push(callback);
      return queue.length;
    },
    caf: () => {
      queue = [];
    },
    pending: () => queue.length,
    run(seconds: number, ms = 16) {
      for (let elapsed = 0; elapsed < seconds * 1000 && queue.length > 0; elapsed += ms) {
        now += ms;
        const current = queue;
        queue = [];
        for (const callback of current) callback(now);
      }
    },
    jump(ms: number) {
      now += ms;
      const current = queue;
      queue = [];
      for (const callback of current) callback(now);
    },
  };
}

const ctx = { tableId: "T3" as const, guests: 2 as const, dishes: [{ foodId: "idli", name: "Idli", pieces: 6, spec: DISH_SPECS.idli }] };
const DELIVERY = planDelivery(ctx, {}).duration;
const WATER = planService("water", ctx, { "dish-0": { visible: true } }).duration;

function setup(reducedMotion = false) {
  const clock = frames();
  const director = new WaiterDirector(ctx, { reducedMotion, raf: clock.raf, caf: clock.caf });
  const root = fakeElement();
  const waiter = fakeElement();
  const table = Object.fromEntries(TABLE_ITEM_IDS.map((id) => [id, fakeElement()]));
  director.bindRoot(root);
  director.bindStage(fakeElement());
  director.bindWaiter(waiter);
  director.bindTray(fakeElement());
  director.bindBubble(fakeElement(), fakeElement());
  for (const id of CARRY_IDS) director.bindCarry(id, fakeElement());
  for (const id of TABLE_ITEM_IDS) director.bindTableItem(id, table[id]);
  return { clock, director, root, waiter, table };
}

describe("WaiterDirector", () => {
  it("starts the delivery as soon as the scene opens and serves the dishes in seconds", () => {
    const { clock, director, root, table } = setup();
    director.mount();
    expect(director.getStatus()).toMatchObject({ activity: "delivery", step: "notify", played: true, delivered: false });
    expect(root.dataset.playback).toBe("playing");
    expect(table["dish-0"].dataset.state).toBe("off");
    clock.run(DELIVERY + 0.5);
    expect(director.getStatus()).toMatchObject({ activity: null, step: "done", delivered: true, caption: "Your dish is served at Table 3." });
    expect(table["dish-0"].dataset.state).toBe("on");
    expect(clock.pending()).toBe(0);
  });

  it("queues a service behind the delivery and plays one job at a time", () => {
    const { clock, director, root } = setup();
    director.mount();
    clock.run(1);
    expect(director.enqueueService("water", "req-1", "T3")).toBe("queued");
    expect(director.getStatus().queue).toEqual(["water"]);
    // The same request, or the same service while it waits, is not queued again.
    expect(director.enqueueService("water", "req-1", "T3")).toBe("duplicate");
    expect(director.enqueueService("water", "req-2", "T3")).toBe("busy");
    expect(director.enqueueService("bill", "req-3", "T3")).toBe("queued");
    expect(director.getStatus().queue).toEqual(["water", "bill"]);
    // No replay while services wait.
    expect(director.replay()).toBe(false);

    const seen: (string | null)[] = [];
    director.subscribe(() => {
      const activity = director.getStatus().activity;
      if (seen.at(-1) !== activity) seen.push(activity);
    });
    clock.run(DELIVERY + WATER + 40);
    expect(seen).toEqual(["delivery", "water", "bill", null]);
    expect(director.tableState()).toMatchObject({ "dish-0": { visible: true }, "glass-0": { visible: true, fill: "full" }, bill: { visible: true } });
    expect(root.dataset.activity).toBe("none");
    // Played once: the recorded request is never animated again.
    expect(director.enqueueService("water", "req-1", "T3")).toBe("duplicate");
  });

  it("starts a service at once when the waiter is free, and never animates another table's request", () => {
    const { clock, director } = setup();
    director.mount();
    clock.run(DELIVERY + 1);
    expect(director.enqueueService("tissues", "req-9", "T5")).toBe("elsewhere");
    expect(director.getStatus().activity).toBe(null);
    expect(director.enqueueService("tissues", "req-10", "T3")).toBe("started");
    expect(director.getStatus()).toMatchObject({ activity: "tissues", step: "notify", caption: "Tissues requested for Table 3." });
  });

  it("replays the delivery from the bell, keeping what services left on the table", () => {
    const { clock, director, table } = setup();
    director.mount();
    clock.run(DELIVERY + 1);
    director.enqueueService("tissues", "req-1", "T3");
    clock.run(30);
    expect(director.replay()).toBe(true);
    expect(director.getStatus()).toMatchObject({ activity: "delivery", step: "notify" });
    expect(table["dish-0"].dataset.state).toBe("off");
    expect(table.tissues.dataset.state).toBe("on");
    clock.run(DELIVERY + 1);
    expect(table["dish-0"].dataset.state).toBe("on");
  });

  it("with reduced motion shows each job's end state without moving, until asked to play", () => {
    const { clock, director, root, table } = setup(true);
    director.mount();
    expect(director.getStatus()).toMatchObject({ activity: null, delivered: true, played: false });
    expect(table["dish-0"].dataset.state).toBe("on");
    expect(root.dataset.motion).toBe("reduced");
    expect(clock.pending()).toBe(0);
    expect(director.enqueueService("cleaning", "req-1", "T3")).toBe("started");
    // Done at once: the plates are cleared.
    expect(director.getStatus()).toMatchObject({ activity: null, caption: "Table 3 is clean." });
    expect(table["dish-0"].dataset.state).toBe("off");
    expect(director.replay()).toBe(true);
    expect(director.getStatus()).toMatchObject({ activity: "delivery", played: true });
    expect(root.dataset.motion).toBe("full");
    clock.run(DELIVERY + 1);
    expect(root.dataset.motion).toBe("reduced");
  });

  it("holds its place while hidden or off screen and never skips ahead", () => {
    const { clock, director } = setup();
    director.mount();
    clock.run(2);
    const t = director.time;
    director.unmount();
    expect(clock.pending()).toBe(0);
    director.mount();
    expect(director.time).toBe(t);
    // Mounting again (Back, Forward) does not restart the delivery.
    expect(director.getStatus().activity).toBe("delivery");
    clock.run(0.2);
    director.setVisible(false);
    const hidden = director.time;
    clock.run(3);
    expect(director.time).toBe(hidden);
    director.setVisible(true);
    clock.jump(10_000);
    expect(director.time - hidden).toBeLessThanOrEqual(0.05 + 1e-9);
  });

  it("turning reduced motion on finishes the running job and the queue at once", () => {
    const { clock, director } = setup();
    director.mount();
    clock.run(1);
    director.enqueueService("bill", "req-1", "T3");
    director.setReducedMotion(true);
    expect(director.getStatus()).toMatchObject({ activity: null, queue: [], delivered: true });
    expect(director.tableState().bill).toEqual({ visible: true });
    expect(clock.pending()).toBe(0);
  });
});
