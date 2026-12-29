"""The declarative template solves real scenes, explains conflicts and is stable."""

import copy
import json
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from amigo3 import spatial
from amigo3.api import create_app
from amigo3.spatial import TEMPLATE_PATH, SpatialLayoutRequest, solve_layout

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests/fixtures/spatial"
CATALOG = json.loads((ROOT / "src/amigo3/web/assets/spatial-templates.json").read_text())


def scene_for(model, positions=None):
    if not shutil.which("node"):
        pytest.skip("Node is needed for the independent browser scene validator")
    output = subprocess.run(
        ["node", str(ROOT / "tests/js/spatial.cjs"), str(ROOT / "src/amigo3/web/spatial.js")],
        input=json.dumps({"model": model, "catalog": CATALOG, "positions": positions}),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(output.stdout)["scene"]


@pytest.fixture(scope="module")
def examples():
    return {
        path.stem: (model := json.loads(path.read_text()), scene_for(model))
        for path in sorted(FIXTURES.glob("*.json"))
    }


@pytest.mark.parametrize(
    "id", ["59cc772c00000000", "59dc728000000351", "62b4ffe300004795", "67c10cc400009089"]
)
def test_optima_preserve_biology_and_pass_independent_routing_validation(examples, id):
    model, scene = examples[id]
    request = SpatialLayoutRequest.model_validate(scene["request"])
    before = request.model_dump()
    # Verify geometry/optimality independently of the interactive wall-clock budget.
    result = solve_layout(request, timeout_ms=30000)
    assert result["status"] == "optimal", result
    assert request.model_dump() == before
    solved = scene_for(model, result["positions"])
    assert solved["violations"] == []
    assert solved["glyphs"] == scene["glyphs"]
    assert solved["edges"] == scene["edges"]
    assert [o["value"] for o in result["objectives"]] <= [o["value"] for o in result["baseline_objectives"]]
    if id == "62b4ffe300004795":
        assert solved["unplaced"] == 9


def test_equal_optima_have_canonical_solution_across_input_order_and_threads(examples):
    _, scene = examples["59cc772c00000000"]
    original = scene["request"]
    shuffled = copy.deepcopy(original)
    shuffled["glyphs"].reverse()
    shuffled["edges"].reverse()
    shuffled["regions"].reverse()
    # Remove baseline preference so tie-breaking really has to resolve symmetry.
    template = json.loads(TEMPLATE_PATH.read_text())
    template["preferences"] = []

    def run(data):
        return solve_layout(SpatialLayoutRequest.model_validate(data), template=template)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(run, [original, shuffled]))
    assert first["status"] == second["status"] == "optimal"
    assert first["positions"] == second["positions"]


def test_conflicting_pin_has_named_unsat_core_and_no_partial_positions(examples):
    _, scene = examples["67c10cc400009089"]
    data = copy.deepcopy(scene["request"])
    receptor = next(g["id"] for g in data["glyphs"] if g["role"] == "receptor")
    data["pins"] = {receptor: {"x": 420, "y": 132}}
    result = solve_layout(SpatialLayoutRequest.model_validate(data))
    assert result["status"] == "unsat"
    assert "pin:" + receptor in result["conflicts"]
    assert {"membrane_attachment", "region_slots"} & set(result["conflicts"])
    assert "positions" not in result


def test_editing_declarative_rule_changes_feasibility(examples):
    _, scene = examples["59dc728000000351"]
    template = json.loads(TEMPLATE_PATH.read_text())
    side = next(rule for rule in template["constraints"] if rule["id"] == "cytoplasmic_side")
    side["max_distance"] = 145  # GNAS has a slot 158 units below the membrane.
    request = SpatialLayoutRequest.model_validate(scene["request"])
    result = solve_layout(request, template=template)
    assert result["status"] == "unsat"
    assert "cytoplasmic_side" in result["conflicts"]
    side["max_distance"] = 180
    assert solve_layout(request, template=template)["status"] == "optimal"


def test_unknown_operator_is_rejected_instead_of_silently_ignored(examples):
    _, scene = examples["67c10cc400009089"]
    template = json.loads(TEMPLATE_PATH.read_text())
    template["constraints"][0]["op"] = "invent_location"
    with pytest.raises(ValueError, match="Unknown spatial constraint"):
        solve_layout(SpatialLayoutRequest.model_validate(scene["request"]), template=template)


def test_reordering_declarative_preferences_changes_the_tradeoff():
    # An explicit geometric conflict: the centered ligand aligns with the first
    # member of a three-card membrane chain only by making an edge backward.
    request = SpatialLayoutRequest.model_validate(
        {
            "template": "membrane-signaling-v1",
            "glyphs": [
                {"id": "ligand", "region": "extracellular", "role": "ligand"},
                {"id": "receptor", "region": "membrane", "role": "receptor"},
                {"id": "a", "region": "membrane"},
                {"id": "b", "region": "membrane"},
            ],
            "edges": [
                {"source": a, "target": b} for a, b in [("ligand", "receptor"), ("receptor", "a"), ("a", "b")]
            ],
            "regions": [
                {"id": "extracellular", "x": 420, "y": 122, "width": 840, "height": 244},
                {"id": "membrane", "x": 420, "y": 276, "width": 840, "height": 48},
            ],
            "baseline": {
                "ligand": {"x": 420, "y": 132},
                "receptor": {"x": 172, "y": 276},
                "a": {"x": 420, "y": 276},
                "b": {"x": 668, "y": 276},
            },
        }
    )
    aligned = solve_layout(request)
    template = json.loads(TEMPLATE_PATH.read_text())
    flow = next(p for p in template["preferences"] if p["id"] == "causal_flow")
    template["preferences"].remove(flow)
    template["preferences"].insert(0, flow)
    forward = solve_layout(request, template=template)
    assert aligned["status"] == forward["status"] == "optimal"
    aligned_scores = {s["id"]: s["value"] for s in aligned["objectives"]}
    forward_scores = {s["id"]: s["value"] for s in forward["objectives"]}
    assert aligned_scores["ligand_alignment"] < forward_scores["ligand_alignment"]
    assert aligned_scores["causal_flow"] > forward_scores["causal_flow"]
    assert aligned["positions"] != forward["positions"]


def test_unknown_solver_result_never_returns_arbitrary_coordinates(examples, monkeypatch):
    import z3

    _, scene = examples["67c10cc400009089"]
    monkeypatch.setattr(z3.Optimize, "check", lambda self: z3.unknown)
    monkeypatch.setattr(z3.Optimize, "reason_unknown", lambda self: "test budget exhausted")
    result = solve_layout(SpatialLayoutRequest.model_validate(scene["request"]))
    assert result["status"] == "unknown"
    assert "positions" not in result


def out_of_time(monkeypatch):
    """Z3 finds its arrangement but, as after a timeout, does not say that it is optimal."""
    import z3

    check = z3.Optimize.check
    monkeypatch.setattr(z3.Optimize, "check", lambda self: check(self) and z3.unknown)
    monkeypatch.setattr(z3.Optimize, "reason_unknown", lambda self: "canceled")


def test_timeout_returns_the_best_arrangement_marked_as_unproven(examples, monkeypatch):
    model, scene = examples["59cc772c00000000"]
    request = SpatialLayoutRequest.model_validate(scene["request"])
    out_of_time(monkeypatch)
    result = solve_layout(request, timeout_ms=30000)
    assert result["status"] == "feasible" and result["reason"] == "canceled"
    scores, baseline = ([o["value"] for o in result[k]] for k in ("objectives", "baseline_objectives"))
    assert scores < baseline
    assert scene_for(model, result["positions"])["violations"] == []


@pytest.mark.parametrize("fault", ["breaks_a_rule", "no_better_than_lanes"])
def test_timeout_does_not_return_an_unusable_arrangement(examples, monkeypatch, fault):
    import z3

    _, scene = examples["59cc772c00000000"]
    data, template = copy.deepcopy(scene["request"]), None
    if fault == "no_better_than_lanes":
        # The lanes already are the best arrangement.
        best = solve_layout(SpatialLayoutRequest.model_validate(data), timeout_ms=30000)
        data["baseline"] = best["positions"]
    else:
        # An optimizer that only knows the slots stacks cards to shorten connections.
        template = json.loads(TEMPLATE_PATH.read_text())
        template["preferences"] = [p for p in template["preferences"] if p["id"] == "connection_length"]
        add = z3.Optimize.add
        monkeypatch.setattr(z3.Optimize, "add", lambda self, *rules: add(self, rules[0]))
    out_of_time(monkeypatch)
    result = solve_layout(SpatialLayoutRequest.model_validate(data), template=template, timeout_ms=30000)
    assert result["status"] == "unknown" and result["reason"] == "canceled"
    assert "positions" not in result


@pytest.fixture
def scheduler(examples, monkeypatch):
    """The API's scheduler with a recording stand-in for the solver."""
    calls, running, most = [], [], []

    def solve(request):
        calls.append(request)
        running.append(request)
        most.append(len(running))
        time.sleep(0.05)
        running.pop()
        return {"status": status[0], "call": len(calls)}

    status = ["optimal"]
    monkeypatch.setattr(spatial, "solve_layout", solve)
    monkeypatch.setattr(spatial, "_solving", threading.BoundedSemaphore(2))
    monkeypatch.setattr(spatial, "_solved", spatial.OrderedDict())
    monkeypatch.setattr(spatial, "SOLVED_SIZE", 8)

    def request(n=0):
        data = copy.deepcopy(examples["67c10cc400009089"][1]["request"])
        next(iter(data["baseline"].values()))["x"] += n
        return SpatialLayoutRequest.model_validate(data)

    return request, calls, most, status


def test_layouts_are_solved_a_few_at_a_time_and_proven_ones_once(scheduler):
    request, calls, most, status = scheduler
    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(spatial.bounded_layout, [request(n) for n in range(8)]))
    assert max(most) <= 2 and len(calls) == 8
    # An equal request is answered from the cache; the oldest entry goes when it is full.
    assert spatial.bounded_layout(request(3)) == results[3] and len(calls) == 8
    spatial.bounded_layout(request(8))
    assert len(calls) == 9 and len(spatial._solved) == 8
    # A result that ran out of time may turn out better next time.
    status[0] = "feasible"
    assert spatial.bounded_layout(request(9)) != spatial.bounded_layout(request(9))


def test_layout_request_does_not_wait_for_a_solver_indefinitely(scheduler, monkeypatch):
    request, calls, _, _ = scheduler
    monkeypatch.setattr(spatial, "QUEUE_SECONDS", 0.01)
    with spatial._solving, spatial._solving:
        result = spatial.bounded_layout(request())
    assert result["status"] == "unknown" and "being solved" in result["reason"] and not calls
    assert spatial.bounded_layout(request())["status"] == "optimal"


@pytest.mark.parametrize(
    "fault", ["duplicate", "missing_position", "unknown_region", "oversize", "unknown_edge"]
)
def test_invalid_scene_inputs_are_rejected(examples, fault):
    _, scene = examples["67c10cc400009089"]
    data = copy.deepcopy(scene["request"])
    if fault == "duplicate":
        data["glyphs"].append(data["glyphs"][0])
    elif fault == "missing_position":
        data["baseline"].pop(next(iter(data["baseline"])))
    elif fault == "unknown_region":
        data["glyphs"][0]["region"] = "invented_cell"
    elif fault == "oversize":
        data["glyphs"] *= 6
    else:
        data["edges"].append({"source": "absent", "target": data["glyphs"][0]["id"]})
    with pytest.raises(ValidationError):
        SpatialLayoutRequest.model_validate(data)


def test_layout_api_solves_and_rejects_client_template_code(built_data, examples):
    _, scene = examples["67c10cc400009089"]
    with TestClient(create_app(built_data, "duckdb")) as client:
        response = client.post("/api/spatial/layout", json=scene["request"])
        assert response.status_code == 200
        assert response.json()["status"] == "optimal"
        invalid = {**scene["request"], "constraints": [{"op": "anything"}]}
        assert client.post("/api/spatial/layout", json=invalid).status_code == 422


def test_receptor_module_has_named_adjacency_constraint(examples):
    _, scene = examples["59cc772c00000000"]
    data = copy.deepcopy(scene["request"])
    module = next(m for m in data["modules"] if m["kind"] == "receptor_complex")
    a, b = module["members"]
    data["pins"] = {a: data["baseline"][b], b: data["baseline"][a]}
    result = solve_layout(SpatialLayoutRequest.model_validate(data))
    assert result["status"] == "unsat"
    assert "receptor_coreceptor_adjacency" in result["conflicts"]


@pytest.mark.parametrize("fault", ["role", "missing_parent", "wrong_side"])
def test_module_inputs_require_compatible_roles_and_regions(examples, fault):
    _, scene = examples["59cc772c00000000"]
    data = copy.deepcopy(scene["request"])
    assembly = next(m for m in data["modules"] if m["kind"] == "signaling_assembly")
    if fault == "missing_parent":
        assembly["parent"] = "absent"
    elif fault == "wrong_side":
        next(g for g in data["glyphs"] if g["id"] == assembly["members"][0])["region"] = "membrane"
    else:
        next(g for g in data["glyphs"] if g["role"] == "coreceptor")["role"] = "activity"
    with pytest.raises(ValidationError):
        SpatialLayoutRequest.model_validate(data)
