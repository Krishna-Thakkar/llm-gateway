/** The list of teams, and the form for a new one. */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { type Team, api } from "../api";
import { count, day, inrText } from "../format";
import { TeamForm } from "../team-form";
import { Button, Dialog, Empty, PageHeader, Pending } from "../ui";
import { useCanEdit } from "../user";

/** Test teams have a list of their own, because automated tests create hundreds. */
export function TeamsPage() {
  const [params, setParams] = useSearchParams();
  const test = params.get("test") === "true";
  const [adding, setAdding] = useState(false);
  const canEdit = useCanEdit();
  const navigate = useNavigate();
  const teams = useQuery({
    queryKey: test ? ["teams", "test"] : ["teams"],
    queryFn: () => api<Team[]>(`/api/teams?test=${test}`),
  });
  return (
    <>
      <PageHeader title={test ? "Test teams" : "Teams"}>
        {canEdit && !test && (
          <Button primary onClick={() => setAdding(true)}>
            New team
          </Button>
        )}
      </PageHeader>
      {!teams.data ? (
        <Pending error={teams.error} retry={teams.refetch} />
      ) : teams.data.length === 0 ? (
        <Empty>
          {test ? "Automated tests have not created a team yet." : "There are no teams yet."}
        </Empty>
      ) : (
        <TeamTable teams={teams.data} />
      )}
      <button
        type="button"
        className="mt-6 text-sm underline"
        onClick={() => setParams(test ? {} : { test: "true" })}
      >
        {test ? "Back to all teams" : "Show the teams that automated tests have created"}
      </button>
      {adding && (
        <Dialog title="New team" onClose={() => setAdding(false)}>
          <TeamForm
            onSaved={(team) => navigate(`/teams/${team.id}`)}
            onCancel={() => setAdding(false)}
          />
        </Dialog>
      )}
    </>
  );
}

/** Teams with what they have used of their budget this month. */
function TeamTable({ teams }: { teams: Team[] }) {
  return (
    <table className="w-full">
      <thead>
        <tr>
          <th>Team</th>
          <th className="number max-sm:hidden">Active keys</th>
          <th className="number max-md:hidden">Tokens this month</th>
          <th className="number">Spent this month</th>
          <th className="number">Budget</th>
          <th className="w-1/5 max-lg:hidden" aria-hidden />
          <th className="number max-lg:hidden">Created</th>
        </tr>
      </thead>
      <tbody>
        {teams.map((team) => (
          <tr key={team.id} className="relative hover:bg-wash">
            <td>
              <Link to={`/teams/${team.id}`} className="font-medium after:absolute after:inset-0">
                {team.name}
              </Link>
            </td>
            <td className="number max-sm:hidden">
              {team.keys.filter((key) => !key.revoked_at).length}
            </td>
            <td className="number max-md:hidden">{count(team.used.total_tokens)}</td>
            <td className="number">{inrText(team.used.spent_inr)}</td>
            <td className="number">
              {team.monthly_budget_inr === null ? "No limit" : inrText(team.monthly_budget_inr)}
            </td>
            <td className="max-lg:hidden" aria-hidden>
              <BudgetBar team={team} />
            </td>
            <td className="number max-lg:hidden">{day(team.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** How much of the budget is used. */
export function BudgetBar({ team }: { team: Team }) {
  if (team.monthly_budget_inr === null) return null;
  const budget = Number(team.monthly_budget_inr);
  const share = budget ? Math.min(Number(team.used.spent_inr) / budget, 1) : 1;
  return (
    <div className="mt-1 h-3 bg-wash">
      <div
        className={`h-full rounded-r-sm ${share >= 1 ? "bg-failed" : "bg-coral"}`}
        style={{ width: `${share * 100}%` }}
      />
    </div>
  );
}
