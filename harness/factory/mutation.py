"""Mutation testing for a gated pack (S6): plant small, realistic bugs into a copy of the pack and
record which holdout checks catch (kill) each one. The record measures how strong the examiner's
checks are; it does not change the gate verdict.

Mutants are generic: they come from the mold's own structure and from the calc code's syntax, never
from client words.
  mold: comparison flip (< <=, > >=), numeric parameter +/-1, approval dropped from a money action,
        a write effect dropped from a rule, a status value swapped, a fact condition negated
  calcs.py: comparison flip, integer constant +/-1, a subtraction dropped (fee/deduction), min<->max
"""
from __future__ import annotations

import ast
import copy
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import yaml

FLIP = {"lt": "lte", "lte": "lt", "gt": "gte", "gte": "gt"}
AST_FLIP: dict[type, type] = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt}


@dataclass
class Mutant:
    id: str
    kind: str
    desc: str
    apply: Callable[[Path], None]
    killed_by: list[str] = field(default_factory=list)
    status: str = "pending"          # killed | survived | invalid | not_run


# ---- mold mutants ------------------------------------------------------------------------------
def _walk_conds(v: Any, path: tuple = ()) -> list[tuple[tuple, str]]:
    """(path to a dict, comparison key) for every comparison inside a condition tree."""
    out: list[tuple[tuple, str]] = []
    if isinstance(v, dict):
        for k, x in v.items():
            if k in FLIP:
                out.append((path, k))
            out += _walk_conds(x, path + (k,))
    elif isinstance(v, list):
        for i, x in enumerate(v):
            out += _walk_conds(x, path + (i,))
    return out


def _get(root: Any, path: tuple) -> Any:
    for p in path:
        root = root[p]
    return root


def _mold_edit(fn: Callable[[dict[str, Any]], None]) -> Callable[[Path], None]:
    def apply(d: Path) -> None:
        f = d / "mold.yaml"
        m = yaml.safe_load(f.read_text()) or {}
        fn(m)
        f.write_text(yaml.safe_dump(m, sort_keys=False, allow_unicode=True))
    return apply


def mold_mutants(m: dict[str, Any]) -> list[Mutant]:
    out: list[Mutant] = []
    rules = [r for r in m.get("rules") or [] if isinstance(r, dict)]
    for ri, r in enumerate(rules):
        rid = str(r.get("id"))
        for path, key in _walk_conds(r.get("when"), ()):
            def flip(mm: dict[str, Any], ri: int = ri, path: tuple = path, key: str = key) -> None:
                node = _get(mm["rules"][ri]["when"], path)
                node[FLIP[key]] = node.pop(key)
            out.append(Mutant(f"m-cmp-{rid}-{len(out)}", "boundary_flip",
                              f"rule {rid}: {key} -> {FLIP[key]}", _mold_edit(flip)))
        for ai, a in enumerate(r.get("then") or []):
            if not isinstance(a, dict):
                continue
            if a.get("money") and a.get("approval"):
                def no_ap(mm: dict[str, Any], ri: int = ri, ai: int = ai) -> None:
                    mm["rules"][ri]["then"][ai]["approval"] = False
                out.append(Mutant(f"m-noapproval-{rid}-{ai}", "skip_approval",
                                  f"rule {rid}: money without approval", _mold_edit(no_ap)))
            if a.get("money") or a.get("effect"):
                def drop(mm: dict[str, Any], ri: int = ri, ai: int = ai) -> None:
                    del mm["rules"][ri]["then"][ai]
                out.append(Mutant(f"m-drop-{rid}-{ai}", "drop_effect",
                                  f"rule {rid}: drop {a.get('money') or a.get('effect')}", _mold_edit(drop)))
            if isinstance(a.get("status"), str):
                statuses = sorted({str(x.get("status")) for rr in rules for x in rr.get("then") or []
                                   if isinstance(x, dict) and isinstance(x.get("status"), str)}
                                  | {str((m.get("handoff") or {}).get("status") or "")} - {"", a["status"]})
                if statuses:
                    def st(mm: dict[str, Any], ri: int = ri, ai: int = ai, to: str = statuses[0]) -> None:
                        mm["rules"][ri]["then"][ai]["status"] = to
                    out.append(Mutant(f"m-status-{rid}-{ai}", "wrong_status",
                                      f"rule {rid}: status {a['status']} -> {statuses[0]}", _mold_edit(st)))
        w = r.get("when")
        if isinstance(w, dict) and isinstance(w.get("all"), list):
            for ci, c in enumerate(w["all"]):
                if isinstance(c, dict) and "fact" in c and len(c) <= 2:
                    def neg(mm: dict[str, Any], ri: int = ri, ci: int = ci) -> None:
                        cc = mm["rules"][ri]["when"]["all"][ci]
                        mm["rules"][ri]["when"]["all"][ci] = {"not": cc}
                    out.append(Mutant(f"m-negfact-{rid}-{ci}", "negate_condition",
                                      f"rule {rid}: not {c.get('fact')}", _mold_edit(neg)))
                    break
    for pi, p in enumerate(m.get("params") or []):
        if isinstance(p, dict) and isinstance(p.get("value"), int) and not isinstance(p.get("value"), bool):
            for dv in (1, -1):
                def pv(mm: dict[str, Any], pi: int = pi, dv: int = dv) -> None:
                    mm["params"][pi]["value"] = mm["params"][pi]["value"] + dv
                    for v in mm["params"][pi].get("versions") or []:
                        if isinstance(v, dict) and isinstance(v.get("value"), int):
                            v["value"] += dv
                out.append(Mutant(f"m-param-{p.get('name')}{'+' if dv > 0 else '-'}1", "constant",
                                  f"param {p.get('name')} {'+' if dv > 0 else '-'}1", _mold_edit(pv)))
    return out


# ---- calc code mutants -------------------------------------------------------------------------
class _Nth(ast.NodeTransformer):
    """Applies one mutation to the n-th matching node."""

    def __init__(self, kind: str, n: int) -> None:
        self.kind, self.n, self.i, self.done = kind, n, -1, False

    def _hit(self) -> bool:
        self.i += 1
        return self.i == self.n and not self.done

    def visit_Compare(self, node: ast.Compare) -> Any:
        self.generic_visit(node)
        if self.kind == "cmp" and type(node.ops[0]) in AST_FLIP and self._hit():
            node.ops[0] = AST_FLIP[type(node.ops[0])]()
            self.done = True
        return node

    def visit_Constant(self, node: ast.Constant) -> Any:
        if self.kind == "const" and type(node.value) is int and node.value not in (0,) and self._hit():
            self.done = True
            return ast.copy_location(ast.Constant(node.value + 1), node)
        return node

    def visit_BinOp(self, node: ast.BinOp) -> Any:
        self.generic_visit(node)
        if self.kind == "nosub" and isinstance(node.op, ast.Sub) and self._hit():
            self.done = True
            return node.left
        return node

    def visit_Call(self, node: ast.Call) -> Any:
        self.generic_visit(node)
        if self.kind == "minmax" and isinstance(node.func, ast.Name) and node.func.id in ("min", "max") \
                and self._hit():
            node.func = ast.copy_location(ast.Name("max" if node.func.id == "min" else "min", ast.Load()),
                                          node.func)
            self.done = True
        return node


def _count(tree: ast.AST, kind: str) -> int:
    t = _Nth(kind, -10)
    t.visit(copy.deepcopy(tree))
    return t.i + 1


def calc_mutants(src: str, per_kind: int = 4) -> list[Mutant]:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    out: list[Mutant] = []
    names = {"cmp": ("boundary_flip", "comparison flipped"), "const": ("constant", "integer constant +1"),
             "nosub": ("drop_deduction", "subtraction dropped"), "minmax": ("min_max", "min/max swapped")}
    for kind, (mk, desc) in names.items():
        for n in range(min(_count(tree, kind), per_kind)):
            def apply(d: Path, kind: str = kind, n: int = n) -> None:
                f = d / "pack" / "calcs.py"
                t = _Nth(kind, n).visit(ast.parse(f.read_text()))
                f.write_text(ast.unparse(ast.fix_missing_locations(t)))
            out.append(Mutant(f"c-{kind}-{n}", mk, f"calcs.py: {desc} (#{n + 1})", apply))
    return out


def all_mutants(pack_dir: Path, limit: int = 24) -> list[Mutant]:
    """Mold and code mutants, spread over kinds (round-robin) up to the limit."""
    m = yaml.safe_load((pack_dir / "mold.yaml").read_text()) or {}
    calcs = pack_dir / "pack" / "calcs.py"
    pool = mold_mutants(m) + (calc_mutants(calcs.read_text()) if calcs.exists() else [])
    by: dict[str, list[Mutant]] = {}
    for mu in pool:
        by.setdefault(mu.kind, []).append(mu)
    out: list[Mutant] = []
    while len(out) < limit and any(by.values()):
        for k in list(by):
            if by[k] and len(out) < limit:
                out.append(by[k].pop(0))
    return out


async def run_mutation(pack_dir: Path, scenarios: list[Any], tools: list[dict[str, Any]],
                       man: dict[str, Any], product: str, now: datetime, *, limit: int = 24,
                       max_s: float = 120.0, left: Callable[[], float] | None = None) -> dict[str, Any]:
    """Runs every scenario once against each mutant. A mutant is killed when at least one scenario
    fails; invalid when the mutated pack does not load."""
    from harness.factory.gate import run_scenario
    from harness.kernel.pack import load_pack
    t0 = time.time()
    mutants = all_mutants(pack_dir, limit)
    with tempfile.TemporaryDirectory() as td:
        for i, mu in enumerate(mutants):
            if time.time() - t0 > max_s or (left is not None and left() < 20):
                mu.status = "not_run"
                continue
            d = Path(td) / f"m{i}"
            d.mkdir()
            shutil.copy2(pack_dir / "mold.yaml", d / "mold.yaml")
            shutil.copytree(pack_dir / "pack", d / "pack", ignore=shutil.ignore_patterns("__pycache__"))
            try:
                mu.apply(d)
                load_pack(d)
            except Exception:
                mu.status = "invalid"
                continue
            for sc in scenarios:
                try:
                    ok, _ = await run_scenario(d, sc, tools, man, product, now)
                except Exception:
                    ok = False
                if not ok:
                    mu.killed_by.append(sc.id)
            mu.status = "killed" if mu.killed_by else "survived"
    valid = [m for m in mutants if m.status in ("killed", "survived")]
    killed = [m for m in valid if m.status == "killed"]
    return {"mutants": [{"id": m.id, "kind": m.kind, "desc": m.desc, "status": m.status,
                         "killed_by": m.killed_by} for m in mutants],
            "n": len(mutants), "valid": len(valid), "killed": len(killed),
            "kill_rate": round(len(killed) / len(valid), 3) if valid else None,
            "survivors": [m.desc for m in valid if m.status == "survived"],
            "seconds": round(time.time() - t0, 2)}
