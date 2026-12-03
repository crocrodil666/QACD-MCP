"""The cybernetic loop: observe, propose, discriminate, fuse, checkpoint.

While more than one candidate survives the exact solver, the loop generates a
discriminating experiment: it buys the plaintext position where the frontier
disagrees most, per byte of probe cost. Fixed-order, single-update, and
full-loop strategies share the solver and the oracle meter. State is
checkpointed every round; resume reproduces the same final digest.
"""
from __future__ import annotations

import hashlib
import random
import time
from dataclasses import dataclass, field

from .fixtures import Fixture
from .ir import invert, graph_digest
from .mitm import solve_fixture
from .solver import body_bytes, predict_positions


@dataclass
class Oracle:
    fx: Fixture
    spent: int = 0
    log: list = field(default_factory=list)

    def reveal(self, pos: int, k: int = 1) -> tuple[int, bytes]:
        k = max(1, int(k))
        seg = self.fx.plaintext[pos:pos + k]
        if not seg:
            return pos, b""
        self.spent += len(seg)
        self.log.append([pos, seg.hex()])
        return pos, seg


def merge_windows(windows, pos: int, seg: bytes) -> list:
    out = {p: bytes(v) for p, v in windows}
    for i, b in enumerate(seg):
        out[pos + i] = bytes([b])
    return [(p, out[p]) for p in sorted(out)]


def disagreement_map(frontier_ops, body, positions) -> dict[int, int]:
    votes: dict[int, dict[int, int]] = {}
    for ops in frontier_ops:
        for p, v in predict_positions(ops, body, positions).items():
            votes.setdefault(p, {}).setdefault(int(v), 0)
            votes[p][int(v)] += 1
    return {p: len(c) for p, c in votes.items()}


def known_positions(revealed) -> set:
    out = set()
    for p, seg in revealed:
        for i in range(len(seg)):
            out.add(p + i)
    return out


def pick_probe(frontier_ops, body, *, strategy, revealed, rng,
               scan_stride=3):
    n = len(body)
    known = known_positions(revealed)
    if strategy == "fixed":
        pos = 0
        while pos in known and pos < n - 1:
            pos += 1
        return (pos, 2) if pos < n else None
    cand = [p for p in range(0, n, scan_stride) if p not in known] or \
        [p for p in range(n) if p not in known]
    if not cand:
        return None
    if strategy in ("infogain", "full_loop", "single_update"):
        dis = disagreement_map(frontier_ops, body, cand)
        if max(dis.values(), default=1) <= 1:
            # the sampled columns cannot separate the frontier; widen before
            # spending a probe on a byte that cannot discriminate
            wide = [p for p in range(n) if p not in known]
            dis = disagreement_map(frontier_ops, body, wide) if wide else {}
            if not dis or max(dis.values(), default=1) <= 1:
                return None      # observationally equivalent: no probe helps
            cand = wide
        best = max(cand, key=lambda p: (dis.get(p, 0), -p))
        return (best, 3 if strategy == "single_update" else 2)
    return (rng.choice(cand), 2)


def oracle_verify(fx, cand_ops, header):
    res = invert(list(cand_ops), body_bytes(fx)[header:])
    if not res.ok or len(res.output) != len(fx.plaintext):
        return False, ""
    dig = hashlib.sha256(res.output).hexdigest()
    return dig == fx.oracle_sha256, dig


@dataclass
class LoopResult:
    solved: bool
    candidate: dict | None
    rounds: int
    probe_bytes: int
    combos: int
    wall_s: float
    frontier_sizes: list
    unresolved: int
    reason: str
    final_digest: str
    revealed: list = field(default_factory=list)   # [[pos, hex], ...]
    probes: list = field(default_factory=list)     # oracle purchases in order

    def to_json(self) -> dict:
        return self.__dict__.copy()


def run_loop(fx: Fixture, *, strategy: str = "full_loop",
             max_rounds: int = 12, probe_budget: int = 24,
             frontier_cap: int = 256, seed: int = 7,
             verify_budget: int = 32,
             state_cb=None, resume_state: dict | None = None) -> LoopResult:
    """Strategy in {fixed, single_update, full_loop}.

    Two channels are budgeted separately and never mixed: the oracle meter
    (``probe_budget`` plaintext bytes) and the verification channel
    (``verify_budget`` sha256 tests). Probing exists to shrink a frontier that
    is too large to verify; verification decides among what remains.

    resume_state: {"revealed": [[pos,hex]..], "spent": int, "round": int,
    "combos": int} restores a crashed/killed campaign; determinism gives the
    same final evidence digest as an uninterrupted run. A resume always gets
    at least the checkpointed round to work with, so a campaign checkpointed at
    round k can be resumed with any ``max_rounds >= k``.
    """
    t0 = time.time()
    rng = random.Random(seed)
    oracle = Oracle(fx)
    if resume_state:
        revealed = [(int(p), bytes.fromhex(h))
                    for p, h in resume_state["revealed"]]
        oracle.spent = int(resume_state.get("spent", 0))
        start_round = int(resume_state.get("round", 0)) + 1
        combos_total = int(resume_state.get("combos", 0))
        # never strand a resume outside the round window
        max_rounds = max(int(max_rounds), start_round)
    else:
        revealed = list(fx.crib_windows)
        start_round = 1
        combos_total = 0
    body = body_bytes(fx)[fx.truth_header:]
    frontier_sizes = []
    last_frontier: list = []
    winner = None
    winner_digest = ""
    reason = "max_rounds"
    solved = False
    rounds = start_round - 1

    def try_finish(cands, tag):
        nonlocal solved, winner, winner_digest, reason
        if len(cands) == 1:
            c = cands[0]
            ok, dig = oracle_verify(fx, c.ops, c.header)
            solved, winner, winner_digest = ok, c.to_json(), dig
            reason = tag if ok else "wrong_unique:" + tag
            return ok
        return False

    for rnd in range(start_round, max_rounds + 1):
        rounds = rnd
        sr = solve_fixture(fx, revealed, frontier_cap=frontier_cap)
        combos_total += sr["combos"]
        cands = sr["candidates"]
        frontier_sizes.append(len(cands))
        last_frontier = [(c.header, c.ops) for c in cands]
        if try_finish(cands, "verified_unique"):
            break
        if oracle.spent >= probe_budget:
            reason = "probe_budget"
            break
        if not cands:
            reason = "no_candidates"
            break
        # sample the whole frontier evenly: truncating it to its first members
        # would mislabel separable frontiers as observationally equivalent
        if len(cands) <= 96:
            sample = cands
        else:
            step = max(1, len(cands) // 96)
            sample = cands[::step]
        pk = pick_probe([c.ops for c in sample], body,
                        strategy=strategy, revealed=revealed, rng=rng)
        if pk is None:
            # nothing left to buy: verify the equivalent frontier instead of
            # burning probes, and say exactly which reason fired
            for (h, ops) in last_frontier[:max(1, verify_budget)]:
                ok, dig = oracle_verify(fx, ops, h)
                if ok:
                    solved = True
                    winner = {"header": h,
                              "chain": [o.to_json() for o in ops]}
                    winner_digest = dig
                    reason = "verified_equivalent_frontier"
                    break
            if not solved:
                reason = "indistinguishable"
            break
        pos, width = pk
        _, seg = oracle.reveal(pos, width)
        revealed = merge_windows(revealed, pos, seg)
        if strategy == "single_update" and rnd > start_round:
            sr2 = solve_fixture(fx, revealed, frontier_cap=frontier_cap)
            combos_total += sr2["combos"]
            frontier_sizes.append(len(sr2["candidates"]))
            last_frontier = [(c.header, c.ops) for c in sr2["candidates"]]
            if not try_finish(sr2["candidates"], "verified_single_update"):
                reason = "single_update_unresolved"
            break
        if state_cb is not None:
            state_cb({
                "round": rnd,
                "revealed": [[p, v.hex()] for p, v in revealed],
                "spent": oracle.spent, "combos": combos_total,
                "frontier": [graph_digest(list(o)) for _, o
                             in last_frontier][:64],
                "solved": solved,
            })
    if not solved and last_frontier and reason in ("max_rounds", "probe_budget",
                                                   "indistinguishable"):
        for (h, ops) in last_frontier[:8]:
            ok, dig = oracle_verify(fx, ops, h)
            if ok:
                solved, winner, winner_digest = True, {
                    "header": h,
                    "chain": [o.to_json() for o in ops]}, dig
                reason = "verified_final_scan"
                break
    return LoopResult(solved=solved, candidate=winner, rounds=rounds,
                      probe_bytes=oracle.spent, combos=combos_total,
                      wall_s=round(time.time() - t0, 3),
                      frontier_sizes=frontier_sizes, unresolved=len(last_frontier),
                      reason=reason, final_digest=winner_digest,
                      revealed=[[p, v.hex()] for p, v in revealed],
                      probes=list(oracle.log))
