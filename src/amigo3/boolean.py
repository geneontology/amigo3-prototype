"""Read a module's signed connections as a Boolean network, for interactive simulation.

This is the translation of ai-gene-review's ``module_boolean`` (projects/BOOLEAN_MODELS),
kept semantically identical so a module page simulates the same network that
``ai-gene-review module-to-bnet`` writes; ``tests/test_boolean.py`` pins that against
a committed aigr ``.bnet``.

* **Variables** are the elements (nodes or annotons) that appear as connection
  endpoints. A container node with internal connections is flattened: an edge into
  it activates its **entry** children (no incoming internal activating edge, and not
  a pure inhibitor tier such as a GAP); an edge out of it leaves from its **exit**
  children (no outgoing internal activating edge). A container without internal
  wiring is one lumped step, unless one of its descendants is itself an endpoint, in
  which case it is expanded to its children.
* **Sign**: ``CAUSES``, ``PRECEDES``, ``PROVIDES_INPUT_FOR``, ``HAS_INPUT``,
  ``HAS_OUTPUT`` and ``POSITIVELY_REGULATES`` activate; ``NEGATIVELY_REGULATES``
  inhibits; other types (``PART_OF``) are structural and ignored.
* **Default rule** (CaSQ, PMID:32403123): ``(a1 | a2 | ...) & !(i1 | i2 | ...)``.
  A variable with no incoming edge is an **input** (a stimulus the user sets).

Dynamics (asynchronous updates, attractors, perturbations) run in the browser, so
perturbing a step answers instantly without a server round trip.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from amigo3.db import open_build
from amigo3.errors import RequestError
from amigo3.parse import identifier_variants, normalize_id
from amigo3.satisfiability import collect, fetch, named_participants

ACTIVATING = {"CAUSES", "PRECEDES", "PROVIDES_INPUT_FOR", "HAS_INPUT", "HAS_OUTPUT", "POSITIVELY_REGULATES"}
INHIBITING = {"NEGATIVELY_REGULATES"}
MAX_VARIABLES = 64


def as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def sign_of(connection_type) -> str | None:
    if connection_type in ACTIVATING:
        return "+"
    if connection_type in INHIBITING:
        return "-"
    return None


def iter_nodes(node: dict):
    yield node
    for part in as_list(node.get("parts")):
        child = part.get("node") if isinstance(part, dict) else None
        if isinstance(child, dict):
            yield from iter_nodes(child)
    for variant_set in as_list(node.get("variant_sets")):
        for variant in as_list(
            (variant_set or {}).get("variants") if isinstance(variant_set, dict) else None
        ):
            if isinstance(variant, dict):
                yield from iter_nodes(variant)


def children(node: dict) -> list[str]:
    """Direct child element ids: part nodes, variant nodes, annotons."""
    ids = []
    for part in as_list(node.get("parts")):
        child = part.get("node") if isinstance(part, dict) else None
        if isinstance(child, dict) and child.get("id"):
            ids.append(str(child["id"]))
    for variant_set in as_list(node.get("variant_sets")):
        if isinstance(variant_set, dict):
            ids += [
                str(v["id"])
                for v in as_list(variant_set.get("variants"))
                if isinstance(v, dict) and v.get("id")
            ]
    ids += [str(a["id"]) for a in as_list(node.get("annotons")) if isinstance(a, dict) and a.get("id")]
    return ids


class Flattener:
    """Resolve hierarchical connection endpoints to atomic variables."""

    def __init__(self, module: dict, removed: frozenset = frozenset()):
        self.index, self.parent, self.connections, self.removed = {}, {}, [], removed
        for node in iter_nodes(module):
            if node.get("id"):
                self.index[str(node["id"])] = node
            for annoton in as_list(node.get("annotons")):
                if isinstance(annoton, dict) and annoton.get("id"):
                    self.index[str(annoton["id"])] = annoton
            for child in children(node):
                self.parent[child] = str(node.get("id"))
            self.connections += [
                c
                for c in as_list(node.get("connections"))
                if isinstance(c, dict) and (str(c.get("source")), str(c.get("target"))) not in removed
            ]
        self.endpoints = {str(c.get("source")) for c in self.connections} | {
            str(c.get("target")) for c in self.connections
        }

    def ancestor_child(self, element: str, container: str) -> str | None:
        current, path = element, []
        while current is not None:
            if current in path:
                loop = " > ".join(reversed([*path[path.index(current) :], current]))
                raise ValueError(f"Cyclic module tree: an element shares its ID with one inside it ({loop})")
            path.append(current)
            if self.parent.get(current) == container:
                return current
            current = self.parent.get(current)
        return None

    def internal_edges(self, container: str) -> list[tuple[str, str, str]]:
        out = []
        for connection in self.connections:
            sign = sign_of(connection.get("connection_type"))
            if sign is None:
                continue
            source = self.ancestor_child(str(connection.get("source")), container)
            target = self.ancestor_child(str(connection.get("target")), container)
            if source is not None and target is not None and source != target:
                out.append((source, target, sign))
        return out

    def descendants(self, element: str, path: frozenset = frozenset()) -> set[str]:
        if element in path:
            raise ValueError(f"Cyclic module tree at {element!r}")
        node = self.index.get(element)
        out = set()
        for child in children(node) if node is not None else []:
            out.add(child)
            out |= self.descendants(child, path | {element})
        return out

    def is_atomic(self, element: str) -> bool:
        node = self.index.get(element)
        if node is None or not children(node) or "participant" in node:
            return True
        if self.internal_edges(element):
            return False
        return not (self.descendants(element) & self.endpoints)

    def tiers(self, element: str, kind: str) -> list[str]:
        """Entry (``kind='entries'``) or exit (``'exits'``) variables of an element."""
        if self.is_atomic(element):
            return [element]
        internal = self.internal_edges(element)
        node_children = children(self.index[element])
        if not internal:
            return [x for child in node_children for x in self.tiers(child, kind)]
        incoming_act = {t for _, t, sign in internal if sign == "+"}
        outgoing_act = {s for s, _, sign in internal if sign == "+"}
        outgoing_inh = {s for s, _, sign in internal if sign == "-"}
        result = []
        for child in node_children:
            if kind == "entries":
                if child in incoming_act or (child in outgoing_inh and child not in outgoing_act):
                    continue
            elif child in outgoing_act or (child in outgoing_inh and child not in incoming_act):
                continue
            result += self.tiers(child, kind)
        return result or [element]

    def edges(self) -> list[dict]:
        found = {}
        for connection in self.connections:
            sign = sign_of(connection.get("connection_type"))
            if sign is None:
                continue
            for source in self.tiers(str(connection.get("source")), "exits"):
                for target in self.tiers(str(connection.get("target")), "entries"):
                    if source != target:
                        found.setdefault(
                            (source, target, sign),
                            {"source": source, "target": target, "sign": sign, "connection_types": set()},
                        )["connection_types"].add(connection.get("connection_type"))
        return [
            {**e, "connection_types": sorted(e["connection_types"])}
            for _, e in sorted(found.items(), key=lambda item: item[0])
        ]


def self_regulation(flat: Flattener) -> list[str]:
    """Signed connections with no effect, because they resolve to one step acting on itself."""
    return [
        f"{c.get('source')} → {c.get('target')} ({c.get('connection_type')})"
        for c in flat.connections
        if sign_of(c.get("connection_type")) is not None
        and all(
            source == target
            for source in flat.tiers(str(c.get("source")), "exits")
            for target in flat.tiers(str(c.get("target")), "entries")
        )
    ]


def default_rule(activators: list[str], inhibitors: list[str]) -> str:
    """OR of activators AND NOT (OR of inhibitors).

    >>> default_rule(["a", "b"], ["i"])
    '(a | b) & !i'
    >>> default_rule([], ["i", "j"])
    '!(i | j)'
    """
    act, inh = " | ".join(activators), " | ".join(inhibitors)
    act = f"({act})" if len(activators) > 1 else act
    inh = f"({inh})" if len(inhibitors) > 1 else inh
    if activators and inhibitors:
        return f"{act} & !{inh}"
    return act if activators else f"!{inh}"


def element_label(element: dict | None, identifier: str) -> str:
    if not element:
        return identifier
    return element.get("label") or element.get("title") or identifier


LOGIC_KEYS = ("element", "all_of", "any_of", "none_of")


def logic_operator(expr) -> str:
    if not isinstance(expr, dict):
        raise ValueError(f"a LogicExpression must be a mapping, got {expr!r}")
    keys = [k for k in LOGIC_KEYS if expr.get(k) not in (None, "", [])]
    if len(keys) != 1:
        raise ValueError(f"a LogicExpression sets exactly one of element/all_of/any_of/none_of, got {keys}")
    return keys[0]


def logic_leaves(expr, negated: bool = False):
    """(element, negated) for every leaf; negated under an odd number of none_of."""
    op = logic_operator(expr)
    if op == "element":
        yield str(expr["element"]), negated
        return
    for sub in as_list(expr[op]):
        yield from logic_leaves(sub, negated ^ (op == "none_of"))


def strip_outer(text: str) -> str:
    if not (text.startswith("(") and text.endswith(")")):
        return text
    depth = 0
    for i, ch in enumerate(text):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and i < len(text) - 1:
            return text
    return text[1:-1]


def logic_to_bnet(expr, resolve) -> str:
    """Render activation_logic as a rule; an element stands for its exit tiers, OR'd.

    >>> e = {"any_of": [{"all_of": [{"element": "a"}, {"element": "b"}]}, {"none_of": [{"element": "c"}, {"element": "d"}]}]}
    >>> logic_to_bnet(e, lambda x: [x])
    '(a & b) | !(c | d)'
    """

    def render(node) -> str:
        op = logic_operator(node)
        if op == "element":
            names = list(resolve(str(node["element"])))
            return names[0] if len(names) == 1 else "(" + " | ".join(names) + ")"
        parts = [render(sub) for sub in as_list(node[op])]
        if op == "none_of":
            return "!" + (parts[0] if len(parts) == 1 else "(" + " | ".join(parts) + ")")
        joined = (" & " if op == "all_of" else " | ").join(parts)
        return parts[0] if len(parts) == 1 else f"({joined})"

    return strip_outer(render(expr))


def check_logic(flat: Flattener, edges: list[dict]) -> tuple[list[str], set[str], dict[str, list[str]]]:
    """Problems with declared activation_logic, the elements they affect, and each
    element's deliberately omitted regulators (including elements with problems)."""
    exits = lambda element: flat.tiers(element, "exits")  # noqa: E731
    problems, bad, omitted = [], set(), {}

    def fail(element: str, message: str) -> None:
        bad.add(element)
        problems.append(f"{element}: {message}")

    for element, node in flat.index.items():
        expr = node.get("activation_logic") if isinstance(node, dict) else None
        if not expr:
            if isinstance(node, dict) and node.get("omitted_regulators"):
                fail(element, "omitted_regulators without activation_logic")
            continue
        if flat.tiers(element, "entries") != [element] or exits(element) != [element]:
            fail(element, "activation_logic on a container that is flattened to its tiers")
            continue
        try:
            leaves = list(logic_leaves(expr))
        except ValueError as exc:
            fail(element, str(exc))
            continue
        incoming = {(e["source"], e["sign"]) for e in edges if e["target"] == element}
        used, declared = set(), set()
        for leaf, negated in leaves:
            if leaf not in flat.index:
                fail(element, f"activation_logic names unknown element {leaf}")
                continue
            for var in exits(leaf):
                used.add(var)
                if (var, "-" if negated else "+") not in incoming:
                    kind = "inhibiting" if negated else "activating"
                    fail(
                        element,
                        f"activation_logic names {leaf}, which has no {kind} connection into {element}",
                    )
        for name in map(str, as_list(node.get("omitted_regulators"))):
            if name not in flat.index:
                fail(element, f"omitted_regulators names unknown element {name}")
                continue
            for var in exits(name):
                if var in used:
                    fail(element, f"omitted_regulators names {name}, which its activation_logic uses")
                elif var not in {source for source, _ in incoming}:
                    if (name, element) not in flat.removed:
                        fail(
                            element,
                            f"omitted_regulators names {name}, which has no connection into {element}",
                        )
                else:
                    declared.add(var)
                    omitted.setdefault(element, []).append(var)
        for source, _ in sorted(incoming):
            if source not in used and source not in declared:
                fail(element, f"regulator {source} is not used by its activation_logic")
    return problems, bad, omitted


def compile_network(module: dict, removed: frozenset = frozenset()) -> dict:
    """Variables, signed edges and update rules, honouring activation_logic and removed connections."""
    flat = Flattener(module, removed)
    edges = flat.edges()
    order = []
    for node in iter_nodes(module):
        if node.get("id"):
            order.append(str(node["id"]))
        order += [str(a["id"]) for a in as_list(node.get("annotons")) if isinstance(a, dict) and a.get("id")]
    involved = {e["source"] for e in edges} | {e["target"] for e in edges}
    names = [v for v in dict.fromkeys(order) if v in involved] + sorted(involved - set(order))
    rules = {}
    for name in names:
        activators = sorted({e["source"] for e in edges if e["target"] == name and e["sign"] == "+"})
        inhibitors = sorted({e["source"] for e in edges if e["target"] == name and e["sign"] == "-"})
        if activators or inhibitors:
            rules[name] = default_rule(activators, inhibitors)
    problems, bad, omitted = check_logic(flat, edges)
    omitted = {e: v for e, v in omitted.items() if e not in bad}
    declared = {}
    # A faulty declaration falls back to the default rule for that element only.
    for element, node in flat.index.items():
        if element not in bad and isinstance(node, dict) and node.get("activation_logic"):
            rules[element] = declared[element] = logic_to_bnet(
                node["activation_logic"], lambda x: flat.tiers(x, "exits")
            )
    for edge in edges:
        edge["omitted"] = edge["source"] in omitted.get(edge["target"], [])
    return {
        "flat": flat,
        "names": names,
        "edges": edges,
        "rules": rules,
        "declared": declared,
        "omitted": omitted,
        "problems": problems,
    }


def scenarios(document: dict, base: dict) -> list[dict]:
    """Curated scenarios of the module's derived Boolean models, each with the rules it runs under."""
    out = []
    for model in as_list(document.get("executable_models")):
        if not (
            isinstance(model, dict)
            and model.get("model_type") == "BOOLEAN"
            and model.get("derivation") == "DERIVED_FROM_MODULE"
        ):
            continue
        for scenario in as_list(model.get("scenarios")):
            if not isinstance(scenario, dict) or not scenario.get("id"):
                continue
            removed = frozenset(
                (str(r.get("source")), str(r.get("target")))
                for r in as_list(scenario.get("removed_connections"))
                if isinstance(r, dict)
            )
            problems = []
            declared_pairs = {(str(c.get("source")), str(c.get("target"))) for c in base["flat"].connections}
            problems += [
                f"removed connection {s} -> {t} is not declared" for s, t in sorted(removed - declared_pairs)
            ]
            variant = compile_network(document["module"], removed) if removed else base
            problems += [f"removed_connections break an activation_logic: {p}" for p in variant["problems"]]
            settings = {
                str(s.get("element")): 1 if s.get("active") else 0
                for s in as_list(scenario.get("settings"))
                if isinstance(s, dict)
            }
            added = [name for name in variant["names"] if name not in base["names"]]
            if added:
                problems.append(
                    "removed connections turn a container into one step "
                    f"({', '.join(added)}); the Dynamics tab cannot draw that network yet"
                )
            unknown = sorted(set(settings) - set(variant["names"]))
            if unknown:
                problems.append(f"settings name elements that are not model variables: {unknown}")
            expected = {
                key: [str(x) for x in as_list(scenario.get(key))]
                for key in ("expected_active", "expected_inactive", "expected_oscillating")
            }
            out.append(
                {
                    "id": str(scenario["id"]),
                    "model": str(model.get("id") or ""),
                    "label": scenario.get("label") or str(scenario["id"]),
                    "description": scenario.get("description") or "",
                    "settings": settings,
                    # The scenario's own network (null rules: nothing removed, use the base).
                    # A removed connection can leave a variable with no edges, which drops
                    # out, or lump a container into one step, which appears.
                    "rules": {name: variant["rules"].get(name) for name in variant["names"]}
                    if removed
                    else None,
                    "variables": variant["names"],
                    "removed_edges": sorted(
                        {(e["source"], e["target"]) for e in base["edges"]}
                        - {(e["source"], e["target"]) for e in variant["edges"]}
                    ),
                    "expected_attractor_kind": scenario.get("expected_attractor_kind"),
                    "expected_attractor_count": scenario.get("expected_attractor_count"),
                    **expected,
                    "problems": problems,
                }
            )
    return out


def translate(document: dict) -> dict:
    """The module's Boolean network: variables (with rules and members), signed edges, scenarios, BoolNet text."""
    module = document.get("module")
    if not isinstance(module, dict):
        raise ValueError("Module document has no module tree")
    base = compile_network(module)
    flat, edges = base["flat"], base["edges"]
    variables = []
    for name in base["names"]:
        activators = sorted({e["source"] for e in edges if e["target"] == name and e["sign"] == "+"})
        inhibitors = sorted({e["source"] for e in edges if e["target"] == name and e["sign"] == "-"})
        element = flat.index.get(name)
        parent = flat.index.get(flat.parent.get(name, ""))
        members = []
        if element is not None:
            annotons = [element] if "participant" in element else [entry[0] for entry in collect(element)]
            for annoton in annotons:
                for identifier in named_participants(annoton):
                    if identifier not in members:
                        members.append(identifier)
        variables.append(
            {
                "id": name,
                "label": element_label(element, name),
                "group": element_label(parent, "") if parent is not None and parent is not module else "",
                "kind": "annoton" if element is not None and "participant" in element else "node",
                "activators": activators,
                "inhibitors": inhibitors,
                "rule": base["rules"].get(name),
                "declared_logic": name in base["declared"],
                "omitted_regulators": base["omitted"].get(name, []),
                "input": name not in base["rules"],
                "members": members,
            }
        )
    bnet = ["targets, factors"] + [f"{v['id']}, {v['rule'] or v['id']}" for v in variables]
    return {
        "variables": variables,
        "edges": edges,
        "scenarios": scenarios(document, base),
        "logic_problems": base["problems"],
        "self_regulation": self_regulation(flat),
        "bnet": "\n".join(bnet) + "\n",
        "too_large": len(variables) > MAX_VARIABLES,
    }


def dynamics_metadata(document: dict) -> dict:
    """Build-time search metadata, using exactly the network and scenarios shown by Dynamics.

    Status precedence follows the tab's empty/size guards, then flags declared
    logic mismatches (which the tab can still simulate using default rules).
    Scenario expectations are curated assertions, not computed attractors.
    """
    network = translate(document)
    variables, curated = network["variables"], network["scenarios"]
    if not variables:
        status = "no_signed_connections"
    elif network["too_large"]:
        status = "too_large"
    elif network["logic_problems"]:
        status = "logic_problems"
    else:
        status = "simulable"
    return {
        "dynamics_status": status,
        "boolean_variable_count": len(variables),
        "boolean_input_count": sum(v["input"] for v in variables),
        "has_boolean_scenarios": bool(curated),
        "boolean_scenario_count": len(curated),
        "expected_attractor_kinds": sorted(
            {s["expected_attractor_kind"] for s in curated if s["expected_attractor_kind"]}
        ),
    }


def member_labels(document: dict) -> dict[str, str]:
    """Curated labels of named participants, as a fallback when a member is not a loaded gene."""
    labels = {}

    def visit(value):
        if isinstance(value, dict):
            term = value.get("term")
            if isinstance(term, dict) and term.get("id") and term.get("label"):
                labels.setdefault(normalize_id(str(term["id"])), str(term["label"]))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(document.get("module"))
    return labels


def resolve_members(db, identifiers: list[str]) -> dict[str, list[dict]]:
    """Member identifier -> loaded genes (any species) carrying it."""
    variants = {v: i for i in identifiers for v in identifier_variants(i)}
    result: dict[str, list[dict]] = {}
    if not variants:
        return result
    rows = fetch(
        db.execute(
            """SELECT id, symbol, species, list_intersect(identifiers, ?::VARCHAR[]) FROM genes
            WHERE id IN (SELECT unnest(?::VARCHAR[])) OR list_has_any(identifiers, ?::VARCHAR[])
            ORDER BY species, symbol""",
            [list(variants), list(variants), list(variants)],
        )
    )
    for gene, symbol, species, matched in rows:
        for alias in matched or [gene]:
            source = variants.get(alias) or variants.get(gene)
            if source and all(g["gene_id"] != gene for g in result.get(source, [])):
                result.setdefault(source, []).append({"gene_id": gene, "symbol": symbol, "species": species})
    return result


def module_boolean(path: Path, record: dict) -> dict:
    with open_build(path) as db:
        row = db.execute(
            "SELECT raw_text FROM knowledge_sources WHERE collection='modules' AND record_id=? AND role='module'",
            [record["id"]],
        ).fetchone()
        if not row:
            raise RequestError("Module source is not in this build")
        document = yaml.load(row[0], Loader=yaml.CSafeLoader)
        network = translate(document)
        labels = member_labels(document)
        genes = resolve_members(db, [m for v in network["variables"] for m in v["members"]])
    for variable in network["variables"]:
        variable["members"] = [
            {"id": m, "label": labels.get(m) or m, "genes": genes.get(m, [])} for m in variable["members"]
        ]
    return network
