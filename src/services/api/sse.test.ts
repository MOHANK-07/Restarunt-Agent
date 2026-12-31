import { describe, expect, it } from "vitest";
import { isAbortError } from "./errors";
import { MAX_SSE_BUFFER_CHARS, readEventStream, SseBufferOverflow, SseParser, type SseEvent } from "./sse";
import { byteChunks, sseStream } from "./testing/fakeBackend";

const encoder = new TextEncoder();

function parseChunks(chunks: Uint8Array[]): SseEvent[] {
  const parser = new SseParser();
  const events: SseEvent[] = [];
  for (const chunk of chunks) events.push(...parser.push(chunk));
  events.push(...parser.end());
  return events;
}

const STREAM =
  "\uFEFFid: 1\r\nevent: step_started\r\ndata: {\"label\":\"Idli ₹30 🍛\"}\r\n\r\n" +
  ": keep-alive comment\n" +
  "id: 2\nevent: step_completed\ndata: line one\ndata: line two\n\n" +
  "retry: 1000\n" +
  "data:no space\r\r" +
  "event: result\ndata: {\"type\":\"result\"}\n\n";

const EXPECTED: SseEvent[] = [
  { id: "1", event: "step_started", data: '{"label":"Idli ₹30 🍛"}' },
  { id: "2", event: "step_completed", data: "line one\nline two" },
  { id: "2", event: "message", data: "no space" },
  { id: "2", event: "result", data: '{"type":"result"}' },
];

describe("SSE parser", () => {
  it("parses a whole stream (BOM, CRLF, CR, comments, multi-line data, retry)", () => {
    expect(parseChunks([encoder.encode(STREAM)])).toEqual(EXPECTED);
  });

  it("gives the same events for every split point, including inside UTF-8 characters and CRLF", () => {
    const bytes = encoder.encode(STREAM);
    for (let cut = 1; cut < bytes.length; cut++) {
      expect(parseChunks([bytes.slice(0, cut), bytes.slice(cut)])).toEqual(EXPECTED);
    }
  });

  it("gives the same events for one-byte and odd-sized chunks", () => {
    for (const size of [1, 2, 3, 5, 7, 13]) expect(parseChunks(byteChunks(STREAM, size))).toEqual(EXPECTED);
  });

  it("drops an event that never got its blank line, and events without data", () => {
    expect(parseChunks([encoder.encode("event: lonely\n\nevent: result\ndata: {}\n")])).toEqual([]);
  });

  it("refuses an endless line", () => {
    const parser = new SseParser();
    expect(() => parser.push(encoder.encode("data: " + "x".repeat(MAX_SSE_BUFFER_CHARS + 10)))).toThrow(SseBufferOverflow);
  });
});

describe("readEventStream", () => {
  it("yields events as chunks arrive and finishes at the end", async () => {
    const stream = sseStream(byteChunks(STREAM, 4));
    const events: SseEvent[] = [];
    for await (const event of readEventStream(stream.response.body!)) events.push(event);
    expect(events).toEqual(EXPECTED);
  });

  it("cancels the body when the consumer stops early", async () => {
    const stream = sseStream([STREAM], "hang");
    for await (const event of readEventStream(stream.response.body!)) {
      expect(event.id).toBe("1");
      break;
    }
    await stream.cancelled;
    expect(stream.isCancelled()).toBe(true);
  });

  it("stops a silent stream on abort and cancels the body", async () => {
    const stream = sseStream([], "hang");
    const controller = new AbortController();
    const reading = (async () => {
      for await (const event of readEventStream(stream.response.body!, { signal: controller.signal })) void event;
    })();
    setTimeout(() => controller.abort(), 5);
    const error = await reading.catch((caught: unknown) => caught);
    expect(isAbortError(error)).toBe(true);
    await stream.cancelled;
  });
});
