/**
 * Server-Sent Events parsing for `fetch` bodies (EventSource cannot POST).
 * Follows the WHATWG event-stream rules: LF, CR or CRLF line ends (also split
 * across chunks), multi-byte UTF-8 split across chunks, comments, multi-line
 * `data`, and a trailing event without its blank line is dropped at the end.
 */
import { abortError } from "./errors";

export interface SseEvent {
  id: string | null;
  /** `message` when the stream names no event. */
  event: string;
  data: string;
}

/** Guards memory against a stream that never ends a line or an event. */
export const MAX_SSE_BUFFER_CHARS = 1_000_000;

export class SseBufferOverflow extends Error {
  constructor() {
    super("Event stream line or event too long");
    this.name = "SseBufferOverflow";
  }
}

export class SseParser {
  private readonly decoder = new TextDecoder("utf-8");
  private buffer = "";
  private data: string[] = [];
  private dataChars = 0;
  private eventName = "";
  private lastEventId: string | null = null;

  /** Feeds raw bytes; returns the events completed by them. */
  push(chunk: Uint8Array): SseEvent[] {
    return this.feed(this.decoder.decode(chunk, { stream: true }), false);
  }

  /** Ends the stream; an event without its terminating blank line is discarded. */
  end(): SseEvent[] {
    const events = this.feed(this.decoder.decode(), true);
    this.data = [];
    this.dataChars = 0;
    this.eventName = "";
    return events;
  }

  private feed(text: string, final: boolean): SseEvent[] {
    const out: SseEvent[] = [];
    const buffer = this.buffer + text;
    let start = 0;
    let index = 0;
    while (index < buffer.length) {
      const code = buffer.charCodeAt(index);
      if (code === 10) {
        this.line(buffer.slice(start, index), out);
        start = index + 1;
      } else if (code === 13) {
        // A CR at the very end may be the first half of CRLF: wait for more.
        if (index + 1 === buffer.length && !final) break;
        this.line(buffer.slice(start, index), out);
        if (buffer.charCodeAt(index + 1) === 10) index++;
        start = index + 1;
      }
      index++;
    }
    this.buffer = buffer.slice(start);
    if (final && this.buffer) {
      this.line(this.buffer, out);
      this.buffer = "";
    }
    if (this.buffer.length > MAX_SSE_BUFFER_CHARS) throw new SseBufferOverflow();
    return out;
  }

  private line(line: string, out: SseEvent[]): void {
    if (line === "") {
      this.dispatch(out);
      return;
    }
    if (line.startsWith(":")) return;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    switch (field) {
      case "data":
        this.dataChars += value.length + 1;
        if (this.dataChars > MAX_SSE_BUFFER_CHARS) throw new SseBufferOverflow();
        this.data.push(value);
        break;
      case "event":
        this.eventName = value;
        break;
      case "id":
        if (!value.includes("\u0000")) this.lastEventId = value;
        break;
      default:
        // `retry` and unknown fields are ignored.
        break;
    }
  }

  private dispatch(out: SseEvent[]): void {
    if (this.data.length === 0) {
      this.eventName = "";
      return;
    }
    out.push({ id: this.lastEventId, event: this.eventName || "message", data: this.data.join("\n") });
    this.data = [];
    this.dataChars = 0;
    this.eventName = "";
  }
}

/**
 * Reads events from a byte stream. Stops (and cancels the stream) when the
 * signal aborts or the consumer breaks out of the loop. `onChunk` runs for
 * every chunk received, for idle timeouts.
 */
export async function* readEventStream(
  body: ReadableStream<Uint8Array>,
  options: { signal?: AbortSignal; onChunk?: () => void } = {},
): AsyncGenerator<SseEvent> {
  const { signal, onChunk } = options;
  const reader = body.getReader();
  const parser = new SseParser();
  let aborted: (() => void) | null = null;
  const abortPromise = new Promise<never>((_, reject) => {
    aborted = () => reject(abortError());
  });
  // Rejections are observed through Promise.race; keep the spare one quiet.
  abortPromise.catch(() => undefined);
  const onAbort = () => aborted?.();
  if (signal?.aborted) onAbort();
  signal?.addEventListener("abort", onAbort, { once: true });
  let finished = false;
  try {
    while (true) {
      const { done, value } = await Promise.race([reader.read(), abortPromise]);
      if (done) {
        finished = true;
        for (const event of parser.end()) yield event;
        return;
      }
      onChunk?.();
      if (value && value.byteLength > 0) {
        for (const event of parser.push(value)) yield event;
      }
    }
  } finally {
    signal?.removeEventListener("abort", onAbort);
    if (!finished) {
      // Stop the network read; errors here mean it is already closed.
      reader.cancel().catch(() => undefined);
    }
  }
}
