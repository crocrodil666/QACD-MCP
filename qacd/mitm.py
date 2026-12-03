"""Meet-in-the-middle exact solver.

For a chain F1..FL split at k, any plaintext byte (q, b) propagates FORWARD
through F1..Fk to a mid-state (m, w). Independently, inverting FL..F(k+1) on
the ciphertext maps every column c to a mid-state. A chain explains the crib
iff for every revealed byte there EXISTS a column whose mid-state equals the
propagated one (columns may differ per byte).

Complexities: build the suffix index once per header (S*n entries), then test
each prefix combo with O(#crib bytes) set lookups. Complete over the alphabet;
no random restarts; budget measured in evaluated combinations.
"""
from __future__ import annotations

import base64
from itertools import product

from .fixtures import Fixture
from .ir import Op, get_op, graph_digest
from .solver import Candidate, body_bytes, crib_score, evaluate, flatten_alphabet


def _fwd_stage(op, i: int, v: int, n: int) -> tuple[int, int]:
    name, params = op
    if name == "reverse":
        return n - 1 - i, v
    if name == "xor_pos":
        return i, (v ^ ((i + params.get("z", 0)) & 0xFF)) & 0xFF
    spec = get_op(name)
    return i, int(spec.apply(bytes([v]), **params)[0])


def _bwd_stage(op, i: int, v: int, n: int) -> tuple[int, int]:
    name, params = op
    if name == "reverse":
        return n - 1 - i, v
    gf = get_op(name).byte_fn
    return i, (int(gf(i, v, **params)) if gf else v)


def _fwd_walk(ops, i, v, n):
    for op in ops:
        i, v = _fwd_stage(op, i, v, n)
    return i, v


def _bwd_walk(ops, i, v, n):
    for op in reversed(ops):
        i, v = _bwd_stage(op, i, v, n)
    return i, v


def mitm_solve(fx: Fixture, revealed, *, header: int,
               frontier_cap: int = 4096, verbose: bool = False) -> dict:
    atoms = flatten_alphabet(fx.alphabet)
    A = len(atoms)
    L = fx.stages
    pref_len = L // 2
    suf_len = L - pref_len
    body = body_bytes(fx)[header:]
    n = len(body)
    if n <= 8 or A ** L > 40_000_000:
        return {"header": header, "candidates": [], "combos": 0,
                "reason": "space_too_large"}

    # ---- suffix inverted index: (m,w) -> combo id -------------------------
    key_to_combos: dict[int, list[int]] = {}
    combos_evaluated = 0
    suf_combos = []
    for sid, tail in enumerate(product(range(A), repeat=suf_len)):
        suf_ops = [(atoms[j][0], atoms[j][1]) for j in tail]
        combos_evaluated += 1
        suf_combos.append(suf_ops)
        for c in range(n):
            m, w = _bwd_walk(suf_ops,
                             c, body[c], n)
            k = (w << 20) | m
            lst = key_to_combos.get(k)
            if lst is None or lst[-1] != sid:
                key_to_combos.setdefault(k, []).append(sid)

    # ---- prefix propagation per crib byte ---------------------------------
    cribs = [(int(p) + k, int(v)) for p, bs in revealed for k, v in enumerate(bytes(bs))]
    pref_combos = list(product(range(A), repeat=pref_len))
    survivors: list[tuple[int, int]] = []  # (pref_idx, suf_idx)
    for pi, head in enumerate(pref_combos):
        pre_ops = [(atoms[j][0], atoms[j][1]) for j in head]
        # forward-propagate each crib byte; intersect combo sets
        base = None
        feasible = True
        for (q, b) in cribs:
            if q >= n:
                feasible = False
                break
            m, w = _fwd_walk(pre_ops, q, b, n)
            k = (w << 20) | m
            lst = key_to_combos.get(k)
            if not lst:
                feasible = False
                break
            if base is None:
                base = set(lst)
            else:
                base &= set(lst)
                if not base:
                    feasible = False
                    break
        if not feasible:
            continue
        for sid in (sorted(base) if base else []):
            survivors.append((pi, sid))
            if len(survivors) >= frontier_cap:
                break
        if len(survivors) >= frontier_cap:
            break

    if verbose:
        print('[mitm] hdr', header, 'n', n, 'A', A,
              'survivors', len(survivors),
              'sample', survivors[:4])
    cands: list[Candidate] = []
    seen = set()
    for (pi, sid) in survivors:
        ops = ([Op(atoms[j][0], dict(atoms[j][1])) for j in pref_combos[pi]]
               + [Op(nm, dict(pp)) for nm, pp in suf_combos[sid]])
        cand = Candidate(header, tuple(ops), graph_digest(list(ops)))
        if cand.digest in seen:
            continue
        # belt-and-braces: verify against actual buffers
        land, pt_val = evaluate(cand.ops, body)
        w_, h_ = crib_score(land, pt_val, header, revealed)
        if w_ == len(revealed) and h_ >= sum(len(e) for _, e in revealed):
            seen.add(cand.digest)
            cands.append(cand)
    return {"header": header, "candidates": cands,
            "combos": combos_evaluated + len(pref_combos),
            "reason": "ok" if cands else "none_consistent"}


def solve_fixture(fx: Fixture, revealed, *, frontier_cap: int = 4096, verbose: bool = False) -> dict:
    """Try every candidate header; return the merged evidence."""
    per_header = []
    for h in fx.header_choices:
        r = mitm_solve(fx, revealed, header=h, frontier_cap=frontier_cap, verbose=verbose)
        per_header.append(r)
    best = None
    all_c = []
    combos = sum(r["combos"] for r in per_header)
    for r in per_header:
        all_c.extend(r["candidates"])
        if r["candidates"] and (best is None
                                or len(r["candidates"]) < len(best["candidates"])):
            best = r
    uniq = {}
    for c in all_c:
        uniq.setdefault((c.header, c.digest), c)
    return {"candidates": list(uniq.values()), "combos": combos,
            "per_header": per_header, "best_header": best["header"] if best else None}
