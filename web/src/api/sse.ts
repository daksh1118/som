/**
 * Server-Sent Events over fetch (EventSource cannot send an Authorization header).
 * Used for streamed explanations (S8), which never block the check result.
 */
import { ApiError, problemFrom, type Explanation, type TokenSource } from "./client";

export interface SseEvent {
  event: string;
  data: string;
}

/** Incremental SSE parser: feed text chunks, get complete events (handles split chunks and CRLF). */
export class SseParser {
  private buffer = "";

  push(chunk: string): SseEvent[] {
    this.buffer += chunk.replace(/\r\n?/g, "\n");
    const out: SseEvent[] = [];
    let idx: number;
    while ((idx = this.buffer.indexOf("\n\n")) !== -1) {
      const block = this.buffer.slice(0, idx);
      this.buffer = this.buffer.slice(idx + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith(":")) continue;
        const colon = line.indexOf(":");
        const field = colon === -1 ? line : line.slice(0, colon);
        const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "event") event = value;
        else if (field === "data") data.push(value);
      }
      if (data.length) out.push({ event, data: data.join("\n") });
    }
    return out;
  }
}

export interface ExplanationHandlers {
  onExplanation(e: Explanation): void;
  onDone(): void;
}

/** Stream explanations for a stored check. Resolves when the stream ends; rejects with ApiError. */
export async function streamExplanations(
  checkId: string,
  language: string,
  tokens: TokenSource,
  handlers: ExplanationHandlers,
  signal: AbortSignal,
  baseUrl = window.location.origin,
): Promise<void> {
  let res: Response;
  try {
    res = await fetch(`${baseUrl}/v1/checks/${encodeURIComponent(checkId)}/explanations?language=${encodeURIComponent(language)}`, {
      headers: { Accept: "text/event-stream", Authorization: `Bearer ${await tokens.getAccessToken()}` },
      signal,
    });
  } catch (e) {
    if (signal.aborted) return;
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, "Service unreachable", "Explanations could not be loaded.", undefined);
  }
  if (!res.ok || !res.body) {
    let body: unknown = undefined;
    try {
      body = await res.json();
    } catch {
      /* not JSON */
    }
    throw problemFrom(res.status, body);
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = new SseParser();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    for (const ev of parser.push(value)) {
      if (ev.event === "explanation") handlers.onExplanation(JSON.parse(ev.data) as Explanation);
      else if (ev.event === "done") handlers.onDone();
    }
  }
}
