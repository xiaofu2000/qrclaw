"""
Graph 模块

图结构执行能力：
- nodes/router.py：路由判断 + 计划生成
- nodes/react_loop.py：主 agent ReAct 循环
- nodes/plan_executor.py：计划执行（Plan-and-Execute with Replanning）
- nodes/replanner.py：重规划节点
- runner.py：图入口，节点编排 + 条件边路由
- executor.py：拓扑排序工具函数
"""
