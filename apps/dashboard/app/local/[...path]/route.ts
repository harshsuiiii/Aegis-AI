import { readFile } from "node:fs/promises";
import { z } from "zod";
import { NextRequest } from "next/server";

const config = z.object({
  owner: z.string(),
  projects: z.array(
    z.object({
      id: z.uuid(),
      read: z.string(),
      write: z.string(),
      readId: z.uuid(),
      writeId: z.uuid(),
    }),
  ),
});
const packaged = process.env.AEGIS_PACKAGED === "1";
const base = packaged
  ? "http://api:8000/api/v1/"
  : "http://127.0.0.1:18081/api/v1/";
const port = packaged ? 23001 : 13001;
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
function fail(message: string, status: number) {
  return Response.json({ message }, { status });
}
async function proxy(
  req: NextRequest,
  ctx: { params: Promise<{ path: string[] }> },
) {
  const host = req.headers.get("host");
  if (
    !host ||
    ![`127.0.0.1:${port}`, `localhost:${port}`].includes(host) ||
    req.headers.get("sec-fetch-site") === "cross-site" ||
    (req.method !== "GET" && req.headers.get("origin") !== "http://" + host)
  )
    return fail("Local requests only.", 403);
  try {
    const { owner, projects } = config.parse(
      JSON.parse(
        packaged
          ? await readFile("/private/dashboard.json", "utf8")
          : process.env.AEGIS_DASHBOARD || "{}",
      ),
    );
    const [pid, ...parts] = (await ctx.params).path;
    const path = parts.join("/");
    const call = (url: string, token: string, init: RequestInit = {}) =>
      fetch(base + url, {
        ...init,
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(30000),
        headers: { ...init.headers, Authorization: "Bearer " + token },
      });
    if (pid === "projects" && !path && req.method === "GET") {
      const list = [];
      for (const p of projects) {
        const res = await call("projects/" + p.id, owner);
        if (res.status === 404) continue;
        if (!res.ok) return fail("Cannot open workspace.", res.status);
        const { name } = await res.json();
        list.push({ id: p.id, name });
      }
      return Response.json(list);
    }
    const project = projects.find((p) => p.id === pid);
    if (!project || !paths[req.method]?.test(path))
      return fail("Unavailable.", 404);
    const settings = path === "project" || path.startsWith("keys");
    const token =
      settings ||
      path.startsWith("regressions/") ||
      (path.startsWith("policies") && req.method === "POST")
        ? owner
        : req.method === "GET" || path.startsWith("analysis/")
          ? project.read
          : project.write;
    if (
      req.method === "DELETE" &&
      [project.readId, project.writeId].includes(parts[1])
    )
      return fail("Dashboard connection keys are protected.", 409);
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
    if (response.status === 204) return new Response(null, { status: 204 });
    if (response.ok && path === "keys") {
      const data = await response.json();
      return Response.json({
        ...data,
        items: data.items.map((k: { id: string }) => ({
          ...k,
          connection: [project.readId, project.writeId].includes(k.id),
        })),
      });
    }
    return new Response(response.body, {
      status: response.status,
      headers: {
        "Cache-Control": "no-store",
        "Content-Type":
          response.headers.get("content-type") || "application/json",
        "Content-Disposition":
          response.headers.get("content-disposition") || "inline",
      },
    });
  } catch {
    return fail(
      "Dashboard unavailable. Check the local API and dashboard configuration.",
      503,
    );
  }
}
export { proxy as GET, proxy as POST, proxy as PATCH, proxy as DELETE };
