import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
const packaged = process.env.AEGIS_PACKAGED === "1";
const base = packaged
  ? "http://api:8000/api/v1/"
  : `http://127.0.0.1:${Number(process.env.AEGIS_LOCAL_API_PORT || 18081)}/api/v1/`;
const port = packaged
  ? 23001
  : Number(process.env.AEGIS_LOCAL_DASHBOARD_PORT || 13001);
const id = "[0-9a-f-]{36}";
const paths: Record<string, RegExp> = {
  GET: new RegExp(
    "^(traces(/" +
      id +
      "(/analysis)?)?|regressions|release-checks|evaluations|datasets(/" +
      id +
      "/versions)?|experiments(/" +
      id +
      "/(runs|prompts))?|policies|compare|reviews|jobs/" +
      id +
      "|keys|project)$",
  ),
  POST: new RegExp(
    "^(analysis/(recommend|guardrails|drift)|regressions/" +
      id +
      "/review|release-checks|datasets(/preview|/" +
      id +
      "/versions)?|experiments(/" +
      id +
      "/(runs|prompts))?|policies(/validate)?|reviews|simulations|traces/" +
      id +
      "/(replay|propose)|jobs/" +
      id +
      "/cancel)$",
  ),
  PATCH: /^project$/,
  DELETE: new RegExp("^keys/" + id + "$"),
};

const noStore = { "Cache-Control": "private, no-store", Vary: "Cookie" };
function fail(message: string, status: number) {
  return NextResponse.json({ message }, { status, headers: noStore });
}

// A configured origin must be a bare HTTPS origin. Do not infer trust from forwarded headers.
function allowedOrigin(host: string, configured: string) {
  if (!configured)
    return [`127.0.0.1:${port}`, `localhost:${port}`].includes(host)
      ? "http://" + host
      : null;
  return configured === "https://" + host &&
    new URL(configured).origin === configured
    ? configured
    : null;
}
async function proxy(
  req: NextRequest,
  ctx: { params: Promise<{ path: string[] }> },
) {
  try {
    if (process.env.AEGIS_DEMO_ONLY === "1") return fail("Demo only.", 403);
    const configured = process.env.AEGIS_PUBLIC_ORIGIN || "";
    const origin = allowedOrigin(req.headers.get("host") || "", configured);
    if (
      !origin ||
      req.headers.get("sec-fetch-site") === "cross-site" ||
      (req.method !== "GET" && req.headers.get("origin") !== origin)
    )
      return fail("Origin rejected.", 403);
    const secure = !!configured;
    const cookie = secure ? "__Host-aegis" : "aegis-local";
    const options = {
      secure,
      httpOnly: true,
      sameSite: "strict" as const,
      path: secure ? "/" : "/local",
    };
    const [pid, ...parts] = (await ctx.params).path;
    const path = parts.join("/");
    const token = req.cookies.get(cookie)?.value || "";
    const call = (url: string, bearer: string, init: RequestInit = {}) =>
      fetch(base + url, {
        ...init,
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(30000),
        headers: {
          ...init.headers,
          ...(bearer ? { Authorization: "Bearer " + bearer } : {}),
        },
      });
    if (pid === "auth" && path === "login" && req.method === "POST") {
      if (
        !req.headers.get("content-type")?.startsWith("application/json") ||
        !Number(req.headers.get("content-length")) ||
        Number(req.headers.get("content-length")) > 4096
      )
        return fail("Invalid login request.", 400);
      const credentials = z
        .object({
          username: z.string().trim().toLowerCase().max(64),
          password: z.string().min(1).max(256),
        })
        .strict()
        .safeParse(await req.json().catch(() => null));
      if (!credentials.success) return fail("Invalid credentials.", 401);
      const res = await call("auth/login", "", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(credentials.data),
      });
      if (res.status === 429)
        return fail("Too many attempts. Try again later.", 429);
      if (res.status >= 500) return fail("Sign-in unavailable.", 503);
      if (!res.ok) return fail("Invalid credentials.", 401);
      const auth = z
        .object({
          token: z.string().regex(/^ses_[A-Za-z0-9_-]{43}$/),
          expires_in: z.number().int().positive(),
        })
        .parse(await res.json());
      const reply = NextResponse.json({ success: true }, { headers: noStore });
      reply.cookies.set(cookie, auth.token, {
        ...options,
        maxAge: auth.expires_in,
      });
      return reply;
    }
    // No caller-provided authorization headers, owner credentials or project keys.
    if (!/^ses_[A-Za-z0-9_-]{43}$/.test(token))
      return fail("Sign in required.", 401);
    if (pid === "auth" && path === "logout" && req.method === "POST") {
      const res = await call("auth/logout", token, { method: "POST" });
      if (!res.ok && res.status !== 401)
        return fail("Sign-out unavailable.", 503);
      const reply = new NextResponse(null, { status: 204, headers: noStore });
      reply.cookies.set(cookie, "", { ...options, maxAge: 0 });
      return reply;
    }
    if (
      req.method === "GET" &&
      ((pid === "projects" && !path) || (pid === "auth" && path === "session"))
    ) {
      const res = await call(
        pid === "projects" ? "auth/projects" : "auth/session",
        token,
      );
      return new Response(res.body, {
        status: res.status,
        headers: { ...noStore, "Content-Type": "application/json" },
      });
    }
    if (!z.uuid().safeParse(pid).success || !paths[req.method]?.test(path))
      return fail("Unavailable.", 404);
    const project = { id: pid };
    const settings = path === "project" || path.startsWith("keys");
    const params = new URLSearchParams();
    for (const key of [
      "limit",
      "cursor",
      "status",
      "model",
      "baseline",
      "candidate",
      "format",
      "reviewer",
      "queued",
    ]) {
      const value = req.nextUrl.searchParams.get(key);
      if (value !== null) params.set(key, value);
    }
    if (!settings) params.set("project_id", project.id);
    const target = settings
      ? "projects/" + pid + (path === "project" ? "" : "/" + path)
      : path;
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    if (path.endsWith("/runs") && req.method === "POST")
      headers["Idempotency-Key"] =
        req.headers.get("Idempotency-Key") || crypto.randomUUID();
    const response = await call(target + "?" + params, token, {
      method: req.method,
      headers,
      body: ["PATCH", "POST"].includes(req.method)
        ? await req.text()
        : undefined,
    });

    if (response.status === 204)
      return new Response(null, { status: 204, headers: noStore });
    return new Response(response.body, {
      status: response.status,
      headers: {
        ...noStore,
        "Content-Type":
          response.headers.get("content-type") || "application/json",
        "Content-Disposition":
          response.headers.get("content-disposition") || "inline",
      },
    });
  } catch {
    return fail("Dashboard unavailable. Check the API connection.", 503);
  }
}
export { proxy as GET, proxy as POST, proxy as PATCH, proxy as DELETE };
