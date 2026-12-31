#!/usr/bin/env python3
"""
生成测试拓扑配置文件
"""

import os
import sys

# 图2.1的拓扑结构（测试拓扑）
topology = {
    'A': {'neighbors': [('B', 6.5), ('F', 2.2)], 'port': 5000},
    'B': {'neighbors': [('A', 6.5), ('C', 1.1)], 'port': 5001},
    'C': {'neighbors': [('B', 1.1), ('D', 3.4)], 'port': 5002},
    'D': {'neighbors': [('C', 3.4), ('E', 2.9), ('F', 0.7)], 'port': 5003},
    'E': {'neighbors': [('D', 2.9), ('F', 5.5)], 'port': 5004},
    'F': {'neighbors': [('A', 2.2), ('D', 0.7), ('E', 5.5)], 'port': 5005},
}

# 简单拓扑（用于初始测试）
simple_topology = {
    'A': {'neighbors': [('B', 6.5), ('C', 2.2)], 'port': 5000},
    'B': {'neighbors': [('A', 6.5), ('D', 3.1)], 'port': 5001},
    'C': {'neighbors': [('A', 2.2), ('D', 4.3)], 'port': 5002},
    'D': {'neighbors': [('B', 3.1), ('C', 4.3)], 'port': 5003},
}

def generate_config(router_id, topology_dict, output_dir="configs"):
    """为单个路由器生成配置文件"""
    router_info = topology_dict[router_id]
    neighbors = router_info['neighbors']
    
    config_lines = [str(len(neighbors))]
    
    for neighbor_id, cost in neighbors:
        neighbor_port = topology_dict[neighbor_id]['port']
        config_lines.append(f"{neighbor_id} {cost:.1f} {neighbor_port}")
    
    # 写入文件
    config_file = os.path.join(output_dir, f"config{router_id}.txt")
    with open(config_file, 'w') as f:
        f.write('\n'.join(config_lines))
    
    print(f"生成配置文件：{config_file}")
    return config_file

def generate_all_configs(topology_dict, output_dir="configs"):
    """为所有路由器生成配置文件"""
    # 创建输出目录
    os.makedirs(output_dir, exist_ok=True)
    
    config_files = {}
    for router_id in topology_dict.keys():
        config_file = generate_config(router_id, topology_dict, output_dir)
        config_files[router_id] = config_file
    
    return config_files

def generate_start_script(topology_dict, script_name="scripts/start_all.sh"):
    """生成启动脚本"""
    script_lines = [
        "#!/bin/bash",
        "# 自动生成的启动脚本",
        "echo '启动所有路由器...'",
        ""
    ]
    
    for router_id in sorted(topology_dict.keys()):
        port = topology_dict[router_id]['port']
        config_file = f"configs/config{router_id}.txt"
        
        script_lines.append(f"echo '启动路由器 {router_id}...'")
        script_lines.append(f"gnome-terminal -- bash -c \"python3 lsr.py {router_id} {port} {config_file}; exec bash\"")
        script_lines.append("sleep 1")
        script_lines.append("")
    
    script_lines.append("echo '所有路由器已启动'")
    script_lines.append("echo '按Ctrl+C停止所有路由器'")
    
    # 写入文件
    with open(script_name, 'w') as f:
        f.write('\n'.join(script_lines))
    
    # 设置执行权限
    os.chmod(script_name, 0o755)
    
    print(f"生成启动脚本：{script_name}")
    return script_name

def generate_test_topology():
    """生成测试拓扑"""
    print("生成测试拓扑配置文件...")
    
    # 生成完整拓扑的配置文件
    config_files = generate_all_configs(topology)
    
    # 生成启动脚本
    start_script = generate_start_script(topology, "scripts/start_full.sh")
    
    # 生成简单拓扑的配置文件
    simple_dir = "test_topologies/simple"
    os.makedirs(simple_dir, exist_ok=True)
    generate_all_configs(simple_topology, simple_dir)
    generate_start_script(simple_topology, "scripts/start_simple.sh")
    
    print("\n配置文件已生成:")
    for router_id, config_file in config_files.items():
        print(f"  路由器 {router_id}: {config_file}")
    
    print(f"\n启动脚本:")
    print(f"  完整拓扑: ./scripts/start_full.sh")
    print(f"  简单拓扑: ./scripts/start_simple.sh")

if __name__ == "__main__":
    generate_test_topology()
