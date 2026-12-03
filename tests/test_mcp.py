"""MCP transport tests: a real client session talking to the real server.

Run:  python -m unittest tests.test_mcp -v
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import unittest

from mcp.shared.memory import create_connected_server_and_client_session

from qacd import config
from qacd.server import build_server


def _payload(result):
    """CallToolResult -> dict, preferring structured content."""
    if getattr(result, "structuredContent", None):
        return result.structuredContent
    for block in result.content:
        text = getattr(block, "text", "")
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
    return {}


class TestMCPSurface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.mkdtemp(prefix="qacd_mcp_")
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

    def _run(self, coro_fn):
        return asyncio.run(coro_fn())

    def test_tool_surface_and_status(self):
        async def scenario():
            async with create_connected_server_and_client_session(
                    build_server(), raise_exceptions=True) as session:
                tools = await session.list_tools()
                names = {t.name for t in tools.tools}
                status = _payload(await session.call_tool("server_status", {}))
                fixtures = _payload(await session.call_tool("list_fixtures", {}))
                return names, status, fixtures

        names, status, fixtures = self._run(scenario)
        for required in ("start_experiment", "why_survived", "replay_decision",
                         "compare_runs", "cross_runtime_check", "board_post",
                         "skill_promote", "job_resume", "hermes_round",
                         "adjudicate", "benchmark", "execute_graph"):
            self.assertIn(required, names)
        self.assertNotIn("error", status, status.get("error"))
        self.assertIn("qacd-mcp", status["service"]["service"])
        self.assertEqual(fixtures["count"], 20)

    def test_experiment_explain_replay_roundtrip(self):
        async def scenario():
            async with create_connected_server_and_client_session(
                    build_server(), raise_exceptions=True) as session:
                exp = _payload(await session.call_tool(
                    "start_experiment", {"fixture_id": "fx00_d1"}))
                why = _payload(await session.call_tool(
                    "why_survived", {"run_id": exp["run_id"]}))
                rep = _payload(await session.call_tool(
                    "replay_decision", {"run_id": exp["run_id"]}))
                two = _payload(await session.call_tool(
                    "start_experiment", {"fixture_id": "fx00_d1",
                                         "strategy": "fixed"}))
                cmp_ = _payload(await session.call_tool(
                    "compare_runs", {"run_a": exp["run_id"],
                                     "run_b": two["run_id"]}))
                return exp, why, rep, cmp_

        exp, why, rep, cmp_ = self._run(scenario)
        self.assertTrue(exp["solved"], exp.get("reason"))
        self.assertTrue(why["survivors"])
        self.assertTrue(any(s["is_ground_truth"] for s in why["survivors"]))
        self.assertTrue(rep["replayable"])
        self.assertTrue(rep["evidence_matches"])
        self.assertEqual(rep["recomputed_plaintext_sha256"], rep["oracle_sha256"])
        self.assertIn(cmp_["winner"], (exp["run_id"],))

    def test_execute_graph_and_cross_runtime(self):
        async def scenario():
            async with create_connected_server_and_client_session(
                    build_server(), raise_exceptions=True) as session:
                chain = [{"op": "xor_const", "params": {"k": 37}},
                         {"op": "rol", "params": {"n": 3}}]
                py = _payload(await session.call_tool(
                    "execute_graph", {"chain_json": chain,
                                      "cases_hex": ["00ff10"], "header": 0}))
                nd = _payload(await session.call_tool(
                    "execute_graph", {"chain_json": chain,
                                      "cases_hex": ["00ff10"], "header": 0,
                                      "runtime": "node"}))
                bad = _payload(await session.call_tool(
                    "execute_graph", {"chain_json": [{"op": "rot13"}],
                                      "cases_hex": ["00"]}))
                xr = _payload(await session.call_tool(
                    "cross_runtime_check", {"fixture_id": "fx00_d1",
                                            "cases": 2}))
                return py, nd, bad, xr

        py, nd, bad, xr = self._run(scenario)
        # independent arithmetic: b ^ 0x25 then rotate-left 3
        # 0x00 -> 0x25 -> 0x29 ; 0xff -> 0xda -> 0xd6 ; 0x10 -> 0x35 -> 0xa9
        self.assertEqual(py["cases"][0]["out"], "29d6a9")
        self.assertEqual(py["cases"], nd["cases"])
        self.assertIn("error", bad)
        self.assertTrue(xr["byte_identical"]["python"])
        self.assertTrue(xr["byte_identical"]["node"])
        self.assertFalse(xr["divergence"]["diverged"])

    def test_board_skills_and_jobs(self):
        async def scenario():
            async with create_connected_server_and_client_session(
                    build_server(), raise_exceptions=True) as session:
                card = _payload(await session.call_tool(
                    "board_post", {"kind": "finding", "title": "t",
                                   "body": "b"}))
                cards = _payload(await session.call_tool(
                    "board_list", {"kind": "finding"}))
                weak = _payload(await session.call_tool(
                    "skill_promote", {"name": "s1", "title": "t",
                                      "body_md": "b", "test_script": "x",
                                      "evidence_card": card["card_id"],
                                      "validations": 1}))
                ok = _payload(await session.call_tool(
                    "skill_promote", {"name": "s1", "title": "t",
                                      "body_md": "b", "test_script": "x",
                                      "evidence_card": card["card_id"],
                                      "validations": 3}))
                got = _payload(await session.call_tool(
                    "skill_get", {"name": "s1"}))
                job = _payload(await session.call_tool(
                    "job_start", {"fixture_id": "fx01_d1", "max_rounds": 3}))
                jstat = _payload(await session.call_tool(
                    "job_status", {"job_id": job["job_id"]}))
                return card, cards, weak, ok, got, job, jstat

        card, cards, weak, ok, got, job, jstat = self._run(scenario)
        self.assertTrue(card["card_id"].startswith("card_"))
        self.assertTrue(any(c["card_id"] == card["card_id"]
                            for c in cards["cards"]))
        self.assertIn("error", weak)
        self.assertEqual(ok["version"], 1)
        self.assertIn("Skill:", got["markdown"])
        self.assertEqual(jstat["state"], "done")
        self.assertEqual(jstat["kind"], "loop")

    def test_benchmark_tool(self):
        async def scenario():
            async with create_connected_server_and_client_session(
                    build_server(), raise_exceptions=True) as session:
                return _payload(await session.call_tool(
                    "benchmark", {"fixtures": ["fx00_d1"],
                                  "strategies": ["full_loop", "fixed"],
                                  "max_rounds": 3}))

        out = self._run(scenario)
        self.assertNotIn("error", out, out.get("error"))
        self.assertEqual(len(out["rows"]), 2)
        self.assertIn("full_loop", out["summary"])

    def test_health_and_index_routes_exist(self):
        app = build_server().streamable_http_app()
        paths = {getattr(r, "path", "") for r in app.routes}
        self.assertIn("/health", paths)
        self.assertIn("/", paths)
        self.assertIn("/mcp", paths)

    def test_unknown_fixture_is_a_structured_error(self):
        async def scenario():
            async with create_connected_server_and_client_session(
                    build_server(), raise_exceptions=True) as session:
                return _payload(await session.call_tool(
                    "start_experiment", {"fixture_id": "nope"}))

        out = self._run(scenario)
        self.assertIn("error", out)
        self.assertIn("unknown fixture", out["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

