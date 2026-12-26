/** One team: its settings, its keys and what it has used. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { type NewKey, type Team, api } from "../api";
import { count, day, inrText } from "../format";
import { TeamForm } from "../team-form";
import { Button, Dialog, Empty, Field, PageHeader, Pending } from "../ui";
import { useCanEdit } from "../user";
import { BudgetBar } from "./teams";

type Key = Team["keys"][number];

/** Settings on one side, use and keys on the other. */
export function TeamPage() {
  const { id } = useParams();
  const canEdit = useCanEdit();
  const team = useQuery({ queryKey: ["team", id], queryFn: () => api<Team>(`/api/teams/${id}`) });
  if (!team.data) return <Pending error={team.error} retry={team.refetch} />;
  return (
    <>
      <Link to="/teams" className="text-sm underline">
        All teams
      </Link>
      <PageHeader title={team.data.name}>
        <Link to={`/traces?team_id=${team.data.id}`} className="underline">
          Show its traces
        </Link>
      </PageHeader>
      <div className="grid gap-x-12 gap-y-10 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
        <section>
          <h2 className="mb-3">Settings</h2>
          {!canEdit && <p className="mb-3 text-muted">Only an admin can change these.</p>}
          <TeamForm key={team.data.id} team={team.data} readOnly={!canEdit} onSaved={() => {}} />
        </section>
        <div className="space-y-10">
          <Use team={team.data} />
          <Keys team={team.data} canEdit={canEdit} />
        </div>
      </div>
    </>
  );
}

/** What the team has used this month. */
function Use({ team }: { team: Team }) {
  const budget = team.monthly_budget_inr;
  return (
    <section className="max-w-xl">
      <h2 className="mb-1">This month</h2>
      <p className="mb-2">
        {inrText(team.used.spent_inr)}
        {budget === null ? " spent" : ` spent of ${inrText(budget)}`}, {count(team.used.total_tokens)}
        {team.monthly_token_budget === null
          ? " tokens used"
          : ` tokens used of ${count(team.monthly_token_budget)}`}
      </p>
      <BudgetBar team={team} />
    </section>
  );
}

/** The keys, with a dialog for each change. */
function Keys({ team, canEdit }: { team: Team; canEdit: boolean }) {
  const [creating, setCreating] = useState(false);
  const [changing, setChanging] = useState<Key | null>(null);
  const [revoking, setRevoking] = useState<Key | null>(null);
  const keys = team.keys.toSorted((a, b) => Number(!!a.revoked_at) - Number(!!b.revoked_at));
  return (
    <section>
      <div className="mb-1 flex items-center justify-between">
        <h2>API keys</h2>
        {canEdit && <Button onClick={() => setCreating(true)}>New key</Button>}
      </div>
      {keys.length === 0 ? (
        <Empty>This team has no key yet, so it cannot send requests.</Empty>
      ) : (
        <table className="w-full">
          <thead>
            <tr>
              <th>Key</th>
              <th className="number">Per minute</th>
              <th className="max-sm:hidden">Created</th>
              <th>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {keys.map((key) => (
              <tr key={key.id} className={key.revoked_at ? "text-muted" : ""}>
                <td>{key.prefix}…</td>
                <td className="number">{count(key.rpm)}</td>
                <td className="max-sm:hidden">{day(key.created_at)}</td>
                <td className="text-right whitespace-nowrap">
                  {key.revoked_at
                    ? `Revoked on ${day(key.revoked_at)}`
                    : canEdit && (
                        <span className="space-x-4">
                          <button
                            type="button"
                            className="underline"
                            onClick={() => setChanging(key)}
                          >
                            Change limit
                          </button>
                          <button
                            type="button"
                            className="text-failed underline"
                            onClick={() => setRevoking(key)}
                          >
                            Revoke
                          </button>
                        </span>
                      )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {creating && <NewKeyDialog team={team} onClose={() => setCreating(false)} />}
      {changing && (
        <LimitDialog team={team} apiKey={changing} onClose={() => setChanging(null)} />
      )}
      {revoking && (
        <RevokeDialog team={team} apiKey={revoking} onClose={() => setRevoking(null)} />
      )}
    </section>
  );
}

/** Send a change of a key, then show the team as it is now. */
function useKeyChange<T>(team: Team, change: () => Promise<T>, onDone?: () => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: change,
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["team", team.id] });
      onDone?.();
    },
  });
}

/** Ask for the limit, then show the key once. */
function NewKeyDialog({ team, onClose }: { team: Team; onClose: () => void }) {
  const [rpm, setRpm] = useState("60");
  const [copied, setCopied] = useState(false);
  const create = useKeyChange(team, () =>
    api<NewKey>(`/api/teams/${team.id}/keys`, "POST", { rpm: Number(rpm) }),
  );
  const key = create.data?.api_key;
  if (key) {
    return (
      <Dialog title="Copy the key now" onClose={onClose}>
        <p className="mb-3">Only its hash is stored, so it cannot be shown again.</p>
        <p className="mb-4 rounded-md border border-line bg-wash p-3 break-all select-all">{key}</p>
        <div className="flex gap-3">
          {/* Browsers have no clipboard for pages without HTTPS. */}
          {isSecureContext && (
            <Button
              primary
              onClick={async () => {
                await navigator.clipboard.writeText(key);
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy key"}
            </Button>
          )}
          <Button onClick={onClose}>Close</Button>
        </div>
      </Dialog>
    );
  }
  return (
    <Dialog title={`New key for ${team.name}`} onClose={onClose}>
      <LimitForm
        rpm={rpm}
        setRpm={setRpm}
        change={create}
        action="Create key"
        onCancel={onClose}
      />
    </Dialog>
  );
}

/** Change how many requests a key may send. */
function LimitDialog(props: { team: Team; apiKey: Key; onClose: () => void }) {
  const [rpm, setRpm] = useState(`${props.apiKey.rpm}`);
  const path = `/api/teams/${props.team.id}/keys/${props.apiKey.id}`;
  const change = useKeyChange(
    props.team,
    () => api<Team>(path, "PUT", { rpm: Number(rpm) }),
    props.onClose,
  );
  return (
    <Dialog title={`Limit of ${props.apiKey.prefix}…`} onClose={props.onClose}>
      <LimitForm
        rpm={rpm}
        setRpm={setRpm}
        change={change}
        action="Change limit"
        onCancel={props.onClose}
      />
    </Dialog>
  );
}

/** The one field of both dialogs above. */
function LimitForm(props: {
  rpm: string;
  setRpm: (rpm: string) => void;
  change: { mutate: () => void; isPending: boolean; error: Error | null };
  action: string;
  onCancel: () => void;
}) {
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        props.change.mutate();
      }}
    >
      <Field
        label="Requests per minute"
        type="number"
        min={0}
        step={1}
        required
        value={props.rpm}
        error={props.change.error?.message}
        onChange={(event) => props.setRpm(event.target.value)}
      />
      <div className="flex gap-3">
        <Button primary type="submit" disabled={props.change.isPending}>
          {props.action}
        </Button>
        <Button onClick={props.onCancel}>Cancel</Button>
      </div>
    </form>
  );
}

/** Ask first, because this cannot be undone. */
function RevokeDialog(props: { team: Team; apiKey: Key; onClose: () => void }) {
  const path = `/api/teams/${props.team.id}/keys/${props.apiKey.id}`;
  const revoke = useKeyChange(props.team, () => api<Team>(path, "DELETE"), props.onClose);
  return (
    <Dialog title={`Revoke ${props.apiKey.prefix}…?`} onClose={props.onClose}>
      <p className="mb-4">
        Every app that uses this key gets a 401 error from now on. This cannot be undone.
      </p>
      {revoke.error && (
        <p role="alert" className="mb-4 text-failed">
          {revoke.error.message}
        </p>
      )}
      <div className="flex gap-3">
        <Button primary disabled={revoke.isPending} onClick={() => revoke.mutate()}>
          Revoke key
        </Button>
        <Button onClick={props.onClose}>Keep key</Button>
      </div>
    </Dialog>
  );
}
