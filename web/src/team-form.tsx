/** The settings of a team, for a new one and for an existing one. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, type Team, type TeamInput, api } from "./api";
import { Area, Button, Checkbox, Field, Select } from "./ui";

const POLICIES = ["cheapest", "fastest", "best_quality"];

/** Viewers see the same form, but cannot use it. */
export function TeamForm(props: {
  team?: Team;
  readOnly?: boolean;
  onSaved: (team: Team) => void;
  onCancel?: () => void;
}) {
  const { team, readOnly } = props;
  const client = useQueryClient();
  const [name, setName] = useState(team?.name ?? "");
  const [budget, setBudget] = useState(team ? (team.monthly_budget_inr ?? "") : "100");
  const [tokens, setTokens] = useState(`${team?.monthly_token_budget ?? ""}`);
  const [topics, setTopics] = useState(team?.blocked_topics.join("\n") ?? "");
  const [cache, setCache] = useState(team?.cache_enabled ?? true);
  const [threshold, setThreshold] = useState(`${team?.cache_threshold ?? 0.7}`);
  const [cacheSeconds, setCacheSeconds] = useState(`${team?.cache_ttl_seconds ?? 3600}`);
  const [route, setRoute] = useState(team?.default_route ?? "cheapest");
  const save = useMutation({
    mutationFn: () => {
      const input: TeamInput = {
        name,
        monthly_budget_inr: budget.trim() || null,
        monthly_token_budget: tokens.trim() ? Number(tokens) : null,
        blocked_topics: topics.split("\n").filter((topic) => topic.trim()),
        cache_enabled: cache,
        cache_threshold: Number(threshold),
        cache_ttl_seconds: Number(cacheSeconds),
        default_route: route,
      };
      return team
        ? api<Team>(`/api/teams/${team.id}`, "PUT", input)
        : api<Team>("/api/teams", "POST", input);
    },
    onSuccess: (saved) => {
      client.setQueryData(["team", saved.id], saved);
      client.invalidateQueries({ queryKey: ["teams"] });
      props.onSaved(saved);
    },
  });
  /** The error for one field, or for the whole form if it is about no field. */
  function errorOf(field: string | null): string | null {
    const error = save.error;
    if (!error) return null;
    const about = error instanceof ApiError ? error.field?.split(".")[0] : undefined;
    return (about ?? null) === field ? error.message : null;
  }
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      <Field
        label="Name"
        required
        maxLength={80}
        disabled={readOnly}
        value={name}
        error={errorOf("name")}
        onChange={(event) => setName(event.target.value)}
      />
      <Field
        label="Monthly budget in rupees"
        hint="Leave empty for no limit. With 0 every request is refused."
        type="number"
        min={0}
        step="any"
        disabled={readOnly}
        value={budget}
        error={errorOf("monthly_budget_inr")}
        onChange={(event) => setBudget(event.target.value)}
      />
      <Field
        label="Monthly budget in tokens"
        hint="Leave empty for no limit."
        type="number"
        min={0}
        step={1}
        disabled={readOnly}
        value={tokens}
        error={errorOf("monthly_token_budget")}
        onChange={(event) => setTokens(event.target.value)}
      />
      <Select
        label="Default route"
        hint="Used when a request asks for a model that nobody knows, such as auto."
        disabled={readOnly}
        value={route}
        onChange={(event) => setRoute(event.target.value)}
      >
        {(team?.routes.map((known) => known.name) ?? POLICIES).map((known) => (
          <option key={known} value={known}>
            {known.replaceAll("_", " ")}
          </option>
        ))}
      </Select>
      <Area
        label="Blocked topics"
        hint="One on each line."
        rows={3}
        disabled={readOnly}
        value={topics}
        error={errorOf("blocked_topics")}
        onChange={(event) => setTopics(event.target.value)}
      />
      <Checkbox
        label="Reuse answers to questions that mean the same"
        disabled={readOnly}
        checked={cache}
        onChange={(event) => setCache(event.target.checked)}
      />
      {cache && (
        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Lowest similarity"
            hint="From 0.5 to 1. Higher is stricter."
            type="number"
            min={0.5}
            max={1}
            step={0.01}
            required
            disabled={readOnly}
            value={threshold}
            error={errorOf("cache_threshold")}
            onChange={(event) => setThreshold(event.target.value)}
          />
          <Field
            label="Seconds to keep"
            hint="An hour has 3600."
            type="number"
            min={1}
            max={2592000}
            step={1}
            required
            disabled={readOnly}
            value={cacheSeconds}
            error={errorOf("cache_ttl_seconds")}
            onChange={(event) => setCacheSeconds(event.target.value)}
          />
        </div>
      )}
      {errorOf(null) && (
        <p role="alert" className="text-failed">
          {errorOf(null)}
        </p>
      )}
      {!readOnly && (
        <div className="flex items-center gap-3">
          <Button primary type="submit" disabled={save.isPending}>
            {team ? "Save changes" : "Create team"}
          </Button>
          {props.onCancel && <Button onClick={props.onCancel}>Cancel</Button>}
          {save.isSuccess && <span role="status">Saved. The gateway uses it now.</span>}
        </div>
      )}
    </form>
  );
}
