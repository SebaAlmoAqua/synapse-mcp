"""Bounded, cycle-safe Knowledge Graph traversal and impact analysis."""

from __future__ import annotations

from collections import deque
from pathlib import Path
from typing import Any

from .contracts import GraphValidationError
from .kg_query import GraphData, load_graph_data, validate_node_id

MODES = ("reverse", "forward", "both", "shortest_path")
MAX_DEPTH_LIMIT = 6
MAX_NODES_LIMIT = 200
DEFAULT_MAX_DEPTH = 3
DEFAULT_MAX_NODES = 50
HUB_DEGREE_THRESHOLD = 10
MAX_INCIDENT_HINTS = 50
HUB_KINDS = frozenset({"schema", "domain_key"})


def validate_mode(mode: object) -> str:
    """Validate a traversal mode."""
    if not isinstance(mode, str) or mode not in MODES:
        raise GraphValidationError(
            "invalid_mode", f"mode must be one of: {', '.join(MODES)}"
        )
    return mode


def validate_target_node_id(
    target_node_id: object, mode: str
) -> str | None:
    """Require target_node_id only for shortest_path mode."""
    if mode != "shortest_path":
        if target_node_id is not None:
            raise GraphValidationError(
                "invalid_target_node_id",
                "target_node_id is only allowed when mode is 'shortest_path'",
            )
        return None
    if target_node_id is None:
        raise GraphValidationError(
            "invalid_target_node_id",
            "target_node_id is required when mode is 'shortest_path'",
        )
    return validate_node_id(
        target_node_id,
        field="target_node_id",
        code="invalid_target_node_id",
    )


def validate_max_depth(max_depth: object) -> int:
    """Validate a strict bounded traversal depth."""
    if type(max_depth) is not int or not 1 <= max_depth <= MAX_DEPTH_LIMIT:
        raise GraphValidationError(
            "invalid_max_depth",
            f"max_depth must be an integer between 1 and {MAX_DEPTH_LIMIT}",
        )
    return max_depth


def validate_max_nodes(max_nodes: object) -> int:
    """Validate a strict bounded traversal node cap."""
    if type(max_nodes) is not int or not 1 <= max_nodes <= MAX_NODES_LIMIT:
        raise GraphValidationError(
            "invalid_max_nodes",
            f"max_nodes must be an integer between 1 and {MAX_NODES_LIMIT}",
        )
    return max_nodes


def validate_include_hubs(include_hubs: object) -> bool:
    """Validate a strict boolean hub-gating switch."""
    if type(include_hubs) is not bool:
        raise GraphValidationError(
            "invalid_include_hubs", "include_hubs must be a boolean"
        )
    return include_hubs


def _build_adjacency(
    data: GraphData,
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, list[dict[str, Any]]],
    dict[str, int],
]:
    outgoing: dict[str, list[dict[str, Any]]] = {
        node_id: [] for node_id in data.nodes
    }
    incoming: dict[str, list[dict[str, Any]]] = {
        node_id: [] for node_id in data.nodes
    }
    for edge in data.edges:
        source_id = edge["source_id"]
        target_id = edge["target_id"]
        if source_id in data.nodes and target_id in data.nodes:
            outgoing[source_id].append(edge)
            incoming[target_id].append(edge)
    degree = {
        node_id: len(outgoing[node_id]) + len(incoming[node_id])
        for node_id in data.nodes
    }
    return outgoing, incoming, degree


def _is_gated_hub(
    data: GraphData,
    degree: dict[str, int],
    node_id: str,
    exempt: set[str],
) -> bool:
    if node_id in exempt:
        return False
    node = data.nodes.get(node_id)
    if node is None or node["kind"] not in HUB_KINDS:
        return False
    return degree.get(node_id, 0) >= HUB_DEGREE_THRESHOLD


def _hub_record(
    data: GraphData, degree: dict[str, int], node_id: str
) -> dict[str, Any]:
    node = data.nodes[node_id]
    return {
        "node_id": node_id,
        "kind": node["kind"],
        "name": node["name"],
        "degree": degree.get(node_id, 0),
    }


def _edge_payload(edge: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_id": edge["source_id"],
        "target_id": edge["target_id"],
        "kind": edge["kind"],
        "confidence": edge["confidence"],
        "detail": edge["detail"],
    }


def _adjacent_steps(
    current: str,
    mode: str,
    outgoing: dict[str, list[dict[str, Any]]],
    incoming: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    if mode in ("forward", "both"):
        for edge in outgoing.get(current, ()):
            steps.append(
                {
                    "neighbor_id": edge["target_id"],
                    "direction": "out",
                    "edge": edge,
                }
            )
    if mode in ("reverse", "both"):
        for edge in incoming.get(current, ()):
            steps.append(
                {
                    "neighbor_id": edge["source_id"],
                    "direction": "in",
                    "edge": edge,
                }
            )
    return steps


def _undirected_steps(
    current: str,
    outgoing: dict[str, list[dict[str, Any]]],
    incoming: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for edge in outgoing.get(current, ()):
        steps.append(
            {
                "neighbor_id": edge["target_id"],
                "direction": "out",
                "edge": edge,
            }
        )
    for edge in incoming.get(current, ()):
        steps.append(
            {
                "neighbor_id": edge["source_id"],
                "direction": "in",
                "edge": edge,
            }
        )
    steps.sort(
        key=lambda step: (
            step["neighbor_id"],
            step["edge"]["kind"],
            step["direction"],
        )
    )
    return steps


def _collect_incident_hints(
    data: GraphData, discovered_ids: set[str]
) -> list[dict[str, Any]]:
    hints: dict[str, dict[str, Any]] = {}
    for edge in data.edges:
        if edge["kind"] != "has_incident_hint":
            continue
        if edge["source_id"] not in discovered_ids:
            continue
        target = data.nodes.get(edge["target_id"])
        if target is not None and target["kind"] == "incident_hint":
            hints[target["node_id"]] = target
    for node_id in discovered_ids:
        node = data.nodes.get(node_id)
        if node is not None and node["kind"] == "incident_hint":
            hints[node_id] = node
    ordered = [hints[node_id] for node_id in sorted(hints)]
    return ordered[:MAX_INCIDENT_HINTS]


def _empty_impact(
    status: str,
    *,
    mode: str,
    demo: bool,
    start_node_id: str,
    target_node_id: str | None,
    node: dict[str, Any] | None,
    max_depth: int,
    max_nodes: int,
    include_hubs: bool,
) -> dict[str, Any]:
    return {
        "status": status,
        "mode": mode,
        "demo": demo,
        "node_id": start_node_id,
        "target_node_id": target_node_id,
        "node": node,
        "nodes": [],
        "edges": [],
        "path": [],
        "steps": [],
        "incident_hints": [],
        "skipped_hubs": [],
        "truncated": False,
        "max_depth": max_depth,
        "max_nodes": max_nodes,
        "include_hubs": include_hubs,
    }


def _traverse(
    data: GraphData,
    start_node_id: str,
    mode: str,
    max_depth: int,
    max_nodes: int,
    include_hubs: bool,
) -> dict[str, Any]:
    outgoing, incoming, degree = _build_adjacency(data)
    exempt = {start_node_id}
    nodes: dict[str, dict[str, Any]] = {start_node_id: data.nodes[start_node_id]}
    visited: set[str] = {start_node_id}
    edges_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    skipped: dict[str, dict[str, Any]] = {}
    truncated = False
    queue: deque[tuple[str, int]] = deque([(start_node_id, 0)])

    while queue:
        current, depth = queue.popleft()
        if depth >= max_depth:
            for step in _adjacent_steps(current, mode, outgoing, incoming):
                neighbor_id = step["neighbor_id"]
                if neighbor_id in data.nodes and neighbor_id not in visited:
                    truncated = True
            continue
        steps = _adjacent_steps(current, mode, outgoing, incoming)
        steps.sort(
            key=lambda step: (
                step["neighbor_id"],
                step["edge"]["kind"],
                step["direction"],
            )
        )
        for step in steps:
            neighbor_id = step["neighbor_id"]
            edge = step["edge"]
            if neighbor_id not in data.nodes or neighbor_id == current:
                continue
            is_new = neighbor_id not in visited
            if is_new and not include_hubs and _is_gated_hub(
                data, degree, neighbor_id, exempt
            ):
                skipped.setdefault(
                    neighbor_id, _hub_record(data, degree, neighbor_id)
                )
                if len(visited) >= max_nodes:
                    truncated = True
                    continue
                visited.add(neighbor_id)
                nodes[neighbor_id] = data.nodes[neighbor_id]
                edges_map.setdefault(
                    (edge["source_id"], edge["target_id"], edge["kind"]),
                    _edge_payload(edge),
                )
                continue
            if is_new:
                if len(visited) >= max_nodes:
                    truncated = True
                    continue
                visited.add(neighbor_id)
                nodes[neighbor_id] = data.nodes[neighbor_id]
                edges_map.setdefault(
                    (edge["source_id"], edge["target_id"], edge["kind"]),
                    _edge_payload(edge),
                )
                queue.append((neighbor_id, depth + 1))
            else:
                edges_map.setdefault(
                    (edge["source_id"], edge["target_id"], edge["kind"]),
                    _edge_payload(edge),
                )

    ordered_nodes = [nodes[node_id] for node_id in sorted(nodes)]
    ordered_edges = [
        edges_map[key] for key in sorted(edges_map)
    ]
    hints = _collect_incident_hints(data, set(nodes))
    return {
        "status": "ok",
        "nodes": ordered_nodes,
        "edges": ordered_edges,
        "path": [],
        "steps": [],
        "incident_hints": hints,
        "skipped_hubs": [skipped[key] for key in sorted(skipped)],
        "truncated": truncated,
    }


def _shortest_path(
    data: GraphData,
    start_node_id: str,
    target_node_id: str,
    max_depth: int,
    max_nodes: int,
    include_hubs: bool,
) -> dict[str, Any]:
    outgoing, incoming, degree = _build_adjacency(data)
    exempt = {start_node_id, target_node_id}
    skipped: dict[str, dict[str, Any]] = {}
    truncated = False
    if start_node_id == target_node_id:
        node = data.nodes[start_node_id]
        return {
            "status": "ok",
            "nodes": [node],
            "edges": [],
            "path": [start_node_id],
            "steps": [],
            "incident_hints": _collect_incident_hints(
                data, {start_node_id}
            ),
            "skipped_hubs": [],
            "truncated": False,
        }
    visited: set[str] = {start_node_id}
    queue: deque[
        tuple[
            str,
            int,
            list[str],
            list[dict[str, Any]],
        ]
    ] = deque([(start_node_id, 0, [start_node_id], [])])
    while queue:
        current, depth, path_nodes, path_steps = queue.popleft()
        if depth >= max_depth:
            continue
        for step in _undirected_steps(current, outgoing, incoming):
            neighbor_id = step["neighbor_id"]
            edge = step["edge"]
            if neighbor_id in visited:
                continue
            if neighbor_id not in data.nodes or neighbor_id == current:
                continue
            if neighbor_id != target_node_id and not include_hubs and (
                _is_gated_hub(data, degree, neighbor_id, exempt)
            ):
                skipped.setdefault(
                    neighbor_id, _hub_record(data, degree, neighbor_id)
                )
                continue
            if len(visited) >= max_nodes:
                truncated = True
                continue
            new_step = {
                "from_node_id": current,
                "to_node_id": neighbor_id,
                "direction": step["direction"],
                "edge_kind": edge["kind"],
                "confidence": edge["confidence"],
                "detail": edge["detail"],
            }
            new_path_nodes = [*path_nodes, neighbor_id]
            new_path_steps = [*path_steps, new_step]
            if neighbor_id == target_node_id:
                path_edge_payloads = [
                    {
                        "source_id": edge_item["from_node_id"]
                        if edge_item["direction"] == "out"
                        else edge_item["to_node_id"],
                        "target_id": edge_item["to_node_id"]
                        if edge_item["direction"] == "out"
                        else edge_item["from_node_id"],
                        "kind": edge_item["edge_kind"],
                        "confidence": edge_item["confidence"],
                        "detail": edge_item["detail"],
                    }
                    for edge_item in new_path_steps
                ]
                path_nodes_payload = [
                    data.nodes[node_id] for node_id in new_path_nodes
                ]
                return {
                    "status": "ok",
                    "nodes": path_nodes_payload,
                    "edges": path_edge_payloads,
                    "path": new_path_nodes,
                    "steps": new_path_steps,
                    "incident_hints": _collect_incident_hints(
                        data, set(new_path_nodes)
                    ),
                    "skipped_hubs": [
                        skipped[key] for key in sorted(skipped)
                    ],
                    "truncated": truncated,
                }
            visited.add(neighbor_id)
            queue.append(
                (
                    neighbor_id,
                    depth + 1,
                    new_path_nodes,
                    new_path_steps,
                )
            )
    return {
        "status": "no_path",
        "nodes": [],
        "edges": [],
        "path": [],
        "steps": [],
        "incident_hints": [],
        "skipped_hubs": [skipped[key] for key in sorted(skipped)],
        "truncated": truncated,
    }


def graph_impact(
    db_path: Path | None,
    node_id: object,
    *,
    mode: object = "reverse",
    target_node_id: object = None,
    max_depth: object = DEFAULT_MAX_DEPTH,
    max_nodes: object = DEFAULT_MAX_NODES,
    include_hubs: object = False,
    demo_mode: bool = False,
) -> dict[str, Any]:
    """Compute bounded blast radius, lineage, or shortest path."""
    start_node_id = validate_node_id(node_id)
    normalized_mode = validate_mode(mode)
    normalized_target = validate_target_node_id(
        target_node_id, normalized_mode
    )
    depth_limit = validate_max_depth(max_depth)
    node_limit = validate_max_nodes(max_nodes)
    hubs_flag = validate_include_hubs(include_hubs)
    demo = bool(demo_mode)

    status, data = load_graph_data(db_path, demo_mode=demo)
    if status != "ok" or data is None:
        return _empty_impact(
            status,
            mode=normalized_mode,
            demo=demo,
            start_node_id=start_node_id,
            target_node_id=normalized_target,
            node=None,
            max_depth=depth_limit,
            max_nodes=node_limit,
            include_hubs=hubs_flag,
        )
    if start_node_id not in data.nodes:
        return _empty_impact(
            "not_found",
            mode=normalized_mode,
            demo=demo,
            start_node_id=start_node_id,
            target_node_id=normalized_target,
            node=None,
            max_depth=depth_limit,
            max_nodes=node_limit,
            include_hubs=hubs_flag,
        )
    start_node = data.nodes[start_node_id]
    if normalized_mode == "shortest_path":
        assert normalized_target is not None
        if normalized_target not in data.nodes:
            return _empty_impact(
                "not_found",
                mode=normalized_mode,
                demo=demo,
                start_node_id=start_node_id,
                target_node_id=normalized_target,
                node=None,
                max_depth=depth_limit,
                max_nodes=node_limit,
                include_hubs=hubs_flag,
            )
        result = _shortest_path(
            data,
            start_node_id,
            normalized_target,
            depth_limit,
            node_limit,
            hubs_flag,
        )
    else:
        result = _traverse(
            data,
            start_node_id,
            normalized_mode,
            depth_limit,
            node_limit,
            hubs_flag,
        )
    return {
        "status": result["status"],
        "mode": normalized_mode,
        "demo": demo,
        "node_id": start_node_id,
        "target_node_id": normalized_target,
        "node": start_node,
        **result,
        "max_depth": depth_limit,
        "max_nodes": node_limit,
        "include_hubs": hubs_flag,
    }
