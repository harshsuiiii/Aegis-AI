"use client";
import { useEffect, useState, type ReactNode, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ShieldCheck, ArrowRight } from "lucide-react";

export type Identity = {
  username: string;
  role: "viewer" | "editor" | "admin";
};
export function Access({
  children,
}: {
  children: (user: Identity, logout: () => void) => ReactNode;
}) {
  const [user, setUser] = useState<Identity | null>(),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const cache = useQueryClient();
  useEffect(() => {
    const controller = new AbortController();
    const expired = () => {
      cache.clear();
      setUser(null);
      setError("Session ended. Please sign in again.");
    };
    const changed = (event: StorageEvent) => {
      if (event.key === "aegis-auth") location.reload();
    };
    const restored = (event: PageTransitionEvent) => {
      if (event.persisted) location.reload();
    };
    window.addEventListener("aegis-expired", expired);
    window.addEventListener("storage", changed);
    window.addEventListener("pageshow", restored);
    fetch("/local/auth/session", {
      cache: "no-store",
      signal: controller.signal,
    })
      .then(async (response) => {
        if (response.status === 401) return null;
        if (!response.ok) throw new Error();
        return response.json();
      })
      .then((identity) => {
        if (!controller.signal.aborted) setUser(identity);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setUser(null);
          setError("Workspace unavailable. You can still explore the demo.");
        }
      });
    return () => {
      controller.abort();
      window.removeEventListener("aegis-expired", expired);
      window.removeEventListener("storage", changed);
      window.removeEventListener("pageshow", restored);
    };
  }, [cache]);
  useEffect(() => {
    if (!user) return;
    let timer: number;
    function reset() {
      clearTimeout(timer);
      timer = window.setTimeout(() => void signOut(), 30 * 60 * 1000);
    }
    reset();
    window.addEventListener("keydown", reset);
    window.addEventListener("pointerdown", reset);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("keydown", reset);
      window.removeEventListener("pointerdown", reset);
    };
  }, [user]);
  function refresh() {
    cache.clear();
    try {
      localStorage.setItem("aegis-auth", crypto.randomUUID());
    } finally {
      location.replace("/");
    }
  }
  async function signOut() {
    setUser(null);
    cache.clear();
    setBusy(true);
    setError("");
    try {
      const res = await fetch("/local/auth/logout", { method: "POST" });
      if (!res.ok && res.status !== 401) throw new Error();
      refresh();
    } catch {
      setError(
        "Sign-out could not be confirmed. Retry before leaving this device.",
      );
      setBusy(false);
    }
  }
  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/local/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(form)),
      });
      if (response.ok) {
        refresh();
        return;
      }
      setError(
        response.status === 429
          ? "Too many attempts. Please wait five minutes."
          : response.status === 401
            ? "Incorrect username or password."
            : "Sign-in unavailable. Try again later.",
      );
    } catch {
      setError("Could not reach the workspace.");
    } finally {
      setBusy(false);
    }
  }
  if (user) return children(user, signOut);
  return (
    <div className="access">
      <section className="card pad stack">
        <div className="row wordmark">
          <ShieldCheck /> AegisAI
        </div>
        <h1>Workspace sign-in</h1>
        {error && <p role="alert">{error}</p>}
        {error.startsWith("Sign-out") ? (
          <button onClick={signOut}>Retry sign-out</button>
        ) : user === undefined ? (
          <p role="status">Checking session…</p>
        ) : (
          <form className="stack" onSubmit={signIn}>
            <label>
              Username
              <input
                name="username"
                required
                maxLength={64}
                autoComplete="username"
                autoCapitalize="none"
              />
            </label>
            <label>
              Password
              <input
                name="password"
                type="password"
                required
                maxLength={256}
                autoComplete="current-password"
              />
            </label>
            <button className="primary" disabled={busy}>
              Sign in
            </button>
          </form>
        )}
        <div className="invitation">
          <h2>Reviewing this project?</h2>
          <p>
            Follow a refund error from a model response to a blocked release. No
            account needed.
          </p>
          <a href="/demo">
            Explore read-only demo <ArrowRight size={16} />
          </a>
        </div>
      </section>
    </div>
  );
}
