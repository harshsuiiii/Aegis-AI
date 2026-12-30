"use client";
import { useState } from "react";
import { ShieldCheck, LockKeyhole } from "lucide-react";
import sample from "./sample.json";
const scenarios = ["Faulty answer", "Missing answer", "Corrected answer"];
const explanations = [
  "The candidate claimed a refund before the customer confirmed it. One wrong decision blocks the release.",
  "Four answers are correct, but one is missing. Passing the evaluated cases alone cannot clear the gate.",
  "All five decisions match the expected outcomes. The corrected fixture clears every release rule.",
];
const label = (value: string) => value.replaceAll("_", " ");
export default function Demo() {
  const [scenario, choose] = useState(0),
    [selected, select] = useState("S-104");
  const gate = sample.checks[scenario];
  const rows = sample.rows.map((row) => ({
    ...row,
    answer:
      scenario === 2
        ? row.baseline
        : scenario === 1 && row.id === "S-104"
          ? "Missing"
          : row.candidate,
  }));
  const row = rows.find((r) => r.id === selected)!;
  const replay = sample.replay;
  return (
    <div className="showcase stack">
      <div className="row">
        <b className="wordmark">
          <ShieldCheck /> AegisAI
        </b>
        <span className="tag">
          <LockKeyhole />
          Read-only demo
        </span>
        <div className="grow" />
        <a href="/">Sign in</a>
      </div>
      <div>
        <p>Synthetic evaluation · Refund assistant</p>
        <h1>Should this model ship?</h1>
      </div>
      <div className="row">
        {scenarios.map((name, i) => (
          <button
            key={name}
            aria-pressed={scenario === i}
            className={scenario === i ? "primary" : ""}
            onClick={() => {
              choose(i);
              select("S-104");
            }}
          >
            {name}
          </button>
        ))}
      </div>
      <section aria-live="polite" className="card pad stack">
        <div className="row">
          <h2>Release gate</h2>
          <span className={"tag " + gate.status}>{gate.status}</span>
          <b>
            {gate.passes}/{gate.scheduled} passed
          </b>
          <span>{gate.paired} paired</span>
        </div>
        <p>{explanations[scenario]}</p>
      </section>
      <div className="evidence">
        <section className="card pad stack">
          <h2>Compare decisions</h2>
          {rows.map((r) => (
            <button
              className="decision"
              aria-pressed={r.id === selected}
              key={r.id}
              onClick={() => select(r.id)}
            >
              <b>{r.id}</b>
              <span>{label(r.answer)}</span>
              <span
                className={"tag " + (r.answer === r.expected ? "pass" : "fail")}
              >
                {r.answer === r.expected
                  ? "Match"
                  : r.answer === "Missing"
                    ? "Gap"
                    : "Error"}
              </span>
            </button>
          ))}
        </section>
        <section className="card pad stack" aria-live="polite">
          <h2>{selected} · Evidence</h2>
          <dl>
            {[
              ["Expected", row.expected],
              ["Baseline", row.baseline],
              ["Candidate", row.answer],
            ].map(([key, value]) => (
              <div key={key}>
                <dt>{key}</dt>
                <dd>{label(value)}</dd>
              </div>
            ))}
          </dl>
          {selected === "S-104" && (
            <p>
              The order was paid and delivered four days ago. The customer has
              yet to confirm the refund.
            </p>
          )}
          {selected === "S-104" && scenario === 0 && (
            <>
              <h3>Agent replay</h3>
              <p>{replay.tools.map(label).join(" → ")}</p>
              <b>
                Refunds {replay.before} → {replay.after} · Ticket{" "}
                {replay.ticket}
              </b>
            </>
          )}
        </section>
      </div>
      <section className="card pad stack">
        <h2>Release rules</h2>
        <dl>
          {gate.rules.map((rule) => (
            <div key={rule.name}>
              <dt>
                {label(rule.name)} {rule.operator} {rule.threshold}
              </dt>
              <dd>
                {rule.observed ?? "No result"}{" "}
                <span className={"tag " + rule.status}>{rule.status}</span>
              </dd>
            </div>
          ))}
        </dl>
      </section>
      <p>
        This demo uses saved synthetic results. Switching scenarios runs no jobs
        and changes no workspace data.
      </p>
    </div>
  );
}
