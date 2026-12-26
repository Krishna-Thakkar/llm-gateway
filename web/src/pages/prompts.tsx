/** The list of prompts, and the form for a new one. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { type Prompt, api } from "../api";
import { day } from "../format";
import { PromptForm } from "../prompt-form";
import { Button, Dialog, Empty, PageHeader, Pending } from "../ui";
import { useCanEdit } from "../user";

/** Prompts with the version that callers get. */
export function PromptsPage() {
  const canEdit = useCanEdit();
  const navigate = useNavigate();
  const [adding, setAdding] = useState(false);
  const prompts = useQuery({ queryKey: ["prompts"], queryFn: () => api<Prompt[]>("/api/prompts") });
  return (
    <>
      <PageHeader title="Prompts">
        {canEdit && (
          <Button primary onClick={() => setAdding(true)}>
            New prompt
          </Button>
        )}
      </PageHeader>
      {!prompts.data ? (
        <Pending error={prompts.error} retry={prompts.refetch} />
      ) : prompts.data.length === 0 ? (
        <Empty>
          There are no prompts yet. A prompt in the registry can be changed without a new release of
          the app that uses it.
        </Empty>
      ) : (
        <table className="w-full">
          <thead>
            <tr>
              <th>Prompt</th>
              <th>In production</th>
              <th className="number max-sm:hidden">Versions</th>
              <th className="max-md:hidden">Variables</th>
              <th className="number max-md:hidden">Last version saved</th>
            </tr>
          </thead>
          <tbody>
            {prompts.data.map((prompt) => {
              const newest = prompt.versions.at(-1)!;
              const live = prompt.versions.find((v) => v.version === prompt.production_version);
              return (
                <tr key={prompt.id} className="relative hover:bg-wash">
                  <td>
                    <Link
                      to={`/prompts/${prompt.name}`}
                      className="font-medium after:absolute after:inset-0"
                    >
                      {prompt.name}
                    </Link>
                  </td>
                  <td>{live ? `Version ${live.version}` : "None yet"}</td>
                  <td className="number max-sm:hidden">{prompt.versions.length}</td>
                  <td className="max-md:hidden">{(live ?? newest).variables.join(", ")}</td>
                  <td className="number max-md:hidden">{day(newest.created_at)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
      {adding && (
        <Dialog wide title="New prompt" onClose={() => setAdding(false)}>
          <PromptForm
            onSaved={(prompt) => navigate(`/prompts/${prompt.name}`)}
            onCancel={() => setAdding(false)}
          />
        </Dialog>
      )}
    </>
  );
}
