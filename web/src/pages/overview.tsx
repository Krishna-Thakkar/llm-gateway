/** How the platform is doing: speed, failures, fallbacks and spend. */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { type Breaker, type Overview, api } from "../api";
import { LatencyChart, RequestChart } from "../charts";
import { count, inr, ms, percent } from "../format";
import { Empty, PageHeader, Pending } from "../ui";

const RANGES = {
  "1h": "1 hour",
  "24h": "24 hours",
  "7d": "7 days",
  today: "Today",
  yesterday: "Yesterday",
};
const REFRESH_MS = 5000;

/** The whole page. It refreshes by itself. */
export function OverviewPage() {
  const [params, setParams] = useSearchParams();
  const range = params.get("range") ?? "1h";
  const overview = useQuery({
    queryKey: ["overview", range],
    queryFn: () => api<Overview>(`/api/metrics/overview?range=${range}`),
    refetchInterval: REFRESH_MS,
    placeholderData: keepPreviousData,
  });
  const breakers = useQuery({
    queryKey: ["breakers"],
    queryFn: () => api<Breaker[]>("/api/breakers"),
    refetchInterval: REFRESH_MS,
  });
  const data = overview.data;
  return (
    <>
      <PageHeader title="Overview">
        <div role="group" aria-label="Period" className="flex rounded-md border border-line p-0.5">
          {Object.entries(RANGES).map(([value, name]) => (
            <button
              key={value}
              type="button"
              aria-pressed={range === value}
              onClick={() => setParams({ range: value }, { replace: true })}
              className={`rounded-sm px-2.5 py-1 ${range === value ? "bg-coral-wash font-medium" : "hover:bg-wash"}`}
            >
              {name}
            </button>
          ))}
        </div>
      </PageHeader>
      {data ? (
        <>
          <Numbers data={data} />
          <div className="mt-8 grid gap-x-10 gap-y-8 lg:grid-cols-2">
            <LatencyChart points={data.series} />
            <RequestChart points={data.series} />
          </div>
          <div className="mt-10 grid gap-x-10 gap-y-8 lg:grid-cols-2">
            <Spend data={data} />
            <Models data={data} breakers={breakers.data ?? []} />
          </div>
          <Queue queue={data.queue} />
        </>
      ) : (
        <Pending error={overview.error} retry={overview.refetch} />
      )}
    </>
  );
}

/** The most important numbers, in one row. */
function Numbers({ data }: { data: Overview }) {
  const numbers = [
    { name: "Requests", value: count(data.requests), note: `${count(data.refused)} refused` },
    {
      name: "Error rate",
      value: percent(data.errors, data.requests),
      note: `${count(data.errors)} failed`,
      bad: data.errors > 0,
    },
    {
      name: "Fallback rate",
      value: percent(data.fallbacks, data.answered),
      note: `${count(data.fallbacks)} saved`,
    },
    {
      name: "Cache hit rate",
      value: percent(data.cache_hits, data.cache_lookups),
      note: `${inr(data.saved_micro_inr)} saved`,
    },
    { name: "Full answer", value: ms(data.total.p50), note: `p95 ${ms(data.total.p95)}` },
    { name: "First token", value: ms(data.first_token.p50), note: `p95 ${ms(data.first_token.p95)}` },
    { name: "Overhead", value: ms(data.overhead.p50), note: `p95 ${ms(data.overhead.p95)}` },
    { name: "Spend", value: inr(data.cost_micro_inr), note: `${count(data.tokens)} tokens` },
  ];
  return (
    <dl className="grid grid-cols-2 border-t border-l border-line sm:grid-cols-4 2xl:grid-cols-8">
      {numbers.map(({ name, value, note, bad }) => (
        <div key={name} className="border-r border-b border-line px-4 py-3">
          <dt className="text-sm text-muted">{name}</dt>
          <dd className={`text-xl font-semibold ${bad ? "text-failed" : ""}`}>{value}</dd>
          <dd className="text-sm text-muted">{note}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Who spent how much, with a bar for the comparison. */
function Spend({ data }: { data: Overview }) {
  const most = Math.max(...data.teams.map((team) => team.cost_micro_inr), 1);
  return (
    <section>
      <h2 className="mb-1">Spend by team</h2>
      {data.teams.length ? (
        <table className="w-full">
          <thead>
            <tr>
              <th>Team</th>
              <th className="number">Requests</th>
              <th className="number">Cache hits</th>
              <th className="number">Spend</th>
              <th className="w-1/4" aria-hidden />
            </tr>
          </thead>
          <tbody>
            {data.teams.map((team) => (
              <tr key={team.team_id ?? "tests"}>
                <td>
                  {team.team_id ? (
                    <Link to={`/teams/${team.team_id}`} className="hover:underline">
                      {team.name}
                    </Link>
                  ) : (
                    team.name
                  )}
                </td>
                <td className="number">{count(team.requests)}</td>
                <td className="number">{percent(team.cache_hits, team.cache_lookups)}</td>
                <td className="number">{inr(team.cost_micro_inr)}</td>
                <td aria-hidden>
                  <div
                    className="mt-1 h-3 min-w-px rounded-r-sm bg-coral"
                    style={{ width: `${(team.cost_micro_inr / most) * 100}%` }}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <NoTraffic />
      )}
    </section>
  );
}

const STATES = { closed: "Healthy", open: "Paused", testing: "Testing" };

/** Every model with its load, and whether its circuit breaker lets requests through. */
function Models({ data, breakers }: { data: Overview; breakers: Breaker[] }) {
  const load = new Map(data.models.map((model) => [model.model, model]));
  const requests = (breaker: Breaker) => load.get(breaker.model)?.requests ?? 0;
  const rows = breakers.toSorted((a, b) => requests(b) - requests(a));
  return (
    <section className="min-w-0">
      <h2 className="mb-1">Models</h2>
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <th>Model</th>
              <th>Breaker</th>
              <th className="number">Answers</th>
              <th className="number">p50</th>
              <th className="number">Spend</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((breaker) => {
              const model = load.get(breaker.model);
              return (
                <tr key={breaker.model}>
                  <td className="whitespace-nowrap">{breaker.model}</td>
                  <td
                    className={`whitespace-nowrap ${breaker.state === "closed" ? "text-muted" : "text-failed"}`}
                  >
                    {STATES[breaker.state]}
                    {breaker.state === "open" && ` for ${Math.ceil(breaker.retry_seconds ?? 0)} s`}
                  </td>
                  <td className="number">{count(model?.requests ?? 0)}</td>
                  <td className="number">{ms(model?.p50)}</td>
                  <td className="number">{inr(model?.cost_micro_inr ?? 0)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Shown instead of a table when the period has no requests. */
function NoTraffic() {
  return (
    <Empty>
      No requests in this period.{" "}
      <Link to="/playground" className="text-ink underline">
        Send one from the playground
      </Link>
      .
    </Empty>
  );
}

/** Whether these numbers are complete. */
function Queue({ queue }: { queue: Overview["queue"] }) {
  const late = queue.waiting > 0 && queue.oldest_seconds > 5;
  return (
    <p className={`mt-8 text-sm ${late || queue.dropped ? "text-failed" : "text-muted"}`}>
      {queue.waiting === 0
        ? "All traces are saved."
        : `${count(queue.waiting)} traces are waiting to be saved, the oldest for ${Math.ceil(queue.oldest_seconds)} s.`}
      {queue.dropped > 0 && ` ${count(queue.dropped)} were lost since the start.`}
    </p>
  );
}
