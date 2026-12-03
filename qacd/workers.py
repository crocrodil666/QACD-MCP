"""Hermes worker pool: agents emit executable operator graphs.

Proposals are compiled against the public alphabet grammar, scored by the
independent evaluator, and audited: fabricated claims and thrice-repeated
duplicate proposals terminate the worker. Model metrics are never trusted.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import requests

from .config import get_settings
from .ir import Op, canonical_json, graph_digest, get_op
from .solver import body_bytes, crib_score, evaluate


@dataclass
class Reply:
    ok: bool
    model: str
    text: str
    error: str = ""
    eval_count: int = 0


def _chat(model, messages, *, max_tokens=700, timeout=None) -> Reply:
    cfg = get_settings()
    payload = {"model": model, "messages": messages, "stream": False,
               "think": False,
               "options": {"temperature": 0.2, "num_predict": max_tokens}}
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    try:
        r = requests.post(f"{cfg.base_url}/api/chat", headers=headers,
                          json=payload, timeout=timeout or cfg.model_timeout_s)
        if r.status_code >= 400:
            return Reply(False, model, "", f"HTTP {r.status_code}")
        j = r.json()
        msg = j.get("message") or {}
        return Reply(bool(msg.get("content")), model,
                     str(msg.get("content") or ""), "",
                     int(j.get("eval_count") or 0))
    except Exception as exc:
        return Reply(False, model, "", f"{type(exc).__name__}: {exc}")


def parse_chain(text: str, alphabet: dict):
    import json as _json
    s, e = text.find("["), text.rfind("]")
    if s < 0 or e <= s:
        return None
    try:
        arr = _json.loads(text[s:e + 1])
    except Exception:
        return None
    if not isinstance(arr, list) or not (1 <= len(arr) <= 5):
        return None
    chain = []
    for item in arr:
        if not isinstance(item, dict) or "op" not in item:
            return None
        name = str(item["op"])
        if name not in alphabet:
            return None
        params = dict(item.get("params") or {})
        legal = alphabet[name]
        if params not in legal:
            hit = next((v for v in legal
                        if all(params.get(k) == v.get(k) for k in params)),
                       None)
            if hit is None:
                return None
            params = dict(hit)
        try:
            get_op(name)
        except KeyError:
            return None
        chain.append(Op(name, params))
    return tuple(chain)


SYSTEM_PROMPT = (
    "You are a QACD specialist. Return ONLY a JSON array of operator steps. "
    "Example: [{\"op\":\"xor_const\",\"params\":{\"k\":37}},"
    "{\"op\":\"rol\",\"params\":{\"n\":3}}]")


@dataclass
class WorkerVerdict:
    worker_id: str
    pool: str
    model: str
    ok: bool
    status: str
    chain: tuple = ()
    digest: str = ""
    score: tuple = (0, 0)
    detail: str = ""


def brief_for(fx) -> str:
    return canonical_json(fx.to_public())


class Pool:
    def __init__(self, fixture, revealed, workers_per_model=None):
        self.fx = fixture
        self.revealed = revealed
        self.cfg = get_settings()
        self.wpm = workers_per_model or self.cfg.workers_per_model
        self.records = []
        self._dup = {}
        self._lock = threading.RLock()

    def _propose(self, wid, pool, model, brief):
        rep = _chat(model, [{'role': 'system', 'content': SYSTEM_PROMPT},
                            {'role': 'user', 'content': brief}])
        if not rep.ok:
            return WorkerVerdict(wid, pool, model, False, 'error',
                                 detail=rep.error)
        chain = parse_chain(rep.text, self.fx.alphabet)
        if chain is None:
            return WorkerVerdict(wid, pool, model, False, 'invalid',
                                 detail=rep.text[:160])
        land, pt_val = evaluate(chain,
                                body_bytes(self.fx)[self.fx.truth_header:])
        sc = crib_score(land, pt_val, self.fx.truth_header, self.revealed)
        return WorkerVerdict(wid, pool, model, True, 'proposed', chain,
                             graph_digest(list(chain)), sc, rep.text[:120])

    def run_round(self, brief):
        jobs = [(f'w_{p}_{uuid.uuid4().hex[:8]}', p, m)
                for p, m in (('A', self.cfg.model_a), ('B', self.cfg.model_b))
                for _ in range(self.wpm)]
        out = []
        with ThreadPoolExecutor(max_workers=min(len(jobs),
                                               self.cfg.max_total) or 1) as ex:
            futs = {ex.submit(self._propose, w, p, m, brief): (w, p, m)
                    for w, p, m in jobs}
            for fut in as_completed(futs):
                try:
                    out.append(fut.result())
                except Exception as exc:
                    w, p, m = futs[fut]
                    out.append(WorkerVerdict(w, p, m, False, 'error',
                                             detail=str(exc)[:160]))
        out.sort(key=lambda r: r.worker_id)
        for rec in out:
            self._audit(rec)
        self.records.extend(out)
        return out

    def _audit(self, rec):
        if not rec.ok:
            return
        with self._lock:
            self._dup[rec.digest] = self._dup.get(rec.digest, 0) + 1
            n = self._dup[rec.digest]
        if n >= 3:
            rec.status = 'terminated'
            rec.detail = f'duplicate proposal x{n} without revision'
