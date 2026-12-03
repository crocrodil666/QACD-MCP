"""Graph mutation engine and the shared budgeted beam search.

Moves: param_tweak, type_swap, order_swap, insert_stage, delete_stage,
sibling (xor_const k <-> add_const 256-k), header_move. Each neighbour costs
one evaluation; ties break by canonical digest for reproducibility.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

from .fixtures import Fixture
from .ir import Op, graph_digest
from .solver import (Candidate, body_bytes, crib_score, evaluate,
                     flatten_alphabet)

MOVE_NAMES = ("param_tweak", "type_swap", "order_swap", "insert_stage",
              "delete_stage", "sibling", "header_move")


@dataclass
class SearchCtx:
    fx: Fixture
    bodies: dict = field(default_factory=dict)
    eval_cache: dict = field(default_factory=dict)
    evals_used: int = 0
    nodes_generated: int = 0

    def body(self, header: int) -> bytes:
        if header not in self.bodies:
            self.bodies[header] = body_bytes(self.fx)[header:]
        return self.bodies[header]

    def score(self, cand: Candidate, revealed) -> tuple[int, int]:
        key = (cand.header, cand.digest)
        if key not in self.eval_cache:
            land, pt_val = evaluate(cand.ops, self.body(cand.header))
            self.eval_cache[key] = crib_score(land, pt_val, cand.header, revealed)
            self.evals_used += 1
        return self.eval_cache[key]


def _chain(parts) -> tuple:
    return tuple(Op(n, dict(p)) for n, p in parts)


def neighbours(chain, alphabet, rng, max_stages=5):
    out = []
    L = len(chain)
    atoms = flatten_alphabet(alphabet)
    for i in range(L):
        op = chain[i]
        ps = alphabet.get(op.name) or []
        if ps:
            alt = rng.choice(ps)
            if alt != op.params:
                nc = list(chain)
                nc[i] = Op(op.name, dict(alt))
                out.append(tuple(nc))
        name2, p2 = atoms[rng.randrange(len(atoms))]
        if name2 != op.name:
            nc = list(chain)
            nc[i] = Op(name2, dict(p2))
            out.append(tuple(nc))
        if op.name == "xor_const":
            nc = list(chain)
            nc[i] = Op("add_const", {"k": (256 - op.params["k"]) & 0xFF})
            out.append(tuple(nc))
        elif op.name == "add_const":
            nc = list(chain)
            nc[i] = Op("xor_const", {"k": (-(op.params["k"] % 256)) & 0xFF})
            out.append(tuple(nc))
        if L > 2:
            out.append(tuple(c for j, c in enumerate(chain) if j != i))
        if L < max_stages:
            name3, p3 = atoms[rng.randrange(len(atoms))]
            nc = list(chain)
            nc.insert(i, Op(name3, dict(p3)))
            out.append(tuple(nc))
    for i in range(L - 1):
        nc = list(chain)
        nc[i], nc[i + 1] = nc[i + 1], nc[i]
        out.append(tuple(nc))
    shuf = list(chain)
    rng.shuffle(shuf)
    out.append(tuple(shuf))
    cap = 2 * max(1, L) + 8
    if len(out) > cap:
        out = out[:: len(out) // cap + 1]
    return out


def seed_population(ctx, revealed, rng, per_header=6):
    atoms = flatten_alphabet(ctx.fx.alphabet)
    seeds = []
    for h in ctx.fx.header_choices:
        for _ in range(per_header):
            L = max(2, min(ctx.fx.stages, 3))
            chain = _chain([atoms[rng.randrange(len(atoms))] for _ in range(L)])
            ctx.nodes_generated += 1
            seeds.append(Candidate(h, chain, graph_digest(list(chain))))
    return seeds


def beam_search(ctx, revealed, *, rng, budget=20000, width=96,
                max_stages=None):
    fx = ctx.fx
    max_stages = max_stages or fx.stages
    rl = random.Random(rng.random())
    frontier = seed_population(ctx, revealed, rl)
    best = None
    reason = "budget_exhausted"
    total_bytes = sum(len(e) for _, e in revealed)
    while ctx.evals_used < budget:
        scored = sorted(((ctx.score(c, revealed), c) for c in frontier),
                        key=lambda t: (-t[0][0], -t[0][1], t[1].digest))
        top_sc, top_cand = scored[0]
        if best is None or top_sc > best[0]:
            best = (top_sc, top_cand)
        if best and best[0][0] == len(revealed) and best[0][1] >= total_bytes:
            reason = "crib_consistent"
            break
        frontier = [c for _, c in scored[:width]]
        nxt = []
        for cand in frontier:
            if ctx.evals_used >= budget:
                break
            for cn in neighbours(cand.ops, fx.alphabet, rl, max_stages):
                if ctx.evals_used >= budget:
                    break
                ctx.nodes_generated += 1
                hs = fx.header_choices if rl.random() < 0.35 else [cand.header]
                for h in hs:
                    nxt.append(Candidate(h, cn, graph_digest(list(cn))))
        if not nxt:
            reason = "no_neighbours"
            break
        frontier = nxt
    return {"best": best[1] if best else None,
            "score": best[0] if best else (0, 0),
            "evals": ctx.evals_used, "nodes": ctx.nodes_generated,
            "reason": reason}
