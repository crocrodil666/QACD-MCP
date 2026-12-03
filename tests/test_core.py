"""QACD core tests: solver exactness, loop resume determinism, cross-runtime
byte equality, fusion, quantum arm, board/jobs, and worker grammar policing.

Run:  python -m unittest discover -s tests -t . -v
Rust parity needs a toolchain; set QACD_TEST_RUST=1 to build and check it.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from qacd import config
from qacd.adapters_rt import (build_rust, first_divergence, run_node,
                              run_python, run_rust)
from qacd.board import (get_skill, job_checkpoint, job_claim, job_finish,
                        job_get, job_put, list_cards, list_skills, post_card,
                        promulgate_skill, render_skill_md, set_sentinel,
                        supersede)
from qacd.fixtures import make_suite
from qacd.fusion import composition, consensus, joint
from qacd.ir import Op, execute, graph_digest, invert
from qacd.loop import run_loop
from qacd.mitm import solve_fixture
from qacd.quantum import HAVE_CIRQ, adjudicate_arm
from qacd.solver import body_bytes
from qacd.workers import parse_chain

SUITE = make_suite()
BY_ID = {f.fid: f for f in SUITE}


def fx(fid):
    return BY_ID[fid]


class TmpData(unittest.TestCase):
    """Point the process at a throwaway data dir for the whole class."""

    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.mkdtemp(prefix="qacd_test_")
        cls._prev = os.environ.get("QACD_DATA_DIR")
        os.environ["QACD_DATA_DIR"] = cls._dir
        config._SETTINGS = None

    @classmethod
    def tearDownClass(cls):
        if cls._prev is None:
            os.environ.pop("QACD_DATA_DIR", None)
        else:
            os.environ["QACD_DATA_DIR"] = cls._prev
        config._SETTINGS = None
        shutil.rmtree(cls._dir, ignore_errors=True)


class TestFixtures(unittest.TestCase):
    def test_suite_is_deterministic_and_spans_difficulties(self):
        again = make_suite()
        self.assertEqual([f.fid for f in again], [f.fid for f in SUITE])
        self.assertEqual([graph_digest(f.chain) for f in again],
                         [graph_digest(f.chain) for f in SUITE])
        self.assertEqual(len(SUITE), 20)
        self.assertEqual({f.difficulty for f in SUITE}, {1, 2, 3, 4, 5})
        for f in SUITE:
            self.assertIn(f.truth_header, f.header_choices)
            self.assertEqual(len(f.chain), f.stages)
            self.assertTrue(f.crib_windows)

    def test_public_brief_hides_truth(self):
        pub = fx("fx19_d5").to_public()
        self.assertNotIn("chain", pub)
        self.assertNotIn("plaintext", pub)
        self.assertNotIn("truth_header", pub)
        self.assertIn("alphabet", pub)



class TestIR(unittest.TestCase):
    def test_execute_invert_roundtrip(self):
        for f in SUITE[:6]:
            body = body_bytes(f)
            fwd = execute(f.chain, body)
            self.assertTrue(fwd.ok, fwd.error)
            self.assertEqual(len(fwd.steps), len(f.chain))
            back = invert(f.chain, fwd.output)
            self.assertTrue(back.ok, back.error)
            self.assertEqual(back.output, body)

    def test_digest_is_canonical(self):
        a = [Op("xor_const", {"k": 7}), Op("rol", {"n": 3})]
        b = [Op("xor_const", {"k": 7}), Op("rol", {"n": 3})]
        c = [Op("rol", {"n": 3}), Op("xor_const", {"k": 7})]
        self.assertEqual(graph_digest(a), graph_digest(b))
        self.assertNotEqual(graph_digest(a), graph_digest(c))

    def test_bad_operator_is_evidence_not_crash(self):
        res = execute([Op("nope")], b"abc")
        self.assertFalse(res.ok)
        self.assertEqual(res.stopped_at, 0)


class TestSolver(unittest.TestCase):
    def test_mitm_recovers_ground_truth(self):
        for fid in ("fx00_d1", "fx08_d3"):
            f = fx(fid)
            sol = solve_fixture(f, f.crib_windows, frontier_cap=256)
            digests = {graph_digest(list(c.ops)) for c in sol["candidates"]}
            self.assertIn(graph_digest(f.chain), digests, fid)

    def test_candidate_is_crib_consistent(self):
        from qacd.solver import crib_score, evaluate
        f = fx("fx10_d3")
        sol = solve_fixture(f, f.crib_windows, frontier_cap=128)
        self.assertTrue(sol["candidates"])
        total = sum(len(e) for _, e in f.crib_windows)
        for c in sol["candidates"]:
            land, pv = evaluate(c.ops, body_bytes(f)[c.header:])
            wins, hits = crib_score(land, pv, c.header, f.crib_windows)
            self.assertEqual(wins, len(f.crib_windows))
            self.assertGreaterEqual(hits, total)


class TestLoop(unittest.TestCase):
    def test_full_loop_solves_easy_fixture(self):
        f = fx("fx00_d1")
        res = run_loop(f, strategy="full_loop", seed=7)
        self.assertTrue(res.solved, res.reason)
        self.assertEqual(res.final_digest, f.oracle_sha256)
        self.assertEqual(res.candidate["header"], f.truth_header)

    def test_adaptive_beats_fixed_order_on_probe_cost(self):
        """Both may solve; the loop is judged on probes spent, not luck."""
        f = fx("fx04_d2")
        fixed = run_loop(f, strategy="fixed", max_rounds=6, seed=7)
        full = run_loop(f, strategy="full_loop", max_rounds=6, seed=7)
        self.assertTrue(fixed.solved or full.solved)
        if fixed.solved and full.solved:
            self.assertLessEqual(full.probe_bytes, fixed.probe_bytes)

    def test_resume_reproduces_uninterrupted_digest(self):
        f = fx("fx14_d4")          # needs six rounds of probing to settle
        states = {}

        def cb(state):
            states[int(state["round"])] = dict(state)

        straight = run_loop(f, strategy="full_loop", max_rounds=6,
                            state_cb=cb, seed=7)
        self.assertTrue(straight.solved, straight.reason)
        self.assertIn(2, states, "checkpoint at round 2 expected")
        snap = states[2]
        resumed = run_loop(f, strategy="full_loop", max_rounds=6, seed=7,
                           resume_state={"revealed": snap["revealed"],
                                         "spent": snap["spent"],
                                         "round": snap["round"],
                                         "combos": snap["combos"]})
        self.assertEqual(resumed.solved, straight.solved)
        self.assertEqual(resumed.final_digest, straight.final_digest)
        self.assertGreaterEqual(resumed.probe_bytes, snap["spent"])

    def test_resume_past_cap_still_gets_a_round(self):
        """A checkpoint at round k resumed with max_rounds=k must not stall."""
        f = fx("fx01_d1")
        states = {}

        def cb(state):
            states[int(state["round"])] = dict(state)

        run_loop(f, strategy="full_loop", max_rounds=3, state_cb=cb, seed=7)
        self.assertTrue(states, "no checkpoint emitted")
        snap = states[max(states)]
        res = run_loop(f, strategy="full_loop",
                       max_rounds=snap["round"], seed=7,
                       resume_state={"revealed": snap["revealed"],
                                     "spent": snap["spent"],
                                     "round": snap["round"]})
        self.assertTrue(res.solved, res.reason)
        self.assertEqual(res.final_digest, f.oracle_sha256)


class TestAdapters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = fx("fx00_d1")
        body = body_bytes(cls.f)
        cls.cases = [(body + bytes([i, 0x5A])).hex() for i in range(4)]

    def test_python_slices_header_and_applies_chain(self):
        """Wire format check: strip the declared header, run the chain, land on
        the fixture's framed ciphertext body (no truth leaks into the harness)."""
        f = self.f
        body = body_bytes(f)
        payload = body[f.truth_header:]
        framed = body[:f.truth_header] + f.plaintext
        out = run_python(f.chain, [framed.hex()], f.truth_header)
        self.assertTrue(out["cases"][0]["ok"])
        self.assertEqual(bytes.fromhex(out["cases"][0]["out"]), payload)
        self.assertEqual(len(out["cases"][0]["heads"]), len(f.chain))

    def test_python_matches_ground_truth(self):
        out = run_python(self.f.chain, self.cases, self.f.truth_header)
        self.assertEqual(out["runtime"], "python")
        self.assertTrue(all(c["ok"] for c in out["cases"]))
        self.assertEqual(len(out["cases"]), len(self.cases))

    @unittest.skipIf(shutil.which("node") is None, "node not installed")
    def test_node_matches_python(self):
        py = run_python(self.f.chain, self.cases, self.f.truth_header)
        nd = run_node(self.f.chain, self.cases, self.f.truth_header)
        self.assertNotIn("error", nd, nd.get("error"))
        self.assertEqual(py["cases"], nd["cases"])
        self.assertFalse(first_divergence({"python": py, "node": nd})["diverged"])

    @unittest.skipUnless(os.environ.get("QACD_TEST_RUST") or
                         Path("data/rust_worker").exists(),
                         "cargo build opt-in (QACD_TEST_RUST=1)")
    def test_rust_matches_python(self):
        dst = Path("data/rust_worker")
        exe = dst / "target" / "release" / ("qacd_worker.exe"
                                            if os.name == "nt" else "qacd_worker")
        if not exe.exists():
            exe = build_rust(dst) or exe
        if not exe or not Path(exe).exists():
            self.skipTest("rust binary unavailable")
        py = run_python(self.f.chain, self.cases, self.f.truth_header)
        rs = run_rust(self.f.chain, self.cases, self.f.truth_header, exe)
        self.assertNotIn("error", rs, rs.get("error"))
        self.assertEqual(py["cases"], rs["cases"])

    def test_divergence_locator_finds_step(self):
        a = {"python": {"cases": [{"ok": True, "out": "aa",
                                   "heads": ["a", "b"]}]}}
        b = {"node": {"cases": [{"ok": True, "out": "ab",
                                 "heads": ["a", "c"]}]}}
        d = first_divergence({**a, **b})
        self.assertTrue(d["diverged"])
        self.assertEqual((d["case"], d["runtime"], d["step"]), (0, "node", 1))


class TestFusion(unittest.TestCase):
    def test_composition_caps_stages_and_dedups_consecutive(self):
        f = fx("fx00_d1")
        chain = tuple(f.chain)
        self.assertEqual(len(composition(chain * 3, chain, max_stages=5)), 5)
        self.assertEqual(composition((), (), max_stages=5), ())
        once = composition((chain[0],), (chain[0],), max_stages=5)
        self.assertEqual(len(once), 1)

    def test_consensus_votes_and_ordering(self):
        f = fx("fx10_d3")
        sol = solve_fixture(f, f.crib_windows, frontier_cap=64)
        pairs = [(c.header, tuple(c.ops)) for c in sol["candidates"][:3]]
        self.assertTrue(pairs)
        rows = consensus(pairs * 2, f, f.crib_windows)
        self.assertEqual(len(rows), len(pairs))
        self.assertTrue(all(r["votes"] == 2 for r in rows))
        keys = [(r["score"][0], r["score"][1], r["votes"]) for r in rows]
        self.assertEqual(keys, sorted(keys, reverse=True))

    def test_joint_keeps_explicit_pairing(self):
        f = fx("fx00_d1")
        rows = joint([(f.truth_header, tuple(f.chain))], f, f.crib_windows)
        self.assertEqual(rows[0]["header"], f.truth_header)
        self.assertEqual(rows[0]["digest"], graph_digest(list(f.chain)))


@unittest.skipUnless(HAVE_CIRQ, "cirq not installed")
class TestQuantum(unittest.TestCase):
    def test_arms_run_and_report_verdict(self):
        f = fx("fx10_d3")
        sol = solve_fixture(f, f.crib_windows, frontier_cap=8)
        cands = sol["candidates"][:4]
        truth = graph_digest(f.chain)
        meta = [{"consistency": 1.0 if graph_digest(list(c.ops)) == truth
                 else 0.4} for c in cands]
        out = adjudicate_arm(meta, 0, shots=64, trials=2, seed=3)
        self.assertNotIn("error", out)
        for arm in ("coupled", "independent", "classical_softmax"):
            self.assertIn(arm, out["arms"])
        self.assertIn("verdict", out)


class TestWorkers(unittest.TestCase):
    def setUp(self):
        self.alphabet = fx("fx00_d1").alphabet

    def test_accepts_legal_chain(self):
        chain = parse_chain('[{"op":"xor_const","params":{"k":37}}]',
                            {"xor_const": [{"k": 37}]})
        self.assertIsNotNone(chain)
        self.assertEqual(chain[0].name, "xor_const")

    def test_rejects_fabricated_operator(self):
        self.assertIsNone(parse_chain('[{"op":"rot13","params":{}}]',
                                      self.alphabet))

    def test_rejects_out_of_grid_param(self):
        alpha = {"xor_const": [{"k": 5}, {"k": 9}]}
        self.assertIsNone(parse_chain('[{"op":"xor_const","params":{"k":6}}]',
                                      alpha))

    def test_rejects_prose_and_overlong_chain(self):
        self.assertIsNone(parse_chain("I cannot help with that.", self.alphabet))
        long_chain = "[" + ",".join(['{"op":"ident","params":{}}'] * 7) + "]"
        self.assertIsNone(parse_chain(long_chain, {"ident": [{}]}))


class TestBoard(TmpData):
    def test_card_lifecycle_appends_never_deletes(self):
        cid = post_card(kind="finding", title="t", body="body",
                        fixture_id="fx00_d1", digests={"g": "d"},
                        evidence={"e": 1})
        set_sentinel(cid, "confirmed", note="reproduced twice")
        cid2 = post_card(kind="finding", title="t2", body="correction")
        supersede(cid, cid2)
        cards = {c["card_id"]: c for c in list_cards()}
        self.assertIn(cid, cards)
        self.assertEqual(cards[cid]["sentinel"], "confirmed")
        self.assertEqual(cards[cid]["superseded_by"], cid2)
        self.assertIn("sentinel_notes", cards[cid]["evidence"])

    def test_skill_versioning(self):
        v1 = promulgate_skill(name="mitm_split", title="MITM split",
                              body_md="split at L//2", test_script="pytest",
                              evidence_card="card_x", promoted_by="hermes",
                              validations=2)
        v2 = promulgate_skill(name="mitm_split", title="MITM split 2",
                              body_md="split at ceil", test_script="pytest",
                              evidence_card="card_y", promoted_by="hermes",
                              validations=3)
        self.assertEqual((v1["version"], v2["version"]), (1, 2))
        latest = get_skill("mitm_split")
        self.assertEqual(latest["version"], 2)
        self.assertEqual(get_skill("mitm_split", 1)["title"], "MITM split")
        self.assertIn("Skill:", render_skill_md(latest))
        self.assertIn("mitm_split", {s["skill_id"] for s in list_skills()})

    def test_job_lease_checkpoint_resume(self):
        jid = "job_test_1"
        job_put(jid, "loop", {"fixture": "fx04_d2"})
        self.assertTrue(job_claim(jid, "worker-1", ttl_s=600))
        self.assertFalse(job_claim(jid, "worker-2", ttl_s=600))
        job_checkpoint(jid, {"round": 2, "spent": 4})
        self.assertEqual(job_get(jid)["checkpoint"]["round"], 2)
        job_finish(jid, {"solved": True})
        rec = job_get(jid)
        self.assertEqual(rec["state"], "done")
        self.assertTrue(rec["result"]["solved"])
        self.assertFalse(job_claim(jid, "worker-3"))

    def test_job_lease_expiry_allows_takeover(self):
        jid = "job_test_2"
        job_put(jid, "loop", {})
        self.assertTrue(job_claim(jid, "a", ttl_s=-1))
        self.assertTrue(job_claim(jid, "b", ttl_s=60))

    def test_resume_job_from_checkpoint_matches_straight_run(self):
        """A job killed mid-campaign resumes to the same evidence digest."""
        from qacd import lab
        f = lab.get_fixture("fx14_d4")
        straight = lab.start_job("fx14_d4", max_rounds=6, seed=7)
        jid = "job_resume_probe"
        job_put(jid, "loop", {"fixture_id": "fx14_d4",
                              "strategy": "full_loop", "seed": 7,
                              "probe_budget": 24})
        states = {}

        def cb(state):
            states[int(state["round"])] = dict(state)

        run_loop(f, strategy="full_loop", max_rounds=6, state_cb=cb, seed=7)
        job_checkpoint(jid, states[2])
        out = lab.resume_job(jid, max_rounds=6)
        self.assertTrue(out["solved"], out.get("reason"))
        self.assertEqual(out["final_digest"], straight["final_digest"])
        self.assertEqual(out["resumed_from_round"], 2)
        self.assertEqual(job_get(jid)["state"], "done")



if __name__ == "__main__":
    unittest.main(verbosity=2)


