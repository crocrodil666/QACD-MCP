"""Typed operator intermediate representation and canonical hashing.

An operator is a named, typed, parameterised byte transform. A graph is an
ordered list of operators applied left to right. Everything is plain JSON so
graphs can cross language boundaries and be hashed canonically.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable

BYTES = "bytes"


@dataclass(frozen=True)
class OpSpec:
    """Definition of one operator kind."""
    name: str
    input_type: str
    output_type: str
    param_schema: dict          # {"k": {"type": "int", "lo": 1, "hi": 255}}
    apply: Callable[..., bytes]  # fn(data: bytes, **params) -> bytes
    inverse: Callable[..., bytes] | None = None  # fn(data, **params) -> bytes
    # Optional per-position decoder used by solvers to apply a stage to a
    # single byte with its source index (needed for crib-window reasoning).
    byte_fn: Callable[[int, int], tuple[int, int]] | None = None  # idx, val -> val, _


class Op:
    """One instantiated operator in a graph."""
    __slots__ = ("name", "params")

    def __init__(self, name: str, params: dict | None = None):
        self.name = str(name)
        self.params = dict(params or {})

    def to_json(self) -> dict:
        return {"op": self.name, "params": self.params}

    @staticmethod
    def from_json(obj: dict) -> "Op":
        return Op(str(obj["op"]), obj.get("params") or {})

    def __eq__(self, other) -> bool:
        return (isinstance(other, Op) and other.name == self.name
                and other.params == self.params)

    def __hash__(self) -> int:
        return hash((self.name, tuple(sorted(self.params.items()))))


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def graph_digest(graph: list[Op]) -> str:
    """Canonical digest of an ordered operator list."""
    return sha256_text(canonical_json([op.to_json() for op in graph]))


def digest_of(value: Any) -> str:
    return sha256_text(canonical_json(value))


@dataclass
class StepTrace:
    """Trace of one executed stage."""
    op: dict
    in_len: int
    out_len: int
    out_head: str   # hex of first 8 bytes for divergence location
    sha256: str


@dataclass
class ExecResult:
    ok: bool
    output: bytes
    steps: list[StepTrace] = field(default_factory=list)
    error: str = ""
    stopped_at: int = -1  # stage index where a divergence/error occurred


_REGISTRY: dict[str, OpSpec] = {}


def register(spec: OpSpec) -> None:
    _REGISTRY[spec.name] = spec


def get_op(name: str) -> OpSpec:
    if name not in _REGISTRY:
        raise KeyError(f"unknown operator: {name}")
    return _REGISTRY[name]


def known_ops() -> list[str]:
    return sorted(_REGISTRY)


def execute(graph: list[Op], data: bytes, *, stop_before: int | None = None
            ) -> ExecResult:
    """Run an operator graph; keep per-step traces for replay/divergence."""
    buf = bytes(data)
    steps: list[StepTrace] = []
    for i, op in enumerate(graph):
        if stop_before is not None and i == stop_before:
            return ExecResult(True, buf, steps, stopped_at=i)
        try:
            spec = get_op(op.name)
        except KeyError:
            return ExecResult(False, b"", steps,
                              f"unknown operator: {op.name}", stopped_at=i)
        if spec.input_type != BYTES or spec.output_type != BYTES:
            return ExecResult(False, b"", steps,
                              f"type mismatch at stage {i}", stopped_at=i)
        try:
            out = spec.apply(buf, **op.params)
        except Exception as exc:  # a bad operator is evidence, not a crash
            return ExecResult(False, b"", steps,
                              f"{type(exc).__name__}: {exc}", stopped_at=i)
        steps.append(StepTrace(op.to_json(), len(buf), len(out),
                               out[:8].hex(), sha256_text(canonical_json(
                                   {"op": op.to_json(), "in_len": len(buf),
                                    "out_len": len(out)}))))
        buf = out
    return ExecResult(True, buf, steps)


def invert(graph: list[Op], data: bytes) -> ExecResult:
    """Apply the inverse graph right-to-left (all builtin ops are invertible)."""
    buf = bytes(data)
    steps: list[StepTrace] = []
    for op in reversed(graph):
        try:
            spec = get_op(op.name)
        except KeyError:
            return ExecResult(False, b"", steps,
                              f"unknown operator: {op.name}", stopped_at=-1)
        if spec.inverse is None:
            return ExecResult(False, b"", steps,
                              f"no inverse for {op.name}", stopped_at=-1)
        try:
            out = spec.inverse(buf, **op.params)
        except Exception as exc:
            return ExecResult(False, b"", steps,
                              f"{type(exc).__name__}: {exc}", stopped_at=-1)
        steps.append(StepTrace({"op": op.name, "params": op.params, "dir": "inv"},
                               len(buf), len(out), out[:8].hex(), ""))
        buf = out
    return ExecResult(True, buf, steps)
