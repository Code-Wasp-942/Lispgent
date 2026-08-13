"""父进程侧沙箱：把 agent 的 core.py 放进子进程跑，host 服务经 JSON 行协议代理。

- 子进程 = sys.executable host/_child.py，cwd 限定 agent 文件夹
- 环境变量白名单制：不继承宿主 env（API key 对沙箱不可见）
- 超时强杀
"""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading

# 子进程环境白名单（Windows 下 Python 启动所需的最小集合）
ENV_WHITELIST = ["SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
                 "PYTHONIOENCODING", "PYTHONHASHSEED"]


class SandboxError(Exception):
    pass


def _child_env():
    env = {k: os.environ[k] for k in ENV_WHITELIST if k in os.environ}
    env["PATH"] = os.pathsep.join(
        {os.path.dirname(sys.executable), os.environ.get("PATH", "")})
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def run_agent(agent_dir, tasks, mode, llm_service, state_service,
              timeout=300, benchmarks_root=None):
    """在子进程中执行 agent core.run(host, state)，返回 result dict。

    llm_service / state_service 为宿主侧服务对象（父进程内实现）。
    """
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    agent_dir = os.path.abspath(agent_dir)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False,
                                     encoding="utf-8") as tf:
        json.dump(tasks, tf, ensure_ascii=False)
        tasks_file = tf.name
    proc = subprocess.Popen(
        [sys.executable, os.path.join(repo_root, "host", "_child.py"),
         agent_dir, tasks_file, mode],
        cwd=agent_dir, env=_child_env(),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
    lines = queue.Queue()
    threading.Thread(target=lambda: [lines.put(l) for l in proc.stdout],
                     daemon=True).start()
    result, error = None, None
    try:
        while True:
            try:
                line = lines.get(timeout=timeout)
            except queue.Empty:
                proc.kill()
                raise SandboxError(f"沙箱超时（{timeout}s），已强杀")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue  # 子进程打印的非协议输出，忽略
            if msg.get("type") == "done":
                result = msg["result"]
                break
            if msg.get("type") == "rpc":
                resp = {"id": msg["id"]}
                try:
                    resp.update(ok=True, result=_dispatch(
                        msg["method"], msg.get("kwargs", {}),
                        llm_service, state_service))
                except Exception as e:
                    resp.update(ok=False, error=str(e))
                proc.stdin.write(json.dumps(resp, ensure_ascii=False) + "\n")
                proc.stdin.flush()
    finally:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        os.unlink(tasks_file)
    if proc.returncode not in (0, None) and result is None:
        err = proc.stderr.read() if proc.stderr else ""
        raise SandboxError(f"子进程异常退出（code={proc.returncode}）：\n{err[-2000:]}")
    return result


def _dispatch(method, kwargs, llm_service, state_service):
    if method == "llm":
        extra = {k: v for k, v in kwargs.items() if k != "messages"}
        return llm_service.chat(kwargs["messages"], **extra)
    if method == "append_history":
        return state_service.append_history(kwargs["event"])
    if method == "append_changelog":
        return state_service.append_changelog(kwargs["entry"])
    raise SandboxError(f"未知 RPC 方法：{method}")
