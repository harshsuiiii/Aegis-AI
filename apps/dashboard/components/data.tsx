"use client";
import { createContext, useContext } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import type { Named } from "./model";
export type Nav = (values: Record<string, string>, replace?: boolean) => void;
export const Context = createContext<{
  role: "viewer" | "admin" | "editor";
  project: Named;
  go: Nav;
  q: URLSearchParams;
}>({
  role: "viewer",
  project: { id: "", name: "" },
  go: () => {},
  q: new URLSearchParams(),
});
export const useWorkspace = () => useContext(Context);
export async function request<T>(
  url: string,
  options?: RequestInit,
): Promise<T> {
  const res = await fetch("/local/" + url, options);
  if (res.status === 401) window.dispatchEvent(new Event("aegis-expired"));
  if (!res.ok) {
    const data = await res.json().catch(() => ({}));
    throw new Error(
      data.row
        ? "Row " + data.row + " · " + data.reason
        : res.status === 409
          ? "Conflict. Check the selection or revision and refresh."
          : data.message || "Request failed. Try again.",
    );
  }
  return res.status === 204 ? (undefined as T) : res.json();
}
export function useData<T>(
  path: string,
  enabled = true,
  poll?: (data: T) => boolean,
) {
  const { project } = useWorkspace();
  return useQuery({
    queryKey: [project.id, path],
    queryFn: () => request<T>(project.id + "/" + path),
    enabled: !!project.id && enabled,
    refetchInterval: (query) =>
      poll && query.state.data && poll(query.state.data) ? 2000 : false,
  });
}
export function useList<T>(path: string, enabled = true) {
  const { project } = useWorkspace();
  return useQuery({
    queryKey: [project.id, "list", path],
    enabled: enabled && !!project.id,
    queryFn: async () => {
      let cursor: string | null = null;
      const rows: T[] = [];
      do {
        const params = new URLSearchParams({ limit: "100" });
        if (cursor) params.set("cursor", cursor);
        const page: { items: T[]; next_cursor: string | null } = await request(
          project.id + "/" + path + (path.includes("?") ? "&" : "?") + params,
        );
        rows.push(...page.items);
        cursor = page.next_cursor;
      } while (cursor);
      return rows;
    },
  });
}
export function useAction<T = unknown>(onDone?: (result: T) => void) {
  const { project } = useWorkspace();
  const cache = useQueryClient();
  return useMutation({
    mutationFn: ({
      path,
      body,
      method = "POST",
      key,
    }: {
      path: string;
      body?: unknown;
      method?: string;
      key?: string;
    }) =>
      request<T>(project.id + "/" + path, {
        method,
        headers: {
          "Content-Type": "application/json",
          ...(key ? { "Idempotency-Key": key } : {}),
        },
        body: JSON.stringify(body),
      }),
    onSuccess: (result) => {
      void cache.invalidateQueries({ queryKey: [project.id] });
      onDone?.(result);
    },
  });
}
export function Notice({
  query,
  empty,
}: {
  query: {
    isLoading?: boolean;
    isPending?: boolean;
    error: Error | null;
    refetch?: () => unknown;
  };
  empty?: string;
}) {
  if (query.error)
    return (
      <div className="notice error" role="alert">
        {query.error.message}{" "}
        {query.refetch && (
          <button onClick={() => query.refetch?.()}>Retry</button>
        )}
      </div>
    );
  if (query.isLoading || query.isPending)
    return (
      <div className="notice" role="status">
        Loading…
      </div>
    );
  return empty ? <div className="notice">{empty}</div> : null;
}
