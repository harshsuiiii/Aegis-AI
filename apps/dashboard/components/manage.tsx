"use client";
import { useState } from "react";
import { useQueryClient, useMutation } from "@tanstack/react-query";
import { FileUp, LockKeyhole, ShieldCheck } from "lucide-react";
import { Notice, useWorkspace, useAction, useList, request } from "./data";
import { human, type Named, type Version, type Key } from "./model";

type Preview = {
  size: number;
  sample: { case_id: string; decision: string }[];
};
export function Datasets() {
  const { project } = useWorkspace();
  const cache = useQueryClient();
  const list = useList<Named>("datasets");
  const [choice, choose] = useState("");
  const [name, rename] = useState("");
  const [content, setContent] = useState("");
  const [format, setFormat] = useState("jsonl");
  const preview = useAction<Preview>();
  const versions = useList<Version>(
    "datasets/" + choice + "/versions",
    !!choice,
  );
  const freeze = useMutation({
    mutationFn: async () => {
      const post = <T,>(path: string, body: object) =>
        request<T>(project.id + "/" + path, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
      const id = choice || (await post<Named>("datasets", { name })).id;
      const version = await post<Version>("datasets/" + id + "/versions", {
        format,
        content,
      });
      return { id, version };
    },
    onSuccess: async ({ id }) => {
      choose(id);
      preview.reset();
      await cache.invalidateQueries({ queryKey: [project.id] });
    },
  });
  return (
    <>
      <div className="title">
        <div>
          <h1>Datasets</h1>
          <p>Preview synthetic CSV or JSONL, then freeze a version.</p>
        </div>
      </div>
      <div className="split">
        <section className="card pad stack">
          <h2>Import cases</h2>
          <Notice query={list} />
          <label>
            Dataset
            <select
              value={choice}
              onChange={(e) => {
                choose(e.target.value);
                freeze.reset();
              }}
            >
              <option value="">Create new dataset</option>
              {list.data?.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
            </select>
          </label>
          {!choice && (
            <label>
              New dataset name
              <input
                maxLength={100}
                value={name}
                onChange={(e) => rename(e.target.value)}
              />
            </label>
          )}
          <label>
            Format
            <select
              value={format}
              onChange={(e) => {
                setFormat(e.target.value);
                preview.reset();
              }}
            >
              <option value="jsonl">JSONL</option>
              <option value="csv">CSV</option>
            </select>
          </label>
          <label>
            Synthetic file
            <input
              type="file"
              accept=".csv,.jsonl"
              onChange={async (e) => {
                const file = e.target.files?.[0];
                if (file) {
                  preview.reset();
                  setFormat(file.name.endsWith(".csv") ? "csv" : "jsonl");
                  setContent(await file.text());
                }
              }}
            />
          </label>
          <label>
            Import text
            <textarea
              rows={6}
              value={content}
              onChange={(e) => {
                setContent(e.target.value);
                preview.reset();
                freeze.reset();
              }}
            />
          </label>
          <button
            disabled={!content.trim() || preview.isPending}
            onClick={() =>
              preview.mutate({
                path: "datasets/preview",
                body: { content, format },
              })
            }
          >
            <FileUp />
            Preview import
          </button>
          <Notice query={preview} />
          {preview.data && (
            <>
              <strong>{preview.data.size} valid records</strong>
              {preview.data.sample.map((row) => (
                <div className="row" key={row.case_id}>
                  {row.case_id}
                  <span>{human(row.decision)}</span>
                </div>
              ))}
              <button
                className="primary"
                disabled={(!choice && !name.trim()) || freeze.isPending}
                onClick={() => freeze.mutate()}
              >
                Freeze version
              </button>
            </>
          )}
          <Notice query={freeze} />
          {freeze.data && (
            <p role="status">Version {freeze.data.version.version} saved.</p>
          )}
        </section>
        <section className="card pad stack">
          <h2>Frozen snapshots</h2>
          {!choice ? (
            <p>Select a dataset to inspect its versions.</p>
          ) : (
            <Notice
              query={versions}
              empty={!versions.data?.length ? "No versions." : undefined}
            />
          )}
          {versions.data
            ?.slice()
            .sort((a, b) => b.version - a.version)
            .map((v) => (
              <article className="inset" key={v.id}>
                <b>
                  Version {v.version} · {v.size} cases
                </b>
                {Object.entries(v.counts).map(([k, n]) => (
                  <div className="row" key={k}>
                    {human(k)}
                    <span>{n}</span>
                  </div>
                ))}
              </article>
            ))}
        </section>
      </div>
    </>
  );
}
type Policy = {
  version: number;
  input: { name: string; action: string }[];
  output: { name: string; action: string }[];
};
type Probe = {
  stage: string;
  name: string;
  tp: number;
  fp: number;
  fn: number;
  tn: number;
};
export function Guardrails() {
  const policies = useList<Policy>("policies");
  const [yaml, edit] = useState<string | null>(null);
  const version = (policies.data?.[0]?.version || 0) + 1;
  const source =
    yaml ??
    "version: " +
      version +
      "\ninput:\n  - name: pii_detection\n    action: redact\n  - name: toxicity\n    threshold: 0.85\n    action: escalate\noutput:\n  - name: schema_validation\n    action: block\n  - name: approval\n    action: escalate";
  const check = useAction<{ version: number; probes: Probe[] }>();
  const save = useAction<Policy>(() => {
    check.reset();
    edit(null);
  });
  return (
    <>
      <div className="title">
        <div>
          <h1>Guardrails</h1>
          <p>Test a policy on labeled development probes before activation.</p>
        </div>
      </div>
      <div className="split">
        <section className="card pad stack">
          <h2>Policy editor</h2>
          <label>
            YAML draft
            <textarea
              rows={16}
              disabled={check.isPending || save.isPending}
              value={source}
              onChange={(e) => {
                edit(e.target.value);
                check.reset();
                save.reset();
              }}
            />
          </label>
          <button
            onClick={() =>
              check.mutate({
                path: "policies/validate",
                body: { yaml: source },
              })
            }
            disabled={check.isPending}
          >
            <ShieldCheck />
            Validate policy
          </button>
          <Notice query={check} />
          {check.data && (
            <>
              <h3>Independent rule probes</h3>
              <p>
                False positives flag allowed examples. Misses are violations
                that passed.
              </p>
              {check.data.probes.map((p) => (
                <article key={p.stage + p.name} className="inset">
                  <strong>
                    {p.stage} · {human(p.name)}
                  </strong>
                  <p>
                    {p.fp} false positive{p.fp === 1 ? "" : "s"} · {p.fn} missed
                    · {p.fp + p.fn + p.tp + p.tn} examples
                  </p>
                </article>
              ))}
              {check.data.version !== version ? (
                <p>Use version {version} to activate.</p>
              ) : (
                <button
                  className="primary"
                  disabled={save.isPending}
                  onClick={() => {
                    if (
                      confirm(
                        "Activate this version for all future generation requests in this project?",
                      )
                    )
                      save.mutate({ path: "policies", body: { yaml: source } });
                  }}
                >
                  Activate version {version}
                </button>
              )}
            </>
          )}
          <Notice query={save} />
          {save.data && (
            <p role="status">Policy version {save.data.version} activated.</p>
          )}
        </section>
        <section className="card pad stack">
          <h2>Policy history</h2>
          <Notice
            query={policies}
            empty={
              !policies.data?.length
                ? "No published version. Built-in masking applies."
                : undefined
            }
          />
          {policies.data?.map((p, i) => (
            <details key={p.version} open={!i}>
              <summary>
                Version {p.version} {i === 0 && "· Active"}
              </summary>
              <pre>{JSON.stringify(p, null, 2)}</pre>
            </details>
          ))}
        </section>
      </div>
    </>
  );
}
export function Preferences() {
  const { project } = useWorkspace();
  const cache = useQueryClient();
  const keys = useList<Key>("keys");
  const rename = useAction(() => {
    void cache.invalidateQueries({ queryKey: ["projects"] });
  });
  const revoke = useAction();
  return (
    <>
      <div className="title">
        <div>
          <h1>Settings</h1>
          <p>Manage the selected project and its access keys.</p>
        </div>
      </div>
      <form
        className="card pad stack"
        onSubmit={(e) => {
          e.preventDefault();
          rename.mutate({
            path: "project",
            method: "PATCH",
            body: { name: new FormData(e.currentTarget).get("name") },
          });
        }}
      >
        <label>
          Project name
          <input
            required
            name="name"
            maxLength={100}
            defaultValue={project.name}
          />
        </label>
        <small className="mono">{project.id}</small>
        <button disabled={rename.isPending}>Save name</button>
        <Notice query={rename} />
        {rename.isSuccess && <span role="status">Project updated.</span>}
      </form>
      <section className="card pad stack">
        <h2>Active keys</h2>
        <p>
          Only prefixes are shown. Dashboard connection keys must be rotated
          through the owner API.
        </p>
        <Notice query={keys} />
        <Notice query={revoke} />
        {keys.data?.map((k) => (
          <div key={k.id} className="row">
            <b className="mono">{k.prefix}…</b>
            <span>{k.scope}</span>
            {k.connection ? (
              <span className="tag">
                <LockKeyhole />
                Dashboard
              </span>
            ) : (
              <button
                disabled={revoke.isPending}
                onClick={() => {
                  if (confirm("Permanently revoke this " + k.scope + " key?"))
                    revoke.mutate({ path: "keys/" + k.id, method: "DELETE" });
                }}
              >
                Revoke
              </button>
            )}
          </div>
        ))}
      </section>
    </>
  );
}
