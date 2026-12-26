/** One prompt: its versions, what changed between them, and which one is in production. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { type Prompt, type PromptMessage, type PromptVersion, api } from "../api";
import { diffWords } from "../diff";
import { fullMoment } from "../format";
import { PromptForm } from "../prompt-form";
import { Button, PageHeader, Pending, Select } from "../ui";
import { useCanEdit } from "../user";

/** The versions on one side, and the text of one of them on the other. */
export function PromptPage() {
  const { name } = useParams();
  const canEdit = useCanEdit();
  const [params, setParams] = useSearchParams();
  const [writing, setWriting] = useState(false);
  const query = useQuery({
    queryKey: ["prompt", name],
    queryFn: () => api<Prompt>(`/api/prompts/${name}`),
  });
  const prompt = query.data;
  if (!prompt) return <Pending error={query.error} retry={query.refetch} />;
  const find = (number: string | null) =>
    prompt.versions.find((version) => `${version.version}` === number);
  const shown =
    find(params.get("version")) ?? find(`${prompt.production_version}`) ?? prompt.versions.at(-1)!;
  const other = find(params.get("compare"));
  const show = (version: number, compare?: number) => {
    setWriting(false);
    setParams({ version: `${version}`, ...(compare && { compare: `${compare}` }) });
  };
  return (
    <>
      <Link to="/prompts" className="text-sm underline">
        All prompts
      </Link>
      <PageHeader title={prompt.name}>
        {canEdit && !writing && <Button onClick={() => setWriting(true)}>New version</Button>}
      </PageHeader>
      <div className="grid gap-x-12 gap-y-8 lg:grid-cols-[14rem_minmax(0,1fr)]">
        <Versions prompt={prompt} shown={shown} onShow={show} />
        {writing ? (
          <section className="max-w-3xl">
            <h2 className="mb-3">New version, starting from version {shown.version}</h2>
            <PromptForm
              prompt={prompt}
              start={shown.messages}
              onSaved={(saved) => show(saved.versions.length, shown.version)}
              onCancel={() => setWriting(false)}
            />
          </section>
        ) : (
          <section className="min-w-0 max-w-3xl">
            <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
              <div>
                <h2>Version {shown.version}</h2>
                <p className="text-sm text-muted">
                  Saved by {shown.created_by} on {fullMoment(shown.created_at)}
                </p>
              </div>
              <Promote prompt={prompt} version={shown.version} canEdit={canEdit} />
            </div>
            {prompt.versions.length > 1 && (
              <div className="mb-5 w-56">
                <Select
                  label="Show what changed since"
                  value={other?.version ?? ""}
                  onChange={(event) => show(shown.version, Number(event.target.value) || undefined)}
                >
                  <option value="">Nothing, only the text</option>
                  {prompt.versions
                    .filter((version) => version.version !== shown.version)
                    .map((version) => (
                      <option key={version.version} value={version.version}>
                        Version {version.version}
                      </option>
                    ))}
                </Select>
              </div>
            )}
            <Messages messages={shown.messages} before={other?.messages} />
            <Example prompt={prompt} version={shown} />
          </section>
        )}
      </div>
    </>
  );
}

/** Every version, newest first. */
function Versions(props: {
  prompt: Prompt;
  shown: PromptVersion;
  onShow: (version: number) => void;
}) {
  return (
    <nav aria-label="Versions" className="flex gap-1 overflow-x-auto lg:flex-col">
      {props.prompt.versions.toReversed().map(({ version, created_at }) => (
        <button
          key={version}
          type="button"
          aria-current={version === props.shown.version}
          className="rounded-md px-2.5 py-1.5 text-left whitespace-nowrap hover:bg-wash aria-current:bg-coral-wash"
          onClick={() => props.onShow(version)}
        >
          <span className="font-medium">Version {version}</span>
          <span className="block text-sm text-muted">
            {version === props.prompt.production_version ? "In production" : fullMoment(created_at)}
          </span>
        </button>
      ))}
    </nav>
  );
}

/** Moves the production label. This is also how to go back to an older version. */
export function Promote(props: {
  prompt: Pick<Prompt, "name" | "production_version">;
  version: number;
  canEdit: boolean;
}) {
  const { prompt, version } = props;
  const client = useQueryClient();
  const promote = useMutation({
    mutationFn: () => api<Prompt>(`/api/prompts/${prompt.name}/promote`, "POST", { version }),
    onSuccess: (saved) => {
      client.setQueryData(["prompt", saved.name], saved);
      client.invalidateQueries({ queryKey: ["prompts"] });
      client.invalidateQueries({ queryKey: ["eval-run"] });
    },
  });
  if (version === prompt.production_version) {
    return (
      <p role="status">
        {promote.isSuccess ? `Callers get version ${version} now.` : "In production"}
      </p>
    );
  }
  if (!props.canEdit) return null;
  const back = version < (prompt.production_version ?? 0);
  return (
    <div className="text-right">
      <Button primary disabled={promote.isPending} onClick={() => promote.mutate()}>
        {back ? `Roll back to version ${version}` : `Promote version ${version}`}
      </Button>
      {promote.error && (
        <p role="alert" className="mt-1 text-sm text-failed">
          {promote.error.message}
        </p>
      )}
    </div>
  );
}

/** The text, or the changes since another version. */
function Messages(props: { messages: PromptMessage[]; before?: PromptMessage[] }) {
  const { messages, before } = props;
  const length = Math.max(messages.length, before?.length ?? 0);
  return (
    <div className="space-y-5">
      {Array.from({ length }, (_, index) => {
        const now = messages[index];
        const old = before?.[index];
        return (
          <div key={index}>
            <h3 className="mb-1 text-sm font-medium text-muted capitalize">
              {(now ?? old)!.role}
              {now && old && now.role !== old.role && `, was ${old.role}`}
            </h3>
            <div className="rounded-md border border-line p-3 break-words whitespace-pre-wrap">
              {before ? (
                <Changes before={old?.content ?? ""} after={now?.content ?? ""} />
              ) : (
                <Template text={now!.content} />
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** Text with its variables marked. */
function Template({ text }: { text: string }): ReactNode {
  return text
    .split(/(\{\{\s*[A-Za-z_]\w*\s*\}\})/)
    .map((part, index) =>
      index % 2 ? (
        <span key={index} className="rounded-sm bg-coral-wash px-0.5 font-medium">
          {part}
        </span>
      ) : (
        part
      ),
    );
}

/** New words are underlined and old ones struck through, so colour is not needed to tell them. */
function Changes({ before, after }: { before: string; after: string }): ReactNode {
  return diffWords(before, after).map(({ kind, text }, index) => {
    if (kind === "added") {
      return (
        <ins key={index} className="bg-coral-wash decoration-coral-deep underline-offset-2">
          {text}
        </ins>
      );
    }
    if (kind === "removed") {
      return (
        <del key={index} className="text-muted">
          {text}
        </del>
      );
    }
    return text;
  });
}

/** What an app has to send. */
function Example({ prompt, version }: { prompt: Prompt; version: PromptVersion }) {
  const variables = Object.fromEntries(version.variables.map((name) => [name, "..."]));
  const live = version.version === prompt.production_version;
  const use = { name: prompt.name, version: live ? "production" : version.version, variables };
  return (
    <section className="mt-8">
      <h2 className="mb-1">How to use it</h2>
      <p className="mb-2 text-muted">
        Send this to the chat endpoint. Messages of your own come after the prompt.
      </p>
      <pre className="overflow-x-auto rounded-md border border-line bg-wash p-3 text-sm">
        {JSON.stringify({ model: "auto", prompt: use }, null, 2)}
      </pre>
    </section>
  );
}
