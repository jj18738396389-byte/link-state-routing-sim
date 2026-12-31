#!/usr/bin/env python3
"""故障检测验证：在简单拓扑中强制结束节点 D，检查其余节点能否收敛。

运行：python scripts/verify_failure.py
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))

from algorithms import heap_dijkstra, path_cost  # noqa: E402
from generate_configs import simple_topology  # noqa: E402
from run_topology import adjacency_from_topology, stop_processes, write_configs  # noqa: E402


def main():
    run_dir = ROOT / "logs" / "failure_test_simple"
    config_dir = run_dir / "configs"
    run_dir.mkdir(parents=True, exist_ok=True)
    write_configs(simple_topology, config_dir)
    for old in list(run_dir.glob("*.result.json")) + list(run_dir.glob("*.log")):
        old.unlink()

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    processes = {}
    handles = []
    try:
        for router in sorted(simple_topology):
            stdout = open(run_dir / f"{router}.stdout.log", "w", encoding="utf-8")
            stderr = open(run_dir / f"{router}.stderr.log", "w", encoding="utf-8")
            handles.extend([stdout, stderr])
            command = [
                sys.executable, "-X", "utf8", str(ROOT / "lsr.py"), router,
                str(simple_topology[router]["port"]),
                str(config_dir / f"config{router}.txt"),
                "--algorithm", "heap", "--fast", "--duration", "8",
                "--log-file", str(run_dir / f"{router}.router.log"),
                "--result-json", str(run_dir / f"{router}.result.json"),
            ]
            processes[router] = subprocess.Popen(
                command, cwd=str(ROOT), env=env, stdout=stdout, stderr=stderr,
                creationflags=creationflags,
            )

        time.sleep(2.5)
        if processes["D"].poll() is not None:
            raise RuntimeError("节点 D 在故障注入前已退出")
        print("在 2.5 秒时结束节点 D（其余节点继续运行）...")
        processes["D"].terminate()
        processes["D"].wait(timeout=5)

        deadline = time.monotonic() + 25
        while any(process.poll() is None for process in processes.values()):
            if time.monotonic() > deadline:
                raise RuntimeError("等待其他节点退出超时")
            time.sleep(0.1)
    finally:
        stop_processes(processes)
        for handle in handles:
            handle.close()

    adjacency = adjacency_from_topology(simple_topology)
    remaining = [name for name in simple_topology if name != "D"]
    alive_adjacency = {
        node: [(neighbor, cost) for neighbor, cost in adjacency[node] if neighbor in remaining]
        for node in remaining
    }
    errors = []
    for router in sorted(remaining):
        path = run_dir / f"{router}.result.json"
        if not path.exists():
            errors.append(f"{router}: 没有结果 JSON")
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        actual = payload["routing_table"]
        expected = heap_dijkstra(alive_adjacency, router)
        if "D" in actual:
            errors.append(f"{router}: 仍包含故障节点 D 的路由")
        expected_destinations = set(expected) - {router}
        if set(actual) != expected_destinations:
            errors.append(f"{router}: 目标集合 {sorted(actual)} != {sorted(expected_destinations)}")
        for dest in sorted(set(actual) & expected_destinations):
            item = actual[dest]
            if not math.isclose(item["cost"], expected[dest].cost, rel_tol=1e-9, abs_tol=1e-9):
                errors.append(f"{router}->{dest}: 成本 {item['cost']} != {expected[dest].cost}")
            elif not math.isclose(path_cost(alive_adjacency, item["path"]), item["cost"], rel_tol=1e-9, abs_tol=1e-9):
                errors.append(f"{router}->{dest}: 路径成本不匹配")
        print(f"[{router}] {actual}")

    if errors:
        print("故障检测核验失败：")
        for error in errors:
            print(" -", error)
        return 1
    print("故障检测核验通过：节点 D 下线后，A/B/C 的最终路由中不再出现 D，且按剩余图重新计算正确。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
