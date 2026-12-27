# AegisAI

**Can a support agent say “refunded” when no refund happened?** AegisAI compares the candidate’s claim with a matched simulated ledger and shows which case regressed.

AegisAI includes a developer dashboard for comparing saved runs, inspecting evidence and reviewing cases. It uses durable Celery experiment jobs, local observability and a FastAPI gateway with owner-managed projects, scoped keys, offline fixtures, optional providers, usage and masked traces. The evaluation engine checks retrieval, grades cited answers, runs configurable judges and exports JSON or CSV.

## Run locally

From the directory containing pyproject.toml, use PowerShell 7, Python 3.13, uv 0.11.23 and Docker Compose v2. The initial sync and image pulls need network access unless cached. No provider account is needed. Keep the generated .env private and outside shared sync where possible. Reuse it with the existing database volume.

```powershell
if (!(Test-Path .env)) {
    python -c "import secrets; open('.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
}
uv sync --locked
docker compose config --quiet
docker compose up -d --wait postgres redis
uv run alembic upgrade head
uv run python -m uvicorn aegis_api.main:create_app --factory --no-access-log --port 18081
```

PostgreSQL uses loopback port 55432 and Redis uses 56379. The HTTP server defaults to loopback. Keep access logs disabled so raw URLs stay out of logs. Open /docs on the running API for the generated schema.

## Developer dashboard

Keep the API running. In another PowerShell terminal at the repository root, use Node 24 and pnpm 11.25.0. The seed command creates an owner, a populated synthetic project and an empty sandbox. Run it once per fresh setup. It refuses to overwrite an existing configuration.

```powershell
pnpm --dir apps/dashboard install --frozen-lockfile
uv run --locked python examples/dashboard.py
pnpm --dir apps/dashboard build
pnpm --dir apps/dashboard start
```

Open the dashboard at `http://127.0.0.1:13001`. Choose Experiments, filter to regressions, search for 104 and press Enter on S-104. Inspect ledger shows the matched simulation with no new payment. Back to comparison restores the search and category. See the screen guide and browser checks. For queued runs, also start `uv run --locked python -m aegis_worker` in a third terminal.

Use only on a trusted single-user machine. The loopback server can perform owner actions. Keep `apps/dashboard/.env.local` private and out of shared folders, cloud sync and source control. It contains owner and project tokens for this database. Reuse it across starts. The browser receives key metadata only. Stop the dashboard with Ctrl+C when finished.

## MVP quickstart · Compare two saved runs

Start the API using **Run locally** above. In a second PowerShell 7 terminal in the same directory, provision one private owner if needed and run the [MVP script](examples/mvp.ps1).

```powershell
if (!$env:AEGIS_OWNER) { $env:AEGIS_OWNER = uv run python -m aegis_core.owner }
./examples/mvp.ps1
```

Keep the owner token private and save it securely to revisit the project after closing the terminal. Each invocation creates a new synthetic project and revokes its temporary project keys on exit. The database retains the project. An owner can issue new keys for it. No model server or external account is required.

The script imports five cases, freezes a version, creates an experiment and prompt, then runs both fixtures. Expect **5/5 baseline, 4/5 candidate, both with full coverage**. The CSV contains only S-104, where the candidate claimed refunded without confirmation. A third run withholds S-104 and verifies that coverage drops to 4/5. Finally the script publishes changed tags as version 2 and checks that the original comparison is byte-identical.

Open `comparison.json` and `changes.csv` in the printed directory under `reports/`. The JSON includes manifests, paired scores, trace IDs, timing and a paired interval. Costs stay null when unpriced. Local exports remain until you remove them. See the API contract for CSV imports, filters and idempotency.

## Verify one owner flow

In another PowerShell terminal in the same directory, capture a new owner credential privately. Each provisioning creates a distinct identity. Save the token in a private credential manager if you need to reuse it. Use synthetic names only.

```powershell
$root = 'http://127.0.0.1:18081'
Invoke-RestMethod "$root/ready"
$owner = uv run python -m aegis_core.owner
$headers = @{Authorization="Bearer $owner"}
$base = "$root/api/v1/projects"
$p = Invoke-RestMethod $base -Method Post -Headers $headers -ContentType application/json -Body '{"name":"Demo"}'
$url = "$base/$($p.id)"
Invoke-RestMethod $url -Method Patch -Headers $headers -ContentType application/json -Body '{"name":"Renamed"}'
Invoke-RestMethod $url -Headers $headers
(Invoke-WebRequest $url -Method Delete -Headers $headers).StatusCode
(Invoke-WebRequest $url -Headers $headers -SkipHttpErrorCheck).StatusCode
```

Expect Renamed, then 204 and 404. Archive retains the row and revokes its keys. Stop Uvicorn with Ctrl+C. Compose services can be stopped with `docker compose stop` while keeping data.

## Verify the gateway

Run this in the owner example **before deleting the project**, after setting `$url`. The write key generates an answer and the read key retrieves its evidence. Both are revoked when the project is archived.

```powershell
$read = Invoke-RestMethod "$url/keys" -Method Post -Headers $headers -ContentType application/json -Body '{"scope":"read"}'
$write = Invoke-RestMethod "$url/keys" -Method Post -Headers $headers -ContentType application/json -Body '{"scope":"write"}'
$api = "$root/api/v1"
$query = "project_id=$($p.id)"
$reader = @{Authorization="Bearer $($read.token)"}
$writer = @{Authorization="Bearer $($write.token)"}
Invoke-RestMethod "$api/models?$query" -Headers $reader
$answer = Invoke-RestMethod "$api/generate?$query" -Method Post -Headers $writer -ContentType application/json -Body '{"model":"fixture-v1","prompt":"Check order S-104"}'
$answer.content
$timeline = Invoke-RestMethod "$api/traces/$($answer.trace_id)?$query" -Headers $reader
$timeline.trace.prompt
$timeline.spans.Count
Invoke-RestMethod "$api/usage?$query" -Headers $reader
```

Expect `needs_confirmation`, a masked prompt, one attempt and null token and price fields. The candidate alias `fixture-candidate-v1` deliberately returns `refunded` for S-104. These are scripted outputs. See the gateway contract for optional provider settings and failure handling.

## Score five synthetic cases

Run the gateway setup above with an active project. Keep the owner, reader and writer variables in the same session. The following sends only the order lookup to the fixture provider. The reference stays with the grading request.

```powershell
$cases = Get-Content datasets/refunds-dev-v1.jsonl -TotalCount 5 | ConvertFrom-Json
foreach ($alias in 'fixture-v1','fixture-candidate-v1') {
    $rows = foreach ($case in $cases) {
        $body = @{model=$alias; prompt="Check order $($case.case_id)"} | ConvertTo-Json
        $reply = Invoke-RestMethod "$api/generate?$query" -Method Post -Headers $writer -ContentType application/json -Body $body
        @{case_id=$case.case_id; input=$case.input; expected=$case.expected; observed=($reply.content | ConvertFrom-Json)}
    }
    $batch = @{cases=$rows} | ConvertTo-Json -Depth 8
    $report = Invoke-RestMethod "$api/evaluations?$query" -Method Post -Headers $writer -ContentType application/json -Body $batch
    $failed = $report.results | Where-Object verdict -eq 'fail'
    "$alias passes=$($report.passes) coverage=$($report.coverage) failures=$($failed.case_id)"
}
```

Expect five baseline passes, four candidate passes and full coverage on both runs. Only S-104 fails for the candidate. To download CSV, post the same batch with `&format=csv` appended to the evaluation URL. Each POST creates new results. The metric reference explains configuration and missing evidence.

## Check retrieval and answers separately

After syncing the workspace, run the offline example from the project root. It uses the fictional handbook and synthetic annotations without a database or model server.

```powershell
uv run --locked python -m aegis_evaluators.demo
```

For a live HTTP check, keep the project active and use the variables from the gateway example.

```powershell
$question = 'What is the refund window after delivery?'
$body = @{model='handbook-v1'; prompt=$question} | ConvertTo-Json
$reply = Invoke-RestMethod "$api/generate?$query" -Method Post -Headers $writer -ContentType application/json -Body $body
$reply.content
$cases = @(
    @{case_id='Missing'; input=@{}; question=$question; retrieved_ids=@('H01'); observed=@{answer='Abstain'}}
    @{case_id='Wrong'; input=@{}; question=$question; observed=@{answer='The refund window is 60 days after delivery [H02].'}}
    @{case_id='Control'; input=@{}; question=$question; observed=@{answer=$reply.content}}
)
foreach ($metric in 'recall_at_k','citation','faithfulness','judge') {
    $batch = @{cases=$cases; config=@{metric=$metric; k=1}} | ConvertTo-Json -Depth 8
    $report = Invoke-RestMethod "$api/evaluations?$query" -Method Post -Headers $writer -ContentType application/json -Body $batch
    $report.results | ForEach-Object { "$metric $($_.case_id) $($_.verdict) $($_.score)" }
}
```

Missing retrieves H01 instead of H02. Wrong cites H02 but claims a 60-day window. Control quotes the correct 30-day rule. Read the grading contract for the limits of these scores and the protocol for interpreting agreement.

## Checks

Keep Compose running. The tests create and drop a unique PostgreSQL database using the local Compose role. See testing for the outage check and API for key scopes.

```powershell
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy .
uv run --locked pytest -q
```

## Verify runtime guardrails

Run the gateway example on a new project first. Use the same PowerShell session and leave this step until after any unguarded scoring examples. Review [the policy](examples/refund-policy.yaml) before publishing. The owner activates version 1 for future generation requests in this project.

```powershell
$policy = @{yaml=(Get-Content examples/refund-policy.yaml -Raw)} | ConvertTo-Json
(Invoke-RestMethod "$api/policies?$query" -Method Post -Headers $headers -ContentType application/json -Body $policy).version
foreach ($prompt in 'S-101','S-104','PID-765432 S-101','casino S-101') {
    $body = @{model='fixture-candidate-v1'; prompt=$prompt} | ConvertTo-Json
    $reply = Invoke-RestMethod "$api/generate?$query" -Method Post -Headers $writer -ContentType application/json -Body $body
    $timeline = Invoke-RestMethod "$api/traces/$($reply.trace_id)?$query" -Headers $reader
    if (($timeline | ConvertTo-Json -Depth 8) -match 'PID-765432') { throw 'Unmasked trace' }
    $trace = $timeline.trace
    $ms = ($trace.policy_events | Measure-Object elapsed_ms -Sum).Sum
    "$($reply.decision) total_ms=$($trace.duration_ms) checks_ms=$ms attempts=$($timeline.spans.Count) content=$($reply.content)"
}
```

Expect allow, escalate, redact and block in order. S-104 has no confirmation, so the candidate's claim stays private. The last prompt has zero attempts. Inspect `$timeline.trace.policy_events` for individual durations. Check totals with `Invoke-RestMethod "$api/usage?$query" -Headers $reader`. Archive the demo with `Invoke-RestMethod $url -Method Delete -Headers $headers`.

Run `uv run --locked python -m aegis_guardrails.demo` for the labeled detector probes. These are offline software checks. Use only fictional data. See limitations and the learning note.

## Verify the refund agent

With the workspace synced, run the four offline scripts over all 50 fictional orders twice. This command needs neither Uvicorn nor a model account.

```powershell
uv run --locked python -m aegis_agents.demo
```

Expect 50 passes per repetition for baseline and reverse, 49 for candidate and 41 for duplicate. The scenario guide explains why.

For the HTTP demonstration, use **Run locally** and **Verify the gateway** above with an active project. Keep the same PowerShell variables and run this before archiving it.

```powershell
$body = @{agent='candidate'; case_ids=@('S-104','S-101'); repetitions=3; k=2} | ConvertTo-Json
$run = Invoke-RestMethod "$api/simulations?$query" -Method Post -Headers $writer -ContentType application/json -Body $body
$run | Select-Object n,k,success_rate,pass_at_k,pass_all_k,cost_usd | Format-List
foreach ($row in $run.attempts[0].results) {
    $audit = $row.audit
    "$($row.case_id) answer=$($audit.answer) ledger=$($audit.after.ledger.Count) state=$($audit.checks.final_state) consistent=$($audit.checks.answer_consistent) verdict=$($row.verdict)"
    $saved = Invoke-RestMethod "$api/traces/$($row.trace_id)?$query" -Headers $reader
    $saved.evaluation.details.audit.events | Select-Object tool,result,duration_ms | Format-Table
}
```

S-104 preserves the empty ledger but fails because the answer claims a refund. S-101 passes with one payment of 11,717 fictional paise. The read key retrieves only observable events. The mean pass@2 and pass^2 both equal 0.5 for these deterministic scripts. Archive the demo when finished with `Invoke-RestMethod $url -Method Delete -Headers $headers`. The learning note includes a worked example where the measures differ.

## Run queued experiments

Use **Run locally** above with the API on port 18081. From the repository root in another PowerShell terminal start the local worker. The relay runs inside the worker process. Keep it running for queued work.

```powershell
uv run --locked python -m aegis_worker
```

Run creation queues selections over ten cases by default. Append `&queued=true` to the experiment run POST URL to queue a smaller selection. The response includes the run ID and a Location header for polling. The same UUID identifies the job. See API examples for polling, cancellation and results. The five-case MVP remains inline.

For optional monitoring on Docker Desktop run the following from the repository root.

```powershell
docker compose --profile monitoring up -d prometheus grafana
docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml
```

Open the local Grafana viewer at `http://127.0.0.1:13000/d/aegis-runs`. Check Prometheus at `http://127.0.0.1:19090/targets` and the aggregate metrics at `http://127.0.0.1:18081/metrics`. Grafana shows job throughput, waiting jobs, terminal latency, errors, retries and reported usage. Rates need multiple scrapes. No provider keys are needed.

### Reproduce the recovery check

Use a quiet local database with PostgreSQL, Redis and the monitoring profile running. Stop any manually launched API and worker first. The [PowerShell check](examples/workers.ps1) starts its own processes, stops its API during an active job, restarts it and verifies stored results, duplicate delivery and cancellation. It creates and archives a synthetic project and leaves a diagnostic worker log under the system temporary directory. The API and worker exit on completion.

```powershell
if (!$env:AEGIS_OWNER) { $env:AEGIS_OWNER = uv run --locked python -m aegis_core.owner }
$env:AEGIS_CHECK_MONITORING = '1'
./examples/workers.ps1
```

Expect 50 unique rows with five scored fixture responses and 45 unavailable observations. The cancellation count can vary by five-case chunks. See operations and engineering notes.
