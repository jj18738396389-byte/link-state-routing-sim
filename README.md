# 链路状态路由协议仿真（修复版）

这是一个用 Python 实现的**链路状态路由协议仿真**课程项目：同时启动多个路由器进程，每个实例绑定一个本地 UDP 端口，通过 LSA 交换链路状态、维护拓扑并计算最短路径路由表。

本目录是原课程提交的**修复与重构版**，原始文件未改动。修复重点：原「新算法」有多跳路由 bug，原报告里的「STOC 2025 论文算法」「减少约 40% 冗余广播」等说法没有依据。现在代码、测试和说明保持一致。

## 功能

- 多路由实例：每个实例一个 UDP Socket，使用多线程处理消息接收、LSA 广播、心跳和路由计算。
- LSA 洪泛：序列号去重、过期序列过滤、TTL 限制，记录被过滤的重复 LSA 数量。
- 邻居故障检测：周期性心跳 + 超时判定，故障后更新拓扑并重算路由；启动阶段设置宽限期，避免因启动顺序不同产生误报。
- 两种最短路径实现：
  - `heap`（默认）：基于标准库 `heapq` 的 Dijkstra，O((V + E) log V)。
  - `bucket`：基于整数缩放和循环桶队列的 Dial 风格 Dijkstra，用于算法对比；不是 STOC 2025 论文算法，也不保证更快。
- 可重复的验证：单元测试、随机图对拍、端到端路由核验、节点下线测试和基准测试。

## 环境与运行

要求 Python 3.9+（在 Python 3.12 验证）。核心代码、测试与基准**只用标准库**，没有第三方依赖。

在项目根目录打开终端，一键跑完整六节点拓扑：

```bash
python scripts/run_topology.py --topology full --algorithm heap
python scripts/run_topology.py --topology full --algorithm bucket
```

默认使用 `--fast` 缩短计时（几秒钟完成演示），并自动核对每个路由器的最终路由表。使用标准计时可加 `--standard-timing --duration 35`。

其他入口：

```bash
python scripts/run_topology.py --topology simple --algorithm heap
python -m unittest discover -s tests -v
python scripts/verify_failure.py
python benchmarks/benchmark_algorithms.py
```

Linux 下也可使用 `./scripts/start_full.sh` 或 `./scripts/start_simple.sh`（本质是调用上方的 Python 启动器）。单独运行一个路由器实例：

```bash
python lsr.py A 5000 configs/configA.txt --algorithm heap
```

运行日志、结果 JSON 写在 `logs/` 下。`lsr.py` 的完整参数可用 `python lsr.py --help` 查看。

## 拓扑

**简单拓扑（4 节点）**

```
A ---6.5--- B
|           |
2.2        3.1
|           |
C ---4.3--- D
```

**完整拓扑（6 节点）**：A–B 6.5、A–F 2.2、B–C 1.1、C–D 3.4、D–E 2.9、D–F 0.7、E–F 5.5，无向边；端口依次 5000–5005。定义在 `scripts/generate_configs.py`。

以完整拓扑从 A 出发为例，两种算法的结果一致：到 D 的最短路径是 `A-F-D`（成本 2.9），到 C 是 `A-F-D-C`（6.3），到 E 是 `A-F-D-E`（5.8）。

## 修复了什么

| 原提交的问题 | 修复 |
|---|---|
| `new_algorithm()` 在松弛边时写成 `if v not in self.neighbors`，把**非直连节点全部跳过**；从 A 出发只能算出 B、C，漏掉 D；另用 `int(new_dist)` 截断小数成本 | 新增可独立测试的 `algorithms.py`；`bucket_dijkstra` 用整数缩放 + 循环桶队列，能正确计算多跳路径；`new_algorithm` 保留为兼容入口 |
| 把论文说成「清华大学的论文」，写成 O(m+n)，并声称「减少约40%冗余广播」「0.3–0.7ms」 | 删除这些表述。引用的 DOI 对应 STOC 2025 的 *Breaking the Sorting Barrier for Directed Single-Source Shortest Paths*，不是简单的桶结构，本项目没有实现该论文。只陈述可核验的实测结果 |
| 默认在两种算法之间每 30 秒交替 | 默认固定 `heap`，可用 `--algorithm bucket` 显式选择，结果可复现 |
| 启动顺序会让先进程把后启动的邻居误判为故障 | 增加启动宽限期；收到心跳后按正常超时判断 |
| 多进程共用同一日志文件，Windows 上关机时可能报 WSAECONNRESET | 每个进程写独立日志文件；忽略 UDP 对端退出导致的 `ConnectionResetError` |
| 只有报告截图，没有测试，没有可重复的验证 | 新增 11 个 unittest 用例（含 50 张随机图对拍）、端到端核验脚本、故障注入验证和基准脚本 |

## 验证结果

验证环境：Windows 11，Python 3.12.14。

- **单元测试**：`python -m unittest discover -s tests -v` → `Ran 11 tests ... OK`。随机图覆盖整数权重、一位小数权重、零权重、非连通图；每个源点与独立的 Floyd–Warshall 对拍，并核对路径合法性、路径权重和与最短距离一致。
- **端到端（full 拓扑，heap）**：6 个路由器、30 条可达路由全部与期望一致，丢包 0。
- **端到端（full 拓扑，bucket）**：6 个路由器、30 条可达路由全部与期望一致，丢包 0。
- **故障检测**：简单拓扑运行中在 2.5 秒时结束节点 D；A/B/C 检测到邻居失败，最终路由不再包含 D；B→C 改走 `B→A→C`（成本 8.7），核验通过。
- **冗余 LSA 过滤（真实运行统计，仅作例子）**：full + heap 的 6 秒快速运行中，共收到 2057 条 LSA，去重/TTL 规则过滤了 1172 条（57.0%）；full + bucket 为 1172/2058（56.9%）。**这是本次运行的日志统计，会随拓扑、运行时长、调度变化，不是固定的性能提升率**，简历不要写成「减少 40%」。

基准测试（同一台机器，Python 3.12；随机连通图，整数权重 1–20，每个规模 12 个源点，取 5 轮中位数）：

| 节点数 | 平均度数 | heap Dijkstra | 桶队列 Dijkstra | 桶队列 / heap |
|---:|---:|---:|---:|---:|
| 200 | 4 | 4.64 ms | 11.13 ms | 2.40× |
| 500 | 4 | 12.51 ms | 30.68 ms | 2.45× |
| 1000 | 4 | 30.23 ms | 67.14 ms | 2.22× |
| 1000 | 8 | 45.66 ms | 120.33 ms | 2.64× |

**结论：在这个 Python 环境下，标准库 heapq 实现明显更快。** 桶队列版本证明的是算法正确性和工程修复能力，不是性能改进。完整结果见 [benchmarks/results.md](benchmarks/results.md)。

更详细的 bug 分析、修复思路和面试讲法见 [docs/修复与验证报告.md](docs/修复与验证报告.md)。

## 可以作为简历/面试素材的准确表述

- 「基于 Python + UDP Socket 实现多路由节点链路状态仿真，完成 LSA 洪泛、序列号去重/TTL、心跳故障检测和 Dijkstra 路由表计算。」
- 「修复原桶队列最短路径实现在多跳节点和浮点权重上的 bug；用整数缩放 + 循环桶队列实现 Dial 风格 Dijkstra，并与 heapq 版本在随机图上对拍，覆盖 50 张随机图和 11 个单元测试。」
- 「用端到端脚本验证 6 节点、30 条路由；通过强制下线节点验证邻居故障检测与路由收敛。」

**不要写**：实现了 STOC 2025 论文算法、O(m+n) 最短路径、比 Dijkstra 快、固定减少 40% 冗余广播。这些都是原报告里没有代码/实测支撑的旧说法。

## 目录结构

```
lsr.py                        路由器主程序（UDP、线程、日志、结果输出）
algorithms.py                 heapq Dijkstra + 修复后的桶队列 Dijkstra
configs/                      完整拓扑配置
test_topologies/simple/       简单拓扑配置
scripts/generate_configs.py   拓扑配置生成
scripts/run_topology.py       跨平台一键启动与自动核验
scripts/verify_failure.py     节点下线/故障检测验证
scripts/start_full.sh          Linux 启动包装脚本
scripts/start_simple.sh       Linux 启动包装脚本
tests/test_algorithms.py      单元测试与随机图对拍
benchmarks/benchmark_algorithms.py
benchmarks/results.md         实测基准结果
docs/修复与验证报告.md          bug 分析、验证记录、面试口径
logs/                         运行时生成（日志、JSON 结果）
```

## 已知边界

- 这是课程项目/教学仿真，不是生产级路由软件；只监听 `127.0.0.1`。
- 没有认证、加密、路由策略或真实网络故障模型；没有做重启后的序列号代际恢复。
- 桶队列要求非负权重且能缩放到整数（最多 6 位小数），理论复杂度依赖最大边权，不适用于任意精度的实数权重；这类输入应使用默认 `heap`。
- 端到端测试依赖本地端口 5000–5005 空闲；若被占用，先释放端口或修改 `scripts/generate_configs.py` 中的端口并重新生成配置。
