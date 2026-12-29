"""Evidence-preserving activity projection using gocam-py's molecule-chain rules.

Source documents remain untouched. Duplicate assertion records share one displayed
edge; distinct predicates remain separate. Inference matches molecule *instances*,
never just chemical classes. The same projection supplies metrics and the viewer.
"""

from collections import Counter, defaultdict

from gocam.utils import IMPLICIT_CAUSAL_ASSOCIATION_CHAINS


def activity_graph(model: dict) -> dict:
    activities = model.get("activities") or []
    counts = Counter(a["id"] for a in activities)
    reserved = set(counts)
    nodes, by_source = [], defaultdict(list)
    for i, activity in enumerate(activities):
        identifier = activity["id"]
        if counts[identifier] > 1:
            identifier = f"activity:{i}:{identifier}"
            while identifier in reserved:
                identifier = ":" + identifier
            reserved.add(identifier)
        node = {"id": identifier, "source_id": activity["id"], "activity": activity}
        nodes.append(node)
        by_source[activity["id"]].append(node)

    explicit, omitted = {}, []
    for node in nodes:
        for i, association in enumerate(node["activity"].get("causal_associations") or []):
            targets = by_source.get(association.get("downstream_activity"), [])
            if len(targets) != 1:
                omitted.append(
                    {
                        "source": node["id"],
                        "association": association,
                        "reason": "ambiguous_target" if targets else "external_target",
                    }
                )
                continue
            target = targets[0]["id"]
            key = (node["id"], association.get("predicate"), target)
            edge = explicit.setdefault(
                key,
                {
                    "id": f"edge:{node['id']}:{i}",
                    "source": node["id"],
                    "target": target,
                    "predicate": association.get("predicate"),
                    "explicit": True,
                    "associations": [],
                    "supports": [],
                },
            )
            # Keep original assertion/evidence boundaries, including repeated records.
            edge["associations"].append(association)

    consumers = defaultdict(list)
    consumer_predicates = {p for _, p in IMPLICIT_CAUSAL_ASSOCIATION_CHAINS}
    for node in nodes:
        if not node["activity"].get("enabled_by"):
            continue
        for association in node["activity"].get("molecular_associations") or []:
            if association.get("molecule") and association.get("predicate") in consumer_predicates:
                consumers[association["molecule"]].append((node["id"], association))

    inferred = {}
    for node in nodes:
        if not node["activity"].get("enabled_by"):
            continue
        for output in node["activity"].get("molecular_associations") or []:
            for target, input_ in consumers.get(output.get("molecule"), []):
                if (
                    target == node["id"]
                    or (output.get("predicate"), input_.get("predicate"))
                    not in IMPLICIT_CAUSAL_ASSOCIATION_CHAINS
                ):
                    continue
                edge = inferred.setdefault(
                    (node["id"], target),
                    {
                        "id": f"inferred:{len(inferred)}",
                        "source": node["id"],
                        "target": target,
                        "explicit": False,
                        "associations": [],
                        "supports": [],
                    },
                )
                support = {"molecule": output["molecule"], "upstream": output, "downstream": input_}
                if support not in edge["supports"]:
                    edge["supports"].append(support)

    explicit_pairs = defaultdict(list)
    for edge in explicit.values():
        explicit_pairs[edge["source"], edge["target"]].append(edge)
    for pair, edge in inferred.items():
        for asserted in explicit_pairs.get(pair, []):
            asserted["supports"] = edge["supports"]
    edges = list(explicit.values()) + [e for pair, e in inferred.items() if pair not in explicit_pairs]
    return {
        "nodes": nodes,
        "edges": edges,
        "omitted": omitted,
        "duplicate_activity_ids": [key for key, count in counts.items() if count > 1],
    }
