"""QACD MCP surface: the conversational entry point.

Anonymous by design (the brief calls for an open plugin): no bearer token is
enforced. Every tool delegates to ``qacd.lab`` so the transport layer stays
dumb, and every failure comes back as ``{"error": ...}`` rather than a stack
trace, because an agent reads these responses.

Transport: streamable HTTP at ``/mcp`` (env ``QACD_MCP_PATH``), with ``/health``
and ``/`` for probes and tool discovery.
"""
from __future__ import annotations

import os
import traceback

from mcp.server.fastmcp import FastMCP

from . import board, lab
from .config import get_settings

INSTRUCTIONS = (
    "QACD is a Quantum Agentic Cybernetic Decryption lab. It treats a "
    "cryptographic artifact as a hypothesis space: agents propose executable "
    "operator graphs, the verifier charges them against a byte oracle, and "
    "only candidates that survive a discriminating experiment are carried "
    "forward. Nothing is claimed solved unless its plaintext SHA-256 matches "
    "the oracle. Use list_fixtures -> start_experiment -> why_survived -> "
    "replay_decision to follow one decision end to end."
)


def _safe(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # transport must never leak a traceback
        return {"error": f"{type(exc).__name__}: {exc}",
                "trace": traceback.format_exc(limit=3)}


def build_server() -> FastMCP:
    cfg = get_settings()
    mcp = FastMCP(
        name=cfg.service_name,
        instructions=INSTRUCTIONS,
        host=cfg.host,
        port=int(os.environ.get("PORT", cfg.port)),
        streamable_http_path=cfg.mcp_path,
        json_response=True,
        stateless_http=bool(int(os.environ.get("QACD_STATELESS", "1"))),
    )

    # ---- lab -------------------------------------------------------------
    @mcp.tool()
    def server_status() -> dict:
        """Health and capabilities: models, runtimes, board counts, invariants."""
        return _safe(lab.status)

    @mcp.tool()
    def list_fixtures() -> dict:
        """The 20 hidden-transform fixtures (difficulty, stages, framing)."""
        return _safe(lambda: {"fixtures": lab.fixture_index(),
                              "count": len(lab.fixture_index())})

    @mcp.tool()
    def inspect_artifact(fixture_id: str = "", artifact_hex: str = "",
                         header_choices: list[int] | None = None,
                         stages: int = 0) -> dict:
        """Structural facts about an artifact: entropy, printable ratio,
        self-described framing vs the candidate header space. Never guesses
        plaintext."""
        return _safe(lab.inspect_artifact, fixture_id=fixture_id,
                     artifact_hex=artifact_hex,
                     header_choices=header_choices, stages=stages)

    @mcp.tool()
    def start_experiment(fixture_id: str, strategy: str = "full_loop",
                         max_rounds: int = 8, probe_budget: int = 24,
                         seed: int = 7) -> dict:
        """Run the cybernetic loop on a fixture. strategy is one of fixed,
        single_update, full_loop. Returns the verified candidate, probe cost,
        frontier sizes, and the run_id used by why_survived/replay_decision."""
        return _safe(lab.start_experiment, fixture_id, strategy=strategy,
                     max_rounds=max_rounds, probe_budget=probe_budget,
                     seed=seed)

    @mcp.tool()
    def why_survived(run_id: str, limit: int = 12) -> dict:
        """Explain a decision: survivors, the crib bytes each explains, votes,
        and the probe/combination accounting that eliminated the rest."""
        return _safe(lab.why_survived, run_id, limit=limit)

    @mcp.tool()
    def compare_runs(run_a: str, run_b: str) -> dict:
        """Head-to-head on probes, rounds, combinations and wall time; solved
        beats unsolved, then fewer probes wins."""
        return _safe(lab.compare_runs, run_a, run_b)

    @mcp.tool()
    def replay_decision(run_id: str) -> dict:
        """Re-execute the winning graph from scratch and re-derive its digest;
        replayable only if the plaintext bytes come back identical."""
        return _safe(lab.replay_decision, run_id)

    @mcp.tool()
    def cross_runtime_check(fixture_id: str, cases: int = 3,
                            build: bool = False) -> dict:
        """Run one graph through Python, Node and Rust and report byte equality
        plus the first divergent runtime/case/step."""
        return _safe(lab.cross_runtime, fixture_id, cases=cases, build=build)

    @mcp.tool()
    def execute_graph(chain_json: list[dict], cases_hex: list[str],
                      header: int = 0, runtime: str = "python") -> dict:
        """Execute an agent-emitted operator graph over hex cases in a chosen
        runtime (python|node|rust). Unknown operators are rejected up front."""
        return _safe(lab.execute_graph, chain_json, cases_hex,
                     header=header, runtime=runtime)

    @mcp.tool()
    def adjudicate(fixture_id: str, shots: int = 256,
                   trials: int = 8) -> dict:
        """Cirq arms (coupled / independent register) against a matched
        classical control on the surviving frontier. Reports accuracy, depth
        and a verdict; no advantage is assumed."""
        return _safe(lab.adjudicate, fixture_id, shots=shots, trials=trials)

    @mcp.tool()
    def hermes_round(fixture_id: str, workers_per_model: int = 5,
                     rounds: int = 1) -> dict:
        """Run the Hermes lab: two models x N workers propose typed graphs; the
        verifier scores them, quarantines duplicates, and fuses the proposals."""
        return _safe(lab.hermes_round, fixture_id,
                     workers_per_model=workers_per_model, rounds=rounds)

    @mcp.tool()
    def benchmark(fixtures: list[str] | None = None,
                  strategies: list[str] | None = None, max_rounds: int = 6,
                  probe_budget: int = 18) -> dict:
        """Strategy sweep under identical budgets. Every row is oracle-checked,
        so solve rates are evidence, not self-report."""
        return _safe(lab.benchmark, fixtures=fixtures, strategies=strategies,
                     max_rounds=max_rounds, probe_budget=probe_budget)

    # ---- discovery board -------------------------------------------------
    @mcp.tool()
    def board_post(kind: str, title: str, body: str, run_id: str = "",
                   fixture_id: str = "", evidence: dict | None = None) -> dict:
        """Append a permanent card to the Discovery Board (corrections are new
        cards that supersede, never deletions)."""
        return _safe(lambda: {"card_id": board.post_card(
            kind=kind, title=title, body=body, run_id=run_id,
            fixture_id=fixture_id, evidence=evidence or {})})

    @mcp.tool()
    def board_list(kind: str = "", limit: int = 50) -> dict:
        """List board cards, newest first, optionally filtered by kind."""
        return _safe(lambda: {"cards": board.list_cards(kind or None, limit)})

    @mcp.tool()
    def skill_promote(name: str, title: str, body_md: str, test_script: str,
                      evidence_card: str, validations: int = 2) -> dict:
        """Promote a procedure into the versioned skill registry. Requires >=2
        independent reproductions and a runnable validation script."""
        return _safe(lab.promote_skill, name=name, title=title,
                     body_md=body_md, test_script=test_script,
                     evidence_card=evidence_card, validations=validations)

    @mcp.tool()
    def skill_list() -> dict:
        """Latest version of every promoted skill."""
        return _safe(lambda: {"skills": board.list_skills()})

    @mcp.tool()
    def skill_get(name: str, version: int | None = None) -> dict:
        """One skill with its rendered markdown procedure."""
        return _safe(lab.skill_detail, name, version)

    @mcp.tool()
    def job_start(fixture_id: str, strategy: str = "full_loop",
                  max_rounds: int = 8, probe_budget: int = 24,
                  seed: int = 7) -> dict:
        """Start a durable run that checkpoints every round."""
        return _safe(lab.start_job, fixture_id, strategy=strategy,
                     max_rounds=max_rounds, probe_budget=probe_budget,
                     seed=seed)

    @mcp.tool()
    def job_status(job_id: str) -> dict:
        """Job state, lease owner, last checkpoint and result."""
        return _safe(board.job_get, job_id)

    @mcp.tool()
    def job_resume(job_id: str, max_rounds: int = 12) -> dict:
        """Resume from the last checkpoint and finish the campaign."""
        return _safe(lab.resume_job, job_id, max_rounds=max_rounds)

    # ---- resources -------------------------------------------------------
    @mcp.resource("qacd://status")
    def status_resource() -> str:
        """Lab capability snapshot as JSON."""
        import json as _json
        return _json.dumps(lab.status(), indent=2)

    @mcp.resource("qacd://fixtures")
    def fixtures_resource() -> str:
        """Fixture index as JSON."""
        import json as _json
        return _json.dumps(lab.fixture_index(), indent=2)

    # ---- health / discovery ---------------------------------------------
    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request):
        from starlette.responses import JSONResponse
        s = _safe(lab.status)
        return JSONResponse({"status": "ok" if "error" not in s else "degraded",
                             **s})

    @mcp.custom_route("/", methods=["GET"])
    async def index(_request):
        from starlette.responses import JSONResponse
        cfg2 = get_settings()
        return JSONResponse({
            "service": cfg2.service_name,
            "title": cfg2.title,
            "version": cfg2.version,
            "mcp_endpoint": cfg2.mcp_path,
            "transport": "streamable-http",
            "auth": "none",
            "tools": sorted(t.name for t in await mcp.list_tools()),
        })

    return mcp


def main() -> None:
    server = build_server()
    transport = os.environ.get("QACD_TRANSPORT", "streamable-http")
    server.run(transport=transport)


if __name__ == "__main__":
    main()


