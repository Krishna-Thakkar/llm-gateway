/** Everything about one request. */

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useParams } from "react-router";
import { type Trace, type TraceDetails, api } from "../api";
import { count, fullMoment, inr, ms, percent } from "../format";
import { Outcome, Timeline } from "../route";
import { PageHeader, Pending } from "../ui";

/** The timeline of the attempts first, then the facts. */
export function TracePage() {
  const { id } = useParams();
  const trace = useQuery({
    queryKey: ["trace", id],
    queryFn: () => api<TraceDetails>(`/api/traces/${id}`),
  });
  if (!trace.data) return <Pending error={trace.error} retry={trace.refetch} />;
  return (
    <>
      <Link to="/traces" className="text-sm underline">
        All traces
      </Link>
      <PageHeader title={<Outcome trace={trace.data} />} />
      <section className="max-w-4xl">
        <h2 className="mb-3">Route</h2>
        <Timeline trace={trace.data} />
      </section>
      <Messages trace={trace.data} />
      <Facts trace={trace.data} />
    </>
  );
}

/** What was asked and answered. Personal data was replaced before it was saved. */
function Messages({ trace }: { trace: Trace }) {
  const messages = [
    { title: "Last message", text: trace.input },
    { title: "Answer", text: trace.output },
  ].filter(({ text }) => text);
  return (
    <div className="mt-10 grid max-w-4xl gap-x-10 gap-y-6 lg:grid-cols-2">
      {messages.map(({ title, text }) => (
        <section key={title} className="min-w-0">
          <h2 className="mb-1">{title}</h2>
          <p className="max-h-80 overflow-y-auto border-t border-line py-2 break-words whitespace-pre-wrap">
            {text}
          </p>
        </section>
      ))}
    </div>
  );
}

const TOPIC_CHECKS = {
  passed: "Allowed",
  blocked: "Blocked",
  failed: "Not possible, so the request went on",
};
const CACHE_RESULTS = { hit: "Hit", miss: "Miss", skip: "Not used for this request" };

/** Names and values. Rows without a value are left out. */
function Facts({ trace }: { trace: TraceDetails }) {
  const estimated = trace.usage_estimated ? " (estimated)" : "";
  const facts: [string, ReactNode][] = [
    ["Time", fullMoment(trace.created_at)],
    ["Team", <Link to={`/teams/${trace.team_id}`} className="underline">{trace.team_name}</Link>],
    ["Asked for", trace.requested_model],
    [
      "Prompt",
      trace.prompt_name && (
        <Link
          to={`/prompts/${trace.prompt_name}?version=${trace.prompt_version}`}
          className="underline"
        >
          {trace.prompt_name}, version {trace.prompt_version}
        </Link>
      ),
    ],
    ["Answered by", trace.model && `${trace.model} (${trace.provider})`],
    ["Route", trace.route?.replaceAll("_", " ")],
    ["Models ordered by", trace.policy?.replaceAll("_", " ")],
    ["A/B variant", trace.variant],
    ["Streamed", trace.stream ? "Yes" : "No"],
    ["Personal data replaced", trace.redacted?.join(", ")],
    ["Blocked topics", trace.topic_check && TOPIC_CHECKS[trace.topic_check]],
    ["JSON answer", trace.repaired && "Did not match the schema, asked again"],
    ["Cache", trace.cache && CACHE_RESULTS[trace.cache]],
    [
      "Feedback",
      trace.feedback &&
        `${percent(trace.feedback.score, 1)}${trace.feedback.comment ? `, ${trace.feedback.comment}` : ""}`,
    ],
    ["Prompt tokens", `${count(trace.prompt_tokens ?? 0)}${estimated}`],
    ["Answer tokens", `${count(trace.completion_tokens ?? 0)}${estimated}`],
    ["Tokens read from the provider's cache", count(trace.cached_tokens ?? 0)],
    ["Cost", inr(trace.cost_micro_inr ?? 0)],
    ["First token after", trace.first_token_ms && ms(trace.first_token_ms)],
    ["Total time", ms(trace.total_ms)],
    ["Gateway overhead", ms(trace.overhead_ms)],
    [
      "Session",
      trace.session_id && (
        <Link to={`/traces?session_id=${encodeURIComponent(trace.session_id)}`} className="underline">
          {trace.session_id}
        </Link>
      ),
    ],
    ["Trace ID", <span className="break-all">{trace.id}</span>],
  ];
  return (
    <section className="mt-10 max-w-4xl">
      <h2 className="mb-1">Details</h2>
      <dl className="lg:columns-2 lg:gap-10">
        {facts
          .filter(([, value]) => value)
          .map(([name, value]) => (
            <div
              key={name}
              className="flex break-inside-avoid justify-between gap-6 border-b border-line py-2"
            >
              <dt className="text-muted">{name}</dt>
              <dd className="text-right">{value}</dd>
            </div>
          ))}
      </dl>
    </section>
  );
}
