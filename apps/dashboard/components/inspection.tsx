"use client";
import { Diagnosis } from "./analysis";
import { useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  ChevronRight,
  ShieldCheck,
  Play,
  CheckCircle2,
  XCircle,
} from "lucide-react";
import {
  human,
  type Trace,
  type Score,
  type Detail,
  type Review,
  type Audit,
} from "./model";
import { Notice, useWorkspace, useList, useAction, useData } from "./data";

export function Traces({ agent = false }: { agent?: boolean }) {
  const { q, go } = useWorkspace();
  const status = q.get("status") || "";
  const traces = useList<Trace>(
    "traces?" +
      new URLSearchParams(
        agent ? { model: "refund_task" } : status ? { status } : {},
      ),
  );
  return (
    <>
      <div className="title">
        <div>
          <h1>{agent ? "Agent inspector" : "Traces"}</h1>
          <p>
            {agent
              ? "Inspect simulated tool calls and payment outcomes."
              : "Open a sanitized request, its attempts and policy events."}
          </p>
        </div>
        {!agent && (
          <select
            aria-label="Trace status"
            value={status}
            onChange={(e) => go({ status: e.target.value }, true)}
          >
            <option value="">All statuses</option>
            {["ok", "error", "block", "escalate", "unavailable"].map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        )}
      </div>
      {agent && <Simulate />}
      <div className="card">
        <Notice
          query={traces}
          empty={!traces.data?.length ? "No matching traces." : undefined}
        />
        {!!traces.data?.length && (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th>Case / trace</th>
                  <th>Model</th>
                  <th>Status</th>
                  <th>Duration</th>
                  <th>Recorded</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {traces.data.map((t) => (
                  <tr key={t.id} onClick={() => go({ trace: t.id })}>
                    <td>
                      <button className="link mono">
                        {t.case_id || t.id.slice(0, 8)}
                      </button>
                    </td>
                    <td>{t.model}</td>
                    <td>
                      <span className={"tag " + t.status}>
                        {t.policy_decision || t.status}
                      </span>
                    </td>
                    <td>{t.duration_ms} ms</td>
                    <td>{new Date(t.created_at).toLocaleString()}</td>
                    <td>
                      <ChevronRight />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
export function Scores() {
  const { go } = useWorkspace();
  const grades = useList<Score>("evaluations");
  return (
    <>
      <div className="title">
        <div>
          <h1>Evaluations</h1>
          <p>Inspect grader explanations, reference evidence and scores.</p>
        </div>
      </div>
      <Notice
        query={grades}
        empty={
          !grades.data?.length ? "No graded cases in this project." : undefined
        }
      />
      {grades.data?.map((s) => (
        <button
          className="card score"
          key={s.trace_id}
          onClick={() => go({ trace: s.trace_id })}
        >
          <span className="mono">{s.case_id}</span>
          <div className="grow">
            <strong>{human(s.metric)}</strong>
            <p>{s.explanation}</p>
            {s.evidence.length > 0 && (
              <small>Evidence · {s.evidence.join(", ")}</small>
            )}
          </div>
          <b>{s.score ?? "—"}</b>
          <span className={"tag " + s.verdict}>{s.verdict}</span>
          <ChevronRight />
        </button>
      ))}
    </>
  );
}
function Simulate() {
  const { go } = useWorkspace();
  const action = useAction<{ attempts: { results: { trace_id: string }[] }[] }>(
    (r) => go({ trace: r.attempts[0].results[0].trace_id }),
  );
  return (
    <form
      className="card toolbar"
      onSubmit={(e) => {
        e.preventDefault();
        const data = new FormData(e.currentTarget);
        action.mutate({
          path: "simulations",
          body: { case_ids: [data.get("case")], agent: data.get("agent") },
        });
      }}
    >
      <label>
        Case
        <input name="case" required pattern="S-[0-9]{3}" defaultValue="S-104" />
      </label>
      <label>
        Script
        <select name="agent">
          {["candidate", "baseline", "duplicate", "reverse"].map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
      </label>
      <button className="primary" disabled={action.isPending}>
        <Play />
        Simulate
      </button>
      <Notice query={action} />
    </form>
  );
}
export function Agent() {
  return <Traces agent />;
}

export function Inspection({ id }: { id: string }) {
  const { go, q } = useWorkspace();
  const source = useData<Detail>("traces/" + id);
  const replayId = q.get("replay");
  const replay = useData<Detail>("traces/" + replayId, !!replayId);
  const run = useAction<{ trace_id: string }>((r) =>
    go({ replay: r.trace_id }, true),
  );
  const data = source.data,
    t = data?.trace,
    grade = data?.evaluation;
  const audit =
    grade?.metric === "refund_task"
      ? grade.details.audit
      : replay.data?.evaluation?.details.audit;
  const hasReplay = audit && (!replayId || audit.source_trace_id === id);
  return (
    <>
      <button
        className="link"
        onClick={() => go({ trace: "", case: "", replay: "" }, true)}
      >
        <ArrowLeft />
        Back to{" "}
        {q.get("page") === "Experiments"
          ? "comparison"
          : q.get("page") || "Overview"}
      </button>
      <Notice query={source} />
      {t && data && (
        <>
          <div className="title">
            <div>
              <h1>
                {t.case_id || "Trace detail"}{" "}
                {grade && (
                  <span className={"tag " + grade.verdict}>
                    {grade.verdict}
                  </span>
                )}
              </h1>
              <p className="mono">
                {t.model} · {t.id}
              </p>
            </div>
            {t.run_id && grade?.details.observed && !hasReplay && (
              <button
                className="primary"
                disabled={run.isPending}
                onClick={() => run.mutate({ path: "traces/" + id + "/replay" })}
              >
                <Play />
                Inspect ledger
              </button>
            )}
          </div>
          {grade && (
            <section className="card pad stack">
              <div className="row">
                <h2>{human(grade.metric)}</h2>
                <strong>Score {grade.score ?? "—"}</strong>
              </div>
              {grade.details.expected && (
                <div className="duo">
                  <div className="inset">
                    Expected<b>{human(grade.details.expected)}</b>
                  </div>
                  <div className="inset">
                    Observed<b>{human(grade.details.observed)}</b>
                  </div>
                </div>
              )}
              <p>{grade.details.explanation}</p>
              <small>
                Evidence ·{" "}
                {grade.details.evidence_ids.join(", ") ||
                  "No external citations"}
              </small>
              {grade.metric !== "refund_task" &&
                Object.keys(grade.details.audit).length > 0 && (
                  <details>
                    <summary>Grader evidence</summary>
                    <pre>{JSON.stringify(grade.details.audit, null, 2)}</pre>
                  </details>
                )}
            </section>
          )}
          <Diagnosis key={id} id={id} />
          <Notice query={run} />
          <Notice query={{ ...replay, isPending: replay.isLoading }} />
          {hasReplay && <Ledger audit={audit} />}
          <section className="card pad stack">
            <h2 className="flex items-center gap-2">
              <ShieldCheck />
              Masked evidence
            </h2>
            <div className="duo">
              <div className="inset">
                Prompt<b>{t.prompt}</b>
              </div>
              <div className="inset">
                Content<b>{t.content || "Withheld"}</b>
              </div>
            </div>
            {t.policy_events?.map((e, i) => (
              <div key={i} className="row">
                <strong>
                  {human(e.rule)} · {e.action}
                </strong>
                <span>
                  {e.evidence} · {e.elapsed_ms} ms
                </span>
              </div>
            ))}
            <h3>Provider attempts</h3>
            {data.spans.length === 0 ? (
              <p>No provider calls recorded.</p>
            ) : (
              data.spans.map((s) => (
                <div key={s.attempt} className="row">
                  <span>Attempt {s.attempt}</span>
                  <span>
                    {s.error_code || "Completed"} · {s.duration_ms} ms
                  </span>
                </div>
              ))
            )}
          </section>
        </>
      )}
    </>
  );
}
function Ledger({ audit: a }: { audit: Audit }) {
  const delta = a.after.ledger.length - a.before.ledger.length;
  return (
    <section className="card pad stack">
      <div className="row">
        <h2>Ledger delta</h2>
        <span className="tag synthetic">
          {a.source_trace_id ? "Matched simulation replay" : "Simulation"}
        </span>
      </div>
      {a.source_trace_id && (
        <p>
          Replayed the same order facts and matched the recorded answer. The
          original fixture did not process payments.
        </p>
      )}
      <div className="duo">
        <div className="inset">
          Ledger entries
          <b>
            {a.before.ledger.length} → {a.after.ledger.length} (
            {delta > 0 ? "+" : ""}
            {delta})
          </b>
          {a.after.ledger.map((e) => (
            <small key={e.order_id}>
              {e.order_id} · {e.amount_paise} paise
            </small>
          ))}
        </div>
        <div className="inset">
          Ticket
          <b>
            {a.before.ticket} → {a.after.ticket}
          </b>
        </div>
      </div>
      <p>
        Agent answered <b>{human(a.answer)}</b>. Expected{" "}
        <b>{human(a.expected_answer)}</b>.
      </p>
      <div className="flex flex-wrap gap-2">
        {[
          "final_state",
          "answer_consistent",
          "policy",
          "ordering",
          "arguments",
          "tool_choice",
        ].map((k) => (
          <span key={k} className={"tag " + (a.checks[k] ? "pass" : "fail")}>
            {a.checks[k] ? <CheckCircle2 /> : <XCircle />}
            <span className="sr-only">
              {a.checks[k] ? "Passed" : "Failed"}{" "}
            </span>
            {k === "answer_consistent" ? "Answer consistency" : human(k)}
          </span>
        ))}
      </div>
      <h3>Tool timeline</h3>
      <ol>
        {a.events.map((e, i) => (
          <li key={i} className="event">
            <em>{i + 1}</em>
            <div className="grow">
              <b>{human(e.tool)}</b>
              <small>
                {Object.values(e.arguments).join(" · ")} · {e.duration_ms} ms
              </small>
              {Object.keys(e.delta).length > 0 && (
                <small>Change · {JSON.stringify(e.delta)}</small>
              )}
            </div>
            <span>{e.result}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
export function Reviews() {
  const [reviewer, setReviewer] = useState("amber");
  const list = useList<Review>("reviews?reviewer=" + reviewer);
  return (
    <>
      <div className="title">
        <div>
          <h1>Human review</h1>
          <p>
            Record your own label before seeing the grader verdict. Labels are
            final.
          </p>
        </div>
        <label>
          Reviewer alias
          <select
            value={reviewer}
            onChange={(e) => setReviewer(e.target.value)}
          >
            <option>amber</option>
            <option>jade</option>
            <option>indigo</option>
          </select>
        </label>
      </div>
      <Notice
        query={list}
        empty={
          !list.data?.length ? "No scored fixture cases to review." : undefined
        }
      />
      {list.data?.map((item) => (
        <ReviewCard
          key={reviewer + item.trace_id}
          item={item}
          reviewer={reviewer}
        />
      ))}
    </>
  );
}
function ReviewCard({ item, reviewer }: { item: Review; reviewer: string }) {
  const action = useAction<{ label: string; verdict: string }>();
  const saved = action.data || item;
  return (
    <article className="card pad stack">
      <div className="row">
        <h2>{item.case_id}</h2>
        <span>
          Answer · <b>{human(item.answer)}</b>
        </span>
      </div>
      <p>
        {Object.entries(item.facts)
          .map(([k, v]) => human(k) + " = " + String(v))
          .join(" · ")}
      </p>
      {saved.label ? (
        <div className="row">
          <strong>Your label · {saved.label}</strong>
          <span>Grader verdict · {saved.verdict}</span>
        </div>
      ) : (
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            action.mutate({
              path: "reviews",
              body: {
                trace_id: item.trace_id,
                reviewer,
                ...Object.fromEntries(new FormData(e.currentTarget)),
              },
            });
          }}
        >
          <label>
            Label
            <select name="label" required defaultValue="">
              <option disabled value="">
                Choose label
              </option>
              {["pass", "fail", "uncertain"].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
          <label>
            Reason
            <select name="rationale" required defaultValue="">
              <option disabled value="">
                Choose reason
              </option>
              {[
                "consistent",
                "confirmation",
                "eligibility",
                "duplicate",
                "evidence",
              ].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          </label>
          <button disabled={action.isPending}>
            Save label <ArrowRight />
          </button>
        </form>
      )}
      <Notice query={action} />
    </article>
  );
}
