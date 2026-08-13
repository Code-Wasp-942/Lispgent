"""Codeforces 样例判分：子进程跑解答，逐 token 比较 stdout。

诚实限制：官方完整测试数据不公开，只能以题面样例判分（见 meta.judge_limit）。
全对 1.0，部分通过按比例，无法运行 0 分。禁止 LLM-as-judge。
"""
import json
import os
import subprocess
import sys

TIMEOUT = 10  # 秒/样例


def _tokens(text):
    """whitespace-tolerant：按空白切 token，容忍行尾空白与多余空行。"""
    return str(text).split()


def grade(answer, task):
    agent_dir = task["meta"]["agent_dir"]
    name = os.path.basename(task["meta"]["solution"])
    for base in (os.path.join(agent_dir, "state"),
                 os.path.join(agent_dir, "pending", "state")):
        path = os.path.join(base, name)
        if os.path.exists(path):
            break
    else:
        return 0.0
    env = {"PATH": os.path.dirname(sys.executable),
           "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
           "PYTHONIOENCODING": "utf-8"}
    passed = 0
    for sample in task["meta"]["samples"]:
        try:
            r = subprocess.run([sys.executable, path], input=sample["input"],
                               capture_output=True, text=True, timeout=TIMEOUT,
                               env=env)
            if r.returncode == 0 and _tokens(r.stdout) == _tokens(sample["output"]):
                passed += 1
        except Exception:
            pass
    return passed / max(1, len(task["meta"]["samples"]))
