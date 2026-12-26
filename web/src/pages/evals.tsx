/** Eval runs and datasets, with the forms for new ones. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import {
  ApiError,
  type Breaker,
  type Dataset,
  type DatasetInput,
  type EvalRun,
  type Prompt,
  type RunInput,
  api,
} from "../api";
import { count, moment } from "../format";
import { Area, Button, Checkbox, Dialog, Empty, Field, PageHeader, Pending, Select } from "../ui";
import { useCanEdit } from "../user";

/** The end of the sentence "An answer is correct if". */
export const SCORERS: Record<Dataset["scorer"], string> = {
  exact: "it is the same text",
  contains: "it contains the expected text",
  json_field: "one field of its JSON is the same",
  judge: "a model finds that it means the same",
};

const EXAMPLE = `{"variables": {"message": "The food never came"}, "expected": "approve"}
{"variables": {"message": "I changed my mind"}, "expected": "reject"}`;

/** Runs first, because datasets are made once and used often. */
export function EvalsPage() {
  const canEdit = useCanEdit();
  const [open, setOpen] = useState<"run" | "dataset" | null>(null);
  const runs = useQuery({
    queryKey: ["eval-runs"],
    queryFn: () => api<EvalRun[]>("/api/eval-runs"),
    refetchInterval: ({ state }) => (state.data?.some((run) => !run.finished_at) ? 1000 : false),
  });
  const datasets = useQuery({
    queryKey: ["datasets"],
    queryFn: () => api<Dataset[]>("/api/datasets"),
  });
  if (!runs.data) return <Pending error={runs.error} retry={runs.refetch} />;
  if (!datasets.data) return <Pending error={datasets.error} retry={datasets.refetch} />;
  return (
    <>
      <PageHeader title="Evals">
        {canEdit && (
          <div className="flex gap-3">
            <Button onClick={() => setOpen("dataset")}>New dataset</Button>
            <Button primary disabled={!datasets.data.length} onClick={() => setOpen("run")}>
              New run
            </Button>
          </div>
        )}
      </PageHeader>
      <section className="mb-10">
        <h2 className="mb-1">Runs</h2>
        {runs.data.length === 0 ? (
          <Empty>
            A run asks every question of a dataset with several versions of a prompt on several
            models.{" "}
            {datasets.data.length === 0 && "It needs a dataset first."}
          </Empty>
        ) : (
          <Runs runs={runs.data} />
        )}
      </section>
      <section>
        <h2 className="mb-1">Datasets</h2>
        {datasets.data.length === 0 ? (
          <Empty>There are no datasets yet. A dataset holds questions and expected answers.</Empty>
        ) : (
          <Datasets datasets={datasets.data} />
        )}
      </section>
      {open === "dataset" && <DatasetDialog onClose={() => setOpen(null)} />}
      {open === "run" && <RunDialog datasets={datasets.data} onClose={() => setOpen(null)} />}
    </>
  );
}

/** One row for each run. */
function Runs({ runs }: { runs: EvalRun[] }) {
  return (
    <table className="w-full">
      <thead>
        <tr>
          <th>Prompt</th>
          <th>Versions</th>
          <th className="max-md:hidden">Models</th>
          <th className="max-md:hidden">Dataset</th>
          <th className="number">Answers</th>
          <th className="number max-sm:hidden">Started</th>
        </tr>
      </thead>
      <tbody>
        {runs.map((run) => (
          <tr key={run.id} className="relative hover:bg-wash">
            <td>
              <Link to={`/evals/${run.id}`} className="font-medium after:absolute after:inset-0">
                {run.prompt}
              </Link>
            </td>
            <td>{run.versions.join(", ")}</td>
            <td className="max-md:hidden">{run.models.join(", ")}</td>
            <td className="max-md:hidden">{run.dataset}</td>
            <td className="number">
              {run.finished_at ? count(run.total) : `${count(run.done)} of ${count(run.total)}`}
            </td>
            <td className="number max-sm:hidden">{moment(run.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** One row for each dataset. */
function Datasets({ datasets }: { datasets: Dataset[] }) {
  return (
    <table className="w-full">
      <thead>
        <tr>
          <th>Dataset</th>
          <th className="number">Questions</th>
          <th>An answer is correct if</th>
          <th className="max-sm:hidden">Variables</th>
        </tr>
      </thead>
      <tbody>
        {datasets.map((dataset) => (
          <tr key={dataset.id}>
            <td className="font-medium">{dataset.name}</td>
            <td className="number">{count(dataset.items.length)}</td>
            <td>
              {SCORERS[dataset.scorer]}
              {dataset.json_field && `: ${dataset.json_field}`}
            </td>
            <td className="max-sm:hidden">{Object.keys(dataset.items[0]?.variables ?? {}).join(", ")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Read one question from each line, or say which line is wrong. */
function parseItems(text: string): DatasetInput["items"] {
  const lines = text.split("\n").map((line, index) => ({ line: line.trim(), number: index + 1 }));
  return lines
    .filter(({ line }) => line)
    .map(({ line, number }) => {
      let item: unknown;
      try {
        item = JSON.parse(line);
      } catch {
        throw new Error(`Line ${number} is not valid JSON.`);
      }
      const { variables, expected } = (item ?? {}) as Partial<DatasetInput["items"][number]>;
      if (typeof variables !== "object" || typeof expected !== "string") {
        throw new Error(`Line ${number} needs "variables" with values and "expected" with a text.`);
      }
      return { variables, expected };
    });
}

/** A new dataset, pasted as one JSON object on each line. */
function DatasetDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const [name, setName] = useState("");
  const [scorer, setScorer] = useState<Dataset["scorer"]>("exact");
  const [field, setField] = useState("");
  const [items, setItems] = useState("");
  const save = useMutation({
    mutationFn: async () => {
      const input: DatasetInput = {
        name,
        scorer,
        json_field: scorer === "json_field" ? field : null,
        items: parseItems(items),
      };
      return api<Dataset>("/api/datasets", "POST", input);
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["datasets"] });
      onClose();
    },
  });
  const about = save.error instanceof ApiError ? save.error.field : null;
  return (
    <Dialog wide title="New dataset" onClose={onClose}>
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
          value={name}
          error={about === "name" ? save.error?.message : null}
          onChange={(event) => setName(event.target.value)}
        />
        <Select
          label="An answer is correct if"
          value={scorer}
          onChange={(event) => setScorer(event.target.value as Dataset["scorer"])}
        >
          {Object.entries(SCORERS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </Select>
        {scorer === "json_field" && (
          <Field
            label="Name of the field"
            required
            value={field}
            onChange={(event) => setField(event.target.value)}
          />
        )}
        <Area
          label="Questions"
          hint="One JSON object on each line. A dataset cannot be changed later, so that old runs stay comparable."
          rows={9}
          required
          placeholder={EXAMPLE}
          value={items}
          onChange={(event) => setItems(event.target.value)}
        />
        {save.error && about !== "name" && (
          <p role="alert" className="text-failed">
            {save.error.message}
          </p>
        )}
        <div className="flex gap-3">
          <Button primary type="submit" disabled={save.isPending}>
            Create dataset
          </Button>
          <Button onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </Dialog>
  );
}

/** The value in the list if it is missing there, and the list without it if it is not. */
function toggle<T>(list: T[], value: T): T[] {
  return list.includes(value) ? list.filter((known) => known !== value) : [...list, value];
}

/** Choose what to compare. It starts with the two newest versions. */
function RunDialog({ datasets, onClose }: { datasets: Dataset[]; onClose: () => void }) {
  const navigate = useNavigate();
  const prompts = useQuery({ queryKey: ["prompts"], queryFn: () => api<Prompt[]>("/api/prompts") });
  const models = useQuery({ queryKey: ["breakers"], queryFn: () => api<Breaker[]>("/api/breakers") });
  const [name, setName] = useState<string | null>(null);
  const [chosen, setChosen] = useState<number[] | null>(null);
  const [on, setOn] = useState<string[]>([]);
  const [datasetId, setDatasetId] = useState(datasets[0]?.id ?? "");
  const start = useMutation({
    mutationFn: (input: RunInput) => api<EvalRun>("/api/eval-runs", "POST", input),
    onSuccess: (run) => navigate(`/evals/${run.id}`),
  });
  const failed = prompts.error ?? models.error;
  if (!prompts.data || !models.data) {
    return (
      <Dialog title="New run" onClose={onClose}>
        <Pending error={failed} retry={() => Promise.all([prompts.refetch(), models.refetch()])} />
      </Dialog>
    );
  }
  const prompt = prompts.data.find((known) => known.name === name) ?? prompts.data[0];
  if (!prompt) {
    return (
      <Dialog title="New run" onClose={onClose}>
        <Empty>Create a prompt first. A run compares versions of it.</Empty>
      </Dialog>
    );
  }
  const numbers = prompt.versions.map((version) => version.version);
  const versions = chosen ?? numbers.slice(-2);
  const questions = datasets.find((dataset) => dataset.id === datasetId)?.items.length ?? 0;
  const requests = questions * versions.length * on.length;
  return (
    <Dialog title="New run" onClose={onClose}>
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          start.mutate({ prompt: prompt.name, versions, models: on, dataset_id: datasetId });
        }}
      >
        <Select
          label="Prompt"
          value={prompt.name}
          onChange={(event) => {
            setName(event.target.value);
            setChosen(null);
          }}
        >
          {prompts.data.map((known) => (
            <option key={known.id}>{known.name}</option>
          ))}
        </Select>
        <fieldset>
          <legend className="mb-1 font-medium">Versions, up to 4</legend>
          <div className="flex flex-wrap gap-x-5 gap-y-1">
            {numbers.map((number) => (
              <Checkbox
                key={number}
                label={`Version ${number}`}
                checked={versions.includes(number)}
                onChange={() => setChosen(toggle(versions, number))}
              />
            ))}
          </div>
        </fieldset>
        <fieldset>
          <legend className="mb-1 font-medium">Models, up to 4</legend>
          <div className="grid gap-y-1">
            {models.data.map(({ model }) => (
              <Checkbox
                key={model}
                label={model}
                checked={on.includes(model)}
                onChange={() => setOn(toggle(on, model))}
              />
            ))}
          </div>
        </fieldset>
        <Select
          label="Dataset"
          value={datasetId}
          onChange={(event) => setDatasetId(event.target.value)}
        >
          {datasets.map((dataset) => (
            <option key={dataset.id} value={dataset.id}>
              {dataset.name}
            </option>
          ))}
        </Select>
        {start.error && (
          <p role="alert" className="text-failed">
            {start.error.message}
          </p>
        )}
        <div className="flex items-center gap-3">
          <Button
            primary
            type="submit"
            disabled={
              start.isPending || !requests || versions.length > 4 || on.length > 4
            }
          >
            Start run
          </Button>
          <Button onClick={onClose}>Cancel</Button>
          {requests > 0 && (
            <span className="text-sm text-muted">This sends {count(requests)} requests.</span>
          )}
        </div>
      </form>
    </Dialog>
  );
}
