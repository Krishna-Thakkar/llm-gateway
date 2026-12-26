/** The messages of a prompt, for a new prompt and for a new version of one. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, type Prompt, type PromptMessage, api } from "./api";
import { Area, Button, Field, Select } from "./ui";

const FIRST_MESSAGES: PromptMessage[] = [
  { role: "system", content: "" },
  { role: "user", content: "" },
];

/** Without a prompt, the form asks for a name and creates one. */
export function PromptForm(props: {
  prompt?: Prompt;
  start?: PromptMessage[];
  onSaved: (prompt: Prompt) => void;
  onCancel: () => void;
}) {
  const { prompt } = props;
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [messages, setMessages] = useState(props.start ?? FIRST_MESSAGES);
  const save = useMutation({
    mutationFn: () =>
      prompt
        ? api<Prompt>(`/api/prompts/${prompt.name}/versions`, "POST", { messages })
        : api<Prompt>("/api/prompts", "POST", { name, messages }),
    onSuccess: (saved) => {
      client.setQueryData(["prompt", saved.name], saved);
      client.invalidateQueries({ queryKey: ["prompts"] });
      props.onSaved(saved);
    },
  });
  const field = save.error instanceof ApiError ? save.error.field : null;
  const change = (index: number, part: Partial<PromptMessage>) =>
    setMessages(messages.map((old, i) => (i === index ? { ...old, ...part } : old)));
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      {!prompt && (
        <Field
          label="Name"
          hint="Callers use this name. Small letters, digits, - and _."
          required
          pattern="[a-z0-9][a-z0-9_\-]{0,63}"
          value={name}
          error={field === "name" ? save.error?.message : null}
          onChange={(event) => setName(event.target.value)}
        />
      )}
      {messages.map((message, index) => (
        // Messages have no ID, and they are only added and removed at the end.
        <div key={index} className="space-y-2">
          <div className="w-40">
            <Select
              label={`Message ${index + 1}`}
              value={message.role}
              onChange={(event) =>
                change(index, { role: event.target.value as PromptMessage["role"] })
              }
            >
              <option value="system">System</option>
              <option value="user">User</option>
              <option value="assistant">Assistant</option>
            </Select>
          </div>
          <Area
            label="Text"
            hint={index === messages.length - 1 ? "Write a variable as {{order_id}}." : undefined}
            rows={message.role === "system" ? 7 : 4}
            required
            value={message.content}
            onChange={(event) => change(index, { content: event.target.value })}
          />
        </div>
      ))}
      <div className="flex gap-4 text-sm">
        <button
          type="button"
          className="underline"
          onClick={() => setMessages([...messages, { role: "user", content: "" }])}
        >
          Add a message
        </button>
        {messages.length > 1 && (
          <button
            type="button"
            className="underline"
            onClick={() => setMessages(messages.slice(0, -1))}
          >
            Remove the last message
          </button>
        )}
      </div>
      {save.error && field !== "name" && (
        <p role="alert" className="text-failed">
          {save.error.message}
        </p>
      )}
      <div className="flex gap-3">
        <Button primary type="submit" disabled={save.isPending}>
          {prompt ? `Save version ${prompt.versions.length + 1}` : "Create prompt"}
        </Button>
        <Button onClick={props.onCancel}>Cancel</Button>
      </div>
    </form>
  );
}
