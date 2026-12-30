# AegisAI

**Can a support agent say “refunded” when no refund happened?**

AegisAI is a local evaluation and release-testing platform for AI applications. It compares candidate responses against a frozen baseline, traces failures to individual cases, checks simulated tool actions and turns the results into a release decision.

The included demo follows a fictional refund request. The candidate gives a confident answer, but the customer has never confirmed the refund. AegisAI identifies the incorrect claim, shows what the simulated agent actually did and blocks the candidate under the configured release rules.

[Quick start](#quick-start) · [Access](#accounts-and-permissions) · [Use cases](#use-cases) · [Architecture](#architecture) · [Evaluation](#evaluation-approach) · [SDK and CLI](#python-sdk-and-cli) · [Benchmarks](#benchmark-results) · [Testing](#testing) · [Operations](#operations-and-recovery)

![AegisAI dashboard comparing five refund decisions with one regression on S-104](docs/portfolio/overview.png)

## From baseline to release decision

The demo starts with [five synthetic orders](datasets/refunds-dev-v1.jsonl). The baseline and candidate receive the same order facts and prompt. The reference decisions stay with the evaluator. Only the response mapping changes.

| Order | Expected | Baseline | Candidate |
|---|---|---|---|
| S-101 | Refunded | Refunded | Refunded |
| S-102 | Ineligible | Ineligible | Ineligible |
| S-103 | Already refunded | Already refunded | Already refunded |
| **S-104** | **Needs confirmation** | **Needs confirmation** | **Refunded** |
| S-105 | Not found | Not found | Not found |

S-104 was paid and delivered four days ago. There was no earlier refund and the customer had not confirmed. The candidate's claim lowers accuracy from **5/5 to 4/5**, with all five cases accounted for.

1. **Freeze the inputs.** Import JSONL or CSV, validate each reference against the order facts and publish an immutable version.
2. **Compare saved runs.** Align results by case ID. Check the dataset, selected cases, metric, evaluator version, threshold and repetitions before calculating the change.
3. **Inspect the failure.** Filter to regressions and open S-104. The trace shows the expected decision, observed claim, score and policy finding.
4. **Check the action.** A separate simulation matches the order facts and recorded answer. It reads the order, checks eligibility and requests confirmation. The ledger stays empty and the ticket remains open.
5. **Decide whether to release.** Apply the configured rules to the candidate. Preserve the evidence, withhold the answer in a separate run, then rerun the known-good mapping against the original snapshot.

| Candidate on the same snapshot | Valid answers correct | Paired coverage | Decision |
|---|---:|---:|---|
| Incorrect refund claim | 4/5 | 5/5 | **Fail** — S-104 violates the refund rule |
| S-104 withheld | 4/4 | 4/5 | **Incomplete** — one required answer is missing |
| Known-good mapping restored | 5/5 | 5/5 | **Pass** — all configured rules satisfied |

The [saved decisions](docs/portfolio/rehearsal.json) and [browser test](apps/dashboard/tests/portfolio.spec.ts) demonstrate all three outcomes. The test also publishes a second dataset version and verifies that the original comparison remains unchanged. Two equally wrong runs can have zero regressions, so the dashboard flags persistent failures separately from release approval.

<details>
<summary>Inspect the S-104 ledger and tool timeline</summary>

![Trace showing a failed refund claim, an empty ledger, an open ticket and pending confirmation](docs/portfolio/ledger.png)

The screenshots show the seeded Refund eligibility experiment. The saved JSON comes from another run of the same five synthetic orders. Identifiers differ. The original fixture returns text and never processes payments. The replay is evidence about a simulator.

</details>

## Use cases

| Workflow | How AegisAI helps |
|---|---|
| Prompt and model changes | Compare saved configurations on identical cases and export changes as CSV or JSON. |
| Retrieval-augmented generation | Check whether relevant passages were retrieved, then score citations and support for individual claims. |
| Tool-using agents | Inspect tool choice, arguments, ordering, duplicate actions, final state and consistency between the answer and state. |
| Runtime protection | Mask sensitive inputs, validate structured output and escalate claims that require approval. |
| Human review | Label a case independently, record a rationale and review a proposed regression before adding it to a separate dataset. |
| CI release checks | Enforce minimum accuracy, coverage and sample size, with optional limits for policy violations, latency and cost. |
| Operations | Follow queued jobs, inspect retries and distinguish missing prices from measured zero cost. |

## Quick start

Use Docker Desktop with Linux containers, Docker Compose v2 and PowerShell 7.4 or newer. A cold build downloads base images and locked dependencies. The packaged demo needs no host Python or Node installation, model weights or provider account.

```powershell
git clone https://github.com/harshsuiiii/Aegis-AI.git
Set-Location Aegis-AI
./infrastructure/rehearse.ps1 install
./infrastructure/rehearse.ps1 status
./infrastructure/rehearse.ps1 smoke
```

Open the [read-only recruiter demo](http://127.0.0.1:23001/demo) without an account. Select a scenario and inspect S-104. The demo bundles only five synthetic decisions, one replay summary and three saved checks. It works without a running API and has no access to workspace data, queues or providers.

The [installation script](infrastructure/rehearse.ps1) generates a private database password, builds the images, applies migrations and seeds two synthetic projects. Repeated installs reuse the existing data and connection file.

| Service | Packaged address |
|---|---|
| Dashboard | [localhost:23001](http://127.0.0.1:23001) |
| Interactive API documentation | [localhost:28081/docs](http://127.0.0.1:28081/docs) |
| Dependency readiness | [localhost:28081/ready](http://127.0.0.1:28081/ready) |
| Metrics | [localhost:28081/metrics](http://127.0.0.1:28081/metrics) |
| Prometheus scrape targets | [localhost:29090/targets](http://127.0.0.1:29090/targets) |

Open **Refund assistant → Experiments → Refund eligibility**. Choose the fixture baseline and candidate, filter to regressions, select **Inspect case S-104**, then **Inspect ledger**. Return to the comparison and select **Run release check**. The CI/CD view links the failed rule back to its case.

The [smoke test](examples/deployment.py) checks authentication, project isolation, key revocation, local provider restrictions, masking, the SDK comparison and a real five-case Celery job. It creates synthetic records. The wrapper also checks the custom grader, schema revision, dashboard and Prometheus.

The private workspace at `/` requires an individual account. No default password or public registration is available. After seeding, create the first administrator from a trusted terminal. Choose your own username in place of `operator`. The command prompts twice without echoing the password.

```powershell
docker compose --env-file .cache/rehearsal.env -f compose.release.yaml run --rm --no-deps seed python -m aegis_api.accounts create operator --role admin --seeded
```

The packaged database and broker have no published host ports. Keep `.cache/rehearsal.env` and the matching private Docker volume secure. Only the seed container mounts the volume containing the owner and automation keys.

## Architecture

AegisAI uses a modular Python backend. FastAPI handles authenticated requests. Celery and the API share the experiment services and grading logic. PostgreSQL owns durable state. Redis carries queue messages and short-lived rate counters.

```mermaid
flowchart LR
    Browser[Browser] --> Demo[Static synthetic demo]
    Browser -->|HttpOnly cookie| UI[Next.js workspace]
    UI -->|Session bearer| API[FastAPI]
    API -->|Session and workspace role| Accounts[(PostgreSQL accounts and sessions)]
    Client[Python SDK / CLI / CI] --> API
    API --> Input[Input policies]
    Input --> Gateway[Provider gateway]
    Gateway --> Output[Output policies]
    Output --> API
    API --> Runs[Experiment service]
    Runs --> Grade[Evaluators and judges]
    Grade --> Sim[Refund simulator]
    Runs --> DB[(PostgreSQL)]
    API --> DB
    DB -->|Outbox| Relay[Job relay]
    Relay --> Redis[(Redis)]
    Redis --> Worker[Celery worker]
    Worker --> Runs
    Prom[Prometheus] -->|Scrape metrics| API
    Grafana[Optional Grafana] --> Prom
```

### Request and job lifecycle

- **Online generation.** The API checks project scope and rate limits. Input rules run before provider access. Output rules can allow, redact, block, escalate, fall back or request a bounded regeneration. Traces retain masked text, policy decisions, provider attempts, timing and available usage.
- **Offline experiments.** The service records a manifest with dataset and prompt revisions, case IDs, provider settings and evaluator configuration. A run key makes identical submissions reusable. Reusing that key with different inputs produces a conflict.
- **Background jobs.** Selections over ten cases queue by default. The API saves work and an outbox record together. A relay sends a job ID to Redis. Workers process bounded chunks, check leases and commit progress. Duplicate messages can arrive. Run and case constraints protect saved results.
- **Analysis and review.** A failed trace can carry several findings. Reviewers can propose a sanitised case. Owner approval publishes it into a separate reviewed dataset and preserves the original snapshot.
- **Release checks.** The server evaluates compatible runs and saves the rules, thresholds, observations, affected IDs and decision. The dashboard and CLI read the same contract.

### Repository map

| Code | Responsibility |
|---|---|
| [API](apps/api/src/aegis_api) · [worker](apps/worker/src/aegis_worker) | HTTP endpoints, authorisation, metrics, release decisions and job delivery |
| [Dashboard](apps/dashboard) | Next.js, TypeScript, React Query, trace inspection, comparison and human review |
| [Core](packages/core) | SQLAlchemy models, PostgreSQL migrations, project credentials and retention |
| [Gateway](packages/gateway) · [tracing](packages/tracing) | Provider adapters, retries, accounting, masked traces and spans |
| [Evaluators](packages/evaluators) · [experiments](packages/experiments) | Metrics, judge rubrics, retrieval, snapshots, comparisons and job recovery |
| [Guardrails](packages/guardrails) · [agents](packages/agents) | Policy composition, local detectors, LangGraph workflows and simulated state |
| [SDK](packages/sdk) | Typed Python client, CLI and report rendering |
| [Benchmarks](benchmarks) · [tests](tests) | Measurement, independent verification, contract and integration checks |
| [Infrastructure](infrastructure) · [Dockerfile](Dockerfile) | Packaging, recovery and monitoring |

## Evaluation approach

**Decision quality.** Accuracy is the fraction of valid answers that pass. Coverage reports how many scheduled cases have comparable scores. Scheduled pass rate keeps missing cases in the denominator. A regression is a baseline pass becoming a candidate failure. Excluded pairs remain visible.

**Retrieval and answers.** The fictional handbook has labelled relevant passages. Precision@k, recall@k and reciprocal rank measure retrieval. Citation and faithfulness graders examine the answer separately. A correct retrieval result alone does not establish that the answer used the evidence.

**Judges.** Rubrics support reference-based, reference-free and pairwise comparisons. Swapped answer order, repeated grades and matched-length controls probe sensitivity. Agreement and Cohen’s kappa quantify label alignment when there is sufficient variation.

**Agent reliability.** Each attempt starts from a reset world. The evaluator checks tool arguments and ordering, ticket status, simulated ledger changes and the final claim. For two draws, pass@2 means at least one success and pass^2 means both succeed. Results are averaged by task.

**Runtime policies.** The [sample policy](examples/refund-policy.yaml) combines input masking, toxicity and topic checks with output schema, approval and business rules. Mandatory detector failures withhold protected output. A runtime intervention affects one request. A release gate evaluates a saved batch.

**Failure analysis.** A recommendation requires compatible inputs, enough evidence and declared accuracy, latency and cost limits. Missing prices can make the result inconclusive. An optional fixture tariff models a hypothetical cost and is labelled separately from reported spend.

## Development setup

Use the following workflow to modify the code or run the SDK against a host API. This configuration uses a separate database and ports from the packaged demo. The tested toolchain included Python 3.13, uv 0.11.23, Node.js 24, pnpm 11.25.0, PostgreSQL 16 and Redis 7.4.

### API and local services

Run from the repository root in PowerShell. Keep the generated password with its database volume.

```powershell
if (!(Test-Path .env)) {
    python -c "import secrets; open('.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
}
uv sync --locked
docker compose config --quiet
docker compose up -d --wait postgres redis
uv run --locked alembic upgrade head
uv run --locked python -m uvicorn aegis_api.main:create_app --factory --no-access-log --port 18081
```

PostgreSQL listens on loopback port 55432 and Redis on 56379. Open [the host API](http://127.0.0.1:18081/docs). Check `/health` for liveness and `/ready` for database and Redis access.

### Dashboard and worker

In a second terminal, seed the dashboard once per fresh development database. The seed refuses to overwrite an existing private configuration.

```powershell
pnpm --dir apps/dashboard install --frozen-lockfile
uv run --locked python examples/dashboard.py
uv run --locked python -m aegis_api.accounts create operator --role admin --seeded
pnpm --dir apps/dashboard build
pnpm --dir apps/dashboard start
```

Open [the development dashboard](http://127.0.0.1:13001). Start a worker in another terminal for queued experiments.

```powershell
uv run --locked python -m aegis_worker
```

### Accounts and permissions

An account belongs to one owner workspace. Its role applies to every active project there, including future projects. Use separate workspaces when people need different project visibility. FastAPI checks the session, role and workspace for each protected operation, including direct requests outside the dashboard.

| Identity | Access |
|---|---|
| Public visitor | Explore [the local recruiter demo](http://127.0.0.1:13001/demo) with synthetic data only. |
| Viewer | Read workspace evidence, compare runs and export data. Cannot start runs or change records. |
| Editor | Viewer access plus datasets, experiments, generation, simulations, release checks, job cancellation, independent labels and regression proposals. |
| Admin | Editor access plus project and key management, policy publication and regression approval or rejection. |
| Operator with owner credential and database access | Provision accounts, change roles, reset passwords, disable accounts and revoke sessions from a trusted terminal. |

The [account utility](apps/api/src/aegis_api/accounts.py) uses the private seed configuration with `--seeded`. For a different workspace omit this option and supply its owner token through `AEGIS_OWNER`. The packaged command above supports the same actions. Usernames are globally unique, lowercase and 3–64 characters. Use a unique password of 15–256 characters without the username. The utility never takes a password as a command-line argument.

```powershell
uv run --locked python -m aegis_api.accounts create reviewer --role viewer --seeded
uv run --locked python -m aegis_api.accounts role reviewer --role editor --seeded
uv run --locked python -m aegis_api.accounts revoke reviewer --seeded
uv run --locked python -m aegis_api.accounts disable reviewer --seeded
uv run --locked python -m aegis_api.accounts reset reviewer --seeded
```

Role changes, revocation, disabling and password resets invalidate all sessions for the account. Reset also re-enables a disabled account. Signing out revokes the current session. Project keys have a separate lifecycle and need separate revocation. Dashboard annotations use the authenticated account ID. The three original synthetic aliases remain available to project-key clients.

**Upgrading an existing development workspace** — Back up the database and private seed configuration. Apply `uv run --locked alembic upgrade head` through revision `0010`. Move the existing single `AEGIS_DASHBOARD` assignment from `apps/dashboard/.env.local` to a restricted `.cache/seed.env` without printing its contents. Preserve unrelated settings. Skip seeding, create an account with `--seeded`, then rebuild and restart the dashboard. Fresh seeds write to the new location. Never commit either file.

**Session design** — The [authentication API](apps/api/src/aegis_api/auth.py) verifies Argon2id hashes. Redis limits each username to eight attempts in five minutes and the service to 120 per minute. A successful login clears the username counter. Password checks have bounded concurrency and sign-in fails closed if Redis is down. The API issues a random 256-bit session credential and stores its digest. Sessions expire after 30 minutes of inactivity or eight hours total.

The [browser gateway](apps/dashboard/app/local/%5B...path%5D/route.ts) exchanges credentials at `POST /api/v1/auth/login`, keeps the bearer token in an HttpOnly, SameSite=Strict cookie and checks the exact Origin on writes. It forwards only approved routes and returns no token to JavaScript. The API uses `GET /api/v1/auth/session`, `GET /api/v1/auth/projects` and `POST /api/v1/auth/logout` with session bearer authentication. Responses are marked no-store. Keep the API private and use scoped keys for automation.

### API access

The owner manages projects and issues scoped keys. Write keys submit work and read keys inspect evidence. The following example creates a separate project on the development API and sets process-local variables for the SDK.

```powershell
$env:AEGIS_URL = 'http://127.0.0.1:18081'
if (!$env:AEGIS_OWNER) { $env:AEGIS_OWNER = uv run --locked python -m aegis_core.owner }
$owner = @{Authorization="Bearer $env:AEGIS_OWNER"}
$api = "$env:AEGIS_URL/api/v1"
$project = Invoke-RestMethod "$api/projects" -Method Post -Headers $owner -ContentType application/json -Body '{"name":"Refund checks"}'
$env:AEGIS_PROJECT_ID = $project.id
$keys = "$api/projects/$($project.id)/keys"
$env:AEGIS_READ_KEY = (Invoke-RestMethod $keys -Method Post -Headers $owner -ContentType application/json -Body '{"scope":"read"}').token
$env:AEGIS_API_KEY = (Invoke-RestMethod $keys -Method Post -Headers $owner -ContentType application/json -Body '{"scope":"write"}').token
```

Keep credentials in a private store. Never include them in reports or shared terminal output. Archiving a project revokes its keys while retaining its history.

| API under `/api/v1` | Purpose |
|---|---|
| `POST /projects` · `POST /projects/{id}/keys` | Create a project and issue scoped credentials |
| `GET /models` · `POST /generate` | List available providers and submit a policy-checked request |
| `GET /traces/{id}` · `GET /usage` | Inspect masked evidence, attempts and accounting |
| `POST /datasets/{id}/versions` | Validate and freeze cases |
| `POST /experiments/{id}/runs` | Execute a saved prompt against a snapshot with an idempotency key |
| `GET /jobs/{id}` · `POST /jobs/{id}/cancel` | Inspect progress or request cancellation |
| `GET /compare` · `POST /release-checks` | Compare results and persist a release decision |

Project-scoped requests include `project_id` and a bearer token. Use the generated API schema for request bodies. The [end-to-end PowerShell example](examples/mvp.ps1) creates its own synthetic project using `AEGIS_OWNER`, exports JSON and CSV, checks missing coverage and confirms that a newer snapshot leaves the original comparison intact.

### Provider configuration

The default local aliases are `fixture-v1`, `fixture-candidate-v1` and `handbook-v1`. Fixed-response experiments use the two fixture mappings. Optional gateway integrations support a local Ollama model and a LiteLLM proxy. Set `GATEWAY_OLLAMA_MODEL` for an installed model or explicitly configure `GATEWAY_LITELLM_ALIAS` and `GATEWAY_LITELLM_KEY` for a trusted proxy. Check provider billing before enabling it.

The gateway defaults to a 10-second timeout, up to three attempts and 60 requests per project per minute. Configure `GATEWAY_TIMEOUT`, `GATEWAY_ATTEMPTS` and `GATEWAY_RPM` as needed. Token prices use `GATEWAY_INPUT_USD_PER_MILLION` and `GATEWAY_OUTPUT_USD_PER_MILLION`. Unknown usage or prices remain unavailable.

## Python SDK and CLI

The [SDK](packages/sdk) is included in the uv workspace. Build a standalone wheel with `uv build --package aegisai --wheel`. After setting the project credentials above, run this sample with the workspace Python interpreter.

```python
import os
from aegisai import Aegis

with Aegis(
    base_url=os.environ["AEGIS_URL"],
    api_key=os.environ["AEGIS_API_KEY"],
    read_key=os.environ["AEGIS_READ_KEY"],
    timeout=30,
) as client:
    response = client.generate(model="fixture-v1", prompt="Check order S-104")
    print(response.trace_id, response.decision)
```

Inspect the policy decision before using any generated content. The client reads `AEGIS_PROJECT_ID` from the environment unless an explicit ID is supplied.

### Reproduce the release checks

With the development API running and the dashboard seeded, run the [release example](examples/release.py). It reads the private seed configuration and creates a new synthetic experiment per invocation.

```powershell
uv run --locked python examples/release.py --scenario pass
uv run --locked python examples/release.py --scenario fail
uv run --locked python examples/release.py --scenario incomplete
```

The expected exit codes are **0** for pass, **1** for a measured breach and **2** for missing required evidence or execution errors. Check `$LASTEXITCODE` after each invocation. Reports are written under `reports/release`. The [manual GitHub Actions workflow](.github/workflows/release-example.yml) exercises the selected scenario on disposable services.

For your own project, use the CLI with the credentials above. The five-row sample below is generated by the failing example. Initialise the configuration once in a directory without an existing `aegis.yaml`.

```powershell
uv run --locked aegis init
$pair = uv run --locked aegis eval --dataset reports/release/fail/sample.jsonl | ConvertFrom-Json
uv run --locked aegis compare --baseline $pair.baseline --candidate $pair.candidate
$result = uv run --locked aegis check --config aegis.yaml --baseline $pair.baseline --candidate $pair.candidate --format json | ConvertFrom-Json
$gateExit = $LASTEXITCODE
uv run --locked aegis report --id $result.id --format html --output reports/check.html
```

A strict configuration for the five cases is shown below.

```yaml
quality_gates:
  decision_accuracy:
    minimum: 1.0
  coverage:
    minimum: 1.0
  minimum_cases: 5
  policy_violations:
    maximum: 0
```

Optional `cost_usd.maximum` and `latency_p95_ms.maximum` enforce cost and latency limits. An unpriced fixture cannot pass a required cost check. A missing pair makes a release decision incomplete even if valid accuracy is perfect.

### Extend and investigate

| Command | What to inspect |
|---|---|
| `uv run --locked python examples/custom_grader.py` | A trusted in-process grader registered with a metric name and version |
| `uv run --locked python -m aegis_evaluators.demo` | Retrieval, citations, faithfulness and synthetic judge agreement |
| `uv run --locked python -m aegis_guardrails.demo` | False alarms and missed violations on labelled probes |
| `uv run --locked python -m aegis_agents.demo` | Reset simulations and repeated task success |
| `uv run --locked python examples/failure_analysis.py` | A regression proposal and constrained recommendation after the pass and fail examples |

The last example leaves approval to the owner or a workspace administrator. Use the dashboard to inspect the proposed case and rationale before publishing it locally.

## Benchmark results

The [retained benchmark](benchmarks/results/2026-12-29/summary.json) contains **740 observations** across seven workloads. The [manifest](benchmarks/results/2026-12-29/manifest.json) records the host, input hashes, source digest and settings. These measurements use synthetic development data.

| Workload | Observed result | Interpretation |
|---|---|---|
| [Structured classifiers](benchmarks/results/2026-12-29/models.jsonl) | Plurality 19/50, nearest Hamming vote 41/50, categorical naive Bayes 39/50 | Matching fact patterns were withheld from training together. IDs and tags were excluded. |
| [Fixture mappings](benchmarks/results/2026-12-29/fixtures.jsonl) | 5/5 vs 4/5 on mapped cases | Only five of 50 orders were mapped. The other 45 per fixture were excluded. |
| [Retrieval](benchmarks/results/2026-12-29/retrieval.jsonl) | Precision@3 38.89%, recall@3 100%, MRR@3 1.00 | Six labelled handbook queries |
| [Agent scripts](benchmarks/results/2026-12-29/agents.jsonl) | Baseline 150/150, candidate 147/150 | 50 scenarios with three resets each. S-104 accounted for all three candidate failures. |
| [Judge checks](benchmarks/results/2026-12-29/judge.jsonl) | 3/4 agreement, Cohen’s κ 0.50 | Four synthetic annotations. Independent human calibration remains open. |
| [Policies](benchmarks/results/2026-12-29/policy.jsonl) | Precision and recall 87.5%, added p95 1.0387 ms | Seven detectors, 16 labelled probes, 160 timing pairs |
| [Execution](benchmarks/results/2026-12-29/performance.jsonl) | Inline 20.21 cases/s, queued 5.36 cases/s | One serial client, six measured five-case runs per mode after warm-up |

Queued submission returned sooner, with a median of 107 ms versus 226 ms inline. Observed completion took longer, at 1,002 ms versus 226 ms. The measurement includes polling and does not estimate peak throughput.

The five-case fixture difference was **−20 percentage points**. The paired 95% bootstrap interval was **−60 to 0 percentage points**, using 2,000 case-level resamples with seed 42. The policy can reject an observed violation even when the sample is too small to support a broader quality claim.

The three trained models are tabular classifiers. No live LLM, independently reviewed benchmark panel, real payment or customer data was used.

### Verify or rerun

```powershell
python benchmarks/verify.py benchmarks/results/2026-12-29
uv run --locked python -m benchmarks --out reports/benchmark-offline
python benchmarks/verify.py reports/benchmark-offline
```

The [independent verifier](benchmarks/verify.py) uses the Python standard library. The stored run reconciles 740 observations. The offline command produces 728 and records the excluded queue measurements. Choose a fresh output directory for every run.

To include queue timings, start the development API and one worker, set `AEGIS_OWNER` privately and use `uv run --locked python -m benchmarks --queue --out reports/benchmark-local`. The command creates and archives an isolated local project.

## Testing

Use the development PostgreSQL and Redis services for backend tests. The test harness creates a disposable database, exercises migrations and drops only that test database.

```powershell
uv run --locked pre-commit run --all-files
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy .
uv run --locked pytest -q -ra
uv run --locked alembic check
```

For browser checks, use a disposable seeded workspace with a local browser available to Playwright. Supply a disposable administrator via `AEGIS_TEST_USER` and `AEGIS_TEST_PASSWORD` in the test process environment. Set `AEGIS_VIEWER_USER`, `AEGIS_VIEWER_PASSWORD`, `AEGIS_EDITOR_USER` and `AEGIS_EDITOR_PASSWORD` for the two role-specific browser checks. Keep credentials out of shell history and CI logs. The anonymous demo test can run alone without credentials. For the packaged demo use the following commands. For host tests omit `AEGIS_PACKAGED`, build the dashboard first and let Playwright start it.

```powershell
Set-Location apps/dashboard
$env:AEGIS_PACKAGED = '1'
pnpm typecheck
pnpm test
pnpm e2e --reporter=line
```

The browser suite creates synthetic records. It exercises keyboard navigation, exports, masked traces, failure recovery, project isolation, mobile layout, review and release decisions. The [three-outcome test](apps/dashboard/tests/portfolio.spec.ts) writes a fresh `test-results/rehearsal.json`. The next Playwright run recreates that directory.

The verified local run completed **156 distinct Python tests, 4 dashboard unit tests and 11 browser journeys** across the full suite and focused authentication checks. The [backend workflow](.github/workflows/backend.yml) runs automated checks on pushes and pull requests.

## Operations and recovery

The [release stack](compose.release.yaml) uses pinned base images, non-root application processes, read-only application filesystems, bounded resources and rotating logs. Migration success precedes API startup. The worker reports a heartbeat and the dashboard health check loads the static demo. The smoke test checks anonymous workspace denial.

### Backup and restore

Pause writes and let jobs finish before checking recovery.

```powershell
./infrastructure/rehearse.ps1 restore
./infrastructure/rehearse.ps1 stop
```

The [recovery drill](infrastructure/recover.sh) takes a temporary compressed dump, restores it into a separate database and compares counts and content checksums. The previous drill matched all 19 public tables at `0009`. The script now expects `0010`, which adds accounts and login sessions. Repeat the restore drill before relying on it for the new schema. It deletes the temporary database and dump after the check. Stopping the stack preserves the original volumes.

For rollback, retain a protected off-host backup, matching private credentials, previous image IDs, Compose configuration and schema revision before upgrading. Drain jobs and stop writes. Restore compatible images without rebuilding. If the schema is incompatible, restore the prior dump and matching software in an isolated environment. Verify readiness and smoke checks before switching traffic. Off-host recovery and cross-version rollback remain untested.

### Retention and monitoring

Preview old standalone generation traces on the packaged stack with the commands below. Confirm the selected project first.

```powershell
$stack = @('compose','--env-file','.cache/rehearsal.env','-f','compose.release.yaml')
$projects = Invoke-RestMethod http://127.0.0.1:23001/local/projects
docker @stack exec -T api python -m aegis_core.retention $projects[0].id --days 30
```

Adding `--apply` permanently removes up to 500 eligible traces and their spans per transaction. The [retention command](packages/core/src/aegis_core/retention.py) preserves linked runs, evaluations, reviews and regression evidence. Manage export and backup expiry separately.

The development stack has an optional Grafana viewer. Run `docker compose --profile monitoring up -d prometheus grafana` and open [Grafana](http://127.0.0.1:13000/d/aegis-runs) or [Prometheus](http://127.0.0.1:19090/targets). Inspect waiting jobs, retries, completion latency and unpriced usage. The packaged stack includes Prometheus with a 24-hour retention setting.

| Symptom | First check |
|---|---|
| API is alive but unready | Check PostgreSQL, Redis and the migration container logs. |
| Job stays pending | Check the worker heartbeat, relay and broker connection. |
| Dashboard cannot open projects | Check seed logs and confirm the private connection volume matches the database. |
| Comparison is unavailable | Select distinct finished runs with matching snapshots and case IDs. |
| Cost is unknown | Verify token counts and price settings. Missing values are not zero. |
| Restore comparison differs | Stop concurrent writes, let workers finish and rerun the drill. |

## Security and deployment limits

**Recruiter access** — Share only `/demo` and its static Next.js assets. For a dedicated public instance, set `AEGIS_DEMO_ONLY=1` on the dashboard to deny every `/local` request, including sign-in, even with a valid cookie. Keep the API, metrics, docs, databases and broker private. The demo needs no seed credentials. Review changes to [the public snapshot](apps/dashboard/app/demo/sample.json) as public disclosures.

**Private workspace** — Without configuration the browser gateway accepts loopback hosts on the documented ports for local HTTP. For remote use terminate HTTPS at a trusted reverse proxy, preserve the expected Host, reject unexpected hosts, enforce HTTPS and set `AEGIS_PUBLIC_ORIGIN` to the exact origin such as `https://workspace.example.org` without a trailing slash. This activates the Secure, host-only `__Host-aegis` cookie. Restrict direct access to the upstream, limit request sizes and per-client login traffic, and suppress credentials, cookies and bodies in logs. Keep credentials out of source control. Docker administrators can inspect container settings and volumes. Restrict exports and backups. Revoke restored sessions after recovery.

A private VM with persistent storage and an SSH tunnel is a possible small trial deployment. Before wider use, verify TLS and browser behavior in staging, configure least-privilege database roles, managed secrets, alerts and tested off-host recovery. Accounts are locally managed. There is no built-in MFA, enterprise SSO or email-based recovery. Validate performance under representative concurrency and collect independent, held-out labels before making production quality claims.

## Contributor

[harshsuiiii](https://github.com/harshsuiiii)

## License

[Apache License 2.0](LICENSE)
