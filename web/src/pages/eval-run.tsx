/** The report of a run: how each version did on each model, and where they differ. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { type EvalReport, api } from "../api";
import { count, fullMoment, inr, ms, percent } from "../format";
import { Checkbox, Empty, PageHeader, Pending } from "../ui";
import { useCanEdit } from "../user";
import { SCORERS } from "./evals";
import { Promote } from "./prompt";

type Item = EvalReport["items"][number];

/** The page fills up while the run goes on. */
export function EvalRunPage() {
  const { id } = useParams();
  const query = useQuery({
    queryKey: ["eval-run", id],
    queryFn: () => api<EvalReport>(`/api/eval-runs/${id}`),
    refetchInterval: ({ state }) => (state.data?.finished_at ? false : 1000),
  });
  const run = query.data;
  if (!run) return <Pending error={query.error} retry={query.refetch} />;
  return (
    <>
      <Link to="/evals" className="text-sm underline">
        All runs
      </Link>
      <PageHeader title={`${run.prompt}, ${run.versions.length > 1 ? "versions" : "version"} ${run.versions.join(" and ")}`}>
        <p role="status" className="text-muted">
          {run.finished_at
            ? `Finished on ${fullMoment(run.finished_at)}`
            : `${count(run.done)} of ${count(run.total)} answers so far`}
        </p>
      </PageHeader>
      <Results run={run} />
      <Questions run={run} />
    </>
  );
}

/** One row for each version on each model. */
function Results({ run }: { run: EvalReport }) {
  const canEdit = useCanEdit();
  const prompt = { name: run.prompt, production_version: run.production_version };
  return (
    <section className="mb-10">
      <p className="mb-3">
        Dataset {run.dataset}. An answer is correct if: {SCORERS[run.scorer].toLowerCase()}.
      </p>
      {run.combinations.length === 0 ? (
        <Empty>No answer has arrived yet.</Empty>
      ) : (
        <table className="w-full">
          <thead>
            <tr>
              <th>Model</th>
              <th>Version</th>
              <th className="number">Correct</th>
              <th className="w-1/4 max-md:hidden" aria-hidden />
              <th className="number max-sm:hidden">No answer</th>
              <th className="number">p50</th>
              <th className="number max-sm:hidden">p95</th>
              <th className="number">Cost</th>
            </tr>
          </thead>
          <tbody>
            {run.combinations.map((result) => (
              <tr key={`${result.model} ${result.version}`}>
                <td>{result.model}</td>
                <td>{result.version}</td>
                <td className="number">
                  <span className="font-medium">{percent(result.correct, result.answers)}</span>
                  <span className="ml-2 text-muted max-lg:hidden">
                    {result.correct} of {result.answers}
                  </span>
                </td>
                <td className="max-md:hidden" aria-hidden>
                  <div className="mt-1 h-3 bg-wash">
                    <div
                      className="h-full rounded-r-sm bg-coral"
                      style={{ width: `${(100 * result.correct) / result.answers}%` }}
                    />
                  </div>
                </td>
                <td className="number max-sm:hidden">{result.failed}</td>
                <td className="number">{ms(result.p50)}</td>
                <td className="number max-sm:hidden">{ms(result.p95)}</td>
                <td className="number">{inr(result.cost_micro_inr)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <div className="mt-5 flex flex-wrap items-center gap-x-6 gap-y-3">
        <span>
          {run.production_version
            ? `Callers get version ${run.production_version}.`
            : "No version is in production yet."}
        </span>
        {run.versions
          .filter((version) => version !== run.production_version)
          .map((version) => (
            <Promote key={version} prompt={prompt} version={version} canEdit={canEdit} />
          ))}
        <Link to={`/prompts/${run.prompt}`} className="underline">
          Read the prompt
        </Link>
      </div>
    </section>
  );
}

/** The questions, starting with the ones where the version made a difference. */
function Questions({ run }: { run: EvalReport }) {
  const [all, setAll] = useState(false);
  const different = run.items.filter((item) => item.disagree);
  const shown = all ? run.items : different;
  return (
    <section>
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-3">
        <h2>
          The versions disagree on {different.length} of {run.items.length} questions
        </h2>
        <Checkbox
          label="Show all questions"
          checked={all}
          onChange={(event) => setAll(event.target.checked)}
        />
      </div>
      {shown.length === 0 ? (
        <Empty>On every question so far, all versions were right or all were wrong.</Empty>
      ) : (
        <ol className="border-t border-line">
          {shown.map((item) => (
            <Question key={item.position} item={item} />
          ))}
        </ol>
      )}
    </section>
  );
}

/** One question, with the expected answer on the left and the answers on the right. */
function Question({ item }: { item: Item }) {
  return (
    <li className="grid gap-x-10 gap-y-3 border-b border-line py-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
      <dl className="space-y-1">
        {Object.entries(item.variables).map(([name, value]) => (
          <div key={name}>
            <dt className="inline text-muted">{name}: </dt>
            <dd className="inline break-words">{`${value}`}</dd>
          </div>
        ))}
        <div className="pt-1 font-medium">
          <dt className="inline">Expected: </dt>
          <dd className="inline break-words">{item.expected}</dd>
        </div>
      </dl>
      <ul className="space-y-2">
        {item.answers.map((answer) => (
          <li
            key={`${answer.model} ${answer.version}`}
            className="grid gap-x-4 sm:grid-cols-[13rem_5rem_minmax(0,1fr)]"
          >
            <span>
              {answer.trace_id ? (
                <Link to={`/traces/${answer.trace_id}`} className="underline">
                  {answer.model}
                </Link>
              ) : (
                answer.model
              )}
              <span className="text-muted">, version {answer.version}</span>
            </span>
            <span className={answer.correct ? "" : "text-failed"}>
              {answer.correct ? "Correct" : answer.failed ? "No answer" : "Wrong"}
            </span>
            <span className="min-w-0">
              <span className="line-clamp-3 break-words" title={answer.output}>
                {answer.output}
              </span>
              {answer.note && <span className="block text-sm text-muted">{answer.note}</span>}
            </span>
          </li>
        ))}
      </ul>
    </li>
  );
}
