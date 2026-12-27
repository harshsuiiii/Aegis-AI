import { test } from "node:test";
import assert from "node:assert/strict";
import {
  outcome,
  pct,
  groups,
  visible,
  type Pair,
} from "../components/model.ts";
test("missing evidence cannot clear the assessment", () => {
  assert.equal(
    outcome({ regressions: [], complete: false }),
    "Incomplete evidence",
  );
  assert.equal(
    outcome({ regressions: ["S-104"], complete: true }),
    "Regression detected",
  );
  assert.equal(outcome({ regressions: [], complete: true }), "No regressions");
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
