"use client";

import { FlaskConical, History, Info, Loader2, Pause, Play, Radio, RefreshCw, StepBack, StepForward, TriangleAlert, X } from "lucide-react";
import { useEffect, useId, useMemo, useState, useSyncExternalStore, type ReactNode } from "react";
import { Button } from "@/components/ui/Button";
import { IS_MOCK } from "@/config/appMode";
import { MAX_RUNS, type FeedSnapshot, type LiveStatus, type RunEntry, type ViewId, type WorkflowFeed } from "@/features/workflow/feed";
import { workflowFeedFor } from "@/features/workflow/feedRegistry";
import { buildRunGraph, describeEvent, orderedEvents, type NodeState } from "@/features/workflow/graph";
import { formatDuration, nodeLabel, RUN_STATUS_LABELS, runTitle } from "@/features/workflow/labels";
import { ReplayPlayer, type ReplayState } from "@/features/workflow/replay";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import type { PlacedOrder } from "@/types/order";
import type { WorkflowRunSummary } from "@/types/workflow";
import { cn } from "@/utils/cn";
import { NodeInspector, RunMetrics, TotalsLine } from "./WorkflowDetails";
import { STATE_STYLE, StateIcon, StateLegend, WorkflowGraph } from "./WorkflowGraph";

const timeFormat = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });

const RUN_STATE: Record<WorkflowRunSummary["status"], NodeState> = {
  running: "running",
  completed: "completed",
  waiting_for_customer: "waiting",
  rejected: "failed",
  failed: "failed",
};

function liveText(live: LiveStatus): string {
  switch (live.status) {
    case "live":
      return "Live updates on";
    case "connecting":
      return "Connecting to live updates…";
    case "reconnecting":
      return live.seconds > 0 ? `Reconnecting in ${live.seconds} s…` : "Reconnecting to live updates…";
    case "limited":
      return live.scope === "session"
        ? `Live updates paused: this visit already has its maximum of live views open. Trying again in ${live.seconds} s.`
        : `Live updates are busy. Trying again in ${live.seconds} s.`;
    case "paused":
      return "Live updates paused while this browser tab is hidden";
    case "ended":
      return live.reason === "session_changed" ? "Live updates stopped: your visit was restarted." : "Live updates stopped: this visit has ended.";
    case "failed":
      return `Live updates unavailable. ${live.message}`;
    case "off":
      return "Live updates off";
  }
}

function LiveBadge({ live, onRetry }: { live: LiveStatus; onRetry: () => void }) {
  const on = live.status === "live";
  const warn = live.status === "failed" || live.status === "ended" || live.status === "limited";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <p
        role="status"
        data-testid="workflow-live"
        data-status={live.status}
        className={cn(
          "inline-flex max-w-full items-center gap-2 rounded-full border px-3 py-1.5 text-[13px] font-semibold",
          on ? "border-sky-300 bg-sky-50 text-sky-900" : warn ? "border-brand/30 bg-brand-50 text-brand-dark" : "border-line bg-surface text-ink-soft",
        )}
      >
        {on ? (
          <span className="relative grid size-2.5 place-items-center" aria-hidden="true">
            <span className="wf-live-dot size-2.5 rounded-full bg-sky-600" />
          </span>
        ) : live.status === "connecting" || live.status === "reconnecting" ? (
          <Loader2 className="size-3.5 shrink-0 motion-safe:animate-spin" aria-hidden="true" />
        ) : warn ? (
          <TriangleAlert className="size-3.5 shrink-0" aria-hidden="true" />
        ) : (
          <Radio className="size-3.5 shrink-0" aria-hidden="true" />
        )}
        <span className="min-w-0">{liveText(live)}</span>
      </p>
      {live.status === "failed" ? (
        <Button variant="secondary" size="sm" onClick={onRetry} icon={<RefreshCw className="size-4" aria-hidden="true" />}>
          Retry
        </Button>
      ) : null}
    </div>
  );
}

function ViewSwitch({ view, onChange, counts }: { view: ViewId; onChange: (view: ViewId) => void; counts: Record<ViewId, number> }) {
  const options: { id: ViewId; label: string }[] = [
    { id: "order", label: "This order" },
    { id: "conversation", label: "Conversation" },
  ];
  return (
    <div role="group" aria-label="Show the runs of" className="inline-grid grid-cols-2 gap-1 rounded-2xl border border-line bg-surface p-1 shadow-soft">
      {options.map((option) => (
        <button
          key={option.id}
          type="button"
          aria-pressed={view === option.id}
          onClick={() => onChange(option.id)}
          className={cn(
            "inline-flex h-10 items-center justify-center gap-1.5 rounded-xl px-3 text-sm font-bold whitespace-nowrap transition-colors",
            view === option.id ? "bg-ink text-white" : "text-ink-soft hover:bg-sand",
          )}
        >
          {option.label}
          <span className={cn("rounded-full px-1.5 text-xs tabular", view === option.id ? "bg-white/20" : "bg-sand")}>{counts[option.id]}</span>
        </button>
      ))}
    </div>
  );
}

function RunList({ runs, selectedId, label, onSelect }: { runs: readonly WorkflowRunSummary[]; selectedId: string | null; label: string; onSelect: (runId: string) => void }) {
  return (
    <ol aria-label={label} className="no-scrollbar -mx-1 flex snap-x gap-2 overflow-x-auto px-1 py-1">
      {runs.map((run, index) => {
        const state = RUN_STATE[run.status];
        const selected = run.runId === selectedId;
        return (
          <li key={run.runId} className="snap-start">
            <button
              type="button"
              aria-pressed={selected}
              onClick={() => onSelect(run.runId)}
              data-testid="workflow-run"
              data-kind={run.kind}
              data-status={run.status}
              className={cn(
                "flex w-[11.5rem] flex-col rounded-2xl border-2 px-3 py-2 text-left transition-colors sm:w-[13rem]",
                selected ? "border-ink bg-surface shadow-soft" : "border-line bg-surface/80 hover:border-sand-dark",
              )}
            >
              <span className="flex items-center justify-between gap-2 text-xs font-bold text-muted">
                <span className="tabular">{index + 1}</span>
                <span className={cn("inline-flex items-center gap-1", STATE_STYLE[state].text)}>
                  <StateIcon state={state} className="size-3.5" />
                  {RUN_STATUS_LABELS[run.status]}
                </span>
              </span>
              <span className="mt-1 truncate text-sm font-bold text-ink">{runTitle(run)}</span>
              <span className="mt-0.5 text-xs text-muted tabular">
                {timeFormat.format(run.startedAt)}
                {run.metrics.durationMs !== null ? ` · ${formatDuration(run.metrics.durationMs)}` : ""}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}

type Mode = "live" | "replay" | "recorded" | "stale";

function ModeBanner({ mode, run }: { mode: Mode; run: WorkflowRunSummary }) {
  const copy: Record<Mode, { title: string; text: string; tone: string }> = {
    live: { title: "Live", text: "This run is in progress. Steps appear as the backend records them.", tone: "border-sky-300 bg-sky-50 text-sky-900" },
    replay: { title: "Replay of the recorded run", text: "The recorded events are shown again at a fixed pace. Nothing is sent or run again.", tone: "border-violet-300 bg-violet-50 text-violet-900" },
    recorded: {
      title: "Recorded run",
      text: `Finished at ${run.endedAt !== null ? timeFormat.format(run.endedAt) : "an unknown time"}. Steps, states and timings as the backend recorded them.`,
      tone: "border-line bg-sand/50 text-ink",
    },
    stale: { title: "In progress when last read", text: "Live updates are not connected, so this may be out of date.", tone: "border-gold bg-gold-50 text-[#6B4510]" },
  };
  const { title, text, tone } = copy[mode];
  return (
    <p className={cn("flex items-start gap-2 rounded-2xl border px-3 py-2 text-[13px]", tone)} data-testid="workflow-mode" data-mode={mode}>
      {mode === "replay" ? <History className="mt-0.5 size-4 shrink-0" aria-hidden="true" /> : mode === "live" ? <Radio className="mt-0.5 size-4 shrink-0" aria-hidden="true" /> : <Info className="mt-0.5 size-4 shrink-0" aria-hidden="true" />}
      <span>
        <span className="font-bold">{title}.</span> {text}
      </span>
    </p>
  );
}

function ReplayControls({
  replay,
  player,
  canReplay,
  preparing,
  orderScope,
  onStart,
  describe,
}: {
  replay: ReplayState;
  player: ReplayPlayer;
  canReplay: boolean;
  preparing: boolean;
  orderScope: boolean;
  onStart: (scope: "run" | "order") => void;
  describe: string;
}) {
  if (replay.status === "idle") {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="secondary" size="sm" disabled={!canReplay || preparing} loading={preparing} onClick={() => onStart("run")} icon={<History className="size-4" aria-hidden="true" />}>
          Replay this run
        </Button>
        {orderScope ? (
          <Button variant="soft" size="sm" disabled={!canReplay || preparing} onClick={() => onStart("order")} icon={<Play className="size-4" aria-hidden="true" />}>
            Replay the whole order
          </Button>
        ) : null}
      </div>
    );
  }
  const playing = replay.status === "playing";
  return (
    <div className="grid gap-2">
      <div role="group" aria-label="Replay controls" className="flex flex-wrap items-center gap-2">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => (playing ? player.pause() : player.play())}
          icon={playing ? <Pause className="size-4" aria-hidden="true" /> : <Play className="size-4" aria-hidden="true" />}
        >
          {playing ? "Pause" : replay.status === "finished" ? "Play again" : "Play"}
        </Button>
        <Button variant="ghost" size="sm" aria-label="Previous event" disabled={replay.position <= 1} onClick={() => player.step(-1)} icon={<StepBack className="size-4" aria-hidden="true" />} />
        <Button variant="ghost" size="sm" aria-label="Next event" disabled={replay.position >= replay.total} onClick={() => player.step(1)} icon={<StepForward className="size-4" aria-hidden="true" />} />
        <Button variant="ghost" size="sm" onClick={() => player.stop()} icon={<X className="size-4" aria-hidden="true" />}>
          Exit replay
        </Button>
      </div>
      <p className="text-[13px] text-ink-soft" data-testid="workflow-replay-progress">
        <span className="font-bold text-ink tabular">
          Event {replay.position} of {replay.total}
        </span>
        {replay.tracks.length > 1 && replay.frame ? <span className="tabular"> · run {replay.frame.track + 1} of {replay.tracks.length}</span> : null}
        {describe ? `: ${describe}` : ""}
      </p>
      {replay.omitted > 0 ? (
        <p className="text-xs text-muted" data-testid="workflow-replay-partial">
          {`Partial replay: ${replay.omitted} run${replay.omitted === 1 ? " is" : "s are"} not held on this page, so ${replay.omitted === 1 ? "it is" : "they are"} left out.`}
        </p>
      ) : null}
    </div>
  );
}

function Notice({ title, children, action, tone = "info" }: { title: string; children?: ReactNode; action?: ReactNode; tone?: "info" | "error" | "loading" }) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={cn("grid place-items-center rounded-[22px] border border-dashed px-5 py-10 text-center", tone === "error" ? "border-brand/40 bg-brand-50/60" : "border-sand-dark bg-surface/70")}
    >
      {tone === "loading" ? <Loader2 className="size-6 text-muted motion-safe:animate-spin" aria-hidden="true" /> : tone === "error" ? <TriangleAlert className="size-6 text-brand-dark" aria-hidden="true" /> : <Info className="size-6 text-muted" aria-hidden="true" />}
      <p className="mt-2 font-display text-lg font-semibold">{title}</p>
      {children ? <div className="mx-auto mt-1 max-w-md text-[14px] leading-relaxed text-muted">{children}</div> : null}
      {action ? <div className="mt-3">{action}</div> : null}
    </div>
  );
}

/** Says when this page left runs out to stay within its own cap (MAX_RUNS). */
function trimmedNote(snap: FeedSnapshot): string {
  const { order, conversation, other } = snap.trimmed;
  const total = order + conversation + other;
  if (total === 0) return "";
  const parts = [
    order > 0 ? `${order} run${order === 1 ? "" : "s"} of this order` : null,
    conversation > 0 ? `${conversation} assistant turn${conversation === 1 ? "" : "s"}` : null,
    other > 0 ? `${other} other run${other === 1 ? "" : "s"}` : null,
  ].filter(Boolean);
  return ` This page shows at most ${MAX_RUNS} runs, so it left out ${parts.join(", ")}: the older and repeated ones first, never the selected run or the runs that started and placed this order.`;
}

function retention(snap: FeedSnapshot): string {
  const limits = snap.limits;
  return limits
    ? `The backend keeps the latest ${limits.runsPerSession} runs of a visit for up to ${limits.retentionMinutes} minutes, in memory only.`
    : "The backend keeps a visit's latest runs for a limited time, in memory only.";
}

function RunView({
  feed,
  snap,
  entry,
  player,
  replay,
  orderScope,
}: {
  feed: WorkflowFeed;
  snap: FeedSnapshot;
  entry: RunEntry;
  player: ReplayPlayer;
  replay: ReplayState;
  orderScope: boolean;
}) {
  const wide = useMediaQuery("(min-width: 640px)", true);
  const [picked, setPicked] = useState<{ runId: string; nodeId: string } | null>(null);
  const [preparing, setPreparing] = useState(false);
  const replaying = replay.status !== "idle" && replay.frame?.runId === entry.runId;
  const upto = replaying ? replay.frame!.upto : undefined;
  const graph = useMemo(() => buildRunGraph(entry.events, { summary: entry.summary, upto }), [entry, upto]);
  const run = graph.run ?? entry.summary;
  const events = useMemo(() => orderedEvents(entry.events), [entry.events]);
  const lastShown = events[(upto ?? events.length) - 1] ?? null;
  const describe = lastShown ? describeEvent(lastShown) : "";
  const pickedId = picked && picked.runId === entry.runId && graph.nodes.some((node) => node.id === picked.nodeId) ? picked.nodeId : null;
  const nodeId = pickedId ?? graph.activeNodeId ?? graph.nodes[0]?.id ?? null;
  const node = graph.nodes.find((candidate) => candidate.id === nodeId) ?? null;
  if (!run) return null;
  const mode: Mode = replaying ? "replay" : run.status === "running" ? (snap.live.status === "live" ? "live" : "stale") : "recorded";
  const canReplay = run.status !== "running" && (entry.complete || entry.detail !== "missing");
  const announce = mode === "live" || mode === "replay" ? describe : "";

  const start = async (scope: "run" | "order") => {
    const ids = scope === "order" ? snap.orderRuns.filter((candidate) => candidate.status !== "running").map((candidate) => candidate.runId) : [entry.runId];
    setPreparing(true);
    try {
      await feed.loadRuns(ids);
    } finally {
      setPreparing(false);
    }
    const tracks = ids.flatMap((runId) => {
      const found = feed.entry(runId);
      return found && found.complete && found.events.length > 0 ? [{ runId, count: found.events.length }] : [];
    });
    setPicked(null);
    // Runs this page dropped to stay within its cap are not replayed; the replay says so.
    const omitted = ids.length - tracks.length + (scope === "order" ? snap.trimmed.order : 0);
    feed.setReplayRuns(tracks.map((track) => track.runId));
    player.start(tracks, omitted);
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_340px] xl:grid-cols-[minmax(0,1fr)_360px]">
      <div className="grid min-w-0 content-start gap-3">
        <ModeBanner mode={mode} run={run} />
        <div className="rounded-[22px] border border-line bg-surface p-2 shadow-soft sm:p-4">
          {graph.nodes.length > 0 ? (
            <WorkflowGraph
              graph={graph}
              selectedId={nodeId}
              onSelect={(id) => setPicked({ runId: entry.runId, nodeId: id })}
              label={`Workflow of ${runTitle(run)}, in the order it ran`}
              replaying={replaying}
              wide={wide}
            />
          ) : (
            <p className="p-4 text-sm text-muted">No steps recorded yet.</p>
          )}
          {entry.detail === "loading" ? (
            <p className="flex items-center gap-2 px-2 pt-2 text-xs text-muted">
              <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" /> Loading this run&apos;s recorded steps…
            </p>
          ) : entry.detail === "missing" && !entry.complete ? (
            <p className="px-2 pt-2 text-xs text-muted">This run&apos;s earlier steps are no longer held, so only what arrived live is shown.</p>
          ) : entry.detail === "error" ? (
            <p className="flex flex-wrap items-center gap-2 px-2 pt-2 text-xs text-brand-dark">
              Couldn&apos;t load this run&apos;s steps.
              <button type="button" className="font-bold underline" onClick={() => feed.retry()}>
                Try again
              </button>
            </p>
          ) : null}
          {graph.notRun.length > 0 ? (
            <p className="mt-2 border-t border-dashed border-sand-dark px-2 pt-2 text-xs text-muted" data-testid="workflow-not-run">
              <span className="font-bold">Not used for this request:</span> {graph.notRun.map((tool) => nodeLabel(tool).label).join(", ")}
            </p>
          ) : null}
        </div>
        <ReplayControls replay={replay} player={player} canReplay={canReplay} preparing={preparing} orderScope={orderScope && snap.orderRuns.length > 1} onStart={(scope) => void start(scope)} describe={replaying ? describe : ""} />
        <StateLegend />
        <p className="sr-only" aria-live="polite">
          {announce}
        </p>
      </div>
      <div className="grid min-w-0 content-start gap-4">
        <NodeInspector node={node} graph={graph} replaying={replaying} />
        <RunMetrics run={run} unattributed={graph.unattributedCalls} />
      </div>
    </div>
  );
}

function LiveWorkflow({ order }: { order: PlacedOrder }) {
  const [feed] = useState(() => workflowFeedFor(order));
  const [player] = useState(() => new ReplayPlayer());
  const headingId = useId();
  useEffect(() => {
    feed.acquire();
    // Hidden (another tab of the page, Back/Forward): live updates close and a replay pauses.
    return () => {
      feed.release();
      player.pause();
    };
  }, [feed, player]);
  const snap = useSyncExternalStore(feed.subscribe, feed.getSnapshot, feed.getSnapshot);
  const replay = useSyncExternalStore(player.subscribe, player.getState, player.getState);
  // The runs a replay shows are kept past the page's cap while it lasts.
  useEffect(() => feed.setReplayRuns(replay.tracks.map((track) => track.runId)), [feed, replay.tracks]);
  // A run the replay shows is gone (a reset, or dropped all the same): the replay ends.
  const lostFrame = replay.frame !== null && !snap.runs.has(replay.frame.runId);
  useEffect(() => {
    if (lostFrame) player.stop();
  }, [lostFrame, player]);

  const view = snap.view;
  const runs = view === "order" ? snap.orderRuns : snap.turns;
  const list = view === "order" ? snap.orderList : snap.sessionList;
  const selectedId = snap.selected[view];
  const shownId = replay.frame?.runId ?? selectedId;
  const entry = shownId ? (snap.runs.get(shownId) ?? null) : null;

  const choose = (runId: string) => {
    player.stop();
    feed.select(runId);
  };
  const switchView = (next: ViewId) => {
    player.stop();
    feed.setView(next);
  };

  let body: ReactNode;
  if (runs.length === 0 || !entry?.summary) {
    if (snap.live.status === "ended") {
      body = <Notice title="This visit's workflow can't be shown">Your visit ended or was restarted, so its recorded runs are not read any more.</Notice>;
    } else if (list.status === "error") {
      body = (
        <Notice
          tone="error"
          title="We couldn't load the recorded workflow"
          action={
            <Button variant="secondary" size="sm" onClick={() => feed.retry()} icon={<RefreshCw className="size-4" aria-hidden="true" />}>
              Try again
            </Button>
          }
        >
          {list.message}
        </Notice>
      );
    } else if (list.status !== "ready") {
      body = <Notice tone="loading" title="Loading the recorded workflow…" />;
    } else if (view === "order") {
      body = (
        <Notice title="This order's recorded workflow isn't held any more">
          {retention(snap)} Older runs, and runs from before a server restart, are dropped, so this order can&apos;t be shown or replayed now.
        </Notice>
      );
    } else {
      body = <Notice title="No assistant turns recorded yet">Ask Aaru something in this visit and its workflow appears here as it runs.</Notice>;
    }
  } else {
    body = <RunView key={entry.runId} feed={feed} snap={snap} entry={entry} player={player} replay={replay} orderScope={view === "order"} />;
  }

  return (
    <section aria-labelledby={headingId} className="grid gap-4" data-testid="workflow-panel" data-view={view}>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h2 id={headingId} className="font-display text-2xl font-semibold">
            AI workflow
          </h2>
          <p className="mt-0.5 max-w-2xl text-[14px] leading-relaxed text-muted">
            What Baratie&apos;s backend recorded for this visit: the LangGraph nodes, tools, retrieval, kitchen checks and your approvals, with measured timings.
          </p>
        </div>
        <LiveBadge live={snap.live} onRetry={() => feed.retry()} />
      </div>
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
        <ViewSwitch view={view} onChange={switchView} counts={{ order: snap.orderRuns.length, conversation: snap.turns.length }} />
        <label className="inline-flex min-h-10 items-center gap-2 text-sm font-semibold text-ink-soft">
          <input type="checkbox" className="size-4 accent-[var(--color-ink)]" checked={snap.follow} onChange={(event) => feed.setFollow(event.target.checked)} />
          Follow new activity
        </label>
      </div>
      {runs.length > 0 ? (
        <div className="grid gap-1.5">
          {view === "order" ? <TotalsLine totals={snap.orderTotals} trimmed={snap.trimmed.order} /> : null}
          <RunList runs={runs} selectedId={replay.frame?.runId ?? selectedId} label={view === "order" ? "Runs of this order" : "Assistant turns of this visit"} onSelect={choose} />
        </div>
      ) : null}
      {body}
      <div className="grid gap-1 text-xs leading-relaxed text-muted">
        <p className="flex gap-1.5">
          <Info className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
          <span>
            Live and recorded runs come from Baratie&apos;s backend; a replay shows the record again without running anything. The Kitchen and Waiter tabs are illustrations, not recordings.
          </span>
        </p>
        <p className="pl-5">
          {retention(snap)}
          {snap.evicted ? " Older runs of this visit were dropped to stay within that limit." : ""}
          {trimmedNote(snap)}
          {view === "order" && snap.otherOrderRuns.length > 0
            ? ` ${snap.otherOrderRuns.length} other order run${snap.otherOrderRuns.length === 1 ? "" : "s"} of this visit belong to another review, not to this order.`
            : ""}
        </p>
      </div>
    </section>
  );
}

function MockNotice() {
  return (
    <div className="grid place-items-center rounded-[22px] border border-dashed border-sand-dark bg-surface/70 px-6 py-12 text-center sm:py-16" data-testid="workflow-panel" data-view="mock">
      <span className="grid size-16 place-items-center rounded-2xl bg-gold-50 text-[#8A5A10]">
        <FlaskConical className="size-8" aria-hidden="true" />
      </span>
      <h2 className="mt-4 font-display text-2xl font-semibold">No recorded workflow in this preview</h2>
      <p className="mx-auto mt-2 max-w-md text-[15px] leading-relaxed text-muted">
        This preview runs without Baratie&apos;s backend, so no AI workflow ran for this order and nothing is shown or simulated here. In the live app this tab shows the steps the backend recorded, live and as a replay.
      </p>
      <p className="mt-4 inline-flex items-center rounded-full bg-sand px-3 py-1 text-xs font-bold text-ink-soft">Preview build</p>
    </div>
  );
}

/** The AI Workflow tab: the backend's recorded runs of this order and visit (live builds only). */
export function WorkflowPanel({ order }: { order: PlacedOrder }) {
  if (IS_MOCK) return <MockNotice />;
  return <LiveWorkflow order={order} />;
}
