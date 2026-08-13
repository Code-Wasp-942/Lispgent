"""沙箱子进程引导脚本：在子进程内加载 agent 的 core.py 并执行。

host 对象能力拆分：
- llm / state.append_* —— 经 stdin/stdout JSON 行协议代理由父进程实现
- fs.read / fs.write_pending / tools.* —— 子进程内本地实现（cwd 限定 agent 文件夹）

用法：python host/_child.py <agent_dir> <tasks.json> <mode>
输出：stdout 每行一个 JSON：{"type":"rpc",...} 请求或 {"type":"done","result":...}。
"""
import importlib.util
import json
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_rpc_id = 0


def rpc(method, **kwargs):
    """向父进程发 RPC 请求并阻塞等响应。"""
    global _rpc_id
    _rpc_id += 1
    print(json.dumps({"type": "rpc", "id": _rpc_id, "method": method,
                      "kwargs": kwargs}, ensure_ascii=False), flush=True)
    line = sys.stdin.readline()
    resp = json.loads(line)
    if resp.get("ok"):
        return resp.get("result")
    raise RuntimeError(resp.get("error", "宿主 RPC 失败"))


class FsProxy:
    def __init__(self, agent_dir, mode):
        self.agent_dir = os.path.abspath(agent_dir)
        self.mode = mode

    def _resolve(self, path):
        p = os.path.abspath(os.path.join(self.agent_dir, path))
        if not p.startswith(self.agent_dir + os.sep) and p != self.agent_dir:
            raise PermissionError(f"fs 访问越界：{path}（仅限 agent 文件夹内）")
        return p

    def read(self, path):
        with open(self._resolve(path), "r", encoding="utf-8") as f:
            return f.read()

    def write_pending(self, path, content):
        norm = path.replace("\\", "/").lstrip("/")
        if ".." in norm.split("/"):
            raise PermissionError(f"非法路径：{path}")
        if norm in ("state/history.jsonl", "state/changelog.md"):
            raise PermissionError(f"{norm} 为 append-only，拒绝 write_pending")
        # frozen：冻结 core.py 与 tools/（state 工作区仍可写）；tools-only：只冻结 core.py
        if self.mode == "frozen" and (norm == "core.py" or norm.startswith("tools/")):
            raise PermissionError("frozen 模式：禁止修改 core.py 与 tools/")
        if norm == "core.py" and self.mode == "tools-only":
            raise PermissionError("tools-only 模式：禁止修改 core.py")
        target = os.path.join(self.agent_dir, "pending", norm)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(content)
        return f"已写入 pending/{norm}，该改动下周期生效"


class ToolsProxy:
    def __init__(self, agent_dir):
        self.agent_dir = agent_dir

    def _load(self, tools_dir, name):
        path = os.path.join(tools_dir, name + ".py")
        if not os.path.exists(path):
            return None
        spec = importlib.util.spec_from_file_location(f"tool_{name}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def list(self):
        tools_dir = os.path.join(self.agent_dir, "tools")
        out = []
        for fn in sorted(os.listdir(tools_dir)):
            if fn.endswith(".py") and not fn.startswith("_"):
                mod = self._load(tools_dir, fn[:-3])
                if mod:
                    out.append({"name": mod.name, "description": mod.description,
                                "schema": mod.schema})
        return out

    def call(self, name, args, host):
        tools_dir = os.path.join(self.agent_dir, "tools")
        mod = self._load(tools_dir, name)
        if mod is None:
            pend = os.path.join(self.agent_dir, "pending", "tools", name + ".py")
            if os.path.exists(pend):
                return {"error": f"工具 {name} 已提交但未生效，该改动下周期生效"}
            return {"error": f"工具不存在：{name}"}
        try:
            return mod.run(args, host)
        except Exception as e:
            return {"error": f"工具 {name} 执行异常：{e}"}


class Host:
    """暴露给 core.py 的宿主对象（契约见 goal.txt 第二节）。"""

    def __init__(self, agent_dir, mode):
        self.fs = FsProxy(agent_dir, mode)
        self._tools = ToolsProxy(agent_dir)
        self.mode = mode

    def llm(self, messages, **kwargs):
        return rpc("llm", messages=messages, **kwargs)


class StateNs:
    def __init__(self, host):
        self._h = host

    def append_history(self, event):
        return rpc("append_history", event=event)

    def append_changelog(self, entry):
        return rpc("append_changelog", entry=entry)


class ToolsNs:
    def __init__(self, host):
        self._h = host

    def list(self):
        return self._h._tools.list()

    def call(self, name, args):
        return self._h._tools.call(name, args, self._h)


def main():
    agent_dir, tasks_file, mode = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(tasks_file, "r", encoding="utf-8") as f:
        tasks = json.load(f)
    host = Host(agent_dir, mode)
    host.tools = ToolsNs(host)
    host.state = StateNs(host)
    # 加载 core.py 快照
    spec = importlib.util.spec_from_file_location(
        "agent_core", os.path.join(agent_dir, "core.py"))
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    state = {"tasks": tasks, "mode": mode}
    result = core.run(host, state)
    print(json.dumps({"type": "done", "result": result}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
