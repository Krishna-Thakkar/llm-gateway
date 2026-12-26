/** Every route: how it chooses a model, and what is being tried out on it. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { type Breaker, type Model, type RouteDetails, api } from "../api";
import { BreakerState } from "../breaker";
import { ms } from "../format";
import { RouteForm } from "../route-form";
import { Button, Dialog, PageHeader, Pending } from "../ui";
import { useCanEdit } from "../user";

export const POLICIES = {
  cheapest: "Lowest price",
  fastest: "Fastest first token",
  best_quality: "Highest quality score",
};

/** The routes of all teams, and the facts about the models that decide their order. */
export function RoutesPage() {
  const [adding, setAdding] = useState(false);
  const canEdit = useCanEdit();
  const navigate = useNavigate();
  const routes = useQuery({
    queryKey: ["routes"],
    queryFn: () => api<RouteDetails[]>("/api/routes"),
  });
  return (
    <>
      <PageHeader title="Routes">
        {canEdit && (
          <Button primary onClick={() => setAdding(true)}>
            New route
          </Button>
        )}
      </PageHeader>
      <p className="mb-4 max-w-[75ch]">
        A request names a route as its model. The first model answers, and the others take over in
        this order when it fails. A request for a model that nobody knows, such as auto, takes the
        team's default route.
      </p>
      {routes.data ? (
        <Groups routes={routes.data} />
      ) : (
        <Pending error={routes.error} retry={routes.refetch} />
      )}
      <Models />
      {adding && (
        <Dialog wide title="New route" onClose={() => setAdding(false)}>
          <RouteForm
            onSaved={(route) => navigate(`/routes/${route.id}`)}
            onCancel={() => setAdding(false)}
          />
        </Dialog>
      )}
    </>
  );
}

/** Routes that try something out come first, because every team has the usual three. */
function Groups({ routes }: { routes: RouteDetails[] }) {
  const tried = routes.filter((route) => route.ab || route.shadow);
  if (tried.length === 0) return <RouteTable routes={routes} />;
  return (
    <div className="space-y-10">
      <section>
        <h2 className="mb-1">With an A/B test or shadow traffic</h2>
        <RouteTable routes={tried} />
      </section>
      <section>
        <h2 className="mb-1">All others</h2>
        <RouteTable routes={routes.filter((route) => !tried.includes(route))} />
      </section>
    </div>
  );
}

/** One row for each route. The name of a team is shown once. */
function RouteTable({ routes }: { routes: RouteDetails[] }) {
  const tried = routes.some((route) => route.ab || route.shadow);
  return (
    <div className="overflow-x-auto">
      <table className="w-full">
        <thead>
          <tr>
            <th>Team</th>
            <th>Route</th>
            <th>Order of models by</th>
            <th className="max-lg:hidden">Usual order</th>
            {tried && <th className="max-sm:hidden">A/B test</th>}
            {tried && <th className="max-sm:hidden">Shadow</th>}
          </tr>
        </thead>
        <tbody>
          {routes.map((route, index) => (
            <tr key={route.id} className="relative hover:bg-wash">
              <td className="whitespace-nowrap">
                {routes[index - 1]?.team_id !== route.team_id && route.team}
              </td>
              <td className="whitespace-nowrap">
                <Link
                  to={`/routes/${route.id}`}
                  className="font-medium after:absolute after:inset-0"
                >
                  {route.name.replaceAll("_", " ")}
                </Link>
                {route.is_default && <span className="text-muted"> (default)</span>}
              </td>
              <td className="whitespace-nowrap">{POLICIES[route.policy]}</td>
              <td className="max-lg:hidden">{shorten(route.order)}</td>
              {tried && (
                <td className="max-sm:hidden">
                  {route.ab?.variants.map((variant) => variant.name).join(" or ")}
                </td>
              )}
              {tried && (
                <td className="whitespace-nowrap max-sm:hidden">
                  {route.shadow && `${route.shadow.percent}% to ${route.shadow.model}`}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const MODELS_SHOWN = 3;

/** The first few models, because a request hardly ever gets further. */
function shorten(order: string[]): string {
  const more = order.length - MODELS_SHOWN;
  return order.slice(0, MODELS_SHOWN).join(", ") + (more > 0 ? ` and ${more} more` : "");
}

/** What the policies compare, and which models are paused right now. */
function Models() {
  const models = useQuery({ queryKey: ["models"], queryFn: () => api<Model[]>("/api/models") });
  const breakers = useBreakers();
  return (
    <section className="mt-10">
      <h2 className="mb-1">Models</h2>
      {models.data ? (
        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <th>Model</th>
                <th>Provider</th>
                <th>Circuit breaker</th>
                <th className="number">Input, $ per million</th>
                <th className="number">Output, $ per million</th>
                <th className="number">Quality score</th>
                <th className="number">Expected first token</th>
              </tr>
            </thead>
            <tbody>
              {models.data.map((model) => (
                <tr key={model.name}>
                  <td className="whitespace-nowrap">{model.name}</td>
                  <td>{model.provider}</td>
                  <td>
                    <BreakerState breaker={breakers.get(model.name)} />
                  </td>
                  <td className="number">{Number(model.input)}</td>
                  <td className="number">{Number(model.output)}</td>
                  <td className="number">{model.quality_score}</td>
                  <td className="number">{ms(model.default_ttft_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Pending error={models.error} retry={models.refetch} />
      )}
    </section>
  );
}

const REFRESH_MS = 5000;

/** The state of every breaker by model, kept fresh. */
export function useBreakers(): Map<string, Breaker> {
  const breakers = useQuery({
    queryKey: ["breakers"],
    queryFn: () => api<Breaker[]>("/api/breakers"),
    refetchInterval: REFRESH_MS,
  });
  return new Map(breakers.data?.map((breaker) => [breaker.model, breaker]));
}
