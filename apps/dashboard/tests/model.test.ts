import { test } from "node:test";
import assert from "node:assert/strict";
import {
  compatible,
  type Run,
  outcome,
  pct,
  groups,
  visible,
  type Pair,
} from "../components/model.ts";
test("missing evidence cannot clear the assessment", () => {
  assert.equal(
    outcome({ regressions: [], complete: false, pairs: [] }),
    "Incomplete evidence",
  );
  assert.equal(
    outcome({ regressions: ["S-104"], complete: true, pairs: [] }),
    "Regression detected",
  );
  assert.equal(
    outcome({
      regressions: [],
      complete: true,
      pairs: [{ candidate: { verdict: "pass" } } as Pair],
    }),
    "No regressions",
  );
  assert.equal(pct(null), "—");
  assert.equal(pct(0), "0%");
});
test("case search intersects change filter and groups by expected decision", () => {
  const rows = [
    ["S-101", "unchanged", "refunded"],
    ["S-102", "regression", "ineligible"],
    ["S-103", "regression", "refunded"],
    ["S-104", "regression", "refunded"],
  ].map(
    ([case_id, change, expected]) =>
      ({ case_id, change, candidate: { expected } }) as Pair,
  );
  assert.equal(groups(rows)[0][1].length, 2);
  assert.deepEqual(visible(rows, "regression", "s-104"), [rows[3]]);
  assert.equal(visible(rows, "unchanged", "104").length, 0);
});

test("unchanged failures still need review", () => {
  const sameFailure = {
    change: "unchanged",
    candidate: { verdict: "fail" },
  } as Pair;
  assert.equal(
    outcome({ complete: true, regressions: [], pairs: [sameFailure] }),
    "Candidate failures remain",
  );
});

test("comparison requires distinct runs, same snapshot and case selection", () => {
  const run = (id: string, version_id: string, case_ids: string[]) =>
    ({ id, version_id, manifest: { case_ids } }) as Run;
  const base = run("a", "v1", ["S-101"]);
  assert.equal(compatible(base, base), false);
  assert.equal(compatible(base, run("b", "v2", ["S-101"])), false);
  assert.equal(compatible(base, run("b", "v1", ["S-102"])), false);
  assert.equal(compatible(base, run("b", "v1", ["S-101", "S-102"])), false);
  assert.equal(compatible(base, run("b", "v1", ["S-101"])), true);
});
