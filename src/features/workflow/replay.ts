/**
 * Steps through recorded events of one or more runs, one event per tick, for
 * the workflow replay. It only moves a position over events already read; it
 * sends nothing and runs nothing again. The pace is a fixed presentation pace,
 * not the recorded timing (the measured durations stay on the nodes).
 */
import type { TimerPort } from "./feed";

export interface ReplayTrack {
  runId: string;
  /** Events of the run, in order. */
  count: number;
}

export type ReplayStatus = "idle" | "playing" | "paused" | "finished";

export interface ReplayState {
  status: ReplayStatus;
  tracks: readonly ReplayTrack[];
  /** 1-based number of events shown in all; 0 when idle. */
  position: number;
  total: number;
  /** The run shown and how many of its events, or null when idle. */
  frame: { runId: string; upto: number; track: number } | null;
  /** Runs asked for that are not in this replay (not held, or without events). */
  omitted: number;
}

/** A presentation pace for one event. */
export const REPLAY_STEP_MS = 650;

const IDLE: ReplayState = { status: "idle", tracks: [], position: 0, total: 0, frame: null, omitted: 0 };

const realTimers: TimerPort = {
  set: (callback, ms) => setTimeout(callback, ms),
  clear: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

export function frameAt(tracks: readonly ReplayTrack[], position: number): ReplayState["frame"] {
  let left = position;
  for (let index = 0; index < tracks.length; index++) {
    const track = tracks[index];
    if (left <= track.count) return { runId: track.runId, upto: Math.max(left, 1), track: index };
    left -= track.count;
  }
  const last = tracks[tracks.length - 1];
  return last ? { runId: last.runId, upto: last.count, track: tracks.length - 1 } : null;
}

export class ReplayPlayer {
  private state: ReplayState = IDLE;
  private timer: unknown = null;
  private readonly listeners = new Set<() => void>();

  constructor(
    private readonly timers: TimerPort = realTimers,
    private readonly stepMs: number = REPLAY_STEP_MS,
  ) {}

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getState = (): ReplayState => this.state;

  /** Starts a replay of `tracks` from their first event; `omitted` runs were asked for but are not here. */
  start(tracks: readonly ReplayTrack[], omitted = 0): void {
    const usable = tracks.filter((track) => track.count > 0);
    const left = omitted + tracks.length - usable.length;
    const total = usable.reduce((sum, track) => sum + track.count, 0);
    this.clearTimer();
    if (total === 0) {
      this.set(IDLE);
      return;
    }
    this.set({ status: "playing", tracks: usable, position: 1, total, frame: frameAt(usable, 1), omitted: left });
    this.schedule();
  }

  play(): void {
    if (this.state.status === "idle") return;
    if (this.state.status === "finished") {
      this.start(this.state.tracks, this.state.omitted);
      return;
    }
    this.set({ ...this.state, status: "playing" });
    this.schedule();
  }

  pause(): void {
    if (this.state.status !== "playing") return;
    this.clearTimer();
    this.set({ ...this.state, status: "paused" });
  }

  /** Moves by one event and pauses there. */
  step(delta: 1 | -1): void {
    if (this.state.status === "idle") return;
    this.clearTimer();
    const position = Math.min(this.state.total, Math.max(1, this.state.position + delta));
    this.set({ ...this.state, position, frame: frameAt(this.state.tracks, position), status: position === this.state.total ? "finished" : "paused" });
  }

  /** Leaves the replay; the live or recorded view is shown again. */
  stop(): void {
    this.clearTimer();
    this.set(IDLE);
  }

  private schedule(): void {
    this.clearTimer();
    this.timer = this.timers.set(() => {
      this.timer = null;
      if (this.state.status !== "playing") return;
      const position = this.state.position + 1;
      if (position > this.state.total) {
        this.set({ ...this.state, status: "finished" });
        return;
      }
      this.set({ ...this.state, position, frame: frameAt(this.state.tracks, position), status: position === this.state.total ? "finished" : "playing" });
      if (position < this.state.total) this.schedule();
    }, this.stepMs);
  }

  private clearTimer(): void {
    if (this.timer !== null) this.timers.clear(this.timer);
    this.timer = null;
  }

  private set(state: ReplayState): void {
    this.state = state;
    for (const listener of this.listeners) listener();
  }
}
