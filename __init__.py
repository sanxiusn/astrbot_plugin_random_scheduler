# -*- coding: utf-8 -*-
"""astrbot_plugin_random_scheduler

随机时间定时任务插件。实现在：

- ``core``   ：纯标准库的调度算法（时间窗口、随机取点、星期过滤），可离线单测
- ``store``  ：JSON 持久化（任务定义 + 运行状态）
- ``engine`` ：合成事件唤醒智能体 + 单协程调度循环
- ``main``   ：Star 插件本体与 ``/rt`` 指令
"""

from .main import RandomSchedulerPlugin

__all__ = ["RandomSchedulerPlugin"]
