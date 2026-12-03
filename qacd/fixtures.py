"""Synthetic fixture generator: hidden transform pipelines with a byte oracle.

Each fixture hides an ordered pipeline of reversible byte transforms behind an
ambiguous header. The generator publishes the ciphertext, the framing space,
the operator alphabet (with quantised parameter grids), sparse known-plaintext
windows, and a SHA-256 oracle over the full plaintext. Decoy metadata is
included so naive parsers get hurt. Nothing here is cracked by brute force:
the solver must infer structure the way an analyst would.
"""
from __future__ import annotations

import base64
import hashlib
import random
from dataclasses import dataclass, field

from .ir import Op, execute, graph_digest
from . import ops  # noqa: F401  (registers operators)

ATOM_TYPES = ("xor_const", "add_const", "rol", "nibble", "reverse", "xor_pos")


@dataclass
class Fixture:
    fid: str
    difficulty: int            # 1 easy .. 5 hard
    stages: int                # hidden chain length
    alphabet: dict             # type -> list[params dict]
    header_choices: list[int]  # candidate header lengths (incl. truth)
    truth_header: int
    chain: list[Op]
    plaintext: bytes
    ciphertext_raw: bytes      # framed transform output (pre-b64, with header)
    ciphertext: bytes          # what the solver receives (maybe b64-wrapped)
    b64_wrapped: bool
    crib_windows: list[tuple[int, bytes]]  # revealed (pos, bytes) initially
    decoy_meta: bytes
    oracle_sha256: str
    note: str = ""

    def to_public(self) -> dict:
        return {
            "fid": self.fid, "difficulty": self.difficulty,
            "stages": self.stages, "alphabet": self.alphabet,
            "header_choices": self.header_choices,
            "cipher_len": len(self.ciphertext),
            "b64_wrapped": self.b64_wrapped,
            "crib_windows": [[p, b.hex()] for p, b in self.crib_windows],
            "decoy_meta_len": len(self.decoy_meta),
            "oracle_sha256": self.oracle_sha256,
            "note": self.note,
        }


def _alphabet(rng, levels, *, allow_reverse, allow_xor_pos, rol_hi):
    def keys(n):
        step = max(1, 255 // max(n, 1))
        return [1 + (i * step) % 255 for i in range(n)]
    alpha = {
        'xor_const': [{'k': k} for k in keys(levels)],
        'add_const': [{'k': k} for k in keys(levels)],
        'rol': [{'n': n} for n in range(1, rol_hi + 1)],
        'nibble': [{}],
        'ident': [{}],
    }
    if allow_reverse:
        alpha['reverse'] = [{}]
    if allow_xor_pos:
        alpha['xor_pos'] = [{'z': 0}, {'z': 3}]
    return alpha


_TITLES = [
    'telemetry frame with rotated counters',
    'sensor packet behind a decoy length header',
    'nested bootloader configuration blob',
    'firmware delta manifest fragment',
    'license ticket with obfuscated fields',
    'protocol probe sample from a lab capture',
]


def _apply_chain(chain, data, header):
    res = execute(chain, bytes(data))
    if not res.ok:
        raise RuntimeError(res.error)
    return res.output


def make_fixture(fid, *, difficulty, rng, use_b64=False, misleading=True):
    stages = {1: 2, 2: 3, 3: 3, 4: 4, 5: 4}[difficulty]
    levels = {1: 4, 2: 8, 3: 12, 4: 16, 5: 24}[difficulty]
    alphabet = _alphabet(rng, levels,
                         allow_reverse=difficulty >= 3,
                         allow_xor_pos=difficulty >= 2,
                         rol_hi=7 if difficulty >= 3 else 3)
    types = list(alphabet)
    rng.shuffle(types)
    picked = []
    for t in types:
        if len(picked) >= stages:
            break
        if t == 'ident' and rng.random() < 0.7:
            continue
        picked.append(t)
    while len(picked) < stages:
        picked.append(rng.choice([t for t in types if t != 'ident']))
    chain = [Op(t, dict(rng.choice(alphabet[t]))) for t in picked]

    words = ('quantum agentic cybernetic decryption beacon pipeline '
             'signal probe').split()
    plain = (' '.join(rng.choice(words) for _ in range(rng.randint(6, 14)))
             + '.').encode('ascii')
    if len(plain) < 24:
        plain += b' padding bytes follow.'

    decoy = b''
    if misleading:
        decoy = bytes([0xA7, rng.randrange(256), rng.randrange(256), 0x5E])
        if rng.random() < 0.5:
            decoy += b'LEN=' + len(plain).to_bytes(2, 'little')
    # Wire format: [F][decoy (F bytes)][transformed body]; F declares how
    # many prefix bytes precede the body. Solver-side header = 1 + F.
    payload = _apply_chain(chain, plain, 0)
    header_truth = 1 + len(decoy)
    header_choices = sorted({1, 2, 3, 4, 5, 9} | {header_truth})
    full = bytes([len(decoy)]) + decoy + payload
    ct = (base64.b64encode(full).decode('ascii').encode('ascii')
          if use_b64 else full)

    cribs = [(0, plain[:3])]
    ipos = 4
    if difficulty >= 3:
        ipos = rng.randrange(4, max(5, len(plain) - 6))
        cribs.append((ipos, plain[ipos:ipos + 4]))
    if difficulty >= 4:
        jpos = rng.randrange(max(6, ipos + 5), len(plain) - 3)
        cribs.append((jpos, plain[jpos:jpos + 3]))

    return Fixture(fid=fid, difficulty=difficulty, stages=stages,
                   alphabet=alphabet, header_choices=header_choices,
                   truth_header=header_truth, chain=chain, plaintext=plain,
                   ciphertext_raw=full, ciphertext=ct, b64_wrapped=use_b64,
                   crib_windows=cribs, decoy_meta=decoy,
                   oracle_sha256=hashlib.sha256(plain).hexdigest(),
                   note=rng.choice(_TITLES))


def make_suite(seed=20261203, count=20):
    """Twenty deterministic fixtures spanning difficulties 1..5."""
    rng = random.Random(seed)
    diffs = []
    per = count // 5
    for d in range(1, 6):
        diffs += [d] * per
    while len(diffs) < count:
        diffs.append(3)
    out = []
    for i, d in enumerate(diffs):
        out.append(make_fixture(
            'fx{:02d}_d{}'.format(i, d), difficulty=d,
            rng=random.Random(rng.random()),
            use_b64=(i % 5 == 4), misleading=(i % 3 != 2)))
    out.sort(key=lambda f: f.fid)
    return out
