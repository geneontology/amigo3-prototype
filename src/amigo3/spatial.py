"""Compile a bounded scene placement DSL to Z3. Routing remains in the browser.

Region assignments are immutable inputs. The scaffold supplies a finite set of
slots per region; Z3 chooses which activity occupies which slot. No formulas or
template code are accepted from clients. Each request has its own Z3 context.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import OrderedDict
from itertools import combinations
from pathlib import Path
from threading import BoundedSemaphore, Lock
from typing import Annotated, Literal

import z3
from pydantic import BaseModel, ConfigDict, Field, model_validator

Coordinate = Annotated[int, Field(ge=0, le=20_000)]
Identifier = Annotated[str, Field(min_length=1, max_length=240)]
TEMPLATE_PATH = Path(__file__).with_name("spatial-constraints.json")
SCENE_TEMPLATE_PATH = Path(__file__).parent / "web/assets/spatial-scene-template.json"

# The solver's budget is wall-clock time, so layouts must not compete for a CPU.
_solving = BoundedSemaphore(max(1, (os.cpu_count() or 1) // 2))
QUEUE_SECONDS = 8  # The page gives up after 12 s, and a layout rarely takes more than 4 s.
_solved, _solved_lock = OrderedDict(), Lock()
SOLVED_SIZE = 256


def scene_template():
    return json.loads(SCENE_TEMPLATE_PATH.read_text())


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Point(StrictModel):
    x: Coordinate
    y: Coordinate


class Glyph(StrictModel):
    id: Identifier
    region: Identifier
    role: Identifier = Field(default_factory=lambda: scene_template()["default_role"])


class Edge(StrictModel):
    source: Identifier
    target: Identifier


class Region(StrictModel):
    id: Identifier
    x: Coordinate
    y: Coordinate
    parent: Identifier | None = None
    width: Annotated[int, Field(ge=1, le=20_000)]
    height: Annotated[int, Field(ge=1, le=20_000)]


class SceneModule(StrictModel):
    id: Identifier
    kind: Identifier
    members: list[Identifier] = Field(min_length=1, max_length=6)
    ligand: Identifier | None = None
    parent: Identifier | None = None


class SpatialLayoutRequest(StrictModel):
    template: Identifier
    mode: Literal["scaffold", "panels"] = "scaffold"
    glyphs: list[Glyph] = Field(min_length=1, max_length=24)
    edges: list[Edge] = Field(default_factory=list, max_length=256)
    regions: list[Region] = Field(min_length=1, max_length=24)
    modules: list[SceneModule] = Field(default_factory=list, max_length=8)
    baseline: dict[Identifier, Point] = Field(min_length=1, max_length=24)
    previous: dict[Identifier, Point] = Field(default_factory=dict, max_length=24)
    pins: dict[Identifier, Point] = Field(default_factory=dict, max_length=24)

    @model_validator(mode="after")
    def references(self):
        spec = scene_template()
        configured_regions = {r["id"]: r for r in spec["regions"]}
        if self.template != spec["id"]:
            raise ValueError("Unknown scene template")
        if any(g.region not in configured_regions or g.role not in spec["roles"] for g in self.glyphs):
            raise ValueError("Activity regions and roles must be configured in the scene template")
        if any(r.id not in configured_regions for r in self.regions):
            raise ValueError("Region IDs must be configured in the scene template")
        ids = {g.id for g in self.glyphs}
        if self.mode == "panels" and (self.modules or any(r.parent for r in self.regions)):
            raise ValueError("Compartment panels cannot assert module or parent geometry")
        if len(ids) != len(self.glyphs):
            raise ValueError("Activity IDs must be unique")
        if set(self.baseline) != ids:
            raise ValueError("Baseline positions must identify exactly the scene activities")
        if (set(self.previous) | set(self.pins)) - ids:
            raise ValueError("Previous positions and pins must reference scene activities")
        if any(e.source not in ids or e.target not in ids for e in self.edges):
            raise ValueError("Edges must reference scene activities")
        if len({m.id for m in self.modules}) != len(self.modules):
            raise ValueError("Module IDs must be unique")
        by_id = {g.id: g for g in self.glyphs}
        modules = {m.id: m for m in self.modules}
        for module in self.modules:
            if not set(module.members) <= ids or len(set(module.members)) != len(module.members):
                raise ValueError("Modules must reference distinct scene activities")
            rule = spec["module_types"].get(module.kind)
            if rule is None or rule["layout"] == "context":
                raise ValueError("Unsupported solver module type")
            if not rule["min_members"] <= len(module.members) <= rule["max_members"]:
                raise ValueError("Module member count does not match its configured type")
            if rule.get("member_region") and any(
                by_id[id].region != rule["member_region"] for id in module.members
            ):
                raise ValueError("Module members must occupy their configured region")
            if rule.get("member_roles") and [by_id[id].role for id in module.members] != rule["member_roles"]:
                raise ValueError("Module members must have their configured roles")
            if rule.get("parent_kind"):
                parent = modules.get(module.parent)
                if parent is None or parent.kind != rule["parent_kind"]:
                    raise ValueError("Module requires a parent of its configured kind")
            elif module.parent is not None:
                raise ValueError("This module type does not accept a parent")
            if rule.get("ligand_role"):
                if module.ligand not in ids or by_id[module.ligand].role != rule["ligand_role"]:
                    raise ValueError("Module requires its configured ligand role")
            elif module.ligand is not None:
                raise ValueError("This module type does not accept a ligand")
        regions = {r.id for r in self.regions}
        if len(regions) != len(self.regions):
            raise ValueError("Region IDs must be unique")
        if any(r.parent and (r.parent not in regions or r.parent == r.id) for r in self.regions):
            raise ValueError("Region parents must identify another scene region")
        if self.mode == "panels":
            required = {g.region for g in self.glyphs}
        else:
            required = {
                configured_regions[g.region]["geometry"].get("container", g.region) for g in self.glyphs
            }
            required.update(r["id"] for r in spec["regions"] if r.get("required"))
        if not required <= regions:
            raise ValueError("Every activity region and required scaffold region must be present")
        return self


def solve_layout(request: SpatialLayoutRequest, *, template=None, timeout_ms=3000):
    """Return a proven optimum, named conflicts, a marked best effort, or an explicit unknown result.

    When time runs out, the best arrangement found is `feasible`, not `optimal`. It is returned
    only if it meets every hard rule and its preference scores are better than the baseline's.
    `template` and `timeout_ms` are internal test/experiment hooks, not API inputs.
    A canonical final objective fixes every slot choice when preferences tie.
    """
    start = time.monotonic()
    spec = json.loads(TEMPLATE_PATH.read_text()) if template is None else template
    if spec["id"] != request.template or spec["tie_break"] != "lexicographic_slots_by_activity_id":
        raise ValueError("Unsupported spatial template")
    if request.mode == "panels":
        definition = scene_template()
        fallback = definition["fallback"]
        occupied = {g.region for g in request.glyphs}
        variant = next(
            (v for v in definition.get("scene_variants", []) if occupied.intersection(v["regions_any"])), {}
        )
        relationships = [r for r in variant.get("constraints", []) if {r["before"], r["after"]} <= occupied]
        spec = {
            **spec,
            "constraints": [*fallback["constraints"], *relationships],
            "preferences": [r for r in spec["preferences"] if r["id"] in fallback["preferences"]],
        }
    ctx = z3.Context()
    glyphs = sorted(request.glyphs, key=lambda g: g.id)
    by_id = {g.id: g for g in glyphs}
    regions = {r.id: r for r in request.regions}
    edges = sorted({(e.source, e.target) for e in request.edges if e.source != e.target})
    xs = {g.id: z3.Int(f"x_{i}", ctx) for i, g in enumerate(glyphs)}
    ys = {g.id: z3.Int(f"y_{i}", ctx) for i, g in enumerate(glyphs)}
    choices = {g.id: z3.Int(f"slot_{i}", ctx) for i, g in enumerate(glyphs)}
    slots = {}
    for g in glyphs:
        slots[g.region] = sorted(
            {(request.baseline[h.id].x, request.baseline[h.id].y) for h in glyphs if h.region == g.region},
            key=lambda p: (p[1], p[0]),
        )
    width, height = spec["glyph"]["width"], spec["glyph"]["height"]
    hard = []

    def conjunction(items):
        items = list(items)
        return z3.And(*items) if items else z3.BoolVal(True, ctx)

    def total(items):
        items = list(items)
        return z3.Sum(*items) if items else z3.IntVal(0, ctx)

    def absolute(value):
        return z3.If(value >= 0, value, -value)

    for rule in spec["constraints"]:
        clauses = []
        selected = [g for g in glyphs if not rule.get("where_region") or g.region == rule["where_region"]]
        op = rule["op"]
        if op == "slots_in_assigned_region":
            for g in selected:
                clauses.append(
                    z3.Or(
                        *[
                            z3.And(choices[g.id] == i, xs[g.id] == x, ys[g.id] == y)
                            for i, (x, y) in enumerate(slots[g.region])
                        ]
                    )
                )
        elif op == "inside":
            for g in selected:
                if g.region in rule.get("except_regions", []):
                    continue
                r = regions[rule.get("region_aliases", {}).get(g.region, g.region)]
                clauses.append(
                    z3.And(
                        2 * xs[g.id] - width >= 2 * r.x - r.width,
                        2 * xs[g.id] + width <= 2 * r.x + r.width,
                        2 * ys[g.id] - height >= 2 * r.y - r.height,
                        2 * ys[g.id] + height <= 2 * r.y + r.height,
                    )
                )
        elif op == "region_order":
            before, after = regions[rule["before"]], regions[rule["after"]]
            clauses.append(
                z3.BoolVal(2 * after.y - after.height >= 2 * before.y + before.height + 2 * rule["gap"], ctx)
            )
        elif op == "nested_regions":
            for region in request.regions:
                if region.parent:
                    parent = regions[region.parent]
                    clauses.append(
                        z3.BoolVal(
                            2 * abs(region.x - parent.x) + region.width <= parent.width
                            and 2 * abs(region.y - parent.y) + region.height <= parent.height,
                            ctx,
                        )
                    )
        elif op == "attached_to":
            r = regions[rule["boundary"]]
            clauses.extend(
                z3.And(
                    ys[g.id] == r.y,
                    2 * xs[g.id] - width >= 2 * r.x - r.width,
                    2 * xs[g.id] + width <= 2 * r.x + r.width,
                )
                for g in selected
            )
        elif op == "near_boundary":
            if rule["side"] not in {"above", "below"}:
                raise ValueError("Unknown boundary side")
            sign = 1 if rule["side"] == "below" else -1
            for g in selected:
                distance = sign * (ys[g.id] - regions[rule["boundary"]].y)
                clauses.append(z3.And(distance >= rule["min_distance"], distance <= rule["max_distance"]))
        elif op == "no_overlap":
            for a, b in combinations(selected, 2):
                clauses.append(
                    z3.Or(
                        absolute(xs[a.id] - xs[b.id]) >= width + rule["gap_x"],
                        absolute(ys[a.id] - ys[b.id]) >= height + rule["gap_y"],
                    )
                )
        elif op == "adjacent_members":
            for module in request.modules:
                if module.kind != rule["module_kind"]:
                    continue
                a, b = module.members
                clauses.append(z3.And(ys[a] == ys[b], xs[b] - xs[a] == rule["separation"]))
        elif op == "below_parent_assembly":
            modules = {m.id: m for m in request.modules}
            for module in request.modules:
                if module.parent:
                    clauses.extend(
                        ys[child] >= ys[parent] + rule["min_distance"]
                        for child in module.members
                        for parent in modules[module.parent].members
                    )
        else:
            raise ValueError(f"Unknown spatial constraint: {op}")
        hard.append((rule["id"], conjunction(clauses)))
    for id, pin in sorted(request.pins.items()):
        hard.append((f"pin:{id}", z3.And(xs[id] == pin.x, ys[id] == pin.y)))

    objectives = []
    for rule in spec["preferences"]:
        op = rule["op"]
        if op == "align_connected_roles":
            grouped = {
                (m.ligand, m.members[0]) for m in request.modules if m.kind == rule.get("exclude_module_kind")
            }
            value = total(
                absolute(xs[a] - xs[b])
                for a, b in edges
                if by_id[a].role == rule["source_role"]
                and by_id[b].role == rule["target_role"]
                and (a, b) not in grouped
            )
        elif op == "align_to_pair":
            # Twice the center offset stays in integer arithmetic.
            value = total(
                absolute(2 * xs[m.ligand] - xs[m.members[0]] - xs[m.members[1]])
                for m in request.modules
                if m.kind == rule["module_kind"]
            )
        elif op == "center_below_parent":
            modules = {m.id: m for m in request.modules}
            value = total(
                absolute(
                    len(modules[m.parent].members) * total(xs[id] for id in m.members)
                    - len(m.members) * total(xs[id] for id in modules[m.parent].members)
                )
                for m in request.modules
                if m.parent
            )
        elif op == "forward_within_region":
            value = total(
                z3.If(z3.Or(ys[a] < ys[b], z3.And(ys[a] == ys[b], xs[a] < xs[b])), 0, 1)
                for a, b in edges
                if by_id[a].region == by_id[b].region
            )
        elif op == "short_connections":
            value = total(absolute(xs[a] - xs[b]) + absolute(ys[a] - ys[b]) for a, b in edges)
        elif op == "stay_near_previous":
            value = total(
                absolute(xs[g.id] - request.previous.get(g.id, request.baseline[g.id]).x)
                + absolute(ys[g.id] - request.previous.get(g.id, request.baseline[g.id]).y)
                for g in glyphs
            )
        else:
            raise ValueError(f"Unknown spatial preference: {op}")
        objectives.append((rule["id"], value))
    base = max(map(len, slots.values())) + 1
    canonical = total(choices[g.id] * base ** (len(glyphs) - i - 1) for i, g in enumerate(glyphs))

    def result(status, **values):
        return {
            "status": status,
            "mode": request.mode,
            "template": spec["id"],
            "template_sha256": hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest(),
            "scene_template_sha256": hashlib.sha256(
                json.dumps(scene_template(), sort_keys=True).encode()
            ).hexdigest(),
            "solver": "z3",
            "solver_version": z3.get_version_string(),
            "elapsed_ms": round((time.monotonic() - start) * 1000),
            "constraints": [{"id": r["id"], "description": r["description"]} for r in spec["constraints"]],
            **values,
        }

    # Tracked assertions produce explanations for inconsistent hard requirements.
    check = z3.Solver(ctx=ctx)
    check.set(timeout=timeout_ms)
    for name, formula in hard:
        check.assert_and_track(formula, z3.Bool(name, ctx))
    feasible = check.check()
    if feasible == z3.unsat:
        return result("unsat", conflicts=sorted(str(c) for c in check.unsat_core()))
    if feasible != z3.sat:
        return result("unknown", reason=check.reason_unknown())
    optimizer = z3.Optimize(ctx=ctx)
    optimizer.set(timeout=timeout_ms, priority="lex")
    optimizer.add(*[formula for _, formula in hard])
    handles = [optimizer.minimize(value) for _, value in objectives]
    handles.append(optimizer.minimize(canonical))
    status = optimizer.check()
    proven = status == z3.sat and all(z3.is_true(z3.simplify(h.lower() == h.upper())) for h in handles)
    reason = (
        "Optimality was not proven within the solver budget"
        if status == z3.sat
        else optimizer.reason_unknown()
    )
    try:
        solution = optimizer.model()
    except z3.Z3Exception:  # Time ran out before the optimizer had any arrangement.
        return result("unknown", reason=reason)
    baseline = [
        (variable, z3.IntVal(number, ctx))
        for g in glyphs
        for variable, number in (
            (xs[g.id], request.baseline[g.id].x),
            (ys[g.id], request.baseline[g.id].y),
            (choices[g.id], slots[g.region].index((request.baseline[g.id].x, request.baseline[g.id].y))),
        )
    ]

    def solved(expression):
        return solution.eval(expression, model_completion=True)

    def at_baseline(expression):
        return z3.simplify(z3.substitute(expression, *baseline))

    scores = [solved(score).as_long() for _, score in objectives]
    baseline_scores = [at_baseline(score).as_long() for _, score in objectives]
    if not proven:
        if not all(z3.is_true(solved(rule)) for _, rule in hard):
            return result("unknown", reason=reason)
        if scores >= baseline_scores and all(z3.is_true(at_baseline(rule)) for _, rule in hard):
            return result("unknown", reason=reason)  # The template lanes are as good.
    return result(
        "optimal" if proven else "feasible",
        **({} if proven else {"reason": reason}),
        positions={g.id: {"x": solved(xs[g.id]).as_long(), "y": solved(ys[g.id]).as_long()} for g in glyphs},
        objectives=[{"id": id, "value": n} for (id, _), n in zip(objectives, scores, strict=True)],
        baseline_objectives=[
            {"id": id, "value": n} for (id, _), n in zip(objectives, baseline_scores, strict=True)
        ],
    )


def bounded_layout(request: SpatialLayoutRequest):
    """Solve a layout for the API: a few at a time, and each proven result only once.

    Results that depend on how far the solver got are not kept, so a later request can do better.
    """
    inputs = (request.model_dump_json(), TEMPLATE_PATH.read_text(), SCENE_TEMPLATE_PATH.read_text())
    key = hashlib.sha256("\0".join(inputs).encode()).hexdigest()

    def known():
        with _solved_lock:
            if key in _solved:
                _solved.move_to_end(key)
            return _solved.get(key)

    if found := known():
        return found
    if not _solving.acquire(timeout=QUEUE_SECONDS):
        return {"status": "unknown", "mode": request.mode, "reason": "Other layouts are being solved"}
    try:
        if found := known():  # The same scene may have been solved while this request waited.
            return found
        solved = solve_layout(request)
    finally:
        _solving.release()
    if solved["status"] in ("optimal", "unsat"):
        with _solved_lock:
            _solved[key] = solved
            while len(_solved) > SOLVED_SIZE:
                _solved.popitem(last=False)
    return solved
