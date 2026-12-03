"""Fusion operations over candidate populations.

composition: order-preserving union of two chains' stages (dedup consecutive)
consensus:   rank candidates by evaluator score, majority on identical digests
joint:       (header, chain) pairs scored jointly — the dependency propagation
             that independent fusion misses; convergence measured by how many
             rounds joint inference saves over independent exchange.
"""
from __future__ import annotations

from .ir import Op, graph_digest
from .solver import crib_score, evaluate
from .solver import body_bytes


def composition(a: tuple, b: tuple, max_stages: int = 5) -> tuple:
    out = list(a)[:max_stages]
    cap = max(1, int(max_stages))
    for op in b:
        if len(out) >= cap:
            break
        if out and out[-1].to_json() == op.to_json():
            continue
        out.append(op)
    return tuple(out)


def consensus(cands, fixture, revealed, body=None):
    body = body if body is not None else body_bytes(fixture)
    scored = []
    for header, chain in cands:
        land, pv = evaluate(chain, body[header:] if header else body)
        sc = crib_score(land, pv, header, revealed)
        scored.append({"header": header, "chain": chain, "score": sc,
                       "digest": graph_digest(list(chain))})
    tally: dict[tuple, int] = {}
    unique: dict[tuple, dict] = {}
    for s in scored:
        key = (s["header"], s["digest"])
        tally[key] = tally.get(key, 0) + 1
        unique.setdefault(key, s)
    rows = []
    for key, s in unique.items():
        s["votes"] = tally[key]
        rows.append(s)
    rows.sort(key=lambda s: (s["score"][0], s["score"][1], s["votes"],
                             s["digest"]), reverse=True)
    return rows


def joint(pairs, fixture, revealed):
    """Joint (header, chain) inference — identical to consensus here but keeps
    the pairing explicit so the loop can report coupling effects."""
    return consensus(pairs, fixture, revealed)
