export type Named = { id: string; name: string };
export type Version = {
  id: string;
  version: number;
  size: number;
  counts: Record<string, number>;
};
export type Run = {
  id: string;
  status: string;
  created_at: string;
  version_id: string;
  manifest: {
    dataset_id: string;
    dataset_version: number;
    model: string;
    prompt_version: number;
    case_ids: string[];
  };
  summary: {
    passes: number;
    scheduled: number;
    valid: number;
    accuracy: number | null;
  };
};
export type Observation = {
  trace_id: string;
  case_id: string;
  expected: string;
  observed: string | null;
  verdict: string;
  duration_ms: number | null;
  error_code: string | null;
};
export type Pair = {
  case_id: string;
  change: string;
  baseline: Observation;
  candidate: Observation;
};
export type Comparison = {
  baseline: Run;
  candidate: Run;
  complete: boolean;
  pairs: Pair[];
  paired_count: number;
  regressions: string[];
  improvements: string[];
  exclusions: string[];
  delta: number | null;
};
export type Trace = {
  run_id: string | null;
  id: string;
  case_id: string | null;
  status: string;
  created_at: string;
  duration_ms: number;
  model: string;
  kind: string;
  policy_decision: string | null;
  prompt: string;
  content: string | null;
  policy_events:
    | { rule: string; action: string; elapsed_ms: number; evidence: string }[]
    | null;
};
type Ledger = {
  ledger: { order_id: string; amount_paise: number }[];
  ticket: string;
};
export type Audit = {
  before: Ledger;
  after: Ledger;
  expected: Ledger;
  answer: string;
  expected_answer: string;
  source_trace_id?: string;
  checks: Record<string, boolean | number>;
  events: {
    tool: string;
    result: string | number;
    arguments: Record<string, string | number>;
    duration_ms: number;
    delta: Record<string, unknown>;
  }[];
};
export type Detail = {
  trace: Trace;
  spans: { attempt: number; duration_ms: number; error_code: string | null }[];
  evaluation: null | {
    metric: string;
    score: number | null;
    verdict: string;
    details: {
      audit: Audit;
      explanation: string;
      evidence_ids: string[];
      expected?: string;
      observed?: string;
    };
  };
};
export type Score = {
  metric: string;
  verdict: string;
  case_id: string;
  score: number | null;
  explanation: string;
  evidence: string[];
  trace_id: string;
};
export type Review = {
  trace_id: string;
  case_id: string;
  facts: Record<string, unknown>;
  answer: string;
  label?: string;
  rationale?: string;
  verdict?: string;
};
export type Key = {
  id: string;
  scope: string;
  prefix: string;
  connection: boolean;
};
export const human = (v?: string | null) =>
  v ? v.replaceAll("_", " ") : "Unavailable";
export const pct = (n: number | null) =>
  n === null
    ? "—"
    : (n * 100).toLocaleString("en-US", { maximumFractionDigits: 1 }) + "%";
export const outcome = (
  report: Pick<Comparison, "complete" | "regressions" | "pairs">,
) => {
  if (report.regressions.length) return "Regression detected";
  if (!report.complete) return "Incomplete evidence";
  if (report.pairs.some((row) => row.candidate.verdict !== "pass"))
    return "Candidate failures remain";
  return "No regressions";
};

// Case IDs are sorted in the persisted run manifest.
export function compatible(base: Run, candidate: Run) {
  return (
    base.id !== candidate.id &&
    base.version_id === candidate.version_id &&
    base.manifest.case_ids.length === candidate.manifest.case_ids.length &&
    base.manifest.case_ids.every(
      (id, i) => id === candidate.manifest.case_ids[i],
    )
  );
}
export const visible = (rows: Pair[], filter: string, search: string) =>
  rows.filter(
    (r) =>
      (!filter || r.change === filter) &&
      r.case_id.toLowerCase().includes(search.trim().toLowerCase()),
  );
export function groups(rows: Pair[]) {
  const map = new Map<string, Pair[]>();
  for (const row of rows)
    if (row.change === "regression") {
      const category = row.candidate.expected;
      map.set(category, [...(map.get(category) || []), row]);
    }
  return [...map].sort((a, b) => b[1].length - a[1].length);
}
