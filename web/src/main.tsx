/** Starts the app: data loading, addresses and the login check around every page. */

import {
  QueryCache,
  QueryClient,
  QueryClientProvider,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, NavLink, Route, Routes } from "react-router";
import { ApiError, api, type User } from "./api";
import "./index.css";
import { EvalRunPage } from "./pages/eval-run";
import { EvalsPage } from "./pages/evals";
import { LoginPage } from "./pages/login";
import { OverviewPage } from "./pages/overview";
import { PlaygroundPage } from "./pages/playground";
import { PromptPage } from "./pages/prompt";
import { PromptsPage } from "./pages/prompts";
import { RefundsPage } from "./pages/refunds";
import { RoutePage } from "./pages/route";
import { RoutesPage } from "./pages/routes";
import { ShadowPage } from "./pages/shadow";
import { TeamPage } from "./pages/team";
import { TeamsPage } from "./pages/teams";
import { TracePage } from "./pages/trace";
import { TracesPage } from "./pages/traces";
import { Pending } from "./ui";
import { ME, UserContext } from "./user";

const queries = new QueryClient({
  queryCache: new QueryCache({
    onError: (error) => {
      // The session is over, so go back to the login page.
      if (error instanceof ApiError && error.status === 401) queries.setQueryData(ME, null);
    },
  }),
  defaultOptions: {
    queries: {
      // Asking again helps when the network fails, but not when the server has said no.
      retry: (failures, error) => failures < 2 && !(error instanceof ApiError && error.status > 0),
    },
  },
});

/** The user, or null if nobody is logged in. */
async function loadUser(): Promise<User | null> {
  try {
    return await api<User>("/api/me");
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null;
    throw error;
  }
}

const PAGES = [
  { path: "/", name: "Overview" },
  { path: "/traces", name: "Traces" },
  { path: "/teams", name: "Teams" },
  { path: "/routes", name: "Routes" },
  { path: "/shadow", name: "Shadow" },
  { path: "/prompts", name: "Prompts" },
  { path: "/evals", name: "Evals" },
  { path: "/playground", name: "Playground" },
  { path: "/refunds", name: "Refund agent" },
];

/** The menu, which is a column on a laptop and a row on a phone. */
function Menu({ user }: { user: User }) {
  const client = useQueryClient();
  const logout = useMutation({
    mutationFn: () => api("/api/logout", "POST"),
    onSuccess: () => {
      client.setQueryData(ME, null);
      // The next user must not see this data. ME stays, because the app is watching it.
      client.removeQueries({ predicate: ({ queryKey }) => queryKey[0] !== ME[0] });
    },
  });
  return (
    <div className="border-line max-md:border-b md:sticky md:top-0 md:flex md:h-dvh md:w-52 md:shrink-0 md:flex-col md:border-r">
      <div className="flex items-baseline justify-between px-4 pt-3 md:px-5 md:pt-6 md:pb-5">
        <span className="font-semibold">Tomato gateway</span>
        <button type="button" className="text-sm underline md:hidden" onClick={() => logout.mutate()}>
          Log out
        </button>
      </div>
      <nav className="flex gap-1 overflow-x-auto px-2 py-2 md:flex-col md:px-3 md:py-0">
        {PAGES.map(({ path, name }) => (
          <NavLink
            key={path}
            to={path}
            end={path === "/"}
            className={({ isActive }) =>
              `rounded-md px-2.5 py-1.5 whitespace-nowrap ${isActive ? "bg-coral-wash font-medium" : "hover:bg-wash"}`
            }
          >
            {name}
          </NavLink>
        ))}
      </nav>
      <div className="mt-auto px-5 pb-5 text-sm max-md:hidden">
        <p className="truncate" title={user.email}>
          {user.email}
        </p>
        <p className="mb-2 text-muted">{user.role === "admin" ? "Can edit" : "Can only read"}</p>
        <button type="button" className="underline" onClick={() => logout.mutate()}>
          Log out
        </button>
      </div>
    </div>
  );
}

/** The login page or the page at this address. */
function App() {
  const me = useQuery({ queryKey: ME, queryFn: loadUser, staleTime: Number.POSITIVE_INFINITY });
  if (me.data === undefined) {
    return (
      <div className="px-6">
        <Pending error={me.error} retry={me.refetch} />
      </div>
    );
  }
  if (me.data === null) return <LoginPage />;
  return (
    <UserContext value={me.data}>
      <div className="md:flex">
        <Menu user={me.data} />
        <main className="min-w-0 flex-1 px-4 py-6 md:px-8 lg:px-10">
          <Routes>
            <Route index element={<OverviewPage />} />
            <Route path="traces" element={<TracesPage />} />
            <Route path="traces/:id" element={<TracePage />} />
            <Route path="teams" element={<TeamsPage />} />
            <Route path="teams/:id" element={<TeamPage />} />
            <Route path="routes" element={<RoutesPage />} />
            <Route path="routes/:id" element={<RoutePage />} />
            <Route path="shadow" element={<ShadowPage />} />
            <Route path="prompts" element={<PromptsPage />} />
            <Route path="prompts/:name" element={<PromptPage />} />
            <Route path="evals" element={<EvalsPage />} />
            <Route path="evals/:id" element={<EvalRunPage />} />
            <Route path="playground" element={<PlaygroundPage />} />
            <Route path="refunds" element={<RefundsPage />} />
            <Route path="*" element={<p>There is no page at this address.</p>} />
          </Routes>
        </main>
      </div>
    </UserContext>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queries}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
