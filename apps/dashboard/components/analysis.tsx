"use client";
import { useState } from "react";
import { Notice, useAction, useData, useList, useWorkspace } from "./data";
import { human, pct, type Comparison } from "./model";

type Proposal = {
  id: string;
  trace_id: string;
  case_id: string;
  status: string;
  published_id: string | null;
  record: {
    expected: { decision: string };
    input: Record<string, unknown>;
    tags: string[];
    rationale: string;
  };
};
type Result = {
  findings: { cause: string; evidence: string[] }[];
  can_propose: boolean;
};

export function Diagnosis({ id }: { id: string }) {
  const result = useData<Result>("traces/" + id + "/analysis");
  const action = useAction<Proposal>();
  const { go, role } = useWorkspace();
  if (!result.data?.findings.length) return <Notice query={result} />;
  return (
    <section className="card pad stack">
      <h2>Failure analysis</h2>
      {result.data.findings.map((f) => (
        <div className="row" key={f.cause}>
          <span className="tag fail">{human(f.cause)}</span>
          <span>{f.evidence.join(" · ")}</span>
        </div>
      ))}
      <Notice query={action} />
      {action.data ? (
        <button onClick={() => go({ page: "Failure analysis" })}>
          View {action.data.status} proposal
        </button>
      ) : (
        role !== "viewer" &&
        result.data.can_propose && (
          <button
            disabled={action.isPending}
            onClick={() => action.mutate({ path: "traces/" + id + "/propose" })}
          >
            Propose regression case
          </button>
        )
      )}
    </section>
  );
}

function ReviewCase({ item }: { item: Proposal }) {
  const { go, role } = useWorkspace();
  const action = useAction<Proposal>();
  const row = action.data || item;
  return (
    <article className="card pad stack">
      <div className="row">
        <h2>
          {row.case_id} · {human(row.record.expected.decision)}
        </h2>
        <span className="tag">{row.status}</span>
      </div>
      <p>
        {Object.entries(row.record.input)
          .filter(([, v]) => v !== null)
          .map(([k, v]) => human(k) + " = " + String(v))
          .join(" · ")}
      </p>
      <details>
        <summary>Sanitised case</summary>
        <pre>{JSON.stringify(row.record, null, 2)}</pre>
      </details>
      <div className="flex flex-wrap gap-3">
        <button onClick={() => go({ trace: row.trace_id })}>
          Source trace
        </button>
        {role === "admin" &&
          row.status === "pending" &&
          ["approve", "reject"].map((decision) => (
            <button
              key={decision}
              className={decision === "approve" ? "primary" : ""}
              disabled={action.isPending}
              onClick={() => {
                const message =
                  decision === "approve"
                    ? "Publish " +
                      row.case_id +
                      " in a new Reviewed regressions snapshot?"
                    : "Reject this proposal permanently?";
                if (confirm(message))
                  action.mutate({
                    path: "regressions/" + row.id + "/review",
                    body: { decision },
                  });
              }}
            >
              {decision === "approve" ? "Approve and publish" : "Reject"}
            </button>
          ))}
      </div>
      {row.published_id && (
        <small>Reviewed regressions · Snapshot {row.published_id}</small>
      )}
      <Notice query={action} />
    </article>
  );
}

type Advice = {
  status: string;
  reason: string;
  paired: number;
  cost_basis: string;
  measurements: {
    model: string;
    accuracy: number;
    p95_ms: number;
    calls: number;
    cost_usd: string;
    failed_limits: string[];
  }[];
};
export function Recommendation({ report }: { report: Comparison }) {
  const action = useAction<Advice>();
  return (
    <details className="card pad">
      <summary>Compare models against limits</summary>
      <form
        className="stack mt-4"
        onChange={() => action.reset()}
        onSubmit={(e) => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          const limits = Object.fromEntries(
            Array.from(data)
              .filter(([, v]) => v !== "")
              .map(([k, v]) => [k, Number(v)]),
          );
          action.mutate({
            path: "analysis/recommend",
            body: {
              baseline: report.baseline.id,
              candidate: report.candidate.id,
              ...limits,
            },
          });
        }}
      >
        <div className="duo">
          <label>
            Minimum accuracy
            <input
              required
              name="minimum_accuracy"
              type="number"
              min="0"
              max="1"
              step="any"
              defaultValue="0.9"
            />
          </label>
          <label>
            Maximum p95 (ms)
            <input
              required
              name="max_p95_ms"
              type="number"
              min="0"
              step="any"
              defaultValue="500"
            />
          </label>
          <label>
            Maximum total USD
            <input
              required
              name="max_cost_usd"
              type="number"
              min="0"
              step="any"
              defaultValue="0.05"
            />
          </label>
          <label>
            Optional fixture USD per call
            <input
              name="fixture_usd_per_call"
              type="number"
              min="0"
              step="any"
              placeholder="Use reported costs"
            />
          </label>
        </div>
        <p>
          Enter a tariff only to model a scenario. It estimates cost from
          recorded provider attempts.
        </p>
        <button disabled={action.isPending}>Assess models</button>
        <Notice query={action} />
        {action.data && (
          <>
            <strong>
              {human(action.data.status)} · {action.data.reason}
            </strong>
            <p>
              {action.data.paired} paired cases ·{" "}
              {action.data.cost_basis === "fixture_tariff"
                ? "Estimated cost at declared tariff"
                : "Reported cost"}
            </p>
            {action.data.measurements.map((m) => (
              <div key={m.model} className="inset">
                <b>{m.model}</b>
                {pct(m.accuracy)} accuracy · {m.p95_ms} ms p95 · {m.calls} calls
                · USD {m.cost_usd}
                <p>
                  {m.failed_limits.length
                    ? "Outside limits · " +
                      m.failed_limits.map(human).join(", ")
                    : "Within limits"}
                </p>
              </div>
            ))}
          </>
        )}
      </form>
    </details>
  );
}

type Counts = { tp: number; fp: number; tn: number; fn: number };
type Probe = { counts: Record<string, Counts> };
function GuardrailComparison() {
  const test = useAction<{ before: Probe; after: Probe }>();
  return (
    <form
      className="card pad stack"
      onChange={() => test.reset()}
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const setting = (stage: string) => ({
          toxicity: Number(data.get(stage + "toxicity")),
          groundedness: Number(data.get(stage + "groundedness")),
        });
        test.mutate({
          path: "analysis/guardrails",
          body: { before: setting("Before"), after: setting("After") },
        });
      }}
    >
      <h2>Guardrail comparison</h2>
      <p>
        Use the same labelled development probes for both settings. Active
        policies stay unchanged.
      </p>
      {["Before", "After"].map((stage, i) => (
        <div className="duo" key={stage}>
          {["toxicity", "groundedness"].map((name) => (
            <label key={name}>
              {stage} {name}
              <input
                required
                type="number"
                min="0"
                max="1"
                step="any"
                name={stage + name}
                defaultValue={name === "toxicity" ? (i ? 0.7 : 0.85) : 0.8}
              />
            </label>
          ))}
        </div>
      ))}
      <button disabled={test.isPending}>Compare thresholds</button>
      <Notice query={test} />
      {test.data &&
        Object.entries(test.data.before.counts).map(([name, a]) => {
          const b = test.data!.after.counts[name];
          return (
            <div key={name} className="inset">
              <b>
                {name} · {a.tp + a.tn + a.fp + a.fn} examples
              </b>
              False positives {a.fp} → {b.fp} · Misses {a.fn} → {b.fn}
            </div>
          );
        })}
    </form>
  );
}

type Agreement = {
  n: number;
  agreement: number;
  kappa: number | null;
  disagreements: string[];
};
type Drift =
  | {
      status: "compared";
      before: Agreement;
      after: Agreement;
      agreement_delta: number;
    }
  | { status: "insufficient_evidence"; reason: string };
function JudgeComparison() {
  const scores = useList<{ metric: string; batch_id: string; case_id: string }>(
    "evaluations",
  );
  const batches = Array.from(
    new Set(
      scores.data?.filter((s) => s.metric === "judge").map((s) => s.batch_id),
    ),
  );
  const [first, choose] = useState("");
  const test = useAction<Drift>();
  return (
    <form
      className="card pad stack"
      onChange={() => test.reset()}
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        const labels = Object.fromEntries(
          Array.from(data)
            .filter(([k]) => k.startsWith("grade:"))
            .map(([k, v]) => [k.slice(6), Number(v)]),
        );
        test.mutate({
          path: "analysis/drift",
          body: {
            before: first,
            after: data.get("after"),
            dimension: data.get("dimension"),
            source: data.get("source"),
            reviewer: data.get("reviewer"),
            labels,
          },
        });
      }}
    >
      <h2>Judge agreement drift</h2>
      <p>
        Use the same cases and rubric with independent reference grades from 0
        to 2. Only compare repeated evaluations of the same answers.
      </p>
      <Notice
        query={scores}
        empty={
          batches.length < 2
            ? "Run two individual judge batches to compare agreement."
            : undefined
        }
      />
      {batches.length >= 2 && (
        <>
          <div className="duo">
            {["before", "after"].map((stage) => (
              <label key={stage}>
                {stage === "before" ? "Earlier batch" : "Later batch"}
                <select
                  required
                  name={stage}
                  defaultValue=""
                  onChange={
                    stage === "before"
                      ? (e) => choose(e.target.value)
                      : undefined
                  }
                >
                  <option value="">Choose batch</option>
                  {batches.map((id) => (
                    <option key={id} value={id}>
                      {id.slice(0, 8)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <label>
            Dimension
            <select name="dimension">
              {[
                "faithfulness",
                "correctness",
                "helpfulness",
                "completeness",
                "relevance",
                "instruction_following",
                "policy_compliance",
              ].map((v) => (
                <option key={v}>{v}</option>
              ))}
            </select>
          </label>
          <div className="duo">
            <label>
              Reviewer alias
              <select name="reviewer">
                <option>amber</option>
                <option>jade</option>
                <option>indigo</option>
              </select>
            </label>
            <label>
              Label source
              <select name="source">
                <option>synthetic</option>
                <option>human</option>
              </select>
            </label>
          </div>
          {scores.data
            ?.filter((s) => s.batch_id === first)
            .map((s) => (
              <label key={first + s.case_id}>
                {s.case_id}
                <input
                  required
                  type="number"
                  name={"grade:" + s.case_id}
                  min="0"
                  max="2"
                />
              </label>
            ))}
          <button disabled={test.isPending}>Measure agreement</button>
          <Notice query={test} />
          {test.data &&
            (test.data.status === "compared" ? (
              <>
                <strong>
                  Agreement change ·{" "}
                  {(test.data.agreement_delta * 100).toFixed(1)} percentage
                  points
                </strong>
                {[test.data.before, test.data.after].map((s, i) => (
                  <p key={i}>
                    {i ? "After" : "Before"} · {pct(s.agreement)} of {s.n} · κ{" "}
                    {s.kappa?.toFixed(3) ?? "unavailable"} · Disagreements{" "}
                    {s.disagreements.join(", ") || "none"}
                  </p>
                ))}
              </>
            ) : (
              <p>{test.data.reason}</p>
            ))}
        </>
      )}
    </form>
  );
}

export function FailureAnalysis() {
  const list = useList<Proposal>("regressions");
  return (
    <>
      <div className="title">
        <div>
          <h1>Failure analysis</h1>
          <p>
            Open a failed development trace to propose a case. Owner approval
            publishes a separate regression snapshot.
          </p>
        </div>
      </div>
      <h2>Regression review</h2>
      <Notice
        query={list}
        empty={
          !list.data?.length
            ? "No proposals yet. Inspect a failed experiment case to begin."
            : undefined
        }
      />
      {list.data?.map((p) => (
        <ReviewCase item={p} key={p.id} />
      ))}
      <div className="split">
        <GuardrailComparison />
        <JudgeComparison />
      </div>
    </>
  );
}
