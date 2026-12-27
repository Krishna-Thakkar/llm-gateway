/** The settings of a route, for a new one and for an existing one. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  type Model,
  type NewRouteInput,
  type Prompt,
  type RouteDetails,
  type RouteInput,
  type Team,
  api,
  errorAbout,
} from "./api";
import { POLICIES } from "./pages/routes";
import { Button, Checkbox, Field, Pending, Select } from "./ui";

type AbInput = NonNullable<RouteInput["ab"]>;
type Variant = AbInput["variants"][number];

// The fields that show their own error.
const FIELDS = ["name", "candidates", "ab", "shadow"];

const EMPTY: RouteInput = { policy: "cheapest", candidates: [], ab: null, shadow: null };

type Props = {
  route?: RouteDetails;
  readOnly?: boolean;
  onSaved: (route: RouteDetails) => void;
  onCancel?: () => void;
};

/** Load what can be chosen first. */
export function RouteForm(props: Props) {
  const models = useQuery({ queryKey: ["models"], queryFn: () => api<Model[]>("/api/models") });
  const prompts = useQuery({ queryKey: ["prompts"], queryFn: () => api<Prompt[]>("/api/prompts") });
  const teams = useQuery({ queryKey: ["teams"], queryFn: () => api<Team[]>("/api/teams") });
  if (!models.data || !prompts.data || !teams.data) {
    const failed = [models, prompts, teams].find((query) => query.error) ?? models;
    return <Pending error={failed.error} retry={failed.refetch} />;
  }
  return (
    <Form
      {...props}
      catalog={models.data}
      prompts={prompts.data}
      teams={teams.data}
    />
  );
}

/** Viewers see the same form, but cannot use it. */
function Form(props: Props & { catalog: Model[]; prompts: Prompt[]; teams: Team[] }) {
  const { route, readOnly, catalog } = props;
  const models = catalog.map((model) => model.name);
  const client = useQueryClient();
  const [input, setInput] = useState<RouteInput>(route ?? EMPTY);
  const [teamId, setTeamId] = useState(props.teams[0]?.id ?? "");
  const [name, setName] = useState("");
  const change = (part: Partial<RouteInput>) => setInput((before) => ({ ...before, ...part }));
  const save = useMutation({
    mutationFn: () => {
      const { policy, candidates, ab, shadow } = input;
      const settings: RouteInput = { policy, candidates, ab, shadow };
      if (route) return api<RouteDetails>(`/api/routes/${route.id}`, "PUT", settings);
      const created: NewRouteInput = { ...settings, team_id: teamId, name };
      return api<RouteDetails>("/api/routes", "POST", created);
    },
    onSuccess: (saved) => {
      client.setQueryData(["route", saved.id], saved);
      // The pages of teams list the routes too.
      for (const list of ["routes", "ab-reports", "teams", "team"]) {
        client.invalidateQueries({ queryKey: [list] });
      }
      props.onSaved(saved);
    },
  });
  const errorOf = (field: string) => errorAbout(save.error, field);
  const chosen = catalog.filter((model) => input.candidates.includes(model.name));
  const oneProvider = new Set(chosen.map((model) => model.provider)).size === 1;
  return (
    <form
      className="space-y-6"
      onSubmit={(event) => {
        event.preventDefault();
        save.mutate();
      }}
    >
      {!route && (
        <div className="grid gap-4 sm:grid-cols-2">
          <Select label="Team" value={teamId} onChange={(event) => setTeamId(event.target.value)}>
            {props.teams.map((team) => (
              <option key={team.id} value={team.id}>
                {team.name}
              </option>
            ))}
          </Select>
          <Field
            label="Name"
            hint="What apps send as the model, such as support."
            required
            pattern="[a-z0-9][a-z0-9_\-]*"
            maxLength={40}
            value={name}
            error={errorOf("name")}
            onChange={(event) => setName(event.target.value)}
          />
        </div>
      )}
      <Select
        label="Order of models by"
        disabled={readOnly}
        value={input.policy}
        onChange={(event) => change({ policy: event.target.value as RouteInput["policy"] })}
      >
        {Object.entries(POLICIES).map(([value, text]) => (
          <option key={value} value={value}>
            {text}
          </option>
        ))}
      </Select>
      <fieldset disabled={readOnly}>
        <legend className="mb-1 font-medium">Models it may use</legend>
        <div className="grid gap-1 sm:grid-cols-2">
          {models.map((model) => (
            <Checkbox
              key={model}
              label={model}
              checked={input.candidates.includes(model)}
              onChange={(event) =>
                change({
                  candidates: event.target.checked
                    ? [...input.candidates, model]
                    : input.candidates.filter((known) => known !== model),
                })
              }
            />
          ))}
        </div>
        <p className="mt-1 text-sm text-muted">
          {oneProvider
            ? "Only one provider is selected. When it is down, requests to this route fail."
            : "With none selected, every model may be used."}
        </p>
        <Problem text={errorOf("candidates")} />
      </fieldset>
      <fieldset disabled={readOnly} className="border-t border-line pt-4">
        <Checkbox
          label="A/B test: split the traffic between variants"
          checked={!!input.ab}
          onChange={(event) => change({ ab: event.target.checked ? newTest(models) : null })}
        />
        {input.ab && (
          <TestFields
            test={input.ab}
            models={models}
            prompts={props.prompts}
            onChange={(ab) => change({ ab })}
          />
        )}
        <Problem text={errorOf("ab")} />
      </fieldset>
      <fieldset disabled={readOnly} className="border-t border-line pt-4">
        <Checkbox
          label="Shadow traffic: copy requests to another model"
          checked={!!input.shadow}
          onChange={(event) =>
            change({ shadow: event.target.checked ? { model: models[0] ?? "", percent: 10 } : null })
          }
        />
        {input.shadow && (
          <div className="mt-3 grid gap-4 sm:grid-cols-2">
            <Select
              label="Model to try out"
              value={input.shadow.model}
              onChange={(event) =>
                change({ shadow: { ...input.shadow!, model: event.target.value } })
              }
            >
              <Names names={models} />
            </Select>
            <Field
              label="Requests to copy, in percent"
              type="number"
              min={1}
              max={100}
              required
              value={input.shadow.percent}
              onChange={(event) =>
                change({ shadow: { ...input.shadow!, percent: Number(event.target.value) } })
              }
            />
          </div>
        )}
        {input.shadow && (
          <p className="mt-1 text-sm text-muted">
            Callers never see these answers and do not wait for them. The team Shadow pays.
          </p>
        )}
        <Problem text={errorOf("shadow")} />
      </fieldset>
      {save.error && !FIELDS.some(errorOf) && <Problem text={save.error.message} />}
      {!readOnly && (
        <div className="flex items-center gap-3">
          <Button primary type="submit" disabled={save.isPending}>
            {route ? "Save changes" : "Create route"}
          </Button>
          {props.onCancel && <Button onClick={props.onCancel}>Cancel</Button>}
          {save.isSuccess && <span role="status">Saved. The gateway uses it now.</span>}
        </div>
      )}
    </form>
  );
}

/** Two equal sides that differ in their model. */
function newTest(models: string[]): AbInput {
  return {
    prompt: null,
    variants: ["a", "b"].map((name, index) => newVariant(name, models[index])),
  };
}

/** A side that answers with one model. */
function newVariant(name: string, model: string | undefined): Variant {
  return { name, weight: 50, model: model ?? null, prompt_version: null };
}

/** The first letter that no variant has as its name. */
function freeName(variants: Variant[]): string {
  const taken = variants.map((variant) => variant.name);
  return [..."abcdef"].find((letter) => !taken.includes(letter)) ?? "";
}

/** The prompt that is compared, and one row for each variant. */
function TestFields(props: {
  test: AbInput;
  models: string[];
  prompts: Prompt[];
  onChange: (test: AbInput) => void;
}) {
  const { test } = props;
  const prompt = props.prompts.find((known) => known.name === test.prompt);
  const total = test.variants.reduce((sum, variant) => sum + variant.weight, 0);
  const setVariant = (index: number, part: Partial<Variant>) =>
    props.onChange({
      ...test,
      variants: test.variants.map((old, n) => (n === index ? { ...old, ...part } : old)),
    });
  return (
    <div className="mt-3 space-y-4">
      <Select
        label="Compare versions of a prompt"
        hint="Then only requests that name this prompt without a version take part."
        value={test.prompt ?? ""}
        onChange={(event) =>
          props.onChange({
            prompt: event.target.value || null,
            variants: test.variants.map((variant) => ({ ...variant, prompt_version: null })),
          })
        }
      >
        <option value="">No, only models</option>
        <Names names={props.prompts.map((known) => known.name)} />
      </Select>
      {test.variants.map((variant, index) => (
        <div
          // A row has no other identity, because even its name can change.
          key={index}
          className={`grid grid-cols-2 gap-3 border-t border-line pt-3 ${prompt ? "sm:grid-cols-[1fr_1fr_1.5fr_1fr]" : "sm:grid-cols-[1fr_1fr_2fr]"}`}
        >
          <Field
            label="Variant"
            required
            pattern="[A-Za-z0-9_\-]+"
            maxLength={40}
            value={variant.name}
            onChange={(event) => setVariant(index, { name: event.target.value })}
          />
          <Field
            label="Weight"
            type="number"
            min={1}
            max={100}
            required
            hint={total > 0 && `${Math.round((100 * variant.weight) / total)}% of conversations`}
            value={variant.weight}
            onChange={(event) => setVariant(index, { weight: Number(event.target.value) })}
          />
          <Select
            label="Model"
            value={variant.model ?? ""}
            onChange={(event) => setVariant(index, { model: event.target.value || null })}
          >
            <option value="">As the route decides</option>
            <Names names={props.models} />
          </Select>
          {prompt && (
            <Select
              label="Prompt version"
              value={variant.prompt_version ?? ""}
              onChange={(event) =>
                setVariant(index, { prompt_version: Number(event.target.value) || null })
              }
            >
              <option value="">In production</option>
              {prompt.versions.map(({ version }) => (
                <option key={version}>{version}</option>
              ))}
            </Select>
          )}
          {test.variants.length > 2 && (
            <button
              type="button"
              className="justify-self-start text-sm text-failed underline"
              onClick={() =>
                props.onChange({ ...test, variants: test.variants.filter((_, n) => n !== index) })
              }
            >
              Remove
            </button>
          )}
        </div>
      ))}
      {test.variants.length < 5 && (
        <Button
          onClick={() =>
            props.onChange({
              ...test,
              variants: [
                ...test.variants,
                newVariant(freeName(test.variants), props.models[0]),
              ],
            })
          }
        >
          Add variant
        </Button>
      )}
    </div>
  );
}

/** Options that are shown as they are. */
function Names({ names }: { names: string[] }) {
  return names.map((name) => <option key={name}>{name}</option>);
}

/** What is wrong with a part of the form. */
function Problem({ text }: { text: string | null }) {
  return (
    text && (
      <p role="alert" className="mt-2 text-failed">
        {text}
      </p>
    )
  );
}
