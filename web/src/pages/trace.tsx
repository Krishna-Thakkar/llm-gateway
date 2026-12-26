/** Everything about one request. */

import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useParams } from "react-router";
import { type Trace, api } from "../api";
import { count, fullMoment, inr, ms } from "../format";
import { Outcome, Timeline } from "../route";
import { PageHeader, Pending } from "../ui";

/** The timeline of the attempts first, then the facts. */
export function TracePage() {
  const { id } = useParams();
  const trace = useQuery({
    queryKey: ["trace", id],
    queryFn: () => api<Trace>(`/api/traces/${id}`),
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
      <Facts trace={trace.data} />
    </>
  );
}

/** Names and values. Rows without a value are left out. */
function Facts({ trace }: { trace: Trace }) {
  const estimated = trace.usage_estimated ? " (estimated)" : "";
  const facts: [string, ReactNode][] = [
    ["Time", fullMoment(trace.created_at)],
    ["Team", <Link to={`/teams/${trace.team_id}`} className="underline">{trace.team_name}</Link>],
    ["Asked for", trace.requested_model],
    ["Answered by", trace.model && `${trace.model} (${trace.provider})`],
    ["Route", trace.route?.replaceAll("_", " ")],
    ["Models ordered by", trace.policy?.replaceAll("_", " ")],
    ["Streamed", trace.stream ? "Yes" : "No"],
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
