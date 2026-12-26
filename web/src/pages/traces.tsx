/** The list of requests, newest first. */

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { type Breaker, type Team, type Trace, api, withParams } from "../api";
import { count, inr, moment, ms } from "../format";
import { Outcome, RoutePath } from "../route";
import { Button, Empty, PageHeader, Pending, Select } from "../ui";

const PAGE_SIZE = 50;
const OUTCOMES = {
  ok: "Answered",
  fallback: "Answered after a fallback",
  cached: "Answered from the cache",
  error: "Failed",
  refused: "Refused",
};

/** Filters live in the address, so a filtered list can be shared. */
export function TracesPage() {
  const [params, setParams] = useSearchParams();
  const filters = {
    outcome: params.get("outcome") ?? undefined,
    team_id: params.get("team_id") ?? undefined,
    model: params.get("model") ?? undefined,
    session_id: params.get("session_id") ?? undefined,
  };
  const traces = useInfiniteQuery({
    queryKey: ["traces", filters],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      api<Trace[]>(
        withParams("/api/traces", { ...filters, before: pageParam, limit: `${PAGE_SIZE}` }),
      ),
    getNextPageParam: (page) => (page.length === PAGE_SIZE ? page.at(-1)?.created_at : undefined),
    // New requests appear by themselves until someone has scrolled back in time.
    refetchInterval: (query) => (query.state.data?.pages.length === 1 ? 3000 : false),
  });
  const teams = useQuery({ queryKey: ["teams"], queryFn: () => api<Team[]>("/api/teams") });
  const models = useQuery({ queryKey: ["breakers"], queryFn: () => api<Breaker[]>("/api/breakers") });

  /** Change one filter and keep the others. */
  function choose(name: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next, { replace: true });
  }

  const rows = traces.data?.pages.flat() ?? [];
  return (
    <>
      <PageHeader title="Traces" />
      <div className="mb-4 grid gap-3 sm:grid-cols-3 lg:max-w-3xl">
        <Select
          label="Result"
          value={filters.outcome ?? ""}
          onChange={(event) => choose("outcome", event.target.value)}
        >
          <option value="">All results</option>
          {Object.entries(OUTCOMES).map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </Select>
        <Select
          label="Team"
          value={filters.team_id ?? ""}
          onChange={(event) => choose("team_id", event.target.value)}
        >
          <option value="">All teams</option>
          {teams.data?.map((team) => (
            <option key={team.id} value={team.id}>
              {team.name}
            </option>
          ))}
        </Select>
        <Select
          label="Answered by"
          value={filters.model ?? ""}
          onChange={(event) => choose("model", event.target.value)}
        >
          <option value="">All models</option>
          {models.data?.map(({ model }) => <option key={model}>{model}</option>)}
        </Select>
      </div>
      {filters.session_id && (
        <p className="mb-4">
          Only session {filters.session_id}.{" "}
          <button type="button" className="underline" onClick={() => choose("session_id", "")}>
            Show all sessions
          </button>
        </p>
      )}
      {!traces.data ? (
        <Pending error={traces.error} retry={traces.refetch} />
      ) : rows.length === 0 ? (
        <Empty>
          No request matches.{" "}
          <Link to="/playground" className="text-ink underline">
            Send one from the playground
          </Link>
          , or choose other filters.
        </Empty>
      ) : (
        <>
          <TraceTable rows={rows} />
          {traces.hasNextPage && (
            <Button
              className="mt-4"
              disabled={traces.isFetchingNextPage}
              onClick={() => traces.fetchNextPage()}
            >
              Show older requests
            </Button>
          )}
        </>
      )}
    </>
  );
}

/** One line for each request. On a phone only the most useful columns are left. */
export function TraceTable({ rows }: { rows: Trace[] }) {
  return (
    <table className="w-full">
      <thead>
        <tr>
          <th>Time</th>
          <th className="max-md:hidden">Team</th>
          <th className="max-lg:hidden">Asked for</th>
          <th>Went to</th>
          <th>Result</th>
          <th className="number max-lg:hidden">Tokens</th>
          <th className="number max-md:hidden">Cost</th>
          <th className="number">Total</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((trace) => (
          <tr key={trace.id} className="relative hover:bg-wash">
            <td className="whitespace-nowrap">
              {/* The link covers the whole row. */}
              <Link to={`/traces/${trace.id}`} className="after:absolute after:inset-0">
                {moment(trace.created_at)}
              </Link>
            </td>
            <td className="max-md:hidden">{trace.team_name ?? "Deleted team"}</td>
            <td className="max-w-48 truncate max-lg:hidden">{trace.requested_model ?? "–"}</td>
            <td>
              <RoutePath trace={trace} />
            </td>
            <td>
              <Outcome trace={trace} />
            </td>
            <td className="number max-lg:hidden">
              {count((trace.prompt_tokens ?? 0) + (trace.completion_tokens ?? 0))}
            </td>
            <td className="number max-md:hidden">{inr(trace.cost_micro_inr ?? 0)}</td>
            <td className="number">{ms(trace.total_ms)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
