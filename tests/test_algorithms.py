from __future__ import annotations

import math
import random
import sys
import threading
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import lsr  # noqa: E402
from algorithms import bucket_dijkstra, heap_dijkstra, path_cost  # noqa: E402
from generate_configs import simple_topology, topology as full_topology  # noqa: E402


def adjacency_from_topology(topology):
    return {
        router: [(neighbor, float(cost)) for neighbor, cost in info["neighbors"]]
        for router, info in topology.items()
    }


SIMPLE = adjacency_from_topology(simple_topology)
FULL = adjacency_from_topology(full_topology)


def floyd_warshall(adjacency):
    """Small independent all-pairs oracle used only by the tests."""
    nodes = list(adjacency)
    dist = {u: {v: math.inf for v in nodes} for u in nodes}
    for u in nodes:
        dist[u][u] = 0.0
        for v, weight in adjacency[u]:
            if v in dist:
                dist[u][v] = min(dist[u][v], float(weight))
    for k in nodes:
        for i in nodes:
            for j in nodes:
                via_k = dist[i][k] + dist[k][j]
                if via_k < dist[i][j]:
                    dist[i][j] = via_k
    return dist


class KnownTopologyTests(unittest.TestCase):
    def test_bucket_finds_multihop_route_where_original_failed(self):
        # 原 new_algorithm 在简单拓扑从 A 出发时只返回直连邻居 B、C，漏掉 D。
        # 修复后的桶队列算法必须同时返回 B、C、D，最短 A->D 为 A->C->D = 6.5。
        for algorithm in (heap_dijkstra, bucket_dijkstra):
            routes = algorithm(SIMPLE, "A")
            self.assertEqual(set(routes), {"A", "B", "C", "D"})
            self.assertEqual(routes["D"].path, ("A", "C", "D"))
            self.assertAlmostEqual(routes["D"].cost, 6.5, places=9)

    def test_simple_topology_expected_costs(self):
        expected_from_a = {"A": 0.0, "B": 6.5, "C": 2.2, "D": 6.5}
        expected_from_d = {"D": 0.0, "B": 3.1, "C": 4.3, "A": 6.5}
        for algorithm in (heap_dijkstra, bucket_dijkstra):
            got_a = algorithm(SIMPLE, "A")
            got_d = algorithm(SIMPLE, "D")
            self.assertEqual({k: round(v.cost, 9) for k, v in got_a.items()}, expected_from_a)
            self.assertEqual({k: round(v.cost, 9) for k, v in got_d.items()}, expected_from_d)
            self.assertEqual(got_d["A"].path, ("D", "C", "A"))

    def test_full_topology_expected_costs_and_heuristic_routes(self):
        oracle = floyd_warshall(FULL)
        for source in FULL:
            for algorithm in (heap_dijkstra, bucket_dijkstra):
                got = algorithm(FULL, source)
                self.assertEqual(set(got), set(FULL))
                for dest, result in got.items():
                    self.assertAlmostEqual(result.cost, oracle[source][dest], places=9)
                    self.assertEqual(result.path[0], source)
                    self.assertEqual(result.path[-1], dest)
                    self.assertAlmostEqual(path_cost(FULL, result.path), result.cost, places=9)
        self.assertEqual(bucket_dijkstra(FULL, "A")["D"].path, ("A", "F", "D"))
        self.assertAlmostEqual(bucket_dijkstra(FULL, "A")["D"].cost, 2.9, places=9)


class PropertyTests(unittest.TestCase):
    @staticmethod
    def random_graph(n, extra_edges, seed, mode="int"):
        rng = random.Random(seed)
        nodes = [f"N{i}" for i in range(n)]
        adjacency = {node: [] for node in nodes}
        used = set()

        def weight():
            if mode == "zero":
                return 0.0
            if mode == "decimal":
                return rng.randint(1, 50) / 10.0
            return float(rng.randint(1, 20))

        def add_edge(index_u, index_v):
            u, v = nodes[index_u], nodes[index_v]
            if u == v or (u, v) in used:
                return
            used.add((u, v))
            used.add((v, u))
            w = weight()
            adjacency[u].append((v, w))
            adjacency[v].append((u, w))

        for i in range(1, n):
            add_edge(i, rng.randrange(i))
        attempts = 0
        while len(used) // 2 < n - 1 + extra_edges and attempts < 1000:
            attempts += 1
            add_edge(rng.randrange(n), rng.randrange(n))
        return adjacency

    def assert_matches_oracle(self, adjacency):
        oracle = floyd_warshall(adjacency)
        for source in adjacency:
            heap_result = heap_dijkstra(adjacency, source)
            bucket_result = bucket_dijkstra(adjacency, source)
            self.assertEqual(set(heap_result), set(bucket_result))
            for dest in self._reachable(oracle[source]):
                self.assertIn(dest, heap_result)
                self.assertAlmostEqual(heap_result[dest].cost, oracle[source][dest], places=7)
                self.assertAlmostEqual(bucket_result[dest].cost, heap_result[dest].cost, places=7)
                for result in (heap_result[dest], bucket_result[dest]):
                    self.assertEqual(result.path[0], source)
                    self.assertEqual(result.path[-1], dest)
                    self.assertAlmostEqual(path_cost(adjacency, result.path), result.cost, places=7)
            self.assertEqual(set(heap_result), self._reachable(oracle[source]))

    @staticmethod
    def _reachable(distances):
        return {node for node, value in distances.items() if not math.isinf(value)}

    def test_random_integer_weight_graphs(self):
        for seed in range(30):
            n = 2 + seed % 9
            graph = self.random_graph(n, extra_edges=seed % 8, seed=seed)
            with self.subTest(seed=seed):
                self.assert_matches_oracle(graph)

    def test_random_decimal_weight_graphs(self):
        for seed in range(15):
            graph = self.random_graph(3 + seed % 7, extra_edges=2 + seed % 4, seed=100 + seed, mode="decimal")
            with self.subTest(seed=seed):
                self.assert_matches_oracle(graph)

    def test_zero_weight_edges(self):
        for seed in range(5):
            graph = self.random_graph(5 + seed, extra_edges=3, seed=200 + seed, mode="zero")
            with self.subTest(seed=seed):
                self.assert_matches_oracle(graph)

    def test_disconnected_graph(self):
        graph = {
            "A": [("B", 2.5)],
            "B": [("A", 2.5)],
            "C": [("D", 1.2)],
            "D": [("C", 1.2)],
        }
        for algorithm in (heap_dijkstra, bucket_dijkstra):
            result = algorithm(graph, "A")
            self.assertEqual(set(result), {"A", "B"})
            self.assertAlmostEqual(result["B"].cost, 2.5)

    def test_invalid_input(self):
        bad = {"A": [("B", -1.0)], "B": [("A", -1.0)]}
        for algorithm in (heap_dijkstra, bucket_dijkstra):
            with self.assertRaises(ValueError):
                algorithm(bad, "A")
            with self.assertRaises(KeyError):
                algorithm({"A": []}, "Z")

    def test_bucket_rejects_unscaleable_weights(self):
        graph = {"A": [("B", 1.0 / 3.0)], "B": [("A", 1.0 / 3.0)]}
        with self.assertRaises(ValueError):
            bucket_dijkstra(graph, "A")
        # heapq Dijkstra 不依赖整数缩放，仍可处理。
        self.assertAlmostEqual(heap_dijkstra(graph, "A")["B"].cost, 1.0 / 3.0)


class RouterIntegrationTests(unittest.TestCase):
    @staticmethod
    def make_router(router_id):
        router = lsr.Router.__new__(lsr.Router)
        router.router_id = router_id
        router.neighbors = {}
        router.lock = threading.RLock()
        router.topology = {
            source: lsr.LSAPacket(source, 1, time.time(), list(edges))
            for source, edges in SIMPLE.items()
        }
        return router

    def test_router_bucket_wrapper_includes_multihop_destination(self):
        router = self.make_router("A")
        for method_name in ("new_algorithm", "bucket_dijkstra_algorithm", "dijkstra_algorithm"):
            with self.subTest(method=method_name):
                table = getattr(router, method_name)()
                self.assertEqual(set(table), {"B", "C", "D"})
                self.assertEqual(table["D"].path, ["A", "C", "D"])
                self.assertEqual(table["D"].next_hop, "C")
                self.assertAlmostEqual(table["D"].cost, 6.5, places=9)

    def test_failed_direct_neighbor_is_excluded(self):
        router = self.make_router("A")
        router.neighbors = {
            "B": lsr.NeighborInfo("B", 6.5, 5001, active=False),
            "C": lsr.NeighborInfo("C", 2.2, 5002, active=True),
        }
        for method_name in ("dijkstra_algorithm", "new_algorithm"):
            with self.subTest(method=method_name):
                table = getattr(router, method_name)()
                self.assertNotIn("B", table)
                self.assertIn("C", table)
                self.assertIn("D", table)


if __name__ == "__main__":
    unittest.main(verbosity=2)
