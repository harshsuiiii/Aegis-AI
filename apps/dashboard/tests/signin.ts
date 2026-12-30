import { expect, type Page } from "@playwright/test";
export function credentials() {
  const username = process.env.AEGIS_TEST_USER,
    password = process.env.AEGIS_TEST_PASSWORD;
  if (!username || !password)
    throw new Error(
      "Provide a disposable AEGIS_TEST_USER and AEGIS_TEST_PASSWORD.",
    );
  return { username, password };
}
export async function signIn({
  page,
  baseURL,
}: {
  page: Page;
  baseURL: string | undefined;
}) {
  const response = await page.request.post("/local/auth/login", {
    headers: { Origin: new URL(baseURL!).origin },
    data: credentials(),
  });
  expect(response.status()).toBe(200);
  expect(await response.json()).toEqual({ success: true });
}
