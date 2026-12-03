"""Cross-language worker adapters and the divergence locator.

Protocol: stdin {"header":h,"chain":[...],"cases":["<hex>"..]} ->
stdout {"runtime":..,"cases":[{ok,out,heads[..8-byte step heads..]}]}.
Python in-process; Node and Rust via compiled binaries. Divergence location
reports the first runtime/case/step with differing output.
"""
from __future__ import annotations

import json
import subprocess
import shutil
import tempfile
from pathlib import Path

from .ir import execute

_JS = r"""
const fs = require('fs');
let raw = '';
process.stdin.on('data', d => raw += d);
process.stdin.on('end', () => {
  const req = JSON.parse(raw);
  const ROL = p => (x => p.n ? ((x << p.n) | (x >> (8 - p.n))) & 255 : x);
  const OPS = {
    ident: b => b,
    xor_const: (b, p) => b.map(x => x ^ p.k),
    add_const: (b, p) => b.map(x => (x + p.k) & 255),
    rol: (b, p) => b.map(ROL(p)),
    nibble: b => b.map(x => ((x & 15) << 4) | (x >> 4)),
    xor_pos: (b, p) => b.map((x, i) => x ^ ((i + (p.z || 0)) & 255)),
    reverse: b => b.slice().reverse(),
  };
  const cases = req.cases.map(hx => {
    let buf = Array.from(Buffer.from(hx, 'hex').slice(req.header));
    const heads = [];
    let ok = true;
    for (const step of req.chain) {
      const f = OPS[step.op];
      if (!f) { ok = false; break; }
      buf = f(buf, step.params || {});
      heads.push(buf.slice(0, 8)
        .map(x => x.toString(16).padStart(2, '0')).join(''));
    }
    return {ok, out: Buffer.from(buf).toString('hex'), heads};
  });
  process.stdout.write(JSON.stringify({runtime: 'node', cases}));
});
"""


def run_python(chain, cases, header: int) -> dict:
    outs = []
    for hx in cases:
        res = execute(list(chain), bytes.fromhex(hx)[header:])
        outs.append({"ok": res.ok, "out": res.output.hex(),
                     "heads": [s.out_head for s in res.steps]})
    return {"runtime": "python", "cases": outs}


def _js_file() -> Path:
    p = Path(tempfile.gettempdir()) / "qacd_js_worker.js"
    if not p.exists():
        p.write_text(_JS, encoding="utf-8")
    return p


def run_node(chain, cases, header, timeout=30) -> dict:
    req = json.dumps({"header": header,
                      "chain": [o.to_json() for o in chain],
                      "cases": cases})
    proc = subprocess.run([shutil.which("node") or "node", str(_js_file())],
                          input=req, capture_output=True, text=True,
                          timeout=timeout)
    if proc.returncode != 0:
        return {"runtime": "node", "error": proc.stderr[-400:]}
    return json.loads(proc.stdout)


RUST_MAIN_RS = r'''
use std::io::Read;
fn rol(x: u8, n: u32) -> u8 { x.rotate_left(n % 8) }
fn gv(p: &serde_json::Value, k: &str) -> u8 {
    p.get(k).and_then(|v| v.as_u64()).unwrap_or(0) as u8
}
fn apply(op: &str, p: &serde_json::Value, buf: &[u8]) -> Option<Vec<u8>> {
    Some(match op {
        "ident" => buf.to_vec(),
        "xor_const" => buf.iter().map(|x| x ^ gv(p, "k")).collect(),
        "add_const" => buf.iter().map(|x| x.wrapping_add(gv(p, "k"))).collect(),
        "rol" => buf.iter().map(|x| rol(*x, gv(p, "n") as u32)).collect(),
        "nibble" => buf.iter().map(|x| (x & 15) << 4 | x >> 4).collect(),
        "xor_pos" => buf.iter().enumerate()
            .map(|(i, x)| x ^ ((i as u8).wrapping_add(gv(p, "z")))).collect(),
        "reverse" => buf.iter().rev().cloned().collect(),
        _ => return None,
    })
}
fn hex(s: &str) -> Vec<u8> {
    (0..s.len()).step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap_or(0)).collect()
}
fn main() {
    let mut raw = String::new();
    std::io::stdin().read_to_string(&mut raw).unwrap();
    let req: serde_json::Value = serde_json::from_str(&raw).unwrap();
    let header = req["header"].as_u64().unwrap_or(0) as usize;
    let chain = req["chain"].as_array().unwrap();
    let mut cases = Vec::new();
    for c in req["cases"].as_array().unwrap() {
        let full = hex(c.as_str().unwrap_or(""));
        let mut buf: Vec<u8> = full[header.min(full.len())..].to_vec();
        let mut heads = Vec::new();
        let mut ok = true;
        for st in chain {
            match apply(st["op"].as_str().unwrap_or(""), &st["params"], &buf) {
                Some(nb) => {
                    let h: String = nb.iter().take(8)
                        .map(|b| format!("{:02x}", b)).collect();
                    heads.push(h);
                    buf = nb;
                }
                None => { ok = false; break; }
            }
        }
        let oh: String = buf.iter().map(|b| format!("{:02x}", b)).collect();
        cases.push(serde_json::json!({"ok": ok, "out": oh, "heads": heads}));
    }
    println!("{}", serde_json::json!({"runtime": "rust", "cases": cases}));
}
'''

CARGO_TOML = '''
[package]
name = "qacd_worker"
version = "0.1.0"
edition = "2021"

[dependencies]
serde_json = "1"

[[bin]]
name = "qacd_worker"
path = "src/main.rs"

[profile.release]
opt-level = 3
'''


def build_rust(dst: Path):
    (dst / "src").mkdir(parents=True, exist_ok=True)
    (dst / "Cargo.toml").write_text(CARGO_TOML, encoding="utf-8")
    (dst / "src" / "main.rs").write_text(RUST_MAIN_RS, encoding="utf-8")
    cargo = shutil.which("cargo")
    if not cargo:
        return None
    proc = subprocess.run([cargo, "build", "--release"], cwd=str(dst),
                          capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        (dst / "build_err.txt").write_text(proc.stderr[-4000:],
                                           encoding="utf-8")
        return None
    exe = dst / "target" / "release" / "qacd_worker.exe"
    return exe if exe.exists() else dst / "target" / "release" / "qacd_worker"


def run_rust(chain, cases, header, bin_path, timeout=60) -> dict:
    if not bin_path or not Path(bin_path).exists():
        return {"runtime": "rust", "error": "binary not built"}
    req = json.dumps({"header": header,
                      "chain": [o.to_json() for o in chain],
                      "cases": cases})
    proc = subprocess.run([str(bin_path)], input=req, capture_output=True,
                          text=True, timeout=timeout)
    if proc.returncode != 0:
        return {"runtime": "rust", "error": proc.stderr[-400:]}
    return json.loads(proc.stdout)


def first_divergence(results: dict) -> dict:
    runtimes = [r for r in results.values() if "cases" in r]
    if len(runtimes) < 2:
        return {"diverged": False}
    ref_name, ref = next(iter(results.items()))
    for i in range(len(ref["cases"])):
        base = ref["cases"][i]
        for name, res in results.items():
            if name == ref_name or "cases" not in res:
                continue
            other = res["cases"][i]
            if other["out"] != base["out"]:
                step = 0
                for a, b in zip(base["heads"], other["heads"]):
                    if a != b:
                        break
                    step += 1
                return {"diverged": True, "case": i, "runtime": name,
                        "step": step}
    return {"diverged": False, "cases_checked": len(ref["cases"]),
            "runtimes": sorted(results)}
