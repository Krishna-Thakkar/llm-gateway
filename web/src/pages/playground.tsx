/** Send a request, make a provider fail, and see where the request went. */

import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { ApiError, type PlaygroundKey, type Trace, api } from "../api";
import { type ChatHeaders, sendChat, sendFeedback } from "../chat";
import { Timeline } from "../route";
import { Area, Button, Checkbox, PageHeader, Pending, Select } from "../ui";

type ModelList = { data: { id: string; owned_by: string }[] };

/** The names that failure injection accepts. Without test hooks there is no such list. */
export async function loadProviders(): Promise<string[]> {
  try {
    return (await api<{ providers: string[] }>("/api/eval/providers")).providers;
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) return [];
    throw error;
  }
}

/** Load a key first, because nothing here works without one. */
export function PlaygroundPage() {
  const key = useQuery({
    queryKey: ["playground-key"],
    queryFn: () => api<PlaygroundKey>("/api/playground/key", "POST"),
    // Shorter than the key lives.
    staleTime: 50 * 60 * 1000,
  });
  return (
    <>
      <PageHeader title="Playground" />
      {key.data ? (
        <Playground apiKey={key.data.api_key} />
      ) : (
        <Pending error={key.error} retry={key.refetch} />
      )}
    </>
  );
}

/** The request on one side and the answer on the other. */
function Playground({ apiKey }: { apiKey: string }) {
  const [message, setMessage] = useState("How long does a refund take for a cancelled order?");
  const [model, setModel] = useState("auto");
  const [failing, setFailing] = useState("");
  const [stream, setStream] = useState(true);
  const [answer, setAnswer] = useState("");
  const [headers, setHeaders] = useState<ChatHeaders | null>(null);

  const providers = useQuery({ queryKey: ["providers"], queryFn: loadProviders });
  const models = useQuery({
    queryKey: ["models", apiKey],
    queryFn: async () => {
      const headers = { authorization: `Bearer ${apiKey}` };
      return ((await (await fetch("/v1/models", { headers })).json()) as ModelList).data;
    },
  });
  const chat = useMutation({
    mutationFn: () => {
      setAnswer("");
      setHeaders(null);
      return sendChat({ key: apiKey, model, message, stream, failing }, setHeaders, (text) =>
        setAnswer((before) => before + text),
      );
    },
  });
  // The trace arrives a moment after the answer.
  const trace = useQuery({
    queryKey: ["trace", headers?.traceId],
    queryFn: () => api<Trace>(`/api/traces/${headers?.traceId}`),
    enabled: !!headers?.traceId && !chat.isPending,
    retry: 20,
    retryDelay: 250,
  });
  const routes = models.data?.filter((known) => known.owned_by === "tomato") ?? [];
  const names = models.data?.filter((known) => known.owned_by !== "tomato") ?? [];

  return (
    <div className="grid gap-x-12 gap-y-8 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          chat.mutate();
        }}
      >
        <Area
          label="Message"
          rows={5}
          required
          value={message}
          onChange={(event) => setMessage(event.target.value)}
        />
        <Select label="Model" value={model} onChange={(event) => setModel(event.target.value)}>
          <option value="auto">auto, the team's default route</option>
          <optgroup label="Routes">
            {routes.map(({ id }) => (
              <option key={id} value={id}>
                {id.replaceAll("_", " ")}
              </option>
            ))}
          </optgroup>
          <optgroup label="Models">
            {names.map(({ id }) => (
              <option key={id}>{id}</option>
            ))}
          </optgroup>
        </Select>
        {!!providers.data?.length && (
          <Select
            label="Pretend that a provider is down"
            hint="Only for this request. Choose the one that answered before to see a fallback."
            value={failing}
            onChange={(event) => setFailing(event.target.value)}
          >
            <option value="">None</option>
            {providers.data.map((provider) => (
              <option key={provider}>{provider}</option>
            ))}
          </Select>
        )}
        <Checkbox
          label="Stream the answer"
          checked={stream}
          onChange={(event) => setStream(event.target.checked)}
        />
        <Button primary type="submit" disabled={chat.isPending}>
          {chat.isPending ? "Waiting for the answer" : "Send request"}
        </Button>
      </form>

      <div className="min-w-0 space-y-8" aria-live="polite">
        {chat.isIdle && (
          <p className="text-muted">The answer and the route that the request took appear here.</p>
        )}
        {(answer || chat.error) && (
          <section className="max-w-[75ch]">
            <h2 className="mb-2">{headers?.model ? `Answer from ${headers.cached ? "the cache, by " : ""}${headers.model}` : "No answer"}</h2>
            <p className="whitespace-pre-wrap">{answer}</p>
            {chat.error && <p className="mt-2 text-failed">{chat.error.message}</p>}
            {chat.isSuccess && headers?.traceId && (
              <Rating key={headers.traceId} apiKey={apiKey} traceId={headers.traceId} />
            )}
          </section>
        )}
        {trace.data && (
          <section className="max-w-3xl">
            <div className="mb-3 flex items-baseline justify-between">
              <h2>Route</h2>
              <Link to={`/traces/${trace.data.id}`} className="underline">
                Open the trace
              </Link>
            </div>
            <Timeline trace={trace.data} />
          </section>
        )}
      </div>
    </div>
  );
}

/** Say what the answer was worth. A/B tests compare these scores. */
function Rating({ apiKey, traceId }: { apiKey: string; traceId: string }) {
  const rate = useMutation({ mutationFn: (score: number) => sendFeedback(apiKey, traceId, score) });
  if (rate.isSuccess) return <p className="mt-3 text-sm text-muted">Thank you. The trace has it.</p>;
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
      <Button disabled={rate.isPending} onClick={() => rate.mutate(1)}>
        Good answer
      </Button>
      <Button disabled={rate.isPending} onClick={() => rate.mutate(0)}>
        Bad answer
      </Button>
      {rate.error && <span className="text-failed">{rate.error.message}</span>}
    </div>
  );
}
