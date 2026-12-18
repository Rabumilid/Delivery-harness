"""Domain pack loader. A pack directory holds:

    mold.yaml            the source of truth (rules, facts, params, effects, templates refs)
    pack/calcs.py        `calcs = CalcRegistry()` with @calcs.register(...) functions
    pack/templates.yaml  {template_name: "text with {vars} and {amount:money}"}
    pack/facts.py        optional: pack-specific fact helpers (ids/enums/bools only)
    pack/jobs.py         optional: `jobs = {name: handler}` schedule handlers
    pack/manifest.yaml   effect bindings and read roles -> real world tools (see kernel/manifest.py)

The kernel imports pack code from the pack's own directory under a unique module name.
"""
from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

from harness.kernel.calcs import CalcRegistry
from harness.kernel.manifest import Manifest, check_manifest, load_manifest
from harness.kernel.mold import Mold, load_mold, validate_mold
from harness.kernel.rules import Engine


@dataclass
class Pack:
    root: Path
    mold: Mold
    calcs: CalcRegistry
    templates: dict[str, str]
    facts: ModuleType | None = None
    jobs: dict[str, Any] = field(default_factory=dict)
    engine: Engine | None = None
    calcs_module: ModuleType | None = None
    manifest: Manifest | None = None

    def issues(self, profile_roles: set[str] | None = None,
               world_tools: dict[str, dict[str, Any]] | None = None) -> list[str]:
        out = validate_mold(self.mold, calc_names=self.calcs.names(),
                            template_names=set(self.templates), profile_roles=profile_roles)
        for j in self.mold.schedule_jobs:
            if j.get("handler") and j["handler"] not in self.jobs:
                out.append(f"schedule job {j.get('name')}: handler {j['handler']} not in pack/jobs.py")
        if world_tools is not None:
            if self.manifest is None:
                out.append("pack/manifest.yaml is missing")
            else:
                out += check_manifest(self.manifest, self.mold, world_tools)
        return out


def _load_module(path: Path, tag: str) -> ModuleType:
    name = f"_pack_{tag}_{abs(hash(str(path.resolve())))}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_pack(root: Path) -> Pack:
    root = Path(root)
    mold = load_mold(root / "mold.yaml")
    calcs = CalcRegistry()
    cmod = None
    cp = root / "pack" / "calcs.py"
    if cp.exists():
        cmod = _load_module(cp, "calcs")
        calcs = getattr(cmod, "calcs", calcs)
    tp = root / "pack" / "templates.yaml"
    templates = {str(k): str(v) for k, v in (yaml.safe_load(tp.read_text()) or {}).items()} \
        if tp.exists() else {}
    fp = root / "pack" / "facts.py"
    facts = _load_module(fp, "facts") if fp.exists() else None
    jp = root / "pack" / "jobs.py"
    jobs = getattr(_load_module(jp, "jobs"), "jobs", {}) if jp.exists() else {}
    mp = root / "pack" / "manifest.yaml"
    manifest = load_manifest(mp) if mp.exists() else None
    pack = Pack(root=root, mold=mold, calcs=calcs, templates=templates, facts=facts, jobs=jobs,
                calcs_module=cmod, manifest=manifest)
    pack.engine = Engine(mold, calcs, templates)
    return pack
