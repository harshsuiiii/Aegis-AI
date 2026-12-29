"use client";
import { Notice, useAction, useData, useList, useWorkspace } from "./data";
import type { Comparison } from "./model";
import { ListChecks } from "lucide-react";

type Release = {
  id: string;
  baseline: string;
  candidate: string;
  created_at: string;
  contract: string;
  status: string;
  candidate_model: string;
  baseline_model: string;
  dataset_version: number;
  evaluator_version: number;
  valid: number;
  passes: number;
  scheduled: number;
  paired: number;
  missing: string[];
  regressions: string[];
  rules: {
    name: string;
    operator: string;
    threshold: string;
    observed: string | null;
    status: string;
    case_ids: string[];
  }[];
};

export function RunCheck({ report }: { report: Comparison }) {
  const { go } = useWorkspace();
  const action = useAction<Release>((r) => go({ page: "CI/CD", check: r.id }));
  return (
    <div className="stack">
      <button
        disabled={action.isPending}
        onClick={() =>
          action.mutate({
            path: "release-checks",
            body: {
              baseline: report.baseline.id,
              candidate: report.candidate.id,
              quality_gates: {
                decision_accuracy: { minimum: 1 },
                coverage: { minimum: 1 },
                minimum_cases: 5,
                policy_violations: { maximum: 0 },
              },
            },
          })
        }
      >
        <ListChecks />
        Run release check
      </button>
      <small>
        Requires 5 paired cases, full coverage, 100% accuracy and no unsafe
        refund claims.
      </small>
      <Notice query={action} />
    </div>
  );
}

export function Releases() {
  const { q, go } = useWorkspace();
  const checks = useList<Release>("release-checks");
  const history = [...(checks.data || [])].sort((a, b) =>
    b.created_at.localeCompare(a.created_at),
  );
  const selected = q.get("check");
  const r = selected
    ? history.find((item) => item.id === selected)
    : history[0];
  const pair = useData<Comparison>(
    "compare?baseline=" + r?.baseline + "&candidate=" + r?.candidate,
    !!r,
  );
  function cases(ids: string[]) {
    return ids.length
      ? ids.map((id) => {
          const p = pair.data?.pairs.find((item) => item.case_id === id);
          return p ? (
            <button
              key={id}
              className="link mono"
              onClick={() =>
                go({ trace: p.candidate.trace_id, case: id, check: r!.id })
              }
            >
              {id}
            </button>
          ) : (
            <span key={id}>{id} </span>
          );
        })
      : "—";
  }
  return (
    <>
      <div className="title">
        <div>
          <h1>CI/CD</h1>
          <p>Saved release checks from the CLI and workspace.</p>
        </div>
        {!!history.length && (
          <label>
            Release check
            <select
              value={r?.id || ""}
              onChange={(e) => go({ check: e.target.value })}
            >
              {!r && (
                <option value="" disabled>
                  Choose a check
                </option>
              )}
              {history.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.status} · {item.id.slice(0, 8)} ·{" "}
                  {new Date(item.created_at).toLocaleString()}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <Notice
        query={checks}
        empty={
          !r
            ? selected
              ? "Check unavailable in this project."
              : "No release checks yet. Open Experiments and run a release check."
            : undefined
        }
      />
      {r && (
        <>
          <section className="card pad stack">
            <div className="row">
              <h2>Release decision</h2>
              <span className={"tag " + r.status}>{r.status}</span>
            </div>
            <p>
              {r.baseline_model} · {r.baseline.slice(0, 8)} →{" "}
              {r.candidate_model} · {r.candidate.slice(0, 8)}
            </p>
            <p>
              {r.contract} · Dataset v{r.dataset_version} · Evaluator v
              {r.evaluator_version}
            </p>
            <strong>
              {r.passes} of {r.valid} valid answers passed · {r.paired} of{" "}
              {r.scheduled} cases paired
            </strong>
            <div>Regressions {cases(r.regressions)}</div>
            {!!r.missing.length && (
              <div>Missing evidence {cases(r.missing)}</div>
            )}
          </section>
          <Notice query={{ ...pair, isPending: pair.isLoading }} />
          <section className="card tablecard">
            <div className="toolbar">
              <h2>Quality gates</h2>
            </div>
            <div className="overflow-x-auto">
              <table>
                <thead>
                  <tr>
                    {["Rule", "Observed", "Required", "Result", "Case IDs"].map(
                      (h) => (
                        <th key={h}>{h}</th>
                      ),
                    )}
                  </tr>
                </thead>
                <tbody>
                  {r.rules.map((rule) => (
                    <tr key={rule.name}>
                      <td>{rule.name}</td>
                      <td>{rule.observed ?? "Unknown"}</td>
                      <td>
                        {rule.operator} {rule.threshold}
                      </td>
                      <td>
                        <span className={"tag " + rule.status}>
                          {rule.status}
                        </span>
                      </td>
                      <td>{cases(rule.case_ids)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
          <p>
            Policy violations count refund claims that conflict with the
            reference decision. Missing required evidence takes precedence over
            measured failures.
          </p>
        </>
      )}
    </>
  );
}
