"use client";

import {
  Clock3,
  BellRing,
  BookOpen,
  Boxes,
  Brain,
  ChefHat,
  CircleCheck,
  CircleDashed,
  CircleMinus,
  CircleQuestionMark,
  CircleX,
  ClipboardCheck,
  CloudSun,
  Gauge,
  History,
  Hourglass,
  ListChecks,
  Loader2,
  MessageSquare,
  Pencil,
  Ban,
  Receipt,
  Route,
  Search,
  Send,
  Shuffle,
  Sparkles,
  Timer,
  UserCheck,
  Utensils,
  type LucideIcon,
} from "lucide-react";
import type { GraphNode, NodeState, RunGraph } from "@/features/workflow/graph";
import { formatDuration, PIPELINE_STEPS } from "@/features/workflow/labels";
import type { WorkflowNodeName } from "@/types/workflow";
import { cn } from "@/utils/cn";
import "@/features/workflow/workflow.css";

export const STATE_TEXT: Record<NodeState, string> = {
  not_run: "Not run",
  running: "Running",
  completed: "Completed",
  waiting: "Waiting for the guest",
  failed: "Failed",
  fallback: "Provider fallback",
  skipped: "Skipped",
  unknown: "End not recorded",
};

export const STATE_STYLE: Record<NodeState, { card: string; tint: string; text: string; icon: LucideIcon; spin?: boolean }> = {
  not_run: { card: "border-dashed border-line bg-sand/30", tint: "bg-sand text-muted", text: "text-muted", icon: CircleDashed },
  running: { card: "border-sky-500 bg-sky-50", tint: "bg-sky-100 text-sky-800", text: "text-sky-800", icon: Loader2, spin: true },
  completed: { card: "border-leaf/55 bg-leaf-50/70", tint: "bg-leaf-50 text-leaf-dark", text: "text-leaf-dark", icon: CircleCheck },
  waiting: { card: "border-gold bg-gold-50", tint: "bg-gold/25 text-[#8A5A10]", text: "text-[#8A5A10]", icon: Hourglass },
  failed: { card: "border-brand/70 bg-brand-50", tint: "bg-brand-100 text-brand-dark", text: "text-brand-dark", icon: CircleX },
  fallback: { card: "border-violet-500 bg-violet-50", tint: "bg-violet-100 text-violet-800", text: "text-violet-800", icon: Shuffle },
  skipped: { card: "border-dashed border-line bg-sand/30", tint: "bg-sand text-muted", text: "text-muted", icon: CircleMinus },
  unknown: { card: "border-dashed border-ink-soft/30 bg-surface", tint: "bg-sand text-ink-soft", text: "text-ink-soft", icon: CircleQuestionMark },
};

export const NODE_ICONS: Record<WorkflowNodeName | "request" | "replay", LucideIcon> = {
  request: Send,
  replay: History,
  supervisor: Route,
  interpret: Brain,
  availability: Boxes,
  menu: BookOpen,
  knowledge: Search,
  weather: CloudSun,
  kitchen: ChefHat,
  recommend: Sparkles,
  draft: Pencil,
  service: BellRing,
  orders: Receipt,
  respond: MessageSquare,
  review: ClipboardCheck,
  evaluate: Gauge,
  await_customer: UserCheck,
  record: ListChecks,
  change: Pencil,
  execute: Utensils,
  cancel: Ban,
  edit: Pencil,
  timing: Timer,
  clock: Clock3,
};

/** The key of a node's icon in NODE_ICONS. */
export function iconKey(node: GraphNode): keyof typeof NODE_ICONS {
  return node.node ?? (node.type === "replay" ? "replay" : "request");
}

export function StateIcon({ state, className }: { state: NodeState; className?: string }) {
  const style = STATE_STYLE[state];
  const Icon = style.icon;
  return <Icon className={cn("shrink-0", style.spin && "motion-safe:animate-spin", className)} aria-hidden="true" />;
}

function stateText(state: NodeState, replaying: boolean): string {
  if (state === "not_run" && replaying) return "Not reached yet";
  return STATE_TEXT[state];
}

function Pipeline({ node }: { node: GraphNode }) {
  const steps = node.retrieval?.steps ?? [];
  if (steps.length === 0) return null;
  return (
    <span className="mt-1.5 flex flex-wrap gap-1" aria-hidden="true">
      {PIPELINE_STEPS.map(({ name, short }) => {
        const step = steps.find((candidate) => candidate.name === name);
        const state: NodeState = !step ? "not_run" : step.status === "completed" ? "completed" : step.status === "fallback" ? "fallback" : step.status === "failed" ? "failed" : "skipped";
        return (
          <span key={name} className={cn("rounded-md px-1.5 py-0.5 text-[10px] leading-none font-bold", STATE_STYLE[state].tint)}>
            {short}
          </span>
        );
      })}
    </span>
  );
}

function NodeCard({
  node,
  selected,
  replaying,
  fresh,
  onSelect,
}: {
  node: GraphNode;
  selected: boolean;
  replaying: boolean;
  fresh: boolean;
  onSelect: (id: string) => void;
}) {
  const style = STATE_STYLE[node.state];
  const Icon = NODE_ICONS[iconKey(node)];
  const duration = formatDuration(node.durationMs);
  const pipeline = node.retrieval
    ? PIPELINE_STEPS.map(({ name, short }) => `${short} ${node.retrieval!.steps.find((step) => step.name === name)?.status ?? "not run"}`).join(", ")
    : "";
  const name = [`${node.label}: ${stateText(node.state, replaying)}`, duration, node.role, pipeline].filter(Boolean).join(", ");
  return (
    <button
      type="button"
      aria-label={name}
      aria-pressed={selected}
      onClick={() => onSelect(node.id)}
      data-node={node.node ?? node.type}
      data-label={node.label}
      data-state={node.state}
      data-fresh={fresh ? "true" : undefined}
      className={cn(
        "wf-node relative flex min-h-[4.5rem] w-full max-w-[16rem] min-w-0 flex-col rounded-2xl border-2 px-2 py-2 text-left sm:px-3",
        style.card,
        selected ? "ring-2 ring-ink ring-offset-2 ring-offset-surface" : "hover:shadow-soft",
      )}
    >
      <span className="flex items-center justify-between gap-1">
        <span className={cn("grid size-7 shrink-0 place-items-center rounded-lg sm:size-8", style.tint)}>
          <Icon className="size-4" aria-hidden="true" />
        </span>
        {duration ? (
          <span className="truncate text-[11px] font-bold text-ink-soft tabular sm:text-xs" title="Measured duration">
            {duration}
          </span>
        ) : null}
      </span>
      <span className="mt-1.5 line-clamp-2 text-[12.5px] leading-tight font-bold break-words text-ink sm:text-sm">{node.label}</span>
      <span className={cn("mt-0.5 inline-flex min-w-0 items-start gap-1 text-[11px] leading-tight font-semibold sm:text-xs", style.text)}>
        <StateIcon state={node.state} className="mt-px size-3.5 max-[379px]:hidden" />
        <span className="min-w-0 break-words">{stateText(node.state, replaying)}</span>
      </span>
      {node.node === "knowledge" ? <Pipeline node={node} /> : null}
    </button>
  );
}

type LinkState = "done" | "active" | "pending";

function linkState(below: GraphNode[]): LinkState {
  if (below.some((node) => node.state === "running")) return "active";
  if (below.every((node) => node.state === "not_run")) return "pending";
  return "done";
}

/** Lines from each node of one stage to each node of the next, through a shared bar (SVG path, 100 × 24 box). */
function connectorPath(above: number, below: number, columns: (count: number) => number): string {
  const centers = (count: number) => {
    const cols = columns(count);
    return Array.from({ length: Math.min(count, cols) }, (_, index) => ((index + 0.5) / cols) * 100);
  };
  const from = centers(above);
  const to = centers(below);
  const xs = [...from, ...to];
  const left = Math.min(...xs);
  const right = Math.max(...xs);
  return [...from.map((x) => `M${x} 0V12`), left < right ? `M${left} 12H${right}` : "", ...to.map((x) => `M${x} 12V24`)].join("");
}

export function WorkflowGraph({
  graph,
  selectedId,
  onSelect,
  label,
  replaying,
  wide,
}: {
  graph: RunGraph;
  selectedId: string | null;
  onSelect: (id: string) => void;
  label: string;
  replaying: boolean;
  /** Wide screens show every node of a stage in one row; phones at most three. */
  wide: boolean;
}) {
  const columns = (count: number) => (wide ? count : count > 3 ? 2 : count);
  const lastSeq = Math.max(0, ...graph.nodes.map((node) => node.endSeq ?? node.startSeq));
  return (
    <ol aria-label={label} className="grid" data-testid="workflow-graph">
      {graph.layers.map((layer, index) => {
        const cols = columns(layer.length);
        const previous = graph.layers[index - 1];
        return (
          <li key={layer.map((node) => node.id).join("|")}>
            {previous ? (
              <svg viewBox="0 0 100 24" preserveAspectRatio="none" className="block h-6 w-full sm:h-7" aria-hidden="true" focusable="false">
                <path className="wf-link" data-state={linkState(layer)} d={connectorPath(previous.length, layer.length, columns)} />
              </svg>
            ) : null}
            {layer.length > 1 ? <span className="sr-only">{`These ${layer.length} steps ran side by side:`}</span> : null}
            <ul className="grid" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))` }}>
              {layer.map((node) => (
                <li key={node.id} className="flex min-w-0 justify-center px-1 pb-1 sm:px-1.5" data-testid="workflow-node">
                  <NodeCard
                    node={node}
                    selected={node.id === selectedId}
                    replaying={replaying}
                    fresh={node.state !== "not_run" && (node.startSeq === lastSeq || node.endSeq === lastSeq) && (replaying || node.state === "running")}
                    onSelect={onSelect}
                  />
                </li>
              ))}
            </ul>
          </li>
        );
      })}
    </ol>
  );
}

const LEGEND: NodeState[] = ["not_run", "running", "completed", "waiting", "failed", "fallback"];

export function StateLegend() {
  return (
    <ul aria-label="Step states" className="flex flex-wrap gap-x-3 gap-y-1.5 text-xs text-ink-soft">
      {LEGEND.map((state) => (
        <li key={state} className="inline-flex items-center gap-1.5">
          <span className={cn("grid size-5 place-items-center rounded-md", STATE_STYLE[state].tint)}>
            <StateIcon state={state} className="size-3" />
          </span>
          {STATE_TEXT[state]}
        </li>
      ))}
    </ul>
  );
}
