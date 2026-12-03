"""Lab service: every operation the MCP tool surface exposes.

The MCP layer stays a thin schema shell; all behaviour lives here so it can be
tested without a transport. Runs are kept in-process for fast replay and also
written to the permanent Discovery Board, so an explanation survives a restart
even though the run index does not.
"""
from __future__ import annotations

import base64
import hashlib
import math
import time
import uuid

from . import board
from .adapters_rt import (build_rust, first_divergence, run_node, run_python,
                          run_rust)
from .config import get_settings
from .fixtures import make_suite
from .fusion import composition, consensus, joint
from .ir import Op, execute, get_op, graph_digest, invert, known_ops
from .loop import run_loop
from .mitm import solve_fixture
from .quantum import HAVE_CIRQ, adjudicate_arm
from .solver import body_bytes, crib_score, evaluate
from .workers import Pool, brief_for, parse_chain

_FIXTURES: dict = {}
_RUNS: dict = {}
_RUST = {"path": None, "tried": False}


def fixtures() -> dict:
    if not _FIXTURES:
        for f in make_suite():
            _FIXTURES[f.fid] = f
    return _FIXTURES


def get_fixture(fid: str):
    fx = fixtures().get(str(fid))
    if fx is None:
        raise KeyError(f"unknown fixture: {fid}")
    return fx


def fixture_index() -> list:
    return [{"fid": f.fid, "difficulty": f.difficulty, "stages": f.stages,
             "cipher_len": len(f.ciphertext), "b64_wrapped": f.b64_wrapped,
             "header_choices": f.header_choices, "note": f.note}
            for f in sorted(fixtures().values(), key=lambda f: f.fid)]


def _new_run(kind: str, fid: str, payload: dict) -> str:
    run_id = f"run_{uuid.uuid4().hex[:12]}"
    _RUNS[run_id] = {"run_id": run_id, "kind": kind, "fixture": fid,
                     "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                 time.gmtime()),
                     **payload}
    return run_id


def get_run(run_id: str) -> dict:
    run = _RUNS.get(str(run_id))
    if run is None:
        raise KeyError(f"unknown run: {run_id} (in-process index resets on "
                       "restart; card evidence persists on the board)")
    return run


def _entropy(data: bytes) -> float:
    if not data:
        return 0.0
    freq: dict = {}
    for b in data:
        freq[b] = freq.get(b, 0) + 1
    n = len(data)
    return round(-sum((c / n) * math.log2(c / n) for c in freq.values()), 4)


def _printable_ratio(data: bytes) -> float:
    if not data:
        return 0.0
    ok = sum(1 for b in data if 32 <= b <= 126 or b in (9, 10, 13))
    return round(ok / len(data), 4)


def inspect_artifact(*, fixture_id: str = "", artifact_hex: str = "",
                     artifact_b64: str = "", header_choices=None,
                     stages: int = 0) -> dict:
    """Structural facts about an artifact: framing candidates, entropy, and
    whether it looks like a base64 envelope. Never guesses a plaintext."""
    if fixture_id:
        f = get_fixture(fixture_id)
        blob = f.ciphertext
        choices = f.header_choices
        stages = stages or f.stages
        note = f.note
        b64 = f.b64_wrapped
    else:
        if artifact_b64:
            blob, b64 = base64.b64decode(artifact_b64), True
        elif artifact_hex:
            blob, b64 = bytes.fromhex(artifact_hex), False
        else:
            raise ValueError("provide fixture_id, artifact_hex or artifact_b64")
        choices = [int(c) for c in (header_choices or [1, 2, 3, 4, 5, 9])]
        note = ""
    framed = 1 + blob[0] if blob else 0
    return {
        "length": len(blob),
        "b64_wrapped": b64,
        "entropy": _entropy(blob),
        "printable_ratio": _printable_ratio(blob),
        "first_bytes_hex": blob[:16].hex(),
        "self_described_header": framed,
        "header_choices": choices,
        "declared_body_len": max(0, len(blob) - framed),
        "chain_stages_hint": stages or None,
        "operator_alphabet": known_ops(),
        "note": note,
        "warning": ("self-described header is a claim, not evidence; framing "
                    "must be contested by experiment"),
    }


def start_experiment(fixture_id: str, *, strategy: str = "full_loop",
                     max_rounds: int = 8, probe_budget: int = 24,
                     frontier_cap: int = 256, seed: int = 7,
                     post: bool = True) -> dict:
    """Run the cybernetic loop on one fixture and record the evidence."""
    f = get_fixture(fixture_id)
    res = run_loop(f, strategy=strategy, max_rounds=max_rounds,
                   probe_budget=probe_budget, frontier_cap=frontier_cap,
                   seed=seed)
    run_id = _new_run("experiment", f.fid, {
        "strategy": strategy, "seed": seed, "result": res.to_json(),
        "truth_header": f.truth_header,
        "truth_chain_digest": graph_digest(f.chain),
        "oracle_sha256": f.oracle_sha256})
    card = ""
    if post:
        card = board.post_card(
            kind="experiment",
            title=f"{f.fid} {strategy}: {'solved' if res.solved else 'open'} "
                  f"after {res.rounds} rounds",
            body=(f"Candidate: {res.candidate}\nReason: {res.reason}\n"
                  f"Probes: {res.probe_bytes}B  Combos: {res.combos}\n"
                  f"Frontier: {res.frontier_sizes}"),
            run_id=run_id, fixture_id=f.fid,
            digests={"graph": graph_digest(
                [Op.from_json(o) for o in (res.candidate or {}).get(
                    "chain", [])]) if res.candidate else "",
                "evidence": res.final_digest,
                "truth": graph_digest(f.chain)},
            evidence={"probes": res.probes, "revealed": res.revealed,
                      "frontier_sizes": res.frontier_sizes,
                      "reason": res.reason})
        board.set_sentinel(card, "confirmed" if res.solved else "pending",
                           note=res.reason)
    return {"run_id": run_id, "card_id": card, "fixture": f.fid,
            "strategy": strategy, **res.to_json()}


def why_survived(run_id: str, limit: int = 12) -> dict:
    """Explain a decision: which candidates shared the surviving crib evidence,
    what each was consistent with, and which probes are load-bearing."""
    run = get_run(run_id)
    f = get_fixture(run["fixture"])
    revealed = [(int(p), bytes.fromhex(h)) for p, h in run["result"]["revealed"]]
    sol = solve_fixture(f, revealed, frontier_cap=256)
    rows = consensus([(c.header, tuple(c.ops)) for c in sol["candidates"]],
                     f, revealed)[:limit]
    total_bytes = sum(len(e) for _, e in revealed)
    explains = []
    for r in rows:
        land, pv = evaluate(r["chain"], body_bytes(f)[r["header"]:])
        wins, hits = crib_score(land, pv, r["header"], revealed)
        explains.append({
            "header": r["header"], "digest": r["digest"],
            "crib_windows_matched": wins,
            "crib_bytes_matched": hits,
            "crib_bytes_available": total_bytes,
            "votes": r["votes"],
            "chain": [o.to_json() for o in r["chain"]],
            "is_ground_truth": r["digest"] == graph_digest(f.chain),
        })
    return {
        "run_id": run_id, "fixture": f.fid, "strategy": run["strategy"],
        "verdict": run["result"]["reason"],
        "probes_bought": run["result"]["probes"],
        "crib_state": [[p, v.hex()] for p, v in revealed],
        "frontier_sizes": run["result"]["frontier_sizes"],
        "survivors": explains,
        "elimination_accounting": {
            "frontier_start": run["result"]["frontier_sizes"][0]
            if run["result"]["frontier_sizes"] else 0,
            "frontier_end": len(sol["candidates"]),
            "probe_bytes": run["result"]["probe_bytes"],
            "combos_spent": sol["combos"],
        },
        "note": ("a survivor is not a proof: it is a chain that has not yet "
                 "been contradicted by a purchased byte"),
    }


def compare_runs(run_a: str, run_b: str) -> dict:
    """Head-to-head on the currencies that cost something: probes, rounds,
    combinations, wall time. Solved beats unsolved; then fewer probes wins."""
    a, b = get_run(run_a), get_run(run_b)
    ra, rb = a["result"], b["result"]

    def verdict_key(r):
        return (1 if r["solved"] else 0, -r["probe_bytes"], -r["rounds"],
                -r["combos"])

    winner = a if verdict_key(ra) >= verdict_key(rb) else b
    same_fixture = a["fixture"] == b["fixture"]
    return {
        "a": {"run_id": a["run_id"], "fixture": a["fixture"],
              "strategy": a["strategy"], "solved": ra["solved"],
              "rounds": ra["rounds"], "probe_bytes": ra["probe_bytes"],
              "combos": ra["combos"], "wall_s": ra["wall_s"],
              "reason": ra["reason"], "digest": ra["final_digest"]},
        "b": {"run_id": b["run_id"], "fixture": b["fixture"],
              "strategy": b["strategy"], "solved": rb["solved"],
              "rounds": rb["rounds"], "probe_bytes": rb["probe_bytes"],
              "combos": rb["combos"], "wall_s": rb["wall_s"],
              "reason": rb["reason"], "digest": rb["final_digest"]},
        "same_fixture": same_fixture,
        "winner": winner["run_id"],
        "delta": {"probe_bytes": ra["probe_bytes"] - rb["probe_bytes"],
                  "rounds": ra["rounds"] - rb["rounds"],
                  "combos": ra["combos"] - rb["combos"],
                  "wall_s": round(ra["wall_s"] - rb["wall_s"], 3)},
        "caveat": ("different fixtures: this is a cost comparison, not a "
                   "controlled contrast" if not same_fixture else ""),
    }


def replay_decision(run_id: str) -> dict:
    """Re-execute the winning graph from scratch and re-derive its digest.
    A decision only counts as replayable if the bytes come back identical."""
    run = get_run(run_id)
    f = get_fixture(run["fixture"])
    cand = run["result"].get("candidate")
    if not cand:
        return {"run_id": run_id, "replayable": False,
                "reason": "run produced no candidate"}
    chain = [Op.from_json(o) for o in cand["chain"]]
    header = int(cand["header"])
    body = body_bytes(f)[header:]
    ex = execute(chain, f.plaintext)
    dec = invert(chain, body)
    got = hashlib.sha256(dec.output).hexdigest() if dec.ok else ""
    return {
        "run_id": run_id, "fixture": f.fid, "header": header,
        "graph_digest": graph_digest(chain),
        "recorded_evidence_digest": run["result"].get("final_digest", ""),
        "encrypt_steps": [s.op for s in ex.steps],
        "decrypt_ok": dec.ok,
        "recomputed_plaintext_sha256": got,
        "oracle_sha256": f.oracle_sha256,
        "replayable": dec.ok and got == f.oracle_sha256,
        "evidence_matches": got == run["result"].get("final_digest", ""),
        "decrypted_head": dec.output[:48].decode("ascii", "replace"),
    }


def cross_runtime(fixture_id: str, *, cases: int = 3, build: bool = False) -> dict:
    """Byte-equality of the same graph across Python, Node and Rust, with the
    first divergent runtime/case/step located when they disagree."""
    f = get_fixture(fixture_id)
    body = body_bytes(f)
    payloads = [(body + bytes([i, 0x5A, 0x00])).hex() for i in range(cases)]
    results = {"python": run_python(f.chain, payloads, f.truth_header)}
    if not _RUST["tried"] or build:
        _RUST["tried"] = True
        try:
            _RUST["path"] = build_rust(_rust_dir())
        except Exception:  # toolchain missing is data, not a crash
            _RUST["path"] = None
    try:
        results["node"] = run_node(f.chain, payloads, f.truth_header)
    except Exception as exc:
        results["node"] = {"runtime": "node", "error": f"{type(exc).__name__}: {exc}"}
    if _RUST["path"]:
        results["rust"] = run_rust(f.chain, payloads, f.truth_header,
                                   _RUST["path"])
    else:
        results["rust"] = {"runtime": "rust", "error": "toolchain/binary unavailable"}
    ok = {}
    ref = results["python"]["cases"]
    for name, res in results.items():
        ok[name] = ("cases" in res and res["cases"] == ref)
    return {"fixture": f.fid, "runtimes": sorted(results),
            "byte_identical": ok, "divergence": first_divergence(results),
            "errors": {k: v.get("error") for k, v in results.items()
                       if v.get("error")},
            "cases": len(payloads)}


def _rust_dir():
    from pathlib import Path
    return Path(get_settings().data_dir) / "rust_worker"


def adjudicate(fixture_id: str, *, shots: int = 256, trials: int = 8) -> dict:
    """Quantum-vs-classical arm race over the surviving frontier. The truth index
    comes from the laboratory oracle, never from a model."""
    f = get_fixture(fixture_id)
    if not HAVE_CIRQ:
        return {"fixture": f.fid, "error": "cirq unavailable"}
    sol = solve_fixture(f, f.crib_windows, frontier_cap=16)
    cands = sol["candidates"][:8]
    if not cands:
        return {"fixture": f.fid, "error": "no candidates in frontier"}
    total = sum(len(e) for _, e in f.crib_windows)
    meta = []
    for c in cands:
        land, pv = evaluate(c.ops, body_bytes(f)[c.header:])
        _wins, hits = crib_score(land, pv, c.header, f.crib_windows)
        meta.append({"consistency": (hits / total) if total else 0.0,
                     "crib_hits": hits})
    truth = graph_digest(f.chain)
    truth_index = next((i for i, c in enumerate(cands)
                        if graph_digest(list(c.ops)) == truth), 0)
    arm = adjudicate_arm(meta, truth_index, shots=shots, trials=trials, seed=7)
    arm.update({"fixture": f.fid, "frontier": len(sol["candidates"]),
                "truth_in_frontier": any(graph_digest(list(c.ops)) == truth
                                         for c in cands),
                "candidates": [{"header": c.header,
                                "digest": c.digest,
                                "consistency": m["consistency"]}
                               for c, m in zip(cands, meta)]})
    return arm


def execute_graph(chain_json, cases_hex, *, header: int = 0,
                  runtime: str = "python") -> dict:
    """Run an agent-emitted graph across a runtime. Unknown operators are
    rejected up front; a runtime disagreement is reported, not hidden."""
    chain = []
    for item in chain_json or []:
        if not isinstance(item, dict) or "op" not in item:
            raise ValueError(f"malformed step: {item!r}")
        op = Op.from_json(item)
        try:
            get_op(op.name)          # registry check, explicit rejection
        except KeyError:
            raise ValueError(f"unknown operator: {op.name}") from None
        chain.append(op)
    if not chain:
        raise ValueError("empty chain")
    cases = [str(c) for c in cases_hex]
    if runtime == "node":
        return run_node(chain, cases, header)
    if runtime == "rust":
        if not _RUST["path"]:
            _RUST["tried"] = True
            _RUST["path"] = build_rust(_rust_dir())
        return run_rust(chain, cases, header, _RUST["path"])
    return run_python(chain, cases, header)


def hermes_round(fixture_id: str, *, workers_per_model: int = 5,
                 rounds: int = 1, post: bool = True) -> dict:
    """One or more rounds of the ten-agent Hermes lab. Agents only propose typed
    graphs; the verifier scores them; duplicates get quarantined."""
    cfg = get_settings()
    f = get_fixture(fixture_id)
    if not cfg.llm_ready:
        return {"fixture": f.fid, "error": "no_api_key",
                "hint": "set OLLAMA_API_KEY (and MODEL_A / MODEL_B) to run pools",
                "models": [cfg.model_a, cfg.model_b],
                "planned_workers": 2 * workers_per_model}
    pool = Pool(f, f.crib_windows, workers_per_model=workers_per_model)
    brief = brief_for(f)
    rounds_out = []
    for i in range(max(1, rounds)):
        recs = pool.run_round(brief)
        status = {}
        for r in recs:
            status[r.status] = status.get(r.status, 0) + 1
        valid = [(r.digest, r.chain, r.score) for r in recs
                 if r.ok and r.status == "proposed"]
        pairs = [(f.truth_header, c) for _, c, _ in valid]
        fused = joint(pairs, f, f.crib_windows) if pairs else []
        truth = graph_digest(f.chain)
        rounds_out.append({
            "round": i + 1,
            "status_counts": status,
            "proposed": len(valid),
            "distinct_digests": len({d for d, _, _ in valid}),
            "best": ({"digest": fused[0]["digest"],
                      "header": fused[0]["header"],
                      "score": fused[0]["score"],
                      "votes": fused[0]["votes"],
                      "is_ground_truth": fused[0]["digest"] == truth}
                     if fused else None),
            "verdicts": [{"worker": r.worker_id, "pool": r.pool,
                          "status": r.status, "digest": r.digest[:12],
                          "score": list(r.score),
                          "detail": (r.detail or "")[:200]} for r in recs],
        })
    card = ""
    if post:
        card = board.post_card(
            kind="hermes", title=f"{f.fid} hermes x{rounds}",
            body=f"models {cfg.model_a} + {cfg.model_b}, "
                 f"{workers_per_model} workers each",
            fixture_id=f.fid,
            evidence={"rounds": rounds_out, "brief": brief})
    return {"fixture": f.fid, "card_id": card, "models": [cfg.model_a,
                                                         cfg.model_b],
            "workers": 2 * workers_per_model, "rounds": rounds_out}


def benchmark(*, fixtures=None, strategies=("fixed", "single_update",
                                            "full_loop"),
              max_rounds: int = 6, probe_budget: int = 18,
              seed: int = 7) -> dict:
    """Strategy sweep under identical budgets. Every row is verified by the
    oracle, so 'solved' is never self-reported."""
    ids = [str(x) for x in fixtures] if fixtures else sorted(fixtures())
    rows = []
    for fid in ids:
        f = get_fixture(fid)
        for strat in strategies:
            res = run_loop(f, strategy=strat, max_rounds=max_rounds,
                           probe_budget=probe_budget, seed=seed)
            rows.append({"fixture": f.fid, "difficulty": f.difficulty,
                         "strategy": strat, "solved": res.solved,
                         "rounds": res.rounds, "probe_bytes": res.probe_bytes,
                         "combos": res.combos, "wall_s": res.wall_s,
                         "reason": res.reason})
    summary = {}
    for strat in strategies:
        sel = [r for r in rows if r["strategy"] == strat]
        n = len(sel) or 1
        summary[strat] = {
            "solved": sum(1 for r in sel if r["solved"]), "n": len(sel),
            "solve_rate": round(sum(1 for r in sel if r["solved"]) / n, 3),
            "mean_probe_bytes": round(sum(r["probe_bytes"] for r in sel) / n, 2),
            "mean_rounds": round(sum(r["rounds"] for r in sel) / n, 2),
            "mean_wall_s": round(sum(r["wall_s"] for r in sel) / n, 3),
        }
    return {"rows": rows, "summary": summary,
            "budget": {"max_rounds": max_rounds, "probe_budget": probe_budget},
            "caveat": ("all strategies share the solver and oracle meter; "
                       "budget is evaluated chains plus purchased bytes")}


def start_job(fixture_id: str, *, strategy: str = "full_loop",
              max_rounds: int = 8, probe_budget: int = 24,
              seed: int = 7) -> dict:
    """Durable run: checkpoints every round so a killed worker can be resumed."""
    f = get_fixture(fixture_id)
    job_id = "job_" + uuid.uuid4().hex[:12]
    payload = {"fixture_id": f.fid, "strategy": strategy, "seed": seed,
               "max_rounds": max_rounds, "probe_budget": probe_budget}
    board.job_put(job_id, "loop", payload)
    board.job_claim(job_id, "inline", ttl_s=3600)
    res = run_loop(f, strategy=strategy, max_rounds=max_rounds,
                   probe_budget=probe_budget, seed=seed,
                   state_cb=lambda st: board.job_checkpoint(job_id, st))
    board.job_finish(job_id, res.to_json())
    _new_run("job", f.fid, {"strategy": strategy, "seed": seed,
                            "result": res.to_json(), "job_id": job_id,
                            "truth_header": f.truth_header,
                            "truth_chain_digest": graph_digest(f.chain),
                            "oracle_sha256": f.oracle_sha256})
    return {"job_id": job_id, "state": "done", "fixture": f.fid,
            **res.to_json()}


def resume_job(job_id: str, *, max_rounds: int = 12) -> dict:
    """Resume from the last checkpoint; same evidence digest as an unbroken run."""
    rec = board.job_get(job_id)
    if rec is None:
        raise KeyError(f"unknown job: {job_id}")
    if rec["state"] == "done":
        return {"job_id": job_id, "state": "done", "already_finished": True,
                "result": rec["result"]}
    if not board.job_claim(job_id, "inline", ttl_s=3600):
        return {"job_id": job_id, "state": rec["state"], "claimed": False,
                "lease_owner": rec["lease_owner"]}
    payload = rec["payload"] or {}
    f = get_fixture(payload.get("fixture_id", ""))
    ck = rec["checkpoint"] or {}
    resume_state = ({"revealed": ck["revealed"], "spent": ck.get("spent", 0),
                     "round": ck.get("round", 0), "combos": ck.get("combos", 0)}
                    if ck.get("revealed") else None)
    res = run_loop(f, strategy=payload.get("strategy", "full_loop"),
                   max_rounds=max_rounds,
                   probe_budget=payload.get("probe_budget", 24),
                   seed=payload.get("seed", 7),
                   resume_state=resume_state,
                   state_cb=lambda st: board.job_checkpoint(job_id, st))
    board.job_finish(job_id, res.to_json())
    run_id = _new_run("job-resume", f.fid,
                      {"strategy": payload.get("strategy", "full_loop"),
                       "seed": payload.get("seed", 7),
                       "result": res.to_json(), "job_id": job_id,
                       "truth_header": f.truth_header,
                       "truth_chain_digest": graph_digest(f.chain),
                       "oracle_sha256": f.oracle_sha256})
    return {"job_id": job_id, "state": "done", "run_id": run_id,
            "resumed_from_round": ck.get("round"), "fixture": f.fid,
            **res.to_json()}


def promote_skill(*, name: str, title: str, body_md: str, test_script: str,
                  evidence_card: str, promoted_by: str = "hermes",
                  validations: int = 2) -> dict:
    """Skills need >=2 independent reproductions plus a runnable validation."""
    if int(validations) < 2:
        raise ValueError("skill promotion requires >=2 independent "
                         "reproductions")
    if not str(test_script).strip():
        raise ValueError("skill promotion requires a validation script")
    return board.promulgate_skill(name=name, title=title, body_md=body_md,
                                  test_script=test_script,
                                  evidence_card=evidence_card,
                                  promoted_by=promoted_by,
                                  validations=int(validations))


def skill_detail(name: str, version: int | None = None) -> dict:
    rec = board.get_skill(name, version)
    if rec is None:
        raise KeyError(f"unknown skill: {name}")
    out = dict(rec)
    out["markdown"] = board.render_skill_md(rec)
    return out


def status() -> dict:
    """Health/info: what the lab can actually do in this process right now."""
    import shutil
    cfg = get_settings()
    return {
        "service": cfg.public(),
        "operators": known_ops(),
        "fixtures": len(fixtures()),
        "runs_indexed": len(_RUNS),
        "cirq": HAVE_CIRQ,
        "node": shutil.which("node") is not None,
        "cargo": shutil.which("cargo") is not None,
        "llm_ready": cfg.llm_ready,
        "board": {"cards": len(board.list_cards(limit=1000)),
                  "skills": len(board.list_skills())},
        "invariants": [
            "workers emit typed JSON only; grammar and scoring are verifier "
            "duties, model metrics are never trusted",
            "board corrections append and supersede; nothing is deleted",
            "skill promotion needs >=2 independent reproductions + validation",
            "a solve is a sha256 match against the oracle, never a model claim",
            "resume reproduces the same evidence digest as an unbroken run",
        ],
    }






