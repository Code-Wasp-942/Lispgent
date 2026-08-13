"""单元测试判分：在子进程中导入 Agent 写出的解答文件并跑断言。"""
import json
import os
import subprocess
import sys


def grade(answer, task):
    agent_dir = task["meta"]["agent_dir"]
    rel = task["meta"]["solution"]
    # 当周期写入走 pending，两处都找
    for base in (os.path.join(agent_dir, "state"),
                 os.path.join(agent_dir, "pending", "state")):
        path = os.path.join(base, os.path.basename(rel))
        if os.path.exists(path):
            break
    else:
        return 0.0
    tests = json.dumps(task["meta"]["tests"])
    code = (
        "import importlib.util, json, sys\n"
        "spec = importlib.util.spec_from_file_location('sol', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "tests = json.loads(sys.argv[2])\n"
        "ok = 0\n"
        "for t in tests:\n"
        "    try:\n"
        "        got = getattr(m, t['func'])(*t['args'])\n"
        "        ok += 1 if got == t['expect'] else 0\n"
        "    except Exception:\n"
        "        pass\n"
        "print(json.dumps({'ok': ok, 'total': len(tests)}))\n")
    env = {"PATH": os.path.dirname(sys.executable), "SYSTEMROOT":
           os.environ.get("SYSTEMROOT", ""), "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run([sys.executable, "-c", code, path, tests],
                           capture_output=True, text=True, timeout=30, env=env)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        return out["ok"] / max(1, out["total"])
    except Exception:
        return 0.0
