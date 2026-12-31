#!/usr/bin/env python3

import socket
import threading
import time
import json
import sys
import os
from typing import Dict, List, Tuple, Optional, Set
import signal
import logging
from dataclasses import dataclass
from enum import Enum
import argparse
from pathlib import Path

from algorithms import bucket_dijkstra, heap_dijkstra, ShortestPath


logger = logging.getLogger("lsr")
logger.addHandler(logging.NullHandler())
logger.propagate = False

# 全局常量
UPDATE_INTERVAL = 1.0           # LSA广播间隔（秒）
ROUTE_UPDATE_INTERVAL = 30.0    # 路由表计算间隔（秒）
HEARTBEAT_INTERVAL = 0.3        # 心跳间隔（秒）
HEARTBEAT_TIMEOUT = 1.0         # 心跳超时时间（秒）
STARTUP_GRACE = 8.0             # 邻居启动宽限期（秒），避免先启动的路由器误判尚未启动的邻居
MAX_SEQ_NUM = 2**32 - 1         # 最大序列号

class MessageType(Enum):
    """消息类型枚举"""
    LSA = "LSA"                 # 链路状态通告
    HEARTBEAT = "HEARTBEAT"     # 心跳消息
    ROUTE_QUERY = "ROUTE_QUERY" # 路由查询

@dataclass
class NeighborInfo:
    """邻居信息类"""
    id: str
    cost: float
    port: int
    last_heartbeat: float = 0.0
    active: bool = True
    ip: str = "127.0.0.1"  # 本地回环地址

@dataclass
class LSAPacket:
    """LSA数据包类"""
    source: str
    sequence: int
    timestamp: float
    neighbors: List[Tuple[str, float]]
    ttl: int = 10  # 生存时间，限制洪泛
    
    def to_dict(self):
        return {
            "type": MessageType.LSA.value,
            "source": self.source,
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "neighbors": self.neighbors,
            "ttl": self.ttl
        }
    
    @classmethod
    def from_dict(cls, data: dict):
        return cls(
            source=data["source"],
            sequence=data["sequence"],
            timestamp=data["timestamp"],
            neighbors=[tuple(n) for n in data["neighbors"]],
            ttl=data.get("ttl", 10)
        )

@dataclass
class RouteEntry:
    """路由表条目"""
    destination: str
    next_hop: str
    path: List[str]
    cost: float
    timestamp: float

class Router:
    """路由器类"""
    
    def __init__(self, router_id: str, port: int, config_file: str,
                 algorithm: str = "heap", result_json: str = None):
        # 基本信息
        self.router_id = router_id
        self.port = port
        self.config_file = config_file
        if algorithm not in ("heap", "bucket"):
            raise ValueError("algorithm must be 'heap' or 'bucket'")
        self.algorithm = algorithm
        self.result_json = result_json
        
        # 运行状态
        self.running = False
        self._stopped = False
        self.sequence_num = 0
        
        # 网络数据结构
        self.neighbors: Dict[str, NeighborInfo] = {}
        self.topology: Dict[str, LSAPacket] = {}
        self.routing_table: Dict[str, RouteEntry] = {}
        self.last_algorithm_name = None
        
        # 防止重复处理和洪泛控制
        self.seen_lsas: Set[Tuple[str, int]] = set()  # (source, seq)
        self.lsa_history: Dict[str, int] = {}  # source -> latest seq
        
        # UDP socket
        self.sock = None
        
        # 线程控制
        self.threads = []
        self.lock = threading.RLock()
        
        # 定时器
        self.last_lsa_sent = 0.0
        self.last_route_update = 0.0
        self.last_heartbeat_sent = 0.0
        
        # 统计信息
        self.stats = {
            "lsa_sent": 0,
            "lsa_received": 0,
            "lsa_duplicates_filtered": 0,
            "lsa_stale_filtered": 0,
            "heartbeats_sent": 0,
            "heartbeats_received": 0,
            "packets_dropped": 0
        }
        
        # 加载配置
        self.load_config()
        
        # 初始化LSA
        self.initialize_topology()
        
        # 设置信号处理
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)
    
    def load_config(self):
        """加载配置文件"""
        try:
            with open(self.config_file, 'r') as f:
                lines = [line.strip() for line in f.readlines() if line.strip()]
                
                if not lines:
                    raise ValueError("配置文件为空")
                
                num_neighbors = int(lines[0])
                
                if len(lines) - 1 != num_neighbors:
                    raise ValueError(f"配置错误：期望{num_neighbors}个邻居，找到{len(lines)-1}个")
                
                for i in range(1, num_neighbors + 1):
                    parts = lines[i].split()
                    if len(parts) != 3:
                        raise ValueError(f"行{i}格式错误：{lines[i]}")
                    
                    n_id, cost, n_port = parts
                    
                    # 验证数据
                    if len(n_id) != 1 or not n_id.isupper():
                        raise ValueError(f"路由器ID必须是单个大写字母：{n_id}")
                    
                    cost = float(cost)
                    n_port = int(n_port)
                    
                    # 添加到邻居列表
                    self.neighbors[n_id] = NeighborInfo(
                        id=n_id,
                        cost=cost,
                        port=n_port,
                        # 启动时给尚未开始运行的邻居一段宽限期，收到心跳后
                        # 会刷新为实际时间，避免启动顺序造成的误报故障。
                        last_heartbeat=time.time() + STARTUP_GRACE
                    )
            
            logger.info(f"加载配置文件成功：{len(self.neighbors)}个邻居")
            
        except Exception as e:
            logger.error(f"加载配置文件失败：{e}")
            sys.exit(1)
    
    def initialize_topology(self):
        """初始化拓扑信息"""
        # 添加自己的LSA
        initial_neighbors = [(n_id, info.cost) for n_id, info in self.neighbors.items()]
        self.topology[self.router_id] = LSAPacket(
            source=self.router_id,
            sequence=0,
            timestamp=time.time(),
            neighbors=initial_neighbors
        )
        self.lsa_history[self.router_id] = 0
    
    def setup_socket(self):
        """设置UDP socket"""
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.sock.bind(('127.0.0.1', self.port))
            self.sock.settimeout(0.5)  # 设置超时，便于检查运行状态
            logger.info(f"Socket绑定成功：127.0.0.1:{self.port}")
        except Exception as e:
            logger.error(f"Socket绑定失败：{e}")
            sys.exit(1)
    
    def send_message(self, message: dict, dest_port: int):
        """发送消息到指定端口"""
        try:
            data = json.dumps(message).encode('utf-8')
            self.sock.sendto(data, ('127.0.0.1', dest_port))
            
            # 更新统计
            msg_type = message.get('type', '')
            if msg_type == MessageType.LSA.value:
                self.stats["lsa_sent"] += 1
            elif msg_type == MessageType.HEARTBEAT.value:
                self.stats["heartbeats_sent"] += 1
                
        except Exception as e:
            logger.warning(f"发送消息失败到端口{dest_port}：{e}")
            self.stats["packets_dropped"] += 1
    
    def broadcast_lsa(self):
        """广播LSA给所有邻居"""
        current_time = time.time()
        
        # 检查是否需要发送LSA
        if current_time - self.last_lsa_sent < UPDATE_INTERVAL:
            return
        
        # 创建新的LSA
        self.sequence_num = (self.sequence_num + 1) % MAX_SEQ_NUM
        neighbors = [(n_id, info.cost) for n_id, info in self.neighbors.items() if info.active]
        
        lsa = LSAPacket(
            source=self.router_id,
            sequence=self.sequence_num,
            timestamp=current_time,
            neighbors=neighbors
        )
        
        # 更新本地拓扑
        with self.lock:
            self.topology[self.router_id] = lsa
            self.lsa_history[self.router_id] = self.sequence_num
        
        # 广播给所有活跃邻居
        lsa_dict = lsa.to_dict()
        for neighbor in self.neighbors.values():
            if neighbor.active:
                self.send_message(lsa_dict, neighbor.port)
        
        self.last_lsa_sent = current_time
        logger.debug(f"广播LSA #{self.sequence_num}，邻居：{neighbors}")
    
    def send_heartbeats(self):
        """发送心跳消息"""
        current_time = time.time()
        
        if current_time - self.last_heartbeat_sent < HEARTBEAT_INTERVAL:
            return
        
        heartbeat = {
            "type": MessageType.HEARTBEAT.value,
            "source": self.router_id,
            "timestamp": current_time
        }
        
        for neighbor in self.neighbors.values():
            if neighbor.active:
                self.send_message(heartbeat, neighbor.port)
        
        self.last_heartbeat_sent = current_time
    
    def receive_messages(self):
        """接收消息的主循环"""
        while self.running:
            try:
                data, addr = self.sock.recvfrom(4096)
                message = json.loads(data.decode('utf-8'))
                self.process_message(message)
                
            except socket.timeout:
                continue
            except ConnectionResetError:
                # Windows 的 UDP 套接字在向已关闭端口发送过数据后，可能把对端
                # 返回的 ICMP 端口不可达报成 WSAECONNRESET（10054）。
                # 节点下线/退出时这是预期现象，不应刷 ERROR 日志。
                continue
            except json.JSONDecodeError as e:
                logger.warning(f"JSON解析错误：{e}")
                self.stats["packets_dropped"] += 1
            except Exception as e:
                if self.running:
                    logger.error(f"接收消息错误：{e}")
    
    def process_message(self, message: dict):
        """处理接收到的消息"""
        msg_type = message.get('type')
        
        if msg_type == MessageType.LSA.value:
            self.process_lsa(message)
        elif msg_type == MessageType.HEARTBEAT.value:
            self.process_heartbeat(message)
        else:
            logger.warning(f"未知消息类型：{msg_type}")
    
    def process_lsa(self, lsa_dict: dict):
        """处理LSA消息"""
        try:
            lsa = LSAPacket.from_dict(lsa_dict)
            source = lsa.source
            seq = lsa.sequence
            lsa_key = (source, seq)

            with self.lock:
                # lsa_received 是所有到达的 LSA 数（含重复副本）；
                # 后两项记录被去重/TTL外的序列号规则过滤掉的数量，
                # 用于观察冗余广播被抑制的情况。
                self.stats["lsa_received"] += 1

                # 已处理过的同一 (source, seq) 不再转发
                if lsa_key in self.seen_lsas:
                    self.stats["lsa_duplicates_filtered"] += 1
                    return

                # 检查序列号是否更新
                if source in self.lsa_history and seq <= self.lsa_history[source]:
                    self.stats["lsa_stale_filtered"] += 1
                    return

                # 标记为已处理
                self.seen_lsas.add(lsa_key)
                self.lsa_history[source] = seq

                # 更新拓扑
                self.topology[source] = lsa

                logger.debug(f"收到来自{source}的LSA，序列号：{seq}")

            # 洪泛给其他邻居（TTL减1）。发送时不持有锁。
            if lsa.ttl > 0:
                lsa.ttl -= 1
                self.flood_lsa(lsa)

        except Exception as e:
            logger.error(f"处理LSA错误：{e}")
    
    def flood_lsa(self, lsa: LSAPacket):
        """洪泛LSA给其他邻居"""
        lsa_dict = lsa.to_dict()
        
        for neighbor in self.neighbors.values():
            if neighbor.active and neighbor.id != lsa.source:
                self.send_message(lsa_dict, neighbor.port)
    
    def process_heartbeat(self, heartbeat: dict):
        """处理心跳消息"""
        try:
            source = heartbeat["source"]
            timestamp = heartbeat["timestamp"]
            
            # 更新统计
            self.stats["heartbeats_received"] += 1
            
            # 更新邻居的最后心跳时间
            if source in self.neighbors:
                with self.lock:
                    self.neighbors[source].last_heartbeat = timestamp
                    
                    # 如果之前不活跃，现在标记为活跃
                    if not self.neighbors[source].active:
                        self.neighbors[source].active = True
                        logger.info(f"邻居{source}重新活跃")
                        
        except Exception as e:
            logger.error(f"处理心跳错误：{e}")
    
    def detect_failed_neighbors(self):
        """检测失败的邻居"""
        current_time = time.time()
        failed_neighbors = []
        
        with self.lock:
            for n_id, neighbor in self.neighbors.items():
                if current_time - neighbor.last_heartbeat > HEARTBEAT_TIMEOUT:
                    if neighbor.active:
                        neighbor.active = False
                        failed_neighbors.append(n_id)
                        logger.warning(f"检测到邻居{n_id}失败")
        
        # 如果有邻居失败，立即发送LSA更新
        if failed_neighbors:
            self.broadcast_lsa()
    
    def _active_adjacency(self) -> Dict[str, List[Tuple[str, float]]]:
        """复制当前拓扑快照，并排除已被判定为故障的直连邻居。"""
        adjacency: Dict[str, List[Tuple[str, float]]] = {}
        for node, lsa in self.topology.items():
            edges: List[Tuple[str, float]] = []
            for neighbor, cost in lsa.neighbors:
                if neighbor not in self.topology:
                    continue
                info = self.neighbors.get(neighbor)
                if info is not None and not info.active:
                    continue
                edges.append((neighbor, float(cost)))
            adjacency[node] = edges
        return adjacency

    def _routes_from_paths(self, paths: Dict[str, 'ShortestPath']) -> Dict[str, RouteEntry]:
        routing_table: Dict[str, RouteEntry] = {}
        for destination, result in paths.items():
            if destination == self.router_id:
                continue
            path = list(result.path)
            if len(path) < 2 or path[0] != self.router_id:
                continue
            routing_table[destination] = RouteEntry(
                destination=destination,
                next_hop=path[1],
                path=path,
                cost=result.cost,
                timestamp=time.time(),
            )
        return routing_table

    def dijkstra_algorithm(self) -> Dict[str, RouteEntry]:
        """基于 heapq 的标准 Dijkstra 路由计算。"""
        if len(self.topology) < 2:
            return {}
        with self.lock:
            adjacency = self._active_adjacency()
        return self._routes_from_paths(heap_dijkstra(adjacency, self.router_id))

    def new_algorithm(self) -> Dict[str, RouteEntry]:
        """旧方法名兼容入口：调用修复后的桶队列 Dijkstra（Dial）。"""
        return self.bucket_dijkstra_algorithm()

    def bucket_dijkstra_algorithm(self) -> Dict[str, RouteEntry]:
        """使用整数缩放 + 循环桶队列计算路由表（非 STOC 论文算法）。"""
        if len(self.topology) < 2:
            return {}
        with self.lock:
            adjacency = self._active_adjacency()
        return self._routes_from_paths(bucket_dijkstra(adjacency, self.router_id))

    def calculate_routes(self, use_new_algorithm=None):
        """按当前选择的算法计算路由表。

        ``use_new_algorithm`` 是旧接口的兼容参数：True 选择桶队列 Dijkstra，
        False 选择 heapq Dijkstra，None 使用实例创建时的 ``algorithm``。
        默认不再在不同算法间交替，保证运行结果可复现。
        """
        current_time = time.time()
        if current_time - self.last_route_update < ROUTE_UPDATE_INTERVAL:
            return

        if use_new_algorithm is None:
            algorithm = self.algorithm
        else:
            algorithm = "bucket" if use_new_algorithm else "heap"

        if algorithm == "bucket":
            routing_table = self.bucket_dijkstra_algorithm()
            algorithm_name = "Dial 桶队列 Dijkstra"
        else:
            routing_table = self.dijkstra_algorithm()
            algorithm_name = "heapq Dijkstra"

        with self.lock:
            self.routing_table = routing_table
            self.last_route_update = current_time
            self.last_algorithm_name = algorithm_name

        self.print_routing_table(algorithm_name)
        logger.info(f"路由表计算完成，使用 {algorithm_name}，可达目标数 {len(routing_table)}")

    def print_routing_table(self, algorithm_name=None):
        """打印当前路由表与统计信息。"""
        if algorithm_name is None:
            algorithm_name = self.last_algorithm_name or ("Dial 桶队列 Dijkstra" if self.algorithm == "bucket" else "heapq Dijkstra")
        print(f"\n{'=' * 60}")
        print(f"I am Router {self.router_id}")
        print(f"时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
        print(f"算法: {algorithm_name}")
        print(f"拓扑节点数: {len(self.topology)}")
        print(f"{'=' * 60}")

        if not self.routing_table:
            print("路由表为空")
        else:
            print(f"{'目标':<5} {'成本':<8} {'路径':<30} {'下一跳':<5}")
            print(f"{'-' * 5} {'-' * 8} {'-' * 30} {'-' * 5}")
            for dest, entry in sorted(self.routing_table.items(), key=lambda item: item[0]):
                print(f"{dest:<5} {entry.cost:<8.2f} {'->'.join(entry.path):<30} {entry.next_hop:<5}")

        print(f"{'=' * 60}\n")
        print("统计信息:")
        print(f"  发送LSA: {self.stats['lsa_sent']}")
        print(f"  接收LSA: {self.stats['lsa_received']}")
        print(f"  过滤重复LSA: {self.stats.get('lsa_duplicates_filtered', 0)}")
        print(f"  过滤过期LSA: {self.stats.get('lsa_stale_filtered', 0)}")
        print(f"  发送心跳: {self.stats['heartbeats_sent']}")
        print(f"  接收心跳: {self.stats['heartbeats_received']}")
        print(f"  丢包数: {self.stats['packets_dropped']}")
        print(f"{'=' * 60}\n")

    def _write_result_json(self):
        """可选地写出机器可读的运行结果，供自动化核验脚本使用。"""
        if not self.result_json:
            return
        payload = {
            "router": self.router_id,
            "algorithm": self.last_algorithm_name or self.algorithm,
            "topology_nodes": sorted(self.topology.keys()),
            "routing_table": {
                dest: {
                    "cost": entry.cost,
                    "path": entry.path,
                    "next_hop": entry.next_hop,
                }
                for dest, entry in sorted(self.routing_table.items())
            },
            "stats": dict(self.stats),
        }
        output = Path(self.result_json)
        output.parent.mkdir(parents=True, exist_ok=True)
        temp = output.with_name(output.name + ".tmp")
        temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(output)

    def start(self):
        """启动路由器（阻塞，直到 stop() 或收到退出信号）。"""
        logger.info(f"启动路由器 {self.router_id}...")
        self.setup_socket()
        self.running = True
        self._stopped = False
        self.threads = []

        receiver_thread = threading.Thread(target=self.receive_messages, name="Receiver", daemon=True)
        receiver_thread.start()
        self.threads.append(receiver_thread)

        def lsa_thread_func():
            while self.running:
                self.broadcast_lsa()
                time.sleep(0.1)

        lsa_thread = threading.Thread(target=lsa_thread_func, name="LSA-Broadcast", daemon=True)
        lsa_thread.start()
        self.threads.append(lsa_thread)

        def heartbeat_thread_func():
            while self.running:
                self.send_heartbeats()
                self.detect_failed_neighbors()
                time.sleep(0.1)

        heartbeat_thread = threading.Thread(target=heartbeat_thread_func, name="Heartbeat", daemon=True)
        heartbeat_thread.start()
        self.threads.append(heartbeat_thread)

        def routing_thread_func():
            # calculate_routes 内部按 ROUTE_UPDATE_INTERVAL 限流；
            # 高频轮询只是为了在退出时响应更快。
            while self.running:
                time.sleep(min(1.0, max(0.05, ROUTE_UPDATE_INTERVAL / 4)))
                self.calculate_routes()

        routing_thread = threading.Thread(target=routing_thread_func, name="Routing", daemon=True)
        routing_thread.start()
        self.threads.append(routing_thread)

        logger.info(f"路由器 {self.router_id} 启动完成")
        for thread in self.threads:
            thread.join()

    def stop(self):
        """停止路由器并输出最终路由表与统计（可重复调用）。"""
        if getattr(self, "_stopped", False):
            return
        self._stopped = True
        logger.info(f"停止路由器 {self.router_id}...")
        self.running = False
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.print_routing_table()
        self._write_result_json()
        logger.info(f"路由器 {self.router_id} 已停止")

    def signal_handler(self, signum, frame):
        logger.info(f"接收到信号 {signum}，正在停止...")
        self.stop()
        sys.exit(0)


def configure_logging(router_id: str, log_file: str = None):
    """配置日志；每个进程写自己的日志文件，避免多进程写同一文件冲突。"""
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = logging.Formatter(
        f"%(asctime)s - %(levelname)s - Router{router_id} - %(message)s"
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)
    if log_file:
        path = Path(log_file)
        if path.parent != Path(""):
            path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)


def _set_fast_timing():
    """缩短计时参数，供自动化验证/快速演示使用。"""
    global UPDATE_INTERVAL, ROUTE_UPDATE_INTERVAL, HEARTBEAT_INTERVAL, HEARTBEAT_TIMEOUT, STARTUP_GRACE
    UPDATE_INTERVAL = 0.2
    ROUTE_UPDATE_INTERVAL = 1.2
    HEARTBEAT_INTERVAL = 0.1
    HEARTBEAT_TIMEOUT = 0.6
    STARTUP_GRACE = 2.0


def build_parser():
    parser = argparse.ArgumentParser(description="链路状态路由协议仿真（单路由器实例）")
    parser.add_argument("router_id", help="单个大写字母，例如 A")
    parser.add_argument("port", type=int, help="本实例监听的 UDP 端口")
    parser.add_argument("config_file", help="邻居配置文件路径")
    parser.add_argument("--algorithm", choices=("heap", "bucket"), default="heap",
                        help="最短路径算法：heap=heapq Dijkstra（默认），bucket=Dial 桶队列 Dijkstra")
    parser.add_argument("--log-file", default=None, help="本实例的日志文件路径")
    parser.add_argument("--result-json", default=None, help="停止时写出路由表 JSON 的路径")
    parser.add_argument("--duration", type=float, default=None, help="运行指定秒数后自动停止（用于演示/验证）")
    parser.add_argument("--fast", action="store_true", help="使用缩短的计时参数（自动化验证/快速演示）")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if len(args.router_id) != 1 or not args.router_id.isupper():
        parser.error("路由器ID必须是单个大写字母")
    if args.port < 1024 or args.port > 65535:
        parser.error("端口号必须在1024-65535之间")
    if not os.path.exists(args.config_file):
        parser.error(f"配置文件不存在：{args.config_file}")
    if args.duration is not None and args.duration <= 0:
        parser.error("--duration 必须大于 0")

    if args.fast:
        _set_fast_timing()
    configure_logging(args.router_id, args.log_file)

    router = Router(args.router_id, args.port, args.config_file,
                    algorithm=args.algorithm, result_json=args.result_json)

    if args.duration is not None:
        timer = threading.Timer(args.duration, router.stop)
        timer.daemon = True
        timer.start()

    try:
        router.start()
    except KeyboardInterrupt:
        print("\n接收到中断信号，正在停止...")
        router.stop()
    except Exception as e:
        logger.exception(f"运行错误：{e}")
        router.stop()
        sys.exit(1)


if __name__ == "__main__":
    main()
