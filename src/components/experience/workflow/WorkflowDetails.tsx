"use client";

import { ShieldCheck } from "lucide-react";
import type { ReactNode } from "react";
import type { OrderTotals } from "@/features/workflow/feed";
import type { GraphNode, NodeState, RunGraph, StepRecord } from "@/features/workflow/graph";
import {
  CHECK_DETAIL_LABELS,
  decisionLabel,
  formatDuration,
  intentLabel,
  nodeLabel,
  outcomeLabel,
  PROVIDER_LABELS,
  RETRIEVAL_LABELS,
  RETRIEVAL_METHOD_LABELS,
  RUN_STATUS_LABELS,
  runKindLabel,
  shortRunId,
  triggerLabel,
} from "@/features/workflow/labels";
import type { WorkflowProviderCall, WorkflowRunSummary, WorkflowTokens } from "@/types/workflow";
import { cn } from "@/utils/cn";
import { iconKey, NODE_ICONS, STATE_STYLE, STATE_TEXT, StateIcon } from "./WorkflowGraph";

const KIND_LABELS: Record<StepRecord["kind"], string> = { node: "Graph node", tool: "Tool call", model: "Model call", check: "Check" };
const STEP_STATUS: Record<NonNullable<StepRecord["status"]>, string> = {
  completed: "Completed",
  failed: "Failed",
  skipped: "Skipped",
  fallback: "Fallback",
  waiting: "Waiting for the guest",
};

function Row({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] font-bold tracking-wide text-muted uppercase">{term}</dt>
      <dd className="mt-0.5 text-sm font-semibold break-words text-ink">{children}</dd>
    </div>
  );
}

function None({ children }: { children: ReactNode }) {
  return <span className="font-medium text-muted">{children}</span>;
}

function tokenText(tokens: WorkflowTokens): ReactNode {
  if (tokens.input === null && tokens.output === null && tokens.reasoning === null) return <None>Not reported</None>;
  const parts = [
    tokens.input !== null ? `${tokens.input} in` : null,
    tokens.output !== null ? `${tokens.output} out` : null,
    tokens.reasoning !== null ? `${tokens.reasoning} reasoning` : null,
    tokens.cachedInput !== null ? `${tokens.cachedInput} cached` : null,
  ].filter(Boolean);
  return parts.join(" · ");
}

export function StateChip({ state, replaying = false }: { state: NodeState; replaying?: boolean }) {
  const style = STATE_STYLE[state];
  return (
    <span className={cn("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-bold", style.tint)}>
      <StateIcon state={state} className="size-3.5" />
      {state === "not_run" && replaying ? "Not reached yet" : STATE_TEXT[state]}
    </span>
  );
}

function CallList({ calls }: { calls: readonly WorkflowProviderCall[] }) {
  return (
    <ul className="mt-1.5 grid gap-1.5">
      {calls.map((call, index) => (
        <li key={index} className="rounded-xl border border-line bg-surface px-2.5 py-2 text-[13px]">
          <span className="font-bold">{PROVIDER_LABELS[call.provider] ?? call.provider}</span> <code className="text-xs break-all text-ink-soft">{call.model}</code>
          <span className="block text-ink-soft">
            {call.purpose === "embedding" ? "Embedding" : "Generation"} · {call.outcome === "ok" ? "answered" : call.outcome} · {formatDuration(call.durationMs)}
            {call.fallback ? <span className="font-bold text-violet-800"> · fallback</span> : null}
          </span>
          <span className="block text-xs text-muted">Tokens: {tokenText(call.tokens)}</span>
        </li>
      ))}
    </ul>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="mt-3 border-t border-dashed border-sand-dark pt-3">
      <h4 className="text-xs font-extrabold tracking-[0.12em] text-muted uppercase">{title}</h4>
      {children}
    </div>
  );
}

function RequestDetails({ run }: { run: WorkflowRunSummary }) {
  return (
    <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-2">
      <Row term="Started by">{triggerLabel(run)}</Row>
      <Row term="Category">{run.kind === "assistant_turn" ? (intentLabel(run.intent) ?? <None>Not set</None>) : runKindLabel(run.kind)}</Row>
      {run.kind === "assistant_turn" ? <Row term="Route">{run.route === "rules" ? "Rules" : run.route === "model" ? "Language model" : run.route === "action" ? "Action (no model)" : <None>Not set</None>}</Row> : null}
      {run.intents.length > 1 ? <Row term="Also asked">{run.intents.slice(1).map((intent) => intentLabel(intent)).join(", ")}</Row> : null}
      {run.correlation.reviewVersion !== null ? <Row term="Review version">{run.correlation.reviewVersion}</Row> : null}
      {run.aiUnavailable ? <Row term="Model not used">{run.aiUnavailable}</Row> : null}
    </dl>
  );
}

/** What one node did, from its recorded events only. */
export function NodeInspector({ node, graph, replaying }: { node: GraphNode | null; graph: RunGraph; replaying: boolean }) {
  if (!node) {
    return (
      <section aria-label="Selected step" className="rounded-[22px] border border-line bg-surface p-4 text-sm text-muted shadow-soft sm:p-5">
        Select a step in the graph to see what it did.
      </section>
    );
  }
  const Icon = NODE_ICONS[iconKey(node)];
  const notes = node.steps.filter((step) => step.summary);
  const details = node.steps.flatMap((step) => Object.entries(step.details ?? {}));
  return (
    <section aria-labelledby="wf-step-heading" className="rounded-[22px] border border-line bg-surface p-4 shadow-soft sm:p-5" data-testid="workflow-inspector">
      <p className="text-[11px] font-extrabold tracking-[0.14em] text-muted uppercase">Selected step</p>
      <div className="mt-1.5 flex items-start gap-2.5">
        <span className={cn("grid size-10 shrink-0 place-items-center rounded-xl", STATE_STYLE[node.state].tint)}>
          <Icon className="size-5" aria-hidden="true" />
        </span>
        <div className="min-w-0">
          <h3 id="wf-step-heading" className="font-display text-lg leading-tight font-semibold">
            {node.label}
          </h3>
          <p className="mt-1 flex flex-wrap items-center gap-1.5 text-xs font-semibold text-muted">
            <StateChip state={node.state} replaying={replaying} />
            <span>{node.role}</span>
            {node.durationMs !== null ? <span className="tabular">· {formatDuration(node.durationMs)} measured</span> : null}
          </p>
        </div>
      </div>
      <p className="mt-2.5 text-[13px] leading-relaxed text-ink-soft">{node.about}</p>

      {node.type === "request" && graph.run ? <RequestDetails run={graph.run} /> : null}
      {node.type === "replay" ? (
        <p className="mt-2 text-[13px] text-ink-soft">{node.replayOf ? `Repeats run ${shortRunId(node.replayOf)}.` : "The run it repeats is no longer held."}</p>
      ) : null}

      {node.steps.length > 0 ? (
        <Section title="Recorded steps">
          <ul className="mt-1.5 grid gap-1">
            {node.steps.map((step, index) => (
              <li key={index} className="flex items-baseline justify-between gap-2 text-[13px]">
                <span className="font-semibold">{KIND_LABELS[step.kind]}</span>
                <span className="text-right text-ink-soft tabular">
                  {step.status === null ? (graph.finished ? "End not recorded" : "Running") : STEP_STATUS[step.status]}
                  {step.status === "skipped" && step.kind === "model" ? " (no call sent)" : ""}
                  {step.durationMs !== null && step.status !== "skipped" ? ` · ${formatDuration(step.durationMs)}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      {notes.length > 0 ? (
        <Section title="Recorded note">
          <ul className="mt-1.5 grid gap-1">
            {notes.map((step, index) => (
              <li key={index}>
                <code className="block rounded-lg bg-sand/60 px-2 py-1 text-xs break-words text-ink-soft">{step.summary}</code>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      {details.length > 0 ? (
        <Section title="Counts">
          <dl className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1.5">
            {details.map(([key, value]) => (
              <Row key={key} term={CHECK_DETAIL_LABELS[key] ?? key}>
                {typeof value === "boolean" ? (value ? "Yes" : "No") : value}
              </Row>
            ))}
          </dl>
        </Section>
      ) : null}

      {node.human.length > 0 ? (
        <Section title="Guest approval">
          <ul className="mt-1.5 grid gap-1 text-[13px]">
            {node.human.map((human, index) => (
              <li key={index}>
                {human.state === "waiting"
                  ? `Paused for the guest${human.reviewVersion !== null ? ` at review version ${human.reviewVersion}` : ""}${human.pending !== null ? `, ${human.pending} open question${human.pending === 1 ? "" : "s"}` : ""}.`
                  : `Guest decision received${human.decision ? `: ${decisionLabel(human.decision)}` : ""}.`}
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      {node.calls.length > 0 ? (
        <Section title="Model provider calls">
          <CallList calls={node.calls} />
        </Section>
      ) : null}

      {node.retrieval ? (
        <Section title="Retrieval">
          <dl className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1.5">
            <Row term="Method">{RETRIEVAL_METHOD_LABELS[node.retrieval.method] ?? node.retrieval.method}</Row>
            <Row term="Semantic search">{node.retrieval.semantic}</Row>
            <Row term="Sections kept">{node.retrieval.documents}</Row>
            <Row term="Citations">{node.retrieval.citations}</Row>
            <Row term="Evidence">{node.retrieval.grade.replaceAll("_", " ")}</Row>
            <Row term="Answer">{node.retrieval.answer.replaceAll("_", " ")}</Row>
            <Row term="Generation">{node.retrieval.generation === "llm" ? "Language model" : node.retrieval.generation}</Row>
            <Row term="Cycles">{`${node.retrieval.cycles}${node.retrieval.corrected ? " (corrected)" : ""}`}</Row>
          </dl>
          <ol className="mt-2.5 grid gap-1" aria-label="Retrieval pipeline">
            {node.retrieval.steps.map((step, index) => (
              <li key={index} className="rounded-lg bg-sand/40 px-2 py-1.5 text-[12.5px]">
                <span className="flex items-baseline justify-between gap-2">
                  <span className="font-semibold">{RETRIEVAL_LABELS[step.name]}</span>
                  <span className="shrink-0 text-ink-soft tabular">
                    {step.status} · {formatDuration(step.durationMs)}
                  </span>
                </span>
                {step.summary ? <code className="block text-[11.5px] break-words text-muted">{step.summary}</code> : null}
              </li>
            ))}
          </ol>
          {node.retrieval.problems.length > 0 ? <p className="mt-1.5 text-xs text-brand-dark">Checks raised: {node.retrieval.problems.join(", ")}</p> : null}
        </Section>
      ) : null}

      <p className="mt-3 flex gap-1.5 border-t border-dashed border-sand-dark pt-3 text-xs leading-relaxed text-muted">
        <ShieldCheck className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
        Recorded operations, codes, counts and measured times only. Messages, prompts, model output, reasoning, notes and prices are never recorded.
      </p>
    </section>
  );
}

/** The run's own metrics, as the backend measured them. */
export function RunMetrics({ run, unattributed }: { run: WorkflowRunSummary; unattributed: readonly WorkflowProviderCall[] }) {
  const m = run.metrics;
  const running = run.status === "running";
  return (
    <section aria-labelledby="wf-metrics-heading" className="rounded-[22px] border border-line bg-surface p-4 shadow-soft sm:p-5" data-testid="workflow-metrics">
      <h3 id="wf-metrics-heading" className="font-display text-lg font-semibold">
        Run metrics
      </h3>
      <dl className="mt-2.5 grid grid-cols-2 gap-x-3 gap-y-2.5">
        <Row term="Workflow ID">
          <code className="text-[13px]" title={run.runId}>
            {shortRunId(run.runId)}
          </code>
        </Row>
        <Row term="Category">{run.kind === "assistant_turn" ? (intentLabel(run.intent) ?? <None>Not set</None>) : runKindLabel(run.kind)}</Row>
        <Row term="Status">
          {RUN_STATUS_LABELS[run.status]}
          {run.outcome && !running ? <span className="font-medium text-ink-soft"> · {outcomeLabel(run.outcome)}</span> : null}
        </Row>
        <Row term="Total duration">{m.durationMs !== null ? formatDuration(m.durationMs) : <None>Running</None>}</Row>
        <Row term="Steps">{m.steps}</Row>
        <Row term="Tools">{m.tools.length > 0 ? m.tools.map((tool) => nodeLabel(tool).label).join(", ") : <None>None</None>}</Row>
        <Row term="Model provider">{m.providers.length > 0 ? m.providers.map((provider) => PROVIDER_LABELS[provider] ?? provider).join(", ") : <None>None used</None>}</Row>
        <Row term="Model">{m.models.length > 0 ? <code className="text-[13px] break-all">{m.models.join(", ")}</code> : <None>None used</None>}</Row>
        <Row term="LLM calls">{m.llmCalls}</Row>
        <Row term="Embedding calls">{m.embeddingCalls}</Row>
        <Row term="Tokens">{tokenText(m.tokens)}</Row>
        <Row term="Fallbacks">{m.fallbacks}</Row>
        <Row term="Retrieval">
          {m.retrieval ? `${RETRIEVAL_METHOD_LABELS[m.retrieval.method] ?? m.retrieval.method} · ${m.retrieval.documents} section${m.retrieval.documents === 1 ? "" : "s"}` : <None>Not used</None>}
        </Row>
        <Row term="Human approval">{run.humanApproval === "waiting" ? "Waiting for the guest" : run.humanApproval === "received" ? "Decision received" : <None>Not involved</None>}</Row>
        {m.errors.length > 0 || run.error ? <Row term="Errors">{[...new Set([...(run.error ? [run.error] : []), ...m.errors])].join(", ")}</Row> : null}
      </dl>
      {unattributed.length > 0 ? (
        <Section title="Model provider calls">
          <CallList calls={unattributed} />
        </Section>
      ) : null}
      {running ? <p className="mt-3 text-xs text-muted">This run is still running; its counts are final once it ends.</p> : null}
      {run.replayed ? <p className="mt-3 text-xs text-muted">A repeat of an earlier request: the stored result was returned, so nothing ran and nothing was charged.</p> : null}
      {run.truncated ? <p className="mt-3 text-xs text-muted">Only the first events of this run were kept (the backend keeps at most 200 per run).</p> : null}
    </section>
  );
}

export function TotalsLine({ totals, trimmed = 0 }: { totals: OrderTotals; trimmed?: number }) {
  const tokens = totals.tokens.input === null && totals.tokens.output === null ? "tokens not reported" : `${(totals.tokens.input ?? 0) + (totals.tokens.output ?? 0)} tokens`;
  return (
    <p className="text-[13px] text-ink-soft" data-testid="workflow-totals">
      <span className="font-bold text-ink">
        {totals.runs} run{totals.runs === 1 ? "" : "s"}
      </span>{" "}
      · {formatDuration(totals.durationMs)} measured · {totals.toolCalls} tool call{totals.toolCalls === 1 ? "" : "s"} · {totals.llmCalls} LLM call{totals.llmCalls === 1 ? "" : "s"} · {tokens}
      {totals.fallbacks > 0 ? ` · ${totals.fallbacks} fallback${totals.fallbacks === 1 ? "" : "s"}` : ""}
      {trimmed > 0 ? <span className="font-semibold text-ink"> · sums the runs shown; {trimmed} more not shown here</span> : null}
    </p>
  );
}
