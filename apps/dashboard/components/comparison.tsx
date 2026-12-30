"use client";
import { Recommendation } from "./analysis";
import { RunCheck } from "./releases";
import { useState } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  ArrowDownRight,
  ChevronRight,
  Download,
  Search,
  GitCompareArrows,
  TriangleAlert,
  CheckCircle2,
  Database,
  FlaskConical,
  GitBranch,
  Target,
  Layers,
  Play,
  CircleMinus,
} from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import {
  compatible,
  groups,
  human,
  outcome,
  pct,
  visible,
  type Comparison,
  type Named,
  type Run,
  type Version,
  type Pair,
} from "./model";
import { Notice, useAction, useData, useList, useWorkspace } from "./data";

export function ComparisonView({ overview }: { overview: boolean }) {
  const { q, go, project, role } = useWorkspace();
  const experiments = useList<Named>("experiments"),
    datasets = useList<Named>("datasets");
  const exp =
    experiments.data?.find((x) => x.id === q.get("exp")) ||
    experiments.data?.[0];
  const runs = useList<Run>("experiments/" + exp?.id + "/runs", !!exp);
  const finished = (runs.data || [])
    .filter((x) => ["complete", "incomplete"].includes(x.status))
    .sort((a, b) => b.created_at.localeCompare(a.created_at));
  const base = q.has("base")
    ? finished.find((x) => x.id === q.get("base"))
    : finished.findLast((x) => x.manifest.model === "fixture-v1") ||
      finished[0];
  const candidates = base ? finished.filter((x) => compatible(base, x)) : [];
  const test = q.has("test")
    ? candidates.find((x) => x.id === q.get("test"))
    : candidates[0];
  const path = "compare?baseline=" + base?.id + "&candidate=" + test?.id;
  const comparison = useData<Comparison>(path, !!base && !!test);
  const report = comparison.data;
  const dataName = datasets.data?.find(
    (d) => d.id === base?.manifest.dataset_id,
  )?.name;
  const [newRun, setNewRun] = useState(false);
  return (
    <>
      <div className="title">
        <div>
          <h1>{overview ? "Release overview" : "Experiments"}</h1>
          <p>
            {overview
              ? "Review changes between your baseline and candidate."
              : "Compare saved runs on the same dataset snapshot."}
          </p>
        </div>
        {overview ? (
          <button
            className="primary"
            onClick={() => go({ page: "Experiments" })}
          >
            <GitCompareArrows />
            Compare runs
          </button>
        ) : (
          role !== "viewer" && (
            <button className="primary" onClick={() => setNewRun(!newRun)}>
              <Play />
              {newRun ? "Close setup" : "New run"}
            </button>
          )
        )}
      </div>
      {role !== "viewer" && !overview && newRun && (
        <Launch datasets={datasets.data || []} experiment={exp} />
      )}
      {[experiments, datasets, runs, comparison].map((query, i) => (
        <Notice query={{ ...query, isPending: query.isLoading }} key={i} />
      ))}
      {!experiments.isLoading && !experiments.error && !exp && (
        <div className="card empty">
          <FlaskConical />
          <h2>No experiments yet</h2>
          <p>Freeze a dataset and run both fixtures to compare them.</p>
          <button onClick={() => go({ page: "Datasets" })}>
            Open datasets
          </button>
        </div>
      )}
      {exp && (
        <>
          <section className="selectors card">
            <label>
              <span>
                <FlaskConical />
                Experiment
              </span>
              <select
                value={exp.id}
                onChange={(e) =>
                  go({ exp: e.target.value, base: "", test: "" })
                }
              >
                {experiments.data?.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name}
                    {experiments.data?.some(
                      (other) => other.id !== x.id && other.name === x.name,
                    )
                      ? " · " + x.id.slice(0, 6)
                      : ""}
                  </option>
                ))}
              </select>
            </label>
            {(["base", "test"] as const).map((k, i) => (
              <label key={k}>
                <span>
                  <i className={i ? "purple" : "teal"} />
                  {i ? "Candidate" : "Baseline"}
                </span>
                <select
                  disabled={!finished.length}
                  value={(i ? test : base)?.id || ""}
                  onChange={(e) =>
                    go({ [k]: e.target.value, ...(i ? {} : { test: "" }) })
                  }
                >
                  <option value="" disabled>
                    Choose run
                  </option>
                  {finished.map((x) => (
                    <option
                      key={x.id}
                      disabled={i === 1 && !candidates.includes(x)}
                      value={x.id}
                    >
                      {x.manifest.model} · {x.id.slice(0, 6)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <div>
              <span>
                <Database />
                Dataset
              </span>
              <strong>
                {dataName || "No dataset"}{" "}
                {base && <em>v{base.manifest.dataset_version}</em>}
              </strong>
            </div>
          </section>
          {!overview &&
            runs.data
              ?.filter((r) => !["complete", "incomplete"].includes(r.status))
              .map((r) => <Job key={r.id} id={r.id} />)}
          {!runs.isLoading && !runs.error && !test && (
            <div className="notice">
              Choose two finished runs with matching inputs.
            </div>
          )}
        </>
      )}
      {report && (
        <>
          <Summary report={report} overview={overview} />
          {role !== "viewer" && !overview && <RunCheck report={report} />}
          {role !== "viewer" && !overview && (
            <Recommendation key={path} report={report} />
          )}
          <CaseTable
            report={report}
            csv={"/local/" + project.id + "/" + path + "&format=csv"}
          />
        </>
      )}
    </>
  );
}
function Summary({
  report: r,
  overview,
}: {
  report: Comparison;
  overview: boolean;
}) {
  const { go } = useWorkspace();
  const group = groups(r.pairs)[0],
    ok = outcome(r) === "No regressions";
  const a = r.baseline.summary,
    b = r.candidate.summary,
    n = r.pairs.length;
  return (
    <>
      <div className="stats">
        {[
          [
            "Baseline accuracy",
            pct(a.accuracy),
            a.passes + " of " + a.valid + " passed",
            Target,
          ],
          [
            "Candidate accuracy",
            pct(b.accuracy),
            b.passes + " of " + b.valid + " passed",
            GitBranch,
          ],
          [
            "Paired coverage",
            pct(r.paired_count / n),
            r.paired_count + " of " + n + " cases",
            Layers,
          ],
          [
            "Regressions",
            String(r.regressions.length),
            pct(r.regressions.length / n) + " of " + n + " cases",
            TriangleAlert,
          ],
        ].map(([name, value, sub, Icon], i) => (
          <article className={"card stat s" + i} key={String(name)}>
            <div>
              {String(name)}
              <Icon />
            </div>
            <b>{String(value)}</b>
            <small>{String(sub)}</small>
          </article>
        ))}
      </div>
      {overview && (
        <div className="chartGrid">
          <section className="card pad">
            <h2>Accuracy by run</h2>
            <p>Exact decision match · {n} cases</p>
            {[a, b].map((s, i) => (
              <div className="bar" key={i}>
                <div>
                  <span>{i ? "Candidate" : "Baseline"}</span>
                  <strong>{pct(s.accuracy)}</strong>
                </div>
                <div className="track">
                  <div
                    className={i ? "purple" : "teal"}
                    style={{ width: pct(s.accuracy || 0) }}
                  />
                </div>
              </div>
            ))}
            <div className="ticks">
              <span>0%</span>
              <span>25%</span>
              <span>50%</span>
              <span>75%</span>
              <span>100%</span>
            </div>
          </section>
          <section className={"card pad verdict " + (ok ? "good" : "bad")}>
            <div className="flex items-center gap-2">
              <span className="eyebrow">Run comparison</span>
              <span className={"tag " + (ok ? "pass" : "fail")}>
                {ok ? <CheckCircle2 /> : <TriangleAlert />}
                {ok ? "All cases passed" : "Review"}
              </span>
            </div>
            <h2>{outcome(r)}</h2>
            <p>
              {group
                ? group[1].length === 1
                  ? "For " +
                    group[1][0].case_id +
                    ", the candidate returned “" +
                    human(group[1][0].candidate.observed) +
                    "” instead of “" +
                    human(group[0]) +
                    "”."
                  : group[1].length +
                    " cases changed from pass to fail for “" +
                    human(group[0]) +
                    "”."
                : ok
                  ? "Run a release check to assess the configured thresholds."
                  : !r.complete
                    ? r.exclusions.length + " cases lack comparable evidence."
                    : "The candidate still fails " +
                      (b.valid - b.passes) +
                      " of " +
                      n +
                      " cases. Review the unchanged failures."}
            </p>
            {group && (
              <button
                className="link"
                onClick={() =>
                  go({
                    base: r.baseline.id,
                    test: r.candidate.id,
                    trace: group[1][0].candidate.trace_id,
                    case: group[1][0].case_id,
                  })
                }
              >
                Inspect {group[1][0].case_id}
                <ArrowRight />
              </button>
            )}
          </section>
        </div>
      )}
      {!overview && (
        <div className="card summaryline">
          <strong>{outcome(r)}</strong>
          <span>{r.improvements.length} improvements</span>
          <span>{r.exclusions.length} excluded</span>
          <span>
            Paired change{" "}
            <b>{r.delta === null ? "—" : Math.round(r.delta * 100) + " pp"}</b>
          </span>
        </div>
      )}
    </>
  );
}
function CaseTable({ report, csv }: { report: Comparison; csv: string }) {
  const { q, go } = useWorkspace();
  const filter = q.get("filter") || "",
    search = q.get("search") || "";
  const rows = visible(report.pairs, filter, search).sort(
    (a, b) =>
      Number(b.change === "regression") - Number(a.change === "regression"),
  );
  const open = (row: Pair) =>
    go({
      base: report.baseline.id,
      test: report.candidate.id,
      trace: row.candidate.trace_id,
      case: row.case_id,
    });
  return (
    <section className="card tablecard">
      <div className="toolbar">
        <h2>
          Case comparison <em>{rows.length}</em>
        </h2>
        <div className="grow" />
        <label className="search">
          <Search />
          <input
            placeholder="Search case ID"
            aria-label="Search case ID"
            value={search}
            onChange={(e) => go({ search: e.target.value }, true)}
          />
        </label>
        <select
          value={filter}
          aria-label="Filter changes"
          onChange={(e) => go({ filter: e.target.value }, true)}
        >
          <option value="">All changes</option>
          {["regression", "improvement", "unchanged", "excluded"].map((x) => (
            <option key={x} value={x}>
              {x[0].toUpperCase() + x.slice(1)}
            </option>
          ))}
        </select>
        <a className="btn" download="changes.csv" href={csv}>
          <Download />
          CSV
        </a>
      </div>
      <div className="scroll">
        <table>
          <thead>
            <tr>
              {[
                "Case ID",
                "Expected",
                "Baseline",
                "Candidate",
                "Change",
                "",
              ].map((x) => (
                <th key={x}>{x}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr
                key={row.case_id}
                onClick={() => open(row)}
                className={row.change === "regression" ? "highlight" : ""}
              >
                <td>
                  <button
                    className="link mono"
                    aria-label={"Inspect case " + row.case_id}
                  >
                    {row.case_id}
                  </button>
                </td>
                <td>{human(row.candidate.expected)}</td>
                {[row.baseline, row.candidate].map((o) => (
                  <td key={o.trace_id}>
                    <span className={"decision " + o.verdict}>
                      <i />
                      {human(o.observed)}
                    </span>
                  </td>
                ))}
                <td>
                  <span className={"tag " + row.change}>
                    {row.change === "regression" ? (
                      <ArrowDownRight />
                    ) : row.change === "improvement" ? (
                      <ArrowUpRight />
                    ) : (
                      <CircleMinus />
                    )}
                    {row.change}
                  </span>
                </td>
                <td>
                  <ChevronRight />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!rows.length && (
        <div className="notice">
          No cases match these filters.{" "}
          <button onClick={() => go({ search: "", filter: "" }, true)}>
            Clear filters
          </button>
        </div>
      )}
    </section>
  );
}
function Job({ id }: { id: string }) {
  const cache = useQueryClient();
  const progress = useData<{
    processed: number;
    total: number;
    state: string;
    error_code: string;
  }>("jobs/" + id, true, (job) =>
    ["running", "pending", "queued"].includes(job.state),
  );
  const { role } = useWorkspace();
  const cancel = useAction();
  const job = progress.data;
  return (
    <div className="card toolbar">
      <strong>Job {id.slice(0, 6)}</strong>
      <Notice query={progress} />
      <Notice query={cancel} />
      {job && (
        <>
          <span>
            {job.state} · {job.processed}/{job.total} {job.error_code}
          </span>
          {role !== "viewer" &&
          ["running", "pending", "queued"].includes(job.state) ? (
            <button
              onClick={() => cancel.mutate({ path: "jobs/" + id + "/cancel" })}
            >
              Cancel job
            </button>
          ) : (
            job.state === "completed" && (
              <button onClick={() => cache.invalidateQueries()}>
                Load results
              </button>
            )
          )}
        </>
      )}
    </div>
  );
}
function Launch({
  datasets,
  experiment,
}: {
  datasets: Named[];
  experiment?: Named;
}) {
  const { project, go } = useWorkspace(),
    cache = useQueryClient();
  const [dataset, setDataset] = useState(datasets[0]?.id || ""),
    [message, setMessage] = useState("");
  const versions = useList<Version>(
    "datasets/" + dataset + "/versions",
    !!dataset,
  );
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState(() => crypto.randomUUID());
  return (
    <form
      className="card pad stack"
      onSubmit={async (e) => {
        e.preventDefault();
        const form = new FormData(e.currentTarget);
        setBusy(true);
        try {
          const { request } = await import("./data");
          const post = <T,>(path: string, body: object) =>
            request<T>(project.id + "/" + path, {
              method: "POST",
              headers: {
                "Content-Type": "application/json",
                "Idempotency-Key": key,
              },
              body: JSON.stringify(body),
            });
          const exp =
            experiment ||
            (await post<Named>("experiments", { name: form.get("name") }));
          const root = "experiments/" + exp.id;
          const prompt = await post<{ id: string }>(root + "/prompts", {
            template: form.get("template"),
          });
          const run = await post<Run>(root + "/runs", {
            prompt_id: prompt.id,
            version_id: form.get("version"),
            model: form.get("model"),
          });
          setMessage("Run " + run.id.slice(0, 6) + " · " + run.status);
          go({ exp: exp.id, base: "", test: "" });
          await cache.invalidateQueries();
        } catch (err) {
          setMessage((err as Error).message);
        } finally {
          setBusy(false);
          setKey(crypto.randomUUID());
        }
      }}
    >
      <h2>Run a synthetic fixture</h2>
      {!experiment && (
        <label>
          Experiment name
          <input required name="name" defaultValue="Refund eligibility" />
        </label>
      )}
      <label>
        Dataset
        <select
          required
          value={dataset}
          onChange={(e) => setDataset(e.target.value)}
        >
          {datasets.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </label>
      <Notice query={{ ...versions, isPending: versions.isLoading }} />
      <label>
        Snapshot
        <select name="version" required>
          {versions.data?.map((v) => (
            <option key={v.id} value={v.id}>
              Version {v.version} · {v.size} cases
            </option>
          ))}
        </select>
      </label>
      <label>
        Prompt template
        <input name="template" required defaultValue="Check order {case_id}" />
      </label>
      <label>
        Model
        <select name="model">
          <option>fixture-v1</option>
          <option>fixture-candidate-v1</option>
        </select>
      </label>
      <button disabled={busy || !versions.data?.length}>Start run</button>
      <span role="status">{message}</span>
    </form>
  );
}
