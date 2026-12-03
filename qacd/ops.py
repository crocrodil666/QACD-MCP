"""Built-in reversible byte operators.

Every operator is length-preserving and position-uniform except for
index-dependent behaviour (``xor_pos``) and whole-buffer reversal. Each
operator provides:

* ``apply(data, **params)`` — forward transform
* ``inverse(data, **params)`` — exact inverse
* ``inv_byte(i, y, **params, n=...)`` — inverse of one byte at index ``i``
* ``inv_index(i, **params, n=...)`` — position map under inverse (value-free)

The per-position primitives let the solver test a hypothesis against a small
known-plaintext window without decrypting the whole buffer.
"""
from __future__ import annotations

from .ir import BYTES, OpSpec, register


def _rol(x: int, n: int) -> int:
    n &= 7
    return ((x << n) | (x >> (8 - n))) & 0xFF if n else x


def _ror(x: int, n: int) -> int:
    return _rol(x, 8 - (n & 7)) if (n & 7) else x


def _mk(name, apply, inverse, inv_byte, inv_index=None, params=None):
    register(OpSpec(name, BYTES, BYTES, params or {}, apply, inverse, inv_byte))
    globals()[f"_IDX_{name}"] = inv_index or (lambda i, n=256, **p: i)


# identity -------------------------------------------------------------------
_mk("ident", lambda d: bytes(d), lambda d: bytes(d), lambda i, y, **p: y)

# xor with constant ----------------------------------------------------------
_mk("xor_const",
    lambda d, k=0: bytes((b ^ k) & 0xFF for b in d),
    lambda d, k=0: bytes((b ^ k) & 0xFF for b in d),
    lambda i, y, k=0, **p: (y ^ k) & 0xFF,
    params={"k": {"lo": 1, "hi": 255}})

# add constant mod 256 --------------------------------------------------------
_mk("add_const",
    lambda d, k=0: bytes(((b + k) & 0xFF) for b in d),
    lambda d, k=0: bytes(((b - k) & 0xFF) for b in d),
    lambda i, y, k=0, **p: (y - k) & 0xFF,
    params={"k": {"lo": 1, "hi": 255}})

# rotate bits left within the byte -------------------------------------------
_mk("rol",
    lambda d, n=1: bytes(_rol(b, n) for b in d),
    lambda d, n=1: bytes(_ror(b, n) for b in d),
    lambda i, y, n=1, **p: _ror(y, n),
    params={"n": {"lo": 1, "hi": 7}})

# swap nibbles ---------------------------------------------------------------
_mk("nibble",
    lambda d: bytes((((b & 0x0F) << 4) | (b >> 4)) for b in d),
    lambda d: bytes((((b & 0x0F) << 4) | (b >> 4)) for b in d),
    lambda i, y, **p: (((y & 0x0F) << 4) | (y >> 4)))

# xor with position ----------------------------------------------------------
_mk("xor_pos",
    lambda d, z=0: bytes((b ^ ((i + z) & 0xFF)) for i, b in enumerate(d)),
    lambda d, z=0: bytes((b ^ ((i + z) & 0xFF)) for i, b in enumerate(d)),
    lambda i, y, z=0, **p: (y ^ ((i + z) & 0xFF)) & 0xFF,
    params={"z": {"lo": 0, "hi": 255}})

# reverse whole buffer --------------------------------------------------------
def _rev(d: bytes) -> bytes:
    return d[::-1]


_mk("reverse", _rev, _rev, None)


def reverse_inv_byte(i, y, n, **p):  # special-cased in solvers via inv_index
    return y


def _after_register():
    # position map for reverse depends on buffer length n
    globals()["_IDX_reverse"] = lambda i, n=256, **p: (n - 1 - i)


_after_register()


def inv_index(name: str, i: int, n: int, **params) -> int:
    """Map an output index to its input index under the inverse of ``name``."""
    fn = globals().get(f"_IDX_{name}")
    if fn is None:
        return i
    return int(fn(i, n=n, **params))
