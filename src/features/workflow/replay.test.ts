import { describe, expect, it } from "vitest";
import type { TimerPort } from "./feed";
import { frameAt, ReplayPlayer } from "./replay";

function manualTimers() {
  const pending = new Map<number, () => void>();
  let next = 1;
  const port: TimerPort = {
    set: (callback) => {
      pending.set(next, callback);
      return next++;
    },
    clear: (handle) => pending.delete(handle as number),
  };
  return {
    port,
    count: () => pending.size,
    tick: () => {
      const [id, callback] = [...pending.entries()][0] ?? [];
      if (id === undefined) return false;
      pending.delete(id);
      callback!();
      return true;
    },
  };
}

const TRACKS = [
  { runId: "a", count: 3 },
  { runId: "b", count: 2 },
];

describe("replay player", () => {
  it("maps a position over several runs", () => {
    expect([1, 3, 4, 5].map((position) => frameAt(TRACKS, position))).toEqual([
      { runId: "a", upto: 1, track: 0 },
      { runId: "a", upto: 3, track: 0 },
      { runId: "b", upto: 1, track: 1 },
      { runId: "b", upto: 2, track: 1 },
    ]);
  });

  it("plays one event per tick to the end, then stops ticking", () => {
    const timers = manualTimers();
    const player = new ReplayPlayer(timers.port, 10);
    player.start(TRACKS);
    expect(player.getState()).toMatchObject({ status: "playing", position: 1, total: 5, frame: { runId: "a", upto: 1 } });
    const seen: string[] = [];
    while (timers.tick()) seen.push(`${player.getState().frame!.runId}${player.getState().frame!.upto}`);
    expect(seen).toEqual(["a2", "a3", "b1", "b2"]);
    expect(player.getState().status).toBe("finished");
    expect(timers.count()).toBe(0);
  });

  it("pauses, steps both ways within bounds and plays again from the start once finished", () => {
    const timers = manualTimers();
    const player = new ReplayPlayer(timers.port, 10);
    player.start(TRACKS);
    timers.tick();
    player.pause();
    expect(timers.count()).toBe(0);
    expect(player.getState()).toMatchObject({ status: "paused", position: 2 });
    player.step(-1);
    player.step(-1);
    expect(player.getState().position).toBe(1);
    for (let i = 0; i < 8; i++) player.step(1);
    expect(player.getState()).toMatchObject({ status: "finished", position: 5 });
    player.play();
    expect(player.getState()).toMatchObject({ status: "playing", position: 1 });
    player.stop();
    expect(player.getState()).toMatchObject({ status: "idle", frame: null });
    expect(timers.count()).toBe(0);
  });

  it("says how many runs asked for are not in the replay, also when played again", () => {
    const timers = manualTimers();
    const player = new ReplayPlayer(timers.port, 10);
    player.start([...TRACKS, { runId: "c", count: 0 }], 2);
    expect(player.getState()).toMatchObject({ omitted: 3, total: 5 });
    for (let i = 0; i < 4; i++) player.step(1);
    player.play();
    expect(player.getState()).toMatchObject({ status: "playing", position: 1, omitted: 3 });
    player.stop();
    expect(player.getState().omitted).toBe(0);
  });

  it("does nothing for runs without events", () => {
    const player = new ReplayPlayer(manualTimers().port, 10);
    player.start([{ runId: "a", count: 0 }]);
    expect(player.getState().status).toBe("idle");
  });
});
