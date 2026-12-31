#!/usr/bin/env python3
"""Compare the two shortest-path implementations on generated graphs.

Run from the project root:
    python benchmarks/benchmark_algorithms.py
"""

from __future__ import annotations

import math
import platform
import random
import statistics
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from algorithms import bucket_dijkstra, heap_dijkstra  # noqa: E402


def make_graph(n: int, average_degree: int, seed: int, max_weight: int = 20):
    """Connected undirected graph: random tree + extra edges, integer weights."""
    rng = random.Random(seed)
    nodes = [f"N{i}" for i in range(n)]
    adjacency = {node: [] for node in nodes}
    used = set()

    def add_edge(index_u, index_v, weight):
        u, v = nodes[index_u], nodes[index_v]
        adjacency[u].append((v, float(weight)))
        adjacency[v].append((u, float(weight)))

    for i in range(1, n):
        parent = rng.randrange(i)
        used.add((min(i, parent), max(i, parent)))
        add_edge(i, parent, rng.randint(1, max_weight))

    target_edges = n * average_degree // 2
    while len(used) < target_edges:
        i, j = rng.sample(range(n), 2)
        pair = (min(i, j), max(i, j))
        if pair in used:
            continue
        used.add(pair)
        add_edge(i, j, rng.randint(1, max_weight))
    return adjacency


def time_sources(graph, sources, algorithm, repeats):
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        for source in sources:
            algorithm(graph, source)
        samples.append(time.perf_counter() - start)
    return statistics.median(samples)


def main():
    # (nodes, average degree, max edge weight)
    cases = [(200, 4, 20), (500, 4, 20), (1000, 4, 20), (1000, 8, 20)]
    rows = []
    print(f"Python {platform.python_version()} | {platform.platform()}")
    print(f"{'nodes':>5} {'degree':>6} {'sources':>7} {'heap(ms)':>10} {'bucket(ms)':>11} {'bucket/heap':>11}")
    for n, degree, max_weight in cases:
        graph = make_graph(n, degree, seed=20261231 + n + degree, max_weight=max_weight)
        sources = [f"N{i}" for i in range(0, n, max(1, n // 12))][:12]

        # Warm-up + correctness cross-check on every measured source.
        heap_first = heap_dijkstra(graph, sources[0])
        bucket_first = bucket_dijkstra(graph, sources[0])
        if set(heap_first) != set(bucket_first):
            raise AssertionError("reachable sets differ")
        for source in sources:
            heap_result = heap_dijkstra(graph, source)
            bucket_result = bucket_dijkstra(graph, source)
            if set(heap_result) != set(bucket_result):
                raise AssertionError("reachable sets differ")
            for destination in heap_result:
                if not math.isclose(heap_result[destination].cost, bucket_result[destination].cost,
                                    rel_tol=1e-9, abs_tol=1e-9):
                    raise AssertionError(f"distance mismatch for {source}->{destination}")

        heap_samples = []
        bucket_samples = []
        for _ in range(5):
            heap_samples.append(time_sources(graph, sources, heap_dijkstra, 1))
            bucket_samples.append(time_sources(graph, sources, bucket_dijkstra, 1))
        heap_ms = statistics.median(heap_samples) * 1000
        bucket_ms = statistics.median(bucket_samples) * 1000
        rows.append((n, degree, len(sources), heap_ms, bucket_ms, bucket_ms / heap_ms))
        print(f"{n:>5} {degree:>6} {len(sources):>7} {heap_ms:>10.2f} {bucket_ms:>11.2f} {bucket_ms / heap_ms:>10.2f}x")

    report = [
        "# 算法基准测试结果",
        "",
        f"- 运行环境：Python {platform.python_version()} / {platform.platform()}",
        "- 图类型：连通无向随机图，整数权重 1–20；每个规模使用 12 个源点。",
        "- 计时：每个算法重复 5 轮，取中位数；表中时间为每轮 12 个源点的总耗时。",
        "- 正确性：计时前逐源点比较两种算法的可达集合和最短距离，全部一致。",
        "",
        "| 节点数 | 平均度数 | 源点数 | heapq Dijkstra (ms) | 桶队列 Dijkstra (ms) | 桶队列 / heap |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        report.append("| {} | {} | {} | {:.2f} | {:.2f} | {:.2f}× |".format(*row))
    report.extend(
        [
            "",
            "## 结论",
            "",
            "在本次 Python 3.12 环境下，标准库 `heapq` 实现的 Dijkstra 明显快于纯 Python 的桶队列实现。",
            "桶队列版本的正确性已通过验证，但它不是一个经过性能验证的「加速版」，更不应写成"
            "「性能提升 40%」或「实现了 STOC 2025 论文算法」。修复它的价值在于：修正多跳路径 bug、"
            "用对拍证明两版结果一致、理解 Dial 桶队列依赖小整数权重的适用边界。",
            "",
        ]
    )
    output = Path(__file__).resolve().parent / "results.md"
    output.write_text("\n".join(report), encoding="utf-8")
    print(f"\n结果已写入: {output}")


if __name__ == "__main__":
    main()
