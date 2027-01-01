import type { Page } from "@playwright/test";

/**
 * Records, from before the page loads, how the "Try asking" guide comes on screen:
 * every guide dialog added to or removed from the document (MutationObserver), and one
 * sample per animation frame of each guide dialog and backdrop on screen (opacity,
 * position, scale). Also when view transitions start and finish.
 */
export interface GuideFrame {
  t: number;
  /** Guide dialogs in the document. */
  dialogs: number;
  /** Per guide dialog: panel opacity, top, transform scale, backdrop opacity. */
  panels: { opacity: number; top: number; scale: number; backdrop: number; id: number }[];
  viewTransition: boolean;
}

export interface GuideEvent {
  t: number;
  type: "added" | "removed" | "vt-start" | "vt-end";
  id?: number;
}

export interface GuideMotionRecord {
  events: GuideEvent[];
  frames: GuideFrame[];
}

export async function recordGuideMotion(page: Page) {
  await page.addInitScript(() => {
    const events: GuideEvent[] = [];
    const frames: GuideFrame[] = [];
    const ids = new WeakMap<Element, number>();
    let nextId = 1;
    let transitions = 0;
    const w = window as unknown as { __guideMotion: GuideMotionRecord };
    w.__guideMotion = { events, frames };
    const now = () => Math.round(performance.now());
    const isGuide = (el: Element) => el.getAttribute("role") === "dialog" && (el.textContent ?? "").includes("Try asking Aaru");
    const guidesIn = (node: Node): Element[] => {
      if (!(node instanceof Element)) return [];
      const found = [...node.querySelectorAll('[role="dialog"]')].filter(isGuide);
      return isGuide(node) ? [node, ...found] : found;
    };
    const idOf = (el: Element) => {
      if (!ids.has(el)) ids.set(el, nextId++);
      return ids.get(el)!;
    };

    const start = document.startViewTransition?.bind(document);
    if (start) {
      document.startViewTransition = ((arg: Parameters<typeof start>[0]) => {
        const transition = start(arg);
        transitions++;
        events.push({ t: now(), type: "vt-start" });
        transition.finished.finally(() => {
          transitions--;
          events.push({ t: now(), type: "vt-end" });
        });
        return transition;
      }) as typeof document.startViewTransition;
    }

    new MutationObserver((records) => {
      for (const record of records) {
        // Text arrives after the element: check additions again on the next frame too.
        for (const node of record.addedNodes) for (const el of guidesIn(node)) events.push({ t: now(), type: "added", id: idOf(el) });
        for (const node of record.removedNodes) for (const el of guidesIn(node)) events.push({ t: now(), type: "removed", id: idOf(el) });
      }
    }).observe(document, { childList: true, subtree: true });

    const sample = () => {
      const dialogs = [...document.querySelectorAll('[role="dialog"]')].filter(isGuide);
      if (dialogs.length > 0 || frames.length > 0) {
        frames.push({
          t: now(),
          dialogs: dialogs.length,
          viewTransition: transitions > 0,
          panels: dialogs.map((el) => {
            const style = getComputedStyle(el);
            const matrix = style.transform === "none" ? null : new DOMMatrixReadOnly(style.transform);
            const backdrop = el.previousElementSibling;
            return {
              id: idOf(el),
              opacity: Number(style.opacity),
              top: Math.round(el.getBoundingClientRect().top),
              scale: matrix ? Math.round(matrix.a * 1000) / 1000 : 1,
              backdrop: backdrop ? Number(getComputedStyle(backdrop).opacity) : -1,
            };
          }),
        });
      }
      if (frames.length < 2000) requestAnimationFrame(sample);
    };
    requestAnimationFrame(sample);
  });
  return {
    read: () => page.evaluate(() => (window as unknown as { __guideMotion: GuideMotionRecord }).__guideMotion),
    /** Samples and events until the guide has been still (fully shown) for a while. */
    async settled(): Promise<GuideMotionRecord> {
      await page.waitForFunction(() => {
        const { frames } = (window as unknown as { __guideMotion: GuideMotionRecord }).__guideMotion;
        const last = frames.slice(-20);
        return last.length === 20 && last.every((f) => f.dialogs === 1 && f.panels[0].opacity === 1 && f.panels[0].scale === 1);
      });
      return this.read();
    },
  };
}

/** What went wrong in a recorded entrance, if anything (empty when it was one clean entrance). */
export function entranceProblems({ events, frames }: GuideMotionRecord): string[] {
  const problems: string[] = [];
  const added = events.filter((e) => e.type === "added");
  const removed = events.filter((e) => e.type === "removed");
  const ids = new Set(added.map((e) => e.id));
  if (ids.size !== 1) problems.push(`${ids.size} guide dialogs were added (${JSON.stringify(added)})`);
  if (removed.length > 0) problems.push(`a guide dialog was removed during the entrance (${JSON.stringify(removed)})`);
  // During a view transition the page is painted as snapshots above the live document,
  // so a guide added then would animate in unseen under the arriving page and pop up
  // again when the transition ends.
  let transitionStart: number | null = null;
  for (const event of events) {
    if (event.type === "vt-start") transitionStart = event.t;
    else if (event.type === "vt-end") transitionStart = null;
    else if (event.type === "added" && transitionStart !== null) {
      problems.push(`the guide was added at ${event.t} ms, during a view transition that started at ${transitionStart} ms`);
    }
  }
  const during = frames.find((f) => f.dialogs > 0 && f.viewTransition);
  if (during) problems.push(`the guide was in the document during a view transition at ${during.t} ms`);
  const shown = frames.filter((f) => f.dialogs > 0);
  if (shown.length === 0) problems.push("the guide was never on screen");
  const double = frames.find((f) => f.dialogs > 1);
  if (double) problems.push(`two guide dialogs at once at ${double.t} ms`);
  const firstShown = frames.findIndex((f) => f.dialogs > 0);
  const gap = frames.slice(firstShown).find((f) => f.dialogs === 0);
  if (firstShown >= 0 && gap) problems.push(`the guide disappeared at ${gap.t} ms after first showing`);
  // Opacity and scale only go up during an entrance; a drop means it closed or started over.
  let opacity = 0;
  let scale = 0;
  let backdrop = 0;
  for (const frame of shown) {
    if (frame.dialogs !== 1) continue;
    const p = frame.panels[0];
    if (p.opacity < opacity - 0.02) problems.push(`panel opacity fell from ${opacity} to ${p.opacity} at ${frame.t} ms`);
    if (p.scale < scale - 0.002) problems.push(`panel scale fell from ${scale} to ${p.scale} at ${frame.t} ms`);
    if (p.backdrop >= 0 && p.backdrop < backdrop - 0.02) problems.push(`backdrop opacity fell from ${backdrop} to ${p.backdrop} at ${frame.t} ms`);
    opacity = Math.max(opacity, p.opacity);
    scale = Math.max(scale, p.scale);
    backdrop = Math.max(backdrop, p.backdrop);
  }
  return [...new Set(problems)].slice(0, 12);
}
