#!/usr/bin/env python3
"""一键启动整个路由拓扑，并对最终路由表做自动核验。

示例（在项目根目录运行）：
    python scripts/run_topology.py --topology full --algorithm heap
    python scripts/run_topology.py --topology full --algorithm bucket
    python scripts/run_topology.py --topology simple --algorithm heap

默认使用 --fast 缩短计时，仅用于演示/验证；加 --standard-timing 使用
lsr.py 的默认计时（LSA 1s、路由计算 30s）。
"""

from __future__ import annotations

import argparse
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
from generate_configs import simple_topology, topology as full_topology  # noqa: E402


def adjacency_from_topology(topology):
    return {
        router: [(neighbor, float(cost)) for neighbor, cost in info["neighbors"]]
        for router, info in topology.items()
    }


def write_configs(topology, config_dir: Path) -> None:
    config_dir.mkdir(parents=True, exist_ok=True)
    for router, info in topology.items():
        lines = [str(len(info["neighbors"]))]
        for neighbor, cost in info["neighbors"]:
            lines.append(f"{neighbor} {cost:.1f} {topology[neighbor]['port']}")
        (config_dir / f"config{router}.txt").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )


def stop_processes(processes):
    for process in processes.values():
        if process.poll() is None:
            process.terminate()
    deadline = time.monotonic() + 4
    for process in processes.values():
        if process.poll() is None:
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()


def verify(topology, results):
    adjacency = adjacency_from_topology(topology)
    errors = []
    checks = 0
    for router in sorted(topology):
        expected = heap_dijkstra(adjacency, router)
        payload = results.get(router)
        if payload is None:
            errors.append(f"{router}: 未找到结果 JSON")
            continue
        actual = payload.get("routing_table", {})
        expected_destinations = {dest for dest in expected if dest != router}
        if set(actual) != expected_destinations:
            errors.append(
                f"{router}: 路由目标不一致，缺少 {sorted(expected_destinations - set(actual))}，"
                f"多出 {sorted(set(actual) - expected_destinations)}"
            )
        for dest in sorted(expected_destinations & set(actual)):
            checks += 1
            got = actual[dest]
            exp = expected[dest]
            if not math.isclose(got["cost"], exp.cost, rel_tol=1e-9, abs_tol=1e-9):
                errors.append(f"{router}->{dest}: 成本 {got['cost']} != {exp.cost}")
                continue
            path = got["path"]
            if not path or path[0] != router or path[-1] != dest:
                errors.append(f"{router}->{dest}: 路径端点错误 {path}")
                continue
            try:
                actual_cost = path_cost(adjacency, path)
            except ValueError as exc:
                errors.append(f"{router}->{dest}: 非法路径 {path} ({exc})")
                continue
            if not math.isclose(actual_cost, got["cost"], rel_tol=1e-9, abs_tol=1e-9):
                errors.append(f"{router}->{dest}: 路径 {path} 的权重和 {actual_cost} != {got['cost']}")
            if got["next_hop"] != path[1]:
                errors.append(f"{router}->{dest}: 下一跳 {got['next_hop']} != 路径第二节点 {path[1]}")
    return checks, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--topology", choices=("simple", "full"), default="full")
    parser.add_argument("--algorithm", choices=("heap", "bucket"), default="heap")
    parser.add_argument("--duration", type=float, default=None,
                        help="运行秒数；默认快速模式 6 秒，标准计时 35 秒")
    parser.add_argument("--standard-timing", action="store_true",
                        help="不传 --fast，使用 1s/30s 的默认计时")
    parser.add_argument("--no-check", action="store_true", help="只运行，不做路由正确性核验")
    args = parser.parse_args()

    topology = full_topology if args.topology == "full" else simple_topology
    fast = not args.standard_timing
    duration = args.duration if args.duration is not None else (35.0 if args.standard_timing else 6.0)

    run_dir = ROOT / "logs" / f"demo_{args.topology}_{args.algorithm}"
    config_dir = run_dir / "configs"
    run_dir.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.result.json", "*.stdout.log", "*.stderr.log", "*.router.log"):
        for old in run_dir.glob(pattern):
            old.unlink()
    write_configs(topology, config_dir)

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    processes = {}
    handles = []
    results = {}
    started = time.monotonic()
    try:
        for router in sorted(topology):
            result_path = run_dir / f"{router}.result.json"
            stdout = open(run_dir / f"{router}.stdout.log", "w", encoding="utf-8")
            stderr = open(run_dir / f"{router}.stderr.log", "w", encoding="utf-8")
            handles.extend([stdout, stderr])
            command = [
                sys.executable,
                "-X",
                "utf8",
                str(ROOT / "lsr.py"),
                router,
                str(topology[router]["port"]),
                str(config_dir / f"config{router}.txt"),
                "--algorithm",
                args.algorithm,
                "--duration",
                str(duration),
                "--log-file",
                str(run_dir / f"{router}.router.log"),
                "--result-json",
                str(result_path),
            ]
            if fast:
                command.append("--fast")
            processes[router] = subprocess.Popen(
                command,
                cwd=str(ROOT),
                env=env,
                stdout=stdout,
                stderr=stderr,
                creationflags=creationflags,
            )

        deadline = time.monotonic() + duration + 20
        while any(process.poll() is None for process in processes.values()):
            if time.monotonic() > deadline:
                print("错误：等待路由器退出超时，强制结束。", file=sys.stderr)
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        print("\n收到中断信号，正在停止子进程...", file=sys.stderr)
    finally:
        stop_processes(processes)
        for handle in handles:
            handle.close()

    for router in sorted(topology):
        path = run_dir / f"{router}.result.json"
        if path.exists():
            results[router] = json.loads(path.read_text(encoding="utf-8"))

    elapsed = time.monotonic() - started
    print(f"\n拓扑: {args.topology}    算法: {args.algorithm}    运行: {elapsed:.1f}s")
    if len(results) != len(topology):
        print(f"错误：只有 {len(results)}/{len(topology)} 个路由器写出结果。", file=sys.stderr)
        for router in sorted(set(topology) - set(results)):
            err_path = run_dir / f"{router}.stderr.log"
            if err_path.exists():
                print(f"--- {router} stderr ---\n{err_path.read_text(encoding='utf-8')[-2000:]}", file=sys.stderr)
        return 1

    for router in sorted(results):
        payload = results[router]
        entries = "；".join(
            f"{dest} {item['cost']:.1f} via {'->'.join(item['path'])}"
            for dest, item in sorted(payload["routing_table"].items())
        )
        print(f"[{router}] {payload['algorithm']}: {entries}")

    total_stats = {}
    for payload in results.values():
        for key, value in payload["stats"].items():
            total_stats[key] = total_stats.get(key, 0) + value
    received = total_stats.get("lsa_received", 0)
    filtered = total_stats.get("lsa_duplicates_filtered", 0) + total_stats.get("lsa_stale_filtered", 0)
    ratio = (100.0 * filtered / received) if received else 0.0
    print("\n汇总统计:", json.dumps(total_stats, ensure_ascii=False))
    print(f"被去重/TTL规则过滤的冗余 LSA: {filtered}/{received}（占收到的 {ratio:.1f}%）")
    print(f"详细输出: {run_dir}")

    if args.no_check:
        return 0
    checks, errors = verify(topology, results)
    if errors:
        print("\n核验失败：")
        for error in errors:
            print(" -", error)
        return 1
    print(f"\n核验通过：{len(results)} 个路由器的 {checks} 条可达路由，成本与路径均与 heapq Dijkstra 期望一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
