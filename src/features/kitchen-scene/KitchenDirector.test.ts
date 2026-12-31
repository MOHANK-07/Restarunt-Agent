import { describe, expect, it } from "vitest";
import { KitchenDirector } from "./KitchenDirector";
import { CHEF_IDS } from "./kitchenLayout";
import { buildKitchenPlan } from "./kitchenPlan";

/** Just enough of an element for the director's writes. */
function fakeElement() {
  const props: Record<string, string> = {};
  return {
    dataset: {} as Record<string, string>,
    style: {
      transform: "",
      zIndex: "",
      clipPath: "",
      setProperty: (key: string, value: string) => {
        props[key] = value;
      },
      getPropertyValue: (key: string) => props[key] ?? "",
    },
    querySelectorAll: () => [],
  } as unknown as HTMLElement;
}

/** A manual animation-frame clock. */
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
    /** Runs frames `ms` apart for `seconds` of wall time. */
    run(seconds: number, ms = 16) {
      for (let elapsed = 0; elapsed < seconds * 1000 && queue.length > 0; elapsed += ms) {
        now += ms;
        const current = queue;
        queue = [];
        for (const callback of current) callback(now);
      }
    },
    /** One frame after a long gap (a background tab, a debugger pause). */
    jump(ms: number) {
      now += ms;
      const current = queue;
      queue = [];
      for (const callback of current) callback(now);
    },
  };
}

const plan = buildKitchenPlan({
  orderId: "BR1",
  tableLabel: "Table 3",
  lines: [
    { foodId: "idli", name: "Idli", quantity: 3, piecesPerServing: 2 },
    { foodId: "masala-dosa", name: "Masala Dosa", quantity: 2, piecesPerServing: 1 },
  ],
});

function setup(reducedMotion: boolean) {
  const clock = frames();
  const director = new KitchenDirector(plan, { reducedMotion, raf: clock.raf, caf: clock.caf });
  const root = fakeElement();
  const plates = plan.plates.map(() => fakeElement());
  director.bindRoot(root);
  director.bindStage(fakeElement());
  for (const id of CHEF_IDS) director.bindCook(id, fakeElement());
  plates.forEach((el, i) => director.bindPlate(i, el));
  return { clock, director, root, plates };
}

describe("KitchenDirector", () => {
  it("plays from the ticket as soon as the scene opens and finishes in seconds", () => {
    const { clock, director, root, plates } = setup(false);
    director.mount();
    expect(director.getStatus()).toMatchObject({ playback: "playing", step: "ticket", played: true });
    expect(plates.map((el) => el.dataset.state)).toEqual(["hidden", "hidden"]);
    clock.run(plan.duration + 1);
    expect(director.getStatus()).toMatchObject({ playback: "finished", step: "done" });
    expect(plates.map((el) => el.dataset.state)).toEqual(["placed", "placed"]);
    expect(root.dataset).toMatchObject({ playback: "finished", motion: "full", step: "done" });
    expect(clock.pending()).toBe(0);
  });

  it("with reduced motion shows the finished counter without playing, until asked to", () => {
    const { clock, director, root, plates } = setup(true);
    director.mount();
    expect(director.getStatus()).toEqual({ playback: "finished", step: "done", played: false });
    expect(root.dataset.motion).toBe("reduced");
    expect(plates.map((el) => el.dataset.state)).toEqual(["placed", "placed"]);
    expect(clock.pending()).toBe(0);

    director.replay();
    expect(director.getStatus()).toMatchObject({ playback: "playing", step: "ticket", played: true });
    expect(root.dataset.motion).toBe("full");
    clock.run(plan.duration + 1);
    expect(director.getStatus().playback).toBe("finished");
    expect(root.dataset.motion).toBe("reduced");
  });

  it("holds its place while hidden or off screen and carries on from there", () => {
    const { clock, director } = setup(false);
    director.mount();
    clock.run(3);
    const t = director.time;
    expect(t).toBeGreaterThan(2.5);
    director.unmount();
    expect(clock.pending()).toBe(0);
    clock.run(5);
    expect(director.time).toBe(t);
    director.mount();
    clock.run(1);
    expect(director.time).toBeGreaterThan(t);

    director.setVisible(false);
    const offScreen = director.time;
    clock.run(5);
    expect(director.time).toBe(offScreen);
    director.setVisible(true);
    clock.run(0.5);
    expect(director.time).toBeGreaterThan(offScreen);
  });

  it("never skips ahead after a long gap between frames", () => {
    const { clock, director } = setup(false);
    director.mount();
    clock.run(0.1);
    const before = director.time;
    clock.jump(10_000);
    expect(director.time - before).toBeLessThanOrEqual(0.05 + 1e-9);
  });

  it("replays from the ticket with every plate back off the counter", () => {
    const { clock, director, plates } = setup(false);
    director.mount();
    clock.run(plan.duration + 1);
    director.replay();
    expect(director.time).toBe(0);
    expect(director.getStatus().step).toBe("ticket");
    expect(plates.map((el) => el.dataset.state)).toEqual(["hidden", "hidden"]);
    clock.run(plan.duration + 1);
    expect(plates.map((el) => el.dataset.state)).toEqual(["placed", "placed"]);
  });

  it("switches to the finished picture if reduced motion is turned on while it plays", () => {
    const { clock, director, root } = setup(false);
    director.mount();
    clock.run(2);
    director.setReducedMotion(true);
    expect(director.getStatus().playback).toBe("finished");
    expect(root.dataset.motion).toBe("reduced");
    expect(clock.pending()).toBe(0);
  });
});
