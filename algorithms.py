"""Shortest-path algorithms used by the link-state routing simulation.

The functions in this module are pure (they do not touch sockets or threads),
which makes them easy to test independently of the UDP simulation.

Two implementations are provided:

* ``heap_dijkstra`` -- the textbook priority-queue Dijkstra using heapq.
* ``bucket_dijkstra`` -- a Dial-style circular bucket queue for non-negative
  weights.  Real-valued weights are scaled to integers using the smallest
  power of ten (up to 10^6) that represents every weight in the graph.

``bucket_dijkstra`` is an implementation exercise in this course project.  It
is *not* an implementation of the STOC 2025 paper "Breaking the Sorting
Barrier for Directed Single-Source Shortest Paths".  Its running time depends
on the largest scaled edge weight and it is generally only useful when edge
weights are small integers or have a small common decimal scale.
"""

from __future__ import annotations

from dataclasses import dataclass
import heapq
import math
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple


Adjacency = Mapping[str, Sequence[Tuple[str, float]]]


@dataclass(frozen=True)
class ShortestPath:
    """A shortest-path result: total cost and the full node sequence."""

    cost: float
    path: Tuple[str, ...]


def _validate(adjacency: Adjacency) -> None:
    for node, edges in adjacency.items():
        for neighbor, weight in edges:
            if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                raise TypeError(f"edge {node}->{neighbor} has a non-numeric weight")
            if not math.isfinite(float(weight)):
                raise ValueError(f"edge {node}->{neighbor} has a non-finite weight")
            if weight < 0:
                raise ValueError(f"edge {node}->{neighbor} has a negative weight")


def _assemble(
    adjacency: Adjacency,
    distances: Mapping[str, float],
    previous: Mapping[str, Optional[str]],
    source: str,
) -> Dict[str, ShortestPath]:
    result: Dict[str, ShortestPath] = {}
    for node in adjacency:
        distance = distances[node]
        if math.isinf(distance):
            continue
        path: List[str] = []
        current: Optional[str] = node
        while current is not None:
            path.append(current)
            current = previous[current]
        path.reverse()
        if not path or path[0] != source:
            raise RuntimeError(f"broken predecessor chain for destination {node}")
        result[node] = ShortestPath(float(distance), tuple(path))
    return result


def heap_dijkstra(adjacency: Adjacency, source: str) -> Dict[str, ShortestPath]:
    """Dijkstra with a binary heap.

    Edges pointing to nodes absent from ``adjacency`` are ignored, matching
    the original simulation behaviour when a node's LSA has not arrived yet.
    """

    if source not in adjacency:
        raise KeyError(f"source {source!r} is not in the graph")
    _validate(adjacency)

    distances: Dict[str, float] = {node: math.inf for node in adjacency}
    previous: Dict[str, Optional[str]] = {node: None for node in adjacency}
    distances[source] = 0.0
    queue: List[Tuple[float, str]] = [(0.0, source)]

    while queue:
        distance, node = heapq.heappop(queue)
        if distance > distances[node]:
            continue
        for neighbor, weight in adjacency.get(node, ()):
            if neighbor not in distances:
                continue
            candidate = distance + float(weight)
            if candidate < distances[neighbor]:
                distances[neighbor] = candidate
                previous[neighbor] = node
                heapq.heappush(queue, (candidate, neighbor))

    return _assemble(adjacency, distances, previous, source)


def _choose_scale(adjacency: Adjacency) -> int:
    """Return the smallest power of ten that makes all weights integral."""

    weights = [float(weight) for edges in adjacency.values() for _, weight in edges]
    for scale in (1, 10, 100, 1_000, 10_000, 100_000, 1_000_000):
        if all(abs(weight * scale - round(weight * scale)) <= 1e-7 * max(1.0, abs(weight * scale)) for weight in weights):
            return scale
    raise ValueError(
        "bucket_dijkstra supports weights with at most 6 decimal places; "
        "use heap_dijkstra for arbitrary real weights"
    )


def bucket_dijkstra(
    adjacency: Adjacency, source: str, scale: Optional[int] = None
) -> Dict[str, ShortestPath]:
    """Dijkstra with a circular Dial bucket queue.

    ``scale`` converts each non-negative edge weight to an integer number of
    ticks.  When omitted, the smallest suitable power of ten is selected.
    A circular array of ``max_weight_in_ticks + 1`` bucket keys is enough:
    every newly reached distance is at most ``current + max_edge_weight``.
    Buckets are created lazily in a dictionary so unused distances do not
    consume memory.

    This is the repaired replacement for the broken ``new_algorithm`` in the
    original course submission.  It returns the same shortest-path costs as
    ``heap_dijkstra`` (paths may differ only when several paths tie).
    """

    if source not in adjacency:
        raise KeyError(f"source {source!r} is not in the graph")
    _validate(adjacency)

    if scale is None:
        scale = _choose_scale(adjacency)
    if not isinstance(scale, int) or scale <= 0:
        raise ValueError("scale must be a positive integer")

    scaled_adjacency: Dict[str, List[Tuple[str, int]]] = {}
    max_weight = 0
    for node, edges in adjacency.items():
        converted: List[Tuple[str, int]] = []
        for neighbor, weight in edges:
            if neighbor not in adjacency:
                continue
            scaled = int(round(float(weight) * scale))
            if abs(float(weight) * scale - scaled) > 1e-6 * max(1.0, abs(scaled)):
                raise ValueError(
                    f"weight {weight} cannot be represented exactly with scale {scale}"
                )
            converted.append((neighbor, scaled))
            max_weight = max(max_weight, scaled)
        scaled_adjacency[node] = converted

    distances: Dict[str, float] = {node: float("inf") for node in adjacency}
    previous: Dict[str, Optional[str]] = {node: None for node in adjacency}
    distances[source] = 0
    buckets: Dict[int, List[str]] = {0: [source]}
    pending = 1
    current = 0
    modulus = max_weight + 1

    while pending:
        key = current % modulus
        bucket = buckets.get(key)
        while bucket:
            node = bucket.pop()
            pending -= 1
            if distances[node] != current:
                continue
            for neighbor, weight in scaled_adjacency[node]:
                candidate = current + weight
                if candidate < distances[neighbor]:
                    distances[neighbor] = candidate
                    previous[neighbor] = node
                    buckets.setdefault(candidate % modulus, []).append(neighbor)
                    pending += 1
        current += 1

    result: Dict[str, ShortestPath] = {}
    for node, distance in distances.items():
        if math.isinf(distance):
            continue
        path: List[str] = []
        cursor: Optional[str] = node
        while cursor is not None:
            path.append(cursor)
            cursor = previous[cursor]
        path.reverse()
        if path[0] != source:
            raise RuntimeError(f"broken predecessor chain for destination {node}")
        result[node] = ShortestPath(distance / scale, tuple(path))
    return result


def path_cost(adjacency: Adjacency, path: Sequence[str]) -> float:
    """Return the cost of a concrete path and validate that every edge exists."""

    total = 0.0
    for left, right in zip(path, path[1:]):
        if left not in adjacency:
            raise ValueError(f"unknown node in path: {left!r}")
        for neighbor, weight in adjacency[left]:
            if neighbor == right:
                total += float(weight)
                break
        else:
            raise ValueError(f"no edge {left}->{right} in graph")
    return total
