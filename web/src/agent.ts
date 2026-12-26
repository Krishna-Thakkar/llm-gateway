/** Talks to the refund agent and keeps the conversation while the user looks at other pages. */

import type { QueryClient } from "@tanstack/react-query";
import { api, toError } from "./api";
import { readEvents } from "./chat";

export type Order = {
  id: string;
  items: { name: string; quantity: number; price_each_inr: number }[];
  paid_inr: string;
  delivered_at: string;
  refunded_inr: string | null;
};

type Conversation = { id: string; orders: Order[]; escalation: string | null };

export type ModelStep = {
  type: "model";
  trace_id: string | null;
  model: string | null;
  fallback: boolean;
  ms: number;
  error?: string;
};

export type ToolStep = {
  type: "tool";
  name: string;
  // JSON as the model wrote it, so it can be broken.
  arguments: string;
  result: Record<string, unknown>;
};

export type Step = ModelStep | ToolStep;

/** One message of the customer, what was done about it, and the answer. */
export type Turn = {
  text: string;
  steps: Step[];
  answer: string | null;
  error: string | null;
};

export type Chat = { conversation: Conversation; turns: Turn[] };

type AgentEvent =
  | Step
  | { type: "answer"; text: string }
  | { type: "end"; conversation: Conversation };

export const CHAT = ["refund-agent"];

/** A new customer who has not written yet. */
export async function newChat(): Promise<Chat> {
  return { conversation: await api<Conversation>("/agent/conversations", "POST"), turns: [] };
}

/** Send a message, and add every step to the kept chat as soon as it arrives. */
export async function send(client: QueryClient, chat: Chat, text: string, failing: string) {
  const id = chat.conversation.id;
  let turn: Turn = { text, steps: [], answer: null, error: null };

  /** Show the turn as it is now, unless a new customer was started in the meantime. */
  function show(change: Partial<Turn>, conversation?: Conversation) {
    turn = { ...turn, ...change };
    client.setQueryData<Chat>(CHAT, (now) =>
      now?.conversation.id === id
        ? { conversation: conversation ?? now.conversation, turns: [...chat.turns, turn] }
        : now,
    );
  }

  show({});
  try {
    const response = await fetch(`/agent/conversations/${id}/messages`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text, failing: failing || null }),
    });
    if (!response.ok) throw await toError(response);
    for await (const event of readEvents(response) as AsyncIterable<AgentEvent>) {
      if (event.type === "answer") show({ answer: event.text });
      else if (event.type === "end") show({}, event.conversation);
      else show({ steps: [...turn.steps, event] });
    }
  } catch (error) {
    show({ error: error instanceof Error ? error.message : String(error) });
  }
}
