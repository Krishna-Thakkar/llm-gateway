/** What other models would have answered to the same requests. */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { type ShadowReport, api } from "../api";
import { count, inr, ms, percent } from "../format";
import { Empty, PageHeader, Pending, Period } from "../ui";

const REFRESH_MS = 5000;

/** One report for each candidate that got copies in the period. */
export function ShadowPage() {
  const [params, setParams] = useSearchParams();
  const range = params.get("range") ?? "24h";
  const reports = useQuery({
    queryKey: ["shadow-reports", range],
    queryFn: () => api<ShadowReport[]>(`/api/shadow-reports?range=${range}`),
    refetchInterval: REFRESH_MS,
    placeholderData: keepPreviousData,
  });
  return (
    <>
      <PageHeader title="Shadow">
        <Period range={range} onChange={(value) => setParams({ range: value }, { replace: true })} />
      </PageHeader>
      <p className="mb-8 max-w-[75ch]">
        A candidate answers a copy of some requests after the caller has the real answer. Callers
        never see these answers, and a slow or failing candidate does not affect them.
      </p>
      {!reports.data ? (
        <Pending error={reports.error} retry={reports.refetch} />
      ) : reports.data.length === 0 ? (
        <Empty>
          No request was copied in this period. To start,{" "}
          <Link to="/routes" className="text-ink underline">
            choose a route
          </Link>{" "}
          and switch on its shadow traffic.
        </Empty>
      ) : (
        <div className="space-y-14">
          {reports.data.map((report) => (
            <Report key={`${report.team_id} ${report.route} ${report.model}`} report={report} />
          ))}
        </div>
      )}
    </>
  );
}

/** The two models in numbers, then the answers that differ most. */
function Report({ report }: { report: ShadowReport }) {
  const sides = [
    { name: "Answers that callers got", ...report.primary },
    { name: report.model, ...report.candidate },
  ];
  return (
    <section>
      <h2 className="text-lg">
        {report.model} on the route {report.route.replaceAll("_", " ")} of {report.team}
      </h2>
      <p className="mb-3">
        {report.pairs === 1 ? "1 request" : `${count(report.pairs)} requests`} copied, {percent(report.failed, report.pairs)} without an
        answer from the candidate.
        {report.similarity !== null &&
          ` The answers are ${percent(report.similarity, 1)} alike on average.`}
      </p>
      <div className="max-w-3xl overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <th>Model</th>
              <th className="number">p50</th>
              <th className="number">p95</th>
              <th className="number">Cost per answer</th>
            </tr>
          </thead>
          <tbody>
            {sides.map((side) => (
              <tr key={side.name}>
                <td>{side.name}</td>
                <td className="number">{ms(side.p50)}</td>
                <td className="number">{ms(side.p95)}</td>
                <td className="number">
                  {side.average_cost_micro_inr === null ? "–" : inr(side.average_cost_micro_inr)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {report.most_different.length > 0 && (
        <>
          <h3 className="mt-6 mb-2 font-semibold">The answers that differ most</h3>
          <ol className="border-t border-line">
            {report.most_different.map((pair) => (
              <Pair key={pair.trace_id} pair={pair} />
            ))}
          </ol>
        </>
      )}
    </section>
  );
}

/** One request with both answers side by side. */
function Pair({ pair }: { pair: ShadowReport["most_different"][number] }) {
  const answers = [
    { title: "Caller got", text: pair.output, trace: pair.trace_id },
    { title: "Candidate", text: pair.candidate_output, trace: pair.candidate_trace_id },
  ];
  return (
    <li className="border-b border-line py-4">
      <div className="mb-3 flex justify-between gap-6">
        <p className="line-clamp-3 max-w-[75ch] font-medium break-words">{pair.input}</p>
        <p className="shrink-0 text-muted tabular-nums">{percent(pair.similarity, 1)} alike</p>
      </div>
      <div className="grid gap-x-10 gap-y-4 lg:grid-cols-2">
        {answers.map(({ title, text, trace }) => (
          <div key={title} className="min-w-0">
            <p className="text-sm text-muted">
              {title},{" "}
              <Link to={`/traces/${trace}`} className="underline">
                trace
              </Link>
            </p>
            <p className="max-h-48 overflow-y-auto break-words whitespace-pre-wrap">{text}</p>
          </div>
        ))}
      </div>
    </li>
  );
}
