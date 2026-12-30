"use client";
import { Access, type Identity } from "../components/access";
import metadata from "../package.json";
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  LayoutGrid,
  Activity,
  ClipboardCheck,
  FlaskConical,
  Database,
  ShieldCheck,
  Workflow,
  Users,
  Settings,
  Moon,
  Sun,
  Menu,
  X,
  RefreshCw,
  ChevronsUpDown,
  PanelLeft,
  Box,
  ListChecks,
  ScanSearch,
} from "lucide-react";
import { Context, Notice, request, type Nav } from "../components/data";
import type { Named } from "../components/model";
import { ComparisonView } from "../components/comparison";
import {
  Inspection,
  Traces,
  Scores,
  Agent,
  Reviews,
} from "../components/inspection";
import { FailureAnalysis } from "../components/analysis";
import { Releases } from "../components/releases";
import { Datasets, Guardrails, Preferences } from "../components/manage";

const links = [
  ["Overview", LayoutGrid],
  ["Traces", Activity],
  ["Evaluations", ClipboardCheck],
  ["Experiments", FlaskConical],
  ["Datasets", Database],
  ["Guardrails", ShieldCheck],
  ["Agent inspector", Workflow],
  ["Human review", Users],
  ["CI/CD", ListChecks],
  ["Failure analysis", ScanSearch],
  ["Settings", Settings],
] as const;
export default function Page() {
  const [client] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: false,
            staleTime: 15000,
            refetchOnWindowFocus: false,
          },
        },
      }),
  );
  return (
    <QueryClientProvider client={client}>
      <Suspense fallback={<p role="status">Opening workspace…</p>}>
        <Access>
          {(user, logout) => <Workspace user={user} logout={logout} />}
        </Access>
      </Suspense>
    </QueryClientProvider>
  );
}
function Workspace({ user, logout }: { user: Identity; logout: () => void }) {
  const { role } = user;
  const allowed = (name: string) =>
    role === "admin" ||
    (!["Guardrails", "Settings"].includes(name) &&
      (role === "editor" ||
        !["Datasets", "Human review", "Failure analysis"].includes(name)));
  const params = useSearchParams(),
    q = new URLSearchParams(params.toString());
  const target = q.get("page") || "Overview",
    page = allowed(target) ? target : "Overview",
    trace = q.get("trace");
  const [menu, setMenu] = useState(false),
    [dark, setDark] = useState(false);
  const cache = useQueryClient();
  const list = useQuery({
    queryKey: ["projects"],
    queryFn: () => request<Named[]>("projects"),
  });
  const project =
    list.data?.find((p) => p.id === q.get("project")) || list.data?.[0];
  useEffect(() => setDark(localStorage.getItem("theme") === "dark"), []);
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);
  useEffect(() => {
    if (!menu) return;
    document
      .querySelector<HTMLButtonElement>('[aria-label="Close menu"]')
      ?.focus();
    function close(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setMenu(false);
        requestAnimationFrame(() =>
          document
            .querySelector<HTMLButtonElement>('[aria-label="Open menu"]')
            ?.focus(),
        );
      }
    }
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [menu]);
  useEffect(() => {
    setMenu(false);
    document.querySelector("main")?.focus();
    window.scrollTo(0, 0);
  }, [page, trace, project?.id]);
  const go: Nav = (values, replace = false) => {
    const next = values.project
      ? new URLSearchParams()
      : new URLSearchParams(location.search);
    if (values.page && values.page !== page) {
      for (const k of [
        "trace",
        "replay",
        "status",
        "search",
        "filter",
        "case",
        "return",
      ])
        next.delete(k);
    }
    for (const [k, v] of Object.entries(values)) {
      if (v) next.set(k, v);
      else next.delete(k);
    }
    window.history[replace ? "replaceState" : "pushState"](
      null,
      "",
      "?" + next.toString(),
    );
    setMenu(false);
  };
  const contents = trace ? (
    <Inspection id={trace} />
  ) : page === "Traces" ? (
    <Traces />
  ) : page === "Evaluations" ? (
    <Scores />
  ) : page === "Datasets" ? (
    <Datasets />
  ) : page === "Guardrails" ? (
    <Guardrails />
  ) : page === "Failure analysis" ? (
    <FailureAnalysis />
  ) : page === "CI/CD" ? (
    <Releases />
  ) : page === "Settings" ? (
    <Preferences />
  ) : page === "Human review" ? (
    <Reviews />
  ) : page === "Agent inspector" ? (
    <Agent />
  ) : (
    <ComparisonView overview={page !== "Experiments"} />
  );
  return (
    <div className="shell">
      <a className="skip" href="#main">
        Skip to content
      </a>
      {menu && (
        <button
          className="scrim"
          aria-label="Dismiss menu"
          onClick={() => setMenu(false)}
        />
      )}
      <aside className={menu ? "open" : ""} id="navigation">
        <div className="brand">
          <svg width="31" height="34" viewBox="0 0 32 34" aria-hidden="true">
            <path fill="#6156ee" d="M16 0 30 6V16Q30 26 16 34 2 26 2 16V6Z" />
            <path fill="#4034c6" d="M16 0 30 6V16Q30 26 16 34Z" />
            <path fill="white" d="m16 6 10 17-10-5-10 5Z" />
          </svg>
          Aegis<span>AI</span>
          <button
            className="mobile icon"
            aria-label="Close menu"
            onClick={() => setMenu(false)}
          >
            <X />
          </button>
        </div>
        <div className="project">
          <Box />
          <div>
            <small>Project</small>
            <b>{project?.name || "Select project"}</b>
          </div>
          <ChevronsUpDown />
          <select
            aria-label="Project"
            value={project?.id || ""}
            onChange={(e) => go({ project: e.target.value })}
          >
            {list.data?.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </div>
        <nav aria-label="Dashboard">
          {links.map(
            ([name, Icon], i) =>
              allowed(name) && (
                <div key={name}>
                  {[0, 3, 7].includes(i) && (
                    <div className="navlabel">
                      {i === 0 ? "Monitor" : i === 3 ? "Develop" : "Workspace"}
                    </div>
                  )}
                  <button
                    aria-current={page === name ? "page" : undefined}
                    onClick={() => go({ page: name, trace: "" })}
                  >
                    <Icon />
                    {name}
                  </button>
                </div>
              ),
          )}
        </nav>
        <div className="local">
          <i />
          <span title={user.username} className="truncate">
            {user.username}
          </span>{" "}
          {role} <small>v{metadata.version}</small>
        </div>
      </aside>
      <section className="work" inert={menu}>
        <header>
          <button
            className="mobile icon"
            aria-controls="navigation"
            aria-expanded={menu}
            aria-label="Open menu"
            onClick={() => setMenu(true)}
          >
            <Menu />
          </button>
          <PanelLeft className="desktop" />
          <span className="desktop">Workspace</span>
          <span className="desktop slash">/</span>
          <strong>{page}</strong>
          <div className="grow" />
          <button onClick={logout}>Sign out</button>
          <button
            className="icon"
            aria-label="Refresh data"
            onClick={() => cache.invalidateQueries()}
          >
            <RefreshCw />
          </button>
          <button
            className="icon"
            aria-label={dark ? "Light theme" : "Dark theme"}
            onClick={() => {
              localStorage.setItem("theme", dark ? "light" : "dark");
              setDark(!dark);
            }}
          >
            {dark ? <Sun /> : <Moon />}
          </button>
        </header>
        <main id="main" tabIndex={-1}>
          {project ? (
            <Context.Provider key={project.id} value={{ project, q, go, role }}>
              {contents}
            </Context.Provider>
          ) : (
            <Notice
              query={list}
              empty="No configured projects. Run the dashboard setup in the README."
            />
          )}
        </main>
      </section>
    </div>
  );
}
