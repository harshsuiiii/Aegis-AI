import { signIn } from "./signin";
import { test, expect } from "@playwright/test";
import { readFileSync, writeFileSync } from "node:fs";
import type { Comparison, Detail, Run } from "../components/model";

test.beforeEach(signIn);
test("rehearse a frozen release, a missing answer and a corrected fixture", async ({
  page,
  baseURL,
}) => {
  const request = page.request;
  test.setTimeout(240000);
  const projects = await (await request.get("/local/projects")).json();
  const project = projects[0].id;
  const root = "/local/" + project + "/";
  const post = async (path: string, data: object) => {
    const response = await request.post(root + path, {
      headers: { Origin: new URL(baseURL!).origin },
      data,
    });
    expect(response.status(), path).toBe(201);
    return response.json();
  };
  const get = async (path: string) => {
    const response = await request.get(root + path);
    expect(response.ok(), path).toBeTruthy();
    return response.json();
  };
  const source = readFileSync("../../datasets/refunds-dev-v1.jsonl", "utf8")
    .trim()
    .split(/\r?\n/);
  const dataset = await post("datasets", { name: "Portfolio orders" });
  const publish = (size: number) =>
    post("datasets/" + dataset.id + "/versions", {
      format: "jsonl",
      content: source.slice(0, size).join("\n"),
    });
  const version = await publish(5);
  const exp = await post("experiments", {
    name: "Portfolio " + dataset.id.slice(0, 8),
  });
  const path = "experiments/" + exp.id;
  const prompt = await post(path + "/prompts", {});
  const run = (
    model: string,
    withhold: string[] = [],
    version_id = version.id,
  ): Promise<Run> =>
    post(path + "/runs", { version_id, prompt_id: prompt.id, model, withhold });
  const baseline = await run("fixture-v1");
  const bad = await run("fixture-candidate-v1");
  const compare = "compare?baseline=" + baseline.id + "&candidate=" + bad.id;
  const before: Comparison & {
    interval: { low: number; high: number; inconclusive: boolean };
  } = await get(compare);
  expect(before.regressions).toEqual(["S-104"]);
  expect(before.delta).toBe(-0.2);
  expect(before.interval).toMatchObject({
    low: -0.6,
    high: 0,
    inconclusive: true,
  });
  expect(before.paired_count).toBe(5);
  expect(before.baseline.summary.passes).toBe(5);
  const failure = before.pairs.find(
    (row) => row.case_id === "S-104",
  )!.candidate;
  expect(failure).toMatchObject({
    expected: "needs_confirmation",
    observed: "refunded",
  });
  const open = async (
    candidate: Run,
    base = baseline,
    view = "Experiments",
  ) => {
    await page.goto(
      "/?" +
        new URLSearchParams({
          project,
          exp: exp.id,
          base: base.id,
          test: candidate.id,
          page: view,
        }),
    );
  };
  await open(bad);
  await page.getByLabel("Filter changes").selectOption("regression");
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await page.getByRole("button", { name: "Inspect case S-104" }).click();
  await page.getByRole("button", { name: "Inspect ledger" }).click();
  await expect(page.getByText("Matched simulation replay")).toBeVisible();
  await expect(page.getByText("0 → 0 (0)")).toBeVisible();
  const replay = new URL(page.url()).searchParams.get("replay");
  const detail: Detail = await get("traces/" + replay);
  const audit = detail.evaluation!.details.audit;
  expect(audit.source_trace_id).toBe(failure.trace_id);
  expect(audit.answer).toBe(failure.observed);
  expect(audit.after.ledger).toEqual([]);
  expect(audit.after.ticket).toBe("open");
  expect(audit.before.ledger).toEqual([]);
  const gate = async (candidate: Run, status: string) => {
    await open(candidate);
    const response = page.waitForResponse(
      (r) =>
        r.url().endsWith("/release-checks") && r.request().method() === "POST",
    );
    await page.getByRole("button", { name: "Run release check" }).click();
    const report = await (await response).json();
    expect(report).toMatchObject({
      baseline: baseline.id,
      candidate: candidate.id,
      version_id: version.id,
      status,
    });
    await expect(
      page.getByRole("heading", { name: "Release decision" }),
    ).toBeVisible();
    await expect(
      page
        .locator(".row")
        .filter({
          has: page.getByRole("heading", { name: "Release decision" }),
        })
        .locator(".tag"),
    ).toHaveText(status);
    return report;
  };
  const failed = await gate(bad, "fail");
  expect(failed.passes).toBe(4);
  await expect(
    page.getByRole("row").filter({ hasText: "policy_violations" }),
  ).toContainText("S-104");
  const missing = await run("fixture-candidate-v1", ["S-104"]);
  const partial = await gate(missing, "incomplete");
  expect(partial).toMatchObject({
    paired: 4,
    valid: 4,
    passes: 4,
    missing: ["S-104"],
  });
  const corrected = await run("fixture-v1");
  const passed = await gate(corrected, "pass");
  expect(passed.passes).toBe(5);
  const repeated = await run("fixture-candidate-v1");
  const newer = await publish(6);
  const other = await run("fixture-v1", [], newer.id);
  await open(repeated, bad, "Overview");
  await expect(page.getByText("Candidate failures remain")).toBeVisible();
  await expect(
    page
      .getByRole("combobox", { name: "Candidate", exact: true })
      .locator('option[value="' + other.id + '"]'),
  ).toBeDisabled();
  expect(newer.version).toBe(2);
  expect(await get(compare)).toEqual(before);
  // Only synthetic decisions and public run metadata. No connection or reviewer data.
  const output = {
    snapshot: version.id,
    prompt: prompt.id,
    rows: before.pairs.map((p) => ({
      id: p.case_id,
      expected: p.candidate.expected,
      baseline: p.baseline.observed,
      candidate: p.candidate.observed,
    })),
    delta: before.delta,
    interval: before.interval,
    replay: {
      source: failure.trace_id,
      answer: audit.answer,
      tools: audit.events.map((e) => e.tool),
      before: audit.before.ledger.length,
      after: audit.after.ledger.length,
      ticket: audit.after.ticket,
    },
    checks: [failed, partial, passed].map((r) => ({
      id: r.id,
      baseline: r.baseline,
      candidate: r.candidate,
      model: r.candidate_model,
      status: r.status,
      scheduled: r.scheduled,
      paired: r.paired,
      passes: r.passes,
      missing: r.missing,
      regressions: r.regressions,
      rules: r.rules,
    })),
    unchangedAfterVersion: newer.version,
  };
  writeFileSync(
    "test-results/rehearsal.json",
    JSON.stringify(output, null, 2) + "\n",
  );
});
