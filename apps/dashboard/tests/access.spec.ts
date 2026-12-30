import { test, expect } from "@playwright/test";
import { credentials } from "./signin";
test("anonymous demo uses only static evidence", async ({ page, baseURL }) => {
  const calls: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/local/") || r.url().includes("/api/"))
      calls.push(r.url());
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/demo");
  await expect(page.getByText(/Refunds 0/)).toBeVisible();
  await page.getByRole("button", { name: /S-101/ }).click();
  await expect(page.getByText("S-101 · Evidence")).toBeVisible();
  await page.getByText("Missing answer").click();
  await expect(page.getByText("4 paired")).toBeVisible();
  await page.getByText("Corrected answer").click();
  await expect(page.getByText("5/5 passed")).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  expect(calls).toEqual([]);
  expect((await page.request.get("/local/projects")).status()).toBe(401);
  expect(
    (
      await page.request.post(
        "/local/00000000-0000-4000-8000-000000000000/simulations",
        { headers: { Origin: new URL(baseURL!).origin }, data: {} },
      )
    ).status(),
  ).toBe(401);
});
test("session cookie, CSRF and logout", async ({ page }) => {
  const { username, password } = credentials();
  await page.goto("/");
  await expect(
    page.getByRole("link", { name: /read-only demo/ }),
  ).toHaveAttribute("href", "/demo");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText(username, { exact: true })).toBeVisible();
  const cookie = (await page.context().cookies()).find(
    (c) => c.name === "aegis-local",
  );
  expect(cookie?.httpOnly).toBe(true);
  expect(cookie?.sameSite).toBe("Strict");
  expect(cookie?.path).toBe("/local");
  expect(
    (
      await page.request.post("/local/auth/logout", {
        headers: { Origin: "https://untrusted.invalid" },
      })
    ).status(),
  ).toBe(403);
  expect((await page.request.post("/local/auth/logout")).status()).toBe(403);
  expect((await page.request.get("/local/projects")).status()).toBe(200);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Password")).toBeVisible();
  expect((await page.request.get("/local/projects")).status()).toBe(401);
});

for (const role of ["viewer", "editor"]) {
  const username = process.env["AEGIS_" + role.toUpperCase() + "_USER"];
  const password = process.env["AEGIS_" + role.toUpperCase() + "_PASSWORD"];
  if (username && password)
    test(
      role + " navigation and direct requests",
      async ({ page, baseURL }) => {
        const headers = { Origin: new URL(baseURL!).origin };
        const login = await page.request.post("/local/auth/login", {
          headers,
          data: { username, password },
        });
        expect(login.status()).toBe(200);
        await page.goto("/?page=Settings");
        await expect(page.getByText("Regression detected")).toBeVisible();
        await expect(
          page.getByRole("button", { name: "Settings" }),
        ).toHaveCount(0);
        await page.getByRole("navigation").getByText("Experiments").click();
        await expect(page.getByRole("button", { name: "New run" })).toHaveCount(
          role === "viewer" ? 0 : 1,
        );
        const projects = await (
          await page.request.get("/local/projects")
        ).json();
        const root = "/local/" + projects[0].id;
        expect((await page.request.get(root + "/keys")).status()).toBe(403);
        const write = await page.request.post(root + "/datasets/preview", {
          headers,
          data: { format: "jsonl", content: "bad" },
        });
        expect(write.status()).toBe(role === "viewer" ? 403 : 422);
      },
    );
}
