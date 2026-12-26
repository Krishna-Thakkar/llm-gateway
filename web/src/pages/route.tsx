/** One route: its settings, the order of its models, and its A/B test. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { type AbReport, type RouteDetails, api } from "../api";
import { BreakerState } from "../breaker";
import { count, fullMoment, inr, ms, percent } from "../format";
import { RouteForm } from "../route-form";
import { Button, Dialog, PageHeader, Pending } from "../ui";
import { useCanEdit } from "../user";
import { useBreakers } from "./routes";

const REFRESH_MS = 5000;

/** The A/B test, and below it the settings and what follows from them. */
export function RoutePage() {
  const { id } = useParams();
  const canEdit = useCanEdit();
  const [removing, setRemoving] = useState(false);
  const query = useQuery({
    queryKey: ["route", id],
    queryFn: () => api<RouteDetails>(`/api/routes/${id}`),
  });
  const route = query.data;
  if (!route) return <Pending error={query.error} retry={query.refetch} />;
  return (
    <>
      <Link to="/routes" className="text-sm underline">
        All routes
      </Link>
      <PageHeader title={`${route.name.replaceAll("_", " ")} of ${route.team}`}>
        {canEdit && !route.is_default && (
          <Button onClick={() => setRemoving(true)}>Remove route</Button>
        )}
      </PageHeader>
      {route.ab && <Comparison route={route} />}
      <div className="grid gap-x-12 gap-y-10 xl:grid-cols-[minmax(0,34rem)_minmax(0,1fr)]">
        <section>
          <h2 className="mb-3">Settings</h2>
          {!canEdit && <p className="mb-3 text-muted">Only an admin can change these.</p>}
          <RouteForm key={route.id} route={route} readOnly={!canEdit} onSaved={() => {}} />
        </section>
        <div className="space-y-10">
          <Order route={route} />
          {route.shadow && (
            <section>
              <h2 className="mb-1">Shadow traffic</h2>
              <p>
                {route.shadow.percent}% of the requests also go to {route.shadow.model}.{" "}
                <Link to="/shadow" className="underline">
                  Compare the answers
                </Link>
              </p>
            </section>
          )}
        </div>
      </div>
      {removing && <RemoveDialog route={route} onClose={() => setRemoving(false)} />}
    </>
  );
}

/** Which model is asked first, and which ones wait behind it. */
function Order({ route }: { route: RouteDetails }) {
  const breakers = useBreakers();
  return (
    <section>
      <h2 className="mb-1">Usual order of the models</h2>
      <p className="mb-2 text-sm text-muted">
        For a short message. It can change with the size of a request
        {route.policy === "fastest" && " and with the times that each gateway measures"}.
      </p>
      <ol className="border-t border-line">
        {route.order.map((model, index) => (
          <li key={model} className="flex gap-3 border-b border-line py-2">
            <span className="w-5 text-muted tabular-nums">{index + 1}</span>
            <span className="flex-1">{model}</span>
            <BreakerState breaker={breakers.get(model)} />
          </li>
        ))}
      </ol>
    </section>
  );
}

/** The variants of the test next to each other. It refreshes by itself. */
function Comparison({ route }: { route: RouteDetails }) {
  const reports = useQuery({
    queryKey: ["ab-reports"],
    queryFn: () => api<AbReport[]>("/api/ab-reports"),
    refetchInterval: REFRESH_MS,
  });
  const report = reports.data?.find((known) => known.route_id === route.id);
  if (!report) {
    return reports.data ? null : <Pending error={reports.error} retry={reports.refetch} />;
  }
  return (
    <section className="mb-10">
      <h2 className="mb-1">A/B test</h2>
      <p className="mb-2 text-sm text-muted">
        Since {fullMoment(report.started_at)}
        {report.prompt && `, with the prompt ${report.prompt}`}. Times and costs leave out cached
        answers.
      </p>
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <th>Variant</th>
              <th className="number">Share</th>
              <th className="number">Requests</th>
              <th className="number">Errors</th>
              <th className="number">Fallbacks</th>
              <th className="number">p50</th>
              <th className="number">p95</th>
              <th className="number">Cost per answer</th>
              <th className="number">Feedback</th>
            </tr>
          </thead>
          <tbody>
            {report.variants.map((variant) => (
              <tr key={variant.name}>
                <td>
                  <span className="font-medium">{variant.name}</span>
                  <span className="block text-sm whitespace-nowrap text-muted">
                    {[
                      variant.model,
                      variant.prompt_version && `version ${variant.prompt_version}`,
                    ]
                      .filter(Boolean)
                      .join(", ")}
                  </span>
                </td>
                <td className="number">{percent(variant.share, 1)}</td>
                <td className="number">{count(variant.requests ?? 0)}</td>
                <td className="number">{percent(variant.errors ?? 0, variant.requests ?? 0)}</td>
                <td className="number">{percent(variant.fallbacks ?? 0, variant.requests ?? 0)}</td>
                <td className="number">{ms(variant.p50)}</td>
                <td className="number">{ms(variant.p95)}</td>
                <td className="number">
                  {variant.average_cost_micro_inr == null
                    ? "–"
                    : inr(variant.average_cost_micro_inr)}
                </td>
                <td className="number">
                  {variant.feedback ? `${percent(variant.score!, 1)} of ${variant.feedback}` : "–"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

/** Ask first, because apps may still send this name. */
function RemoveDialog({ route, onClose }: { route: RouteDetails; onClose: () => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const remove = useMutation({
    mutationFn: () => api(`/api/routes/${route.id}`, "DELETE"),
    onSuccess: () => {
      for (const list of ["routes", "teams", "team"]) {
        client.invalidateQueries({ queryKey: [list] });
      }
      navigate("/routes");
    },
  });
  return (
    <Dialog title={`Remove ${route.name}?`} onClose={onClose}>
      <p className="mb-4">
        Apps that still send this name as the model get the default route of {route.team} instead.
      </p>
      {remove.error && <p className="mb-4 text-failed">{remove.error.message}</p>}
      <div className="flex gap-3">
        <Button primary disabled={remove.isPending} onClick={() => remove.mutate()}>
          Remove route
        </Button>
        <Button onClick={onClose}>Cancel</Button>
      </div>
    </Dialog>
  );
}
