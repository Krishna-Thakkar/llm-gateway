/** Sends a chat request to the gateway, the same way any other app does. */

import { toError } from "./api";

export type ChatInput = {
  key: string;
  model: string;
  message: string;
  stream: boolean;
  // Pretend that this provider is down.
  failing: string;
};

export type ChatHeaders = {
  traceId: string | null;
  model: string | null;
  provider: string | null;
  fallback: boolean;
  cached: boolean;
};

/** Send the message. `onHeaders` runs when the answer begins, and `onText` for every part of it. */
export async function sendChat(
  input: ChatInput,
  onHeaders: (headers: ChatHeaders) => void,
  onText: (text: string) => void,
): Promise<void> {
  const response = await fetch("/v1/chat/completions", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      authorization: `Bearer ${input.key}`,
      ...(input.failing && { "x-tomato-chaos": `fail-provider=${input.failing}` }),
    },
    body: JSON.stringify({
      model: input.model,
      messages: [{ role: "user", content: input.message }],
      stream: input.stream,
    }),
  });
  onHeaders({
    traceId: response.headers.get("x-tomato-trace-id"),
    model: response.headers.get("x-tomato-model"),
    provider: response.headers.get("x-tomato-provider"),
    fallback: response.headers.get("x-tomato-fallback") === "true",
    cached: response.headers.get("x-tomato-cache") === "hit",
  });
  if (!response.ok) throw await toError(response);
  if (!input.stream) {
    onText((await response.json()).choices[0].message.content ?? "");
    return;
  }
  for await (const event of readEvents(response)) {
    if (event.error) throw new Error(event.error.message);
    onText(event.choices?.[0]?.delta?.content ?? "");
  }
}

/** Attach a score to an answer, from 0 for bad to 1 for good. */
export async function sendFeedback(key: string, traceId: string, score: number): Promise<void> {
  const response = await fetch("/v1/feedback", {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${key}` },
    body: JSON.stringify({ trace_id: traceId, score }),
  });
  if (!response.ok) throw await toError(response);
}

/** The JSON events of a stream. One event can arrive in several pieces. */
export async function* readEvents(response: Response) {
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let text = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) return;
    text += value;
    const events = text.split("\n\n");
    text = events.pop()!;
    for (const event of events) {
      const data = event.replace(/^data: /, "");
      if (data !== "[DONE]") yield JSON.parse(data);
    }
  }
}
