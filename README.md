# QACD — Quantum Agentic Cybernetic Decryption

An MCP plugin that treats a cryptographic artifact as a **hypothesis space**, not
a lock. Agents emit executable operator graphs, a verifier charges them against a
byte oracle, and the loop buys the one plaintext byte where the surviving
candidates disagree most. What survives is replayed; what was refuted stays on a
permanent board.

```
MCP client ──► qacd/server.py ──► qacd/lab.py ──┬─► mitm.py      exact meet-in-the-middle solver
 (agent)       20 tools           the service    ├─► loop.py      observe→propose→discriminate
                                                 ├─► fusion.py    composition / consensus / joint
                                                 ├─► quantum.py   Cirq arms + classical control
                                                 ├─► workers.py   Hermes pool (2 models × N)
                                                 ├─► adapters_rt  Python / Node / Rust parity
                                                 └─► board.py     SQLite: cards, skills, jobs
```

## What it refuses to do

* **No unverified solves.** A candidate is solved only when its decrypting graph
  reproduces a plaintext whose SHA-256 equals the fixture oracle.
* **No trusted model metrics.** Workers emit typed JSON; the grammar check and
  scoring are verifier duties. Three identical digests from one worker without a
  revision terminate that worker and quarantine the proposal.
* **No deletion.** Board corrections append a card and `supersede` the old one;
  the versioned skill registry keeps every version.
* **No assumed quantum advantage.** `adjudicate` races coupled/independent
  registers against a matched classical control and reports the verdict it
  measured — including "no measurable advantage".
* **No budget sleight of hand.** Every strategy is charged in evaluated
  combinations plus purchased oracle bytes, and `compare_runs` reports both.

## Guarantees

| Invariant | Enforced in |
|---|---|
| Operator graphs are typed JSON, validated against the fixture's public alphabet | `workers.parse_chain`, `lab.execute_graph` |
| Header framing is contested, not believed | `mitm.solve_fixture` sweeps every candidate header |
| Every run is checkpointed per round | `loop.run_loop(state_cb=…)`, `board.job_checkpoint` |
| Resume reproduces the same evidence digest | `tests/test_core.py::TestLoop`, `TestBoard.test_resume_job_…` |
| Cross-runtime equality is proven, not assumed | `adapters_rt.first_divergence` |
| Skills need ≥2 independent reproductions + a validation script | `lab.promote_skill` |

## Two budgets, never mixed

The loop has two independent currencies, and conflating them is how decryption
demos lie:

* **Probe budget** — plaintext bytes bought from the oracle (`probe_budget`,
  default 24). Spent only where surviving candidates *disagree*, so the byte
  carries information.
* **Verification budget** — SHA-256 tests against the published oracle digest
  (`verify_budget`, default 32). Spent only to decide between candidates that no
  probe can separate.

Probing exists to shrink a frontier too large to verify; verification decides
what remains. Every run ends with one of these reasons, verbatim:

| reason | meaning |
|---|---|
| `verified_unique` | the frontier collapsed to one candidate and the hash matched |
| `verified_equivalent_frontier` | no byte could separate the candidates; the hash decided within budget |
| `verified_final_scan` | the round budget ran out; the best frontier was hash-tested |
| `indistinguishable` | equivalent frontier larger than the verification budget — reported unresolved, not "solved" |
| `probe_budget` / `max_rounds` | the meter or the clock stopped the campaign |
| `single_update_unresolved` | the single-update strategy spent its one probe and gave up |

Measured on the shipped fixtures (`python scripts/bench.py`, `max_rounds=6`):
8 of 20 are settled by verification without buying a byte, 8 need probing
(fx14/fx17 need six rounds), and 2 correctly come back `indistinguishable`
because their frontier holds 72 and 96 equivalent chains — more than 32 hash
tests can resolve.


## Quickstart

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    POSIX: source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # or export the same variables
python -m qacd.server         # streamable HTTP on http://127.0.0.1:8000/mcp
curl -s localhost:8000/health # {"status":"ok", ...}
```

The lab is fully functional **without** an API key: the exact solver, the loop,
fusion, the quantum arms, the board, the skill registry and the job runner need
no model at all. The key is only used by `hermes_round`.

## Tests

```bash
python -m unittest discover -s tests -t . -v      # 36 tests
QACD_TEST_RUST=1 python -m unittest discover -s tests -t . -v   # + Rust parity build
```

`tests/test_core.py` covers solver exactness, loop resume determinism, the IR
round-trip, fusion invariants, the Cirq arms, board/skill/job lifecycles and
grammar policing. `tests/test_mcp.py` drives the real MCP server through a real
SDK client session: tool discovery, experiment → explain → replay, cross-runtime
equality, structured errors, and the `/health` + `/` routes.

## Tool catalogue

| Tool | What it answers |
|---|---|
| `server_status` | models, runtimes, board counts, invariants |
| `list_fixtures` | the 20 fixtures: difficulty, stages, framing choices |
| `inspect_artifact` | entropy, printable ratio, self-described vs candidate header |
| `start_experiment` | run the loop → verified candidate, probe cost, frontier sizes |
| `why_survived` | survivors, crib bytes explained, votes, elimination accounting |
| `compare_runs` | probes / rounds / combos / wall time, with a winner |
| `replay_decision` | re-execute the winning graph and re-derive its digest |
| `cross_runtime_check` | Python vs Node vs Rust byte equality + first divergence |
| `execute_graph` | run an agent-emitted graph in a chosen runtime |
| `adjudicate` | Cirq coupled/independent arms vs classical control |
| `hermes_round` | 2 models × N workers propose → verify → quarantine → fuse |
| `benchmark` | fixed / single_update / full_loop under identical budgets |
| `board_post`, `board_list` | permanent discovery board |
| `skill_promote`, `skill_list`, `skill_get` | versioned skill registry |
| `job_start`, `job_status`, `job_resume` | durable, lease-fenced, checkpointed runs |

Resources: `qacd://status`, `qacd://fixtures`. Routes: `/mcp` (streamable HTTP),
`/health`, `/` (tool index).

## Wire protocol shared by every runtime

All adapters speak one request/response shape, so a graph means the same thing
in Python, Node and Rust:

```json
// stdin
{"header": 5, "chain": [{"op": "xor_const", "params": {"k": 37}},
                        {"op": "rol", "params": {"n": 3}}],
 "cases": ["a75e...", "0f01..."]}
// stdout
{"runtime": "rust",
 "cases": [{"ok": true, "out": "70726f62...",
            "heads": ["1a2b3c4d5e6f7081", "..."]}]}
```

`header` bytes are sliced off every case before the first operator; `heads` holds
the first 8 bytes after each stage, which is what `first_divergence` walks to
report `{diverged, case, runtime, step}` instead of a vague "outputs differ".

## Example session (raw JSON-RPC)

```bash
# 1. initialize (stateless: no session id required)
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{
        "protocolVersion":"2024-11-05","capabilities":{},
        "clientInfo":{"name":"curl","version":"0"}}}'

# 2. run an experiment
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{
        "name":"start_experiment","arguments":{"fixture_id":"fx00_d1"}}}'

# 3. explain the decision it just made
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{
        "name":"why_survived","arguments":{"run_id":"run_…"}}}'
```

## Hermes lab (ten agents)

Two models, five workers each, one shared verifier:

```
MODEL_A=deepseek-v4.1-flash:cloud   ×5 workers ┐
MODEL_B=glm-5.3-flash:cloud         ×5 workers ┴─► parse_chain ─► crib score ─► audit ─► fuse
```

* `think:false`, temperature 0.2, `num_predict` capped — agents answer in JSON.
* A proposal that fails the alphabet grammar is `invalid`, never coerced.
* Three identical digests from the same worker without revision → `terminated`,
  output quarantined.
* Transport failures are recorded as `error` verdicts; the round continues.
* Fusion then applies `composition`, `consensus` (majority on identical
  digests) or `joint` (explicit header↔chain pairing).

A live 4-worker round produced 4 proposals, 3 distinct digests, votes `2/1/1`
and `is_ground_truth: false` — reported as such. The pool does not get to
declare success; the oracle does.

## Deploy on Render

`render.yaml` is a complete blueprint: python runtime, `python -m qacd.server`,
health check `/health`, and a 1 GB disk mounted at `/var/data` (SQLite board and
the versioned skill registry live there, so they survive deploys).

```bash
git push origin main
# Render dashboard → New → Blueprint → pick QACD-MCP → Apply
# then set OLLAMA_API_KEY in Environment (render.yaml leaves it `sync: false`)
```

Live: <https://qacd-mcp.onrender.com> — `/health` → 200, `/` lists the twenty
tools, MCP at `POST /mcp`. Two notes from doing it the hard way:

* Render's public API has no "create blueprint" endpoint (only validate / list /
  retrieve / update), so the service was created with `POST /v1/services`. A
  native runtime service must carry its commands in
  `serviceDetails.envSpecificDetails` (`buildCommand`, `startCommand`) — passing
  them at the top level fails with *"serviceDetails must include
  envSpecificDetails"*.
* Render's GitHub App must be installed on the repository it clones, otherwise
  creation fails with *"repository URL is invalid or unfetchable"*. The tree
  Render builds from is the public `crocrodil666/QACD-MCP`;
  `OneNessTORBlockchain/QACD-MCP` is the canonical (private) mirror of the same
  commit.

The service answers even with no key: `/health` reports `llm_ready: false` and
only `hermes_round` degrades to `{"error": "no_api_key"}`. A disk requires a
paid instance type; on the free tier drop the `disk` block and accept that the
board resets on redeploy.

## Install on www.qaclab.fun

**Shape A — service on the site's box, exposed at a subdomain.**

```bash
git clone https://github.com/crocrodil666/QACD-MCP.git /opt/qacd   # public mirror
cd /opt/qacd
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sudo mkdir -p /var/data && sudo chown www-data /var/data
sudo install -m 600 /dev/null /opt/qacd/.env
# put OLLAMA_API_KEY=... and QACD_DATA_DIR=/var/data in /opt/qacd/.env
```

`scripts/kali_bootstrap.sh` does all of the above plus the unit below:
`sudo bash scripts/kali_bootstrap.sh /opt/qacd` (override the source with
`QACD_REPO=<url>` if you have credentials for the private mirror).

`/etc/systemd/system/qacd.service`:

```ini
[Unit]
Description=QACD MCP lab
After=network.target

[Service]
User=www-data
WorkingDirectory=/opt/qacd
EnvironmentFile=/opt/qacd/.env
ExecStart=/opt/qacd/.venv/bin/python -m qacd.server
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now qacd
curl -s localhost:8000/health
```

Caddy (streaming-safe, one line per site):

```caddyfile
mcp.qaclab.fun {
    reverse_proxy 127.0.0.1:8000
}
```

**Shape B — no box at all.** `www.qaclab.fun` is itself a Render service
(`quantumagenticcyberneticlab.onrender.com`), so the lab can live beside it as
its own service. That is what is deployed: `qacd-mcp` holds the custom domain
`mcp.qaclab.fun` and needs exactly one DNS record at the zone that serves
`qaclab.fun`:

```dns
mcp  CNAME  qacd-mcp.onrender.com
```

Until that record is added, point clients at the Render hostname:
`https://qacd-mcp.onrender.com/mcp` (already answering `initialize`). Do not
proxy MCP through the site's Flask app — `gunicorn app:app` runs sync workers,
and a streamable-HTTP request would pin one until the client disconnects.

If it must live under the existing site instead of a subdomain:

```caddyfile
www.qaclab.fun {
    handle_path /qacd/* {
        reverse_proxy 127.0.0.1:8000
    }
    # …the rest of the site
}
```

nginx equivalent — the four lines that matter are `proxy_buffering off`, an
empty `Connection` header, HTTP/1.1, and a long read timeout:

```nginx
location /qacd/mcp {
    proxy_pass http://127.0.0.1:8000/mcp;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host $host;
    proxy_buffering off;
    proxy_read_timeout 3600s;
}
```

**Shape B — point clients at the Render URL.** Nothing to install; the endpoint
is `https://<service>.onrender.com/mcp`.

**Client registration** (Cline / Claude Desktop `mcpServers`, streamable HTTP):

```json
{
  "mcpServers": {
    "qacd": {
      "type": "streamableHttp",
      "url": "https://mcp.qaclab.fun/mcp"
    }
  }
}
```

```bash
claude mcp add --transport http qacd https://mcp.qaclab.fun/mcp
```

Helpers: `scripts/bench.py` (strategy sweep as a table) and
`scripts/kali_bootstrap.sh` (box prep + systemd + proxy reminder).

## Security

* Configuration is environment-only; `.env` is gitignored and `.env.example`
  carries no values.
* The MCP endpoint is **anonymous by design** — that is the brief (an open
  plugin). If a deployment needs a gate, terminate it at the proxy (Cloudflare
  Access / Caddy `basicauth`) rather than in the lab code.
* Outbound traffic is exactly the configured model endpoint; nothing else
  leaves the process.
* **Rotate anything that was ever pasted into a chat or shell**: the Ollama key,
  the Render API key, the SSH key and any GitHub token. Set the new values in
  the host's `.env` / Render dashboard, never in the repo.

## Layout

```
qacd/
  ir.py          typed ops, canonical digests, execute/invert with step traces
  ops.py         seven reversible byte operators (+ per-position inverse maps)
  fixtures.py    20 deterministic hidden-pipeline fixtures with a sha256 oracle
  solver.py      candidate model, backward walk, crib scoring
  mitm.py        exact meet-in-the-middle with a per-header suffix index
  mutation.py    mutation moves + budgeted beam search
  fusion.py      composition / consensus / joint
  loop.py        the cybernetic loop: probe selection, resume, final scan
  quantum.py     Cirq selection circuits, coupled + independent + classical arms
  workers.py     Hermes pool, grammar policing, duplicate quarantine
  adapters_rt.py Python / Node / Rust runners + divergence locator
  board.py       SQLite: board cards, versioned skills, leased jobs
  config.py      env-only settings
  lab.py         the service layer every tool delegates to
  server.py      MCP surface (tools, resources, /health, /)
tests/           test_core.py (29), test_mcp.py (7)
scripts/         bench.py, kali_bootstrap.sh
hermes/          agents.yaml — the ten-agent lab definition
```

## Limitations, stated plainly

* The exact solver is complete **over the published alphabet** and only under
  the space cap (`A**L ≤ 40M`). Above it the loop still runs, but exhaustiveness
  is not claimed and answers remain oracle-verified.
* Fixtures are synthetic and deterministic on purpose: they measure inference,
  budgeting and replayability — not real-world cipher hardness.
* Quantum arms are finite-shot simulator experiments; the verdict is only as
  meaningful as the frontier it races over.
* SQLite plus an in-process run index: cards and skills persist across restarts,
  `run_id`s do not (card evidence does).
* Node/Rust adapters are optional. A missing runtime yields an `error` entry and
  `byte_identical: false` — never a silent pass.

MIT licensed. Built by OneNess Technologies.


