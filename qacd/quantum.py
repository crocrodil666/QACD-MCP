"""Quantum candidate-selection arm (Cirq) with matched classical controls.

Candidates are encoded in |q>; consistency phases mark stronger explanations;
Grover-style diffusion sharpens the mass. A coupled variant adds a framing
register with a compatibility phase. Accuracy, depth, shots, and wall time are
reported against classical controls fed identical information. No advantage is
assumed; the experiment decides.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

try:
    import cirq
    HAVE_CIRQ = True
except Exception:  # pragma: no cover
    cirq = None
    HAVE_CIRQ = False


@dataclass
class QuantumResult:
    arm: str
    accuracy: float
    shots: int
    depth: int
    qubits: int
    wall_s: float
    classical_accuracy: float
    trials: int
    notes: str = ""


def _phases(consistency):
    return [math.pi * (1.0 - min(max(c, 0.0), 1.0)) for c in consistency]


def selection_circuit(num_candidates, consistency, *, noise=0.0,
                      coupled=False, shots=512, seed=7) -> dict:
    if not HAVE_CIRQ:
        return {"error": "cirq unavailable"}
    qubits = max(1, math.ceil(math.log2(max(num_candidates, 2))))
    extra = 1 if coupled else 0
    qs = cirq.LineQubit.range(qubits + extra)
    ph = _phases(consistency)
    circ = cirq.Circuit(cirq.H.on_each(*qs))
    for _ in range(2):
        circ.append(cirq.DiagonalGate(
            [complex(math.cos(ph[min(i, len(ph) - 1)]),
                     math.sin(ph[min(i, len(ph) - 1)]))
             for i in range(2 ** qubits)]).on(*qs[:qubits]))
        if coupled and extra:
            circ.append(cirq.CZPowGate(exponent=0.25).on(qs[0], qs[qubits]))
        circ.append(cirq.H.on_each(*qs))
        # diffusion via diagonal reflection about |0..0> conjugated by H
        circ.append(cirq.DiagonalGate(
            [complex(-1)] * (2 ** qubits - 1) + [complex(1)]).on(*qs[:qubits]))
        circ.append(cirq.H.on_each(*qs))
    if noise > 0:
        circ = cirq.Circuit(cirq.depolarize(noise).on_each(*qs), circ)
    meas = [qs[:qubits], "sel"]
    circ.append(cirq.measure(*qs[:qubits], key="sel"))
    sim = cirq.Simulator(seed=seed)
    t0 = time.time()
    res = sim.run(circ, repetitions=shots)
    wall = time.time() - t0
    hist = res.histogram(key="sel")
    total = sum(hist.values()) or 1
    probs = [hist.get(i, 0) / total for i in range(2 ** qubits)]
    return {"probs": probs, "depth": len(list(circ.all_operations())),
            "qubits": qubits + extra, "wall_s": wall, "shots": shots}


def classical_control(consistency, shots=512, seed=7, tau=0.15):
    arr = np.asarray(consistency, dtype=float)
    scaled = (arr - arr.mean()) / max(arr.std(), 1e-9)
    e = np.exp(scaled / tau)
    p = e / e.sum()
    draws = np.random.default_rng(seed).multinomial(shots, p) / shots
    return draws.tolist()


def adjudicate_arm(candidates_meta, truth_index, *, shots=512, noise=0.0,
                   trials=20, seed=7) -> dict:
    cons = [c["consistency"] for c in candidates_meta]
    out = {"trials": trials, "shots": shots, "noise": noise, "arms": {}}
    for name, coupled in (("coupled", True), ("independent", False)):
        hits = depths = 0
        walls = 0.0
        qb = 0
        for t in range(trials):
            r = selection_circuit(len(candidates_meta), cons, noise=noise,
                                  coupled=coupled, shots=shots, seed=seed + t)
            if "error" in r:
                return {"error": r["error"]}
            depths += r["depth"]
            walls += r["wall_s"]
            qb = r["qubits"]
            hits += int(int(np.argmax(r["probs"][:len(cons)])) == truth_index)
        out["arms"][name] = {"accuracy": hits / trials,
                             "mean_depth": depths / trials,
                             "total_wall_s": round(walls, 4),
                             "qubits": qb}
    cls = classical_control(cons, shots=shots, seed=seed)
    out["arms"]["classical_softmax"] = {
        "accuracy": float(int(np.argmax(cls)) == truth_index),
        "mean_depth": 0, "total_wall_s": 0.0, "qubits": 0}
    out["truth_index"] = truth_index
    best_q = max(out["arms"][a]["accuracy"]
                 for a in ("coupled", "independent"))
    out["verdict"] = ("quantum adds value" if
                      best_q > out["arms"]["classical_softmax"]["accuracy"]
                      else "no measurable advantage over classical control")
    return out
