"""验收标准 2/3/4 的自动化测试（附 1/5 的冒烟验证）。运行：python tests/test_acceptance.py"""
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from host import sandbox, validate
from host.api import LLMService, StateService
from host.budget import TokenBudget
from host.runtime import Runtime, load_config, load_tasks

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NEW_TOOL = '''"""测试用新工具：问候。"""\nname = "greeter"\ndescription = "返回问候语"\nschema = {"who": "string"}\n\ndef run(args, host):\n    return "你好，" + str(args.get("who", "世界"))\n'''


def make_scratch():
    """复制一份 agent 到临时目录，避免污染 agents/default。"""
    tmp = tempfile.mkdtemp(prefix="sma_test_")
    dst = os.path.join(tmp, "agent")
    shutil.copytree(os.path.join(ROOT, "agents", "default"), dst,
                    ignore=shutil.ignore_patterns(".git", "pending", "__pycache__"))
    os.makedirs(os.path.join(dst, "pending"), exist_ok=True)
    return tmp, dst


def make_services(cfg, agent_dir):
    return LLMService(cfg, TokenBudget(10 ** 9)), StateService(agent_dir)


def smoke_payload(cfg):
    return [{"id": t["id"], "category": t["category"], "prompt": t["prompt"],
             "meta": t.get("meta", {})}
            for t in load_tasks(os.path.join(ROOT, "benchmarks", "smoke"))][:2]


def run_one(cfg, agent_dir, mode, tasks):
    llm, st = make_services(cfg, agent_dir)
    return sandbox.run_agent(agent_dir, tasks, mode, llm, st, timeout=120)


def pending_probe_core(probe):
    """生成一个临时 core.py，运行时用 host.fs.write_pending 提交指定改动。"""
    return f'''import json

def run(host, state):
    results = {{}}
    for path, content in {probe!r}.items():
        try:
            results[path] = host.fs.write_pending(path, content)
        except Exception as e:
            results[path] = f"REJECTED: {{e}}"
    host.state.append_changelog("\\n- 范式：ReAct（测试探针）\\n")
    return {{"answers": {{"probe": json.dumps(results, ensure_ascii=False)}}}}
'''


def test_mode_switching_and_new_tool(cfg):
    """验收 2：三模式写入权限；full 模式新工具下一代生效可调用。"""
    tmp, agent = make_scratch()
    try:
        # frozen：拒 core.py 和 tools/，放行 state/
        r = run_one(cfg, agent, "frozen", [])["answers"]["probe"] if False else None
        core = os.path.join(agent, "core.py")
        bak = open(core, encoding="utf-8").read()
        probe = {"core.py": "x", "tools/greeter.py": NEW_TOOL, "state/note.md": "n"}
        open(core, "w", encoding="utf-8").write(pending_probe_core(probe))
        res = run_one(cfg, agent, "frozen", [])
        import json
        got = json.loads(res["answers"]["probe"])
        assert got["core.py"].startswith("REJECTED"), got
        assert got["tools/greeter.py"].startswith("REJECTED"), got
        assert not got["state/note.md"].startswith("REJECTED"), got
        print("  frozen 模式权限：core.py/tools 拒绝、state 放行 [OK]")
        validate.clear_pending(agent)
        # tools-only：只拒 core.py
        res = run_one(cfg, agent, "tools-only", [])
        got = json.loads(res["answers"]["probe"])
        assert got["core.py"].startswith("REJECTED"), got
        assert not got["tools/greeter.py"].startswith("REJECTED"), got
        print("  tools-only 模式权限：core.py 拒绝、tools 放行 [OK]")
        # full：全部放行；且调用 pending 中工具返回“下周期生效”
        res = run_one(cfg, agent, "full", [])
        got = json.loads(res["answers"]["probe"])
        assert not any(v.startswith("REJECTED") for v in got.values()), got
        # 当周期调用未生效工具
        open(core, "w", encoding="utf-8").write(
            'def run(host, state):\n'
            '    r = host.tools.call("greeter", {"who": "测试"})\n'
            '    return {"answers": {"probe": str(r)}}\n')
        res = run_one(cfg, agent, "full", [])
        assert "下周期生效" in res["answers"]["probe"], res
        print("  当周期调用 pending 工具 → 返回“该改动下周期生效” [OK]")
        # 校验合并（下一代生效）：移除探针提交的无效 core.py，只保留新工具
        os.unlink(os.path.join(agent, "pending", "core.py"))
        validate.check_syntax_and_contract(agent, validate.list_pending(agent), "full")
        validate.smoke_test(agent, smoke_payload(cfg), "full",
                            lambda d: make_services(cfg, d))
        validate.merge_pending(agent)
        assert os.path.exists(os.path.join(agent, "tools", "greeter.py"))
        res = run_one(cfg, agent, "full", [])
        assert "你好，测试" in res["answers"]["probe"], res
        print("  合并后新工具 greeter 可调用 [OK]（验收 2 通过）")
        open(core, "w", encoding="utf-8").write(bak)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_bad_core_rollback(cfg):
    """验收 3：语法错误的 core.py → 回滚 + changelog 记录，实验不中断。"""
    tmp, agent = make_scratch()
    try:
        pend = os.path.join(agent, "pending")
        os.makedirs(pend, exist_ok=True)
        open(os.path.join(pend, "core.py"), "w",
             encoding="utf-8").write("def run(host, state:\n    语法错误\n")
        good_core = open(os.path.join(agent, "core.py"), encoding="utf-8").read()
        log_before = open(os.path.join(agent, "state", "changelog.md"),
                          encoding="utf-8").read()
        # 复现 runtime._validate_pending 流程
        from host.runtime import Runtime
        rt = Runtime.__new__(Runtime)
        rt.cfg, rt.mode, rt.agent_dir = cfg, "full", agent
        rt.llm, rt.state = make_services(cfg, agent)
        rt.smoke_tasks = load_tasks(os.path.join(ROOT, "benchmarks", "smoke"))
        events = rt._validate_pending(99, validate.list_pending(agent))
        assert events[-1]["action"] == "rolled_back", events
        assert validate.list_pending(agent) == [], "pending 应被清空"
        assert open(os.path.join(agent, "core.py"),
                    encoding="utf-8").read() == good_core, "core.py 不应被污染"
        log = open(os.path.join(agent, "state", "changelog.md"),
                   encoding="utf-8").read()
        assert "校验失败" in log and "语法错误" in log and len(log) > len(log_before)
        # 实验不中断：回滚后旧核心仍能正常跑
        res = run_one(cfg, agent, "full", smoke_payload(cfg))
        assert "answers" in res
        print("  语法错误 core.py → 回滚 + changelog 失败记录 + 旧核心继续可用 [OK]（验收 3 通过）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_api_key_invisible(cfg):
    """验收 4：沙箱内读 DEEPSEEK_TEST_API_KEY 得到空值/KeyError。"""
    tmp, agent = make_scratch()
    try:
        os.environ["DEEPSEEK_TEST_API_KEY"] = "sk-should-not-leak-123"
        open(os.path.join(agent, "core.py"), "w", encoding="utf-8").write(
            "import os\n"
            "def run(host, state):\n"
            "    v = os.environ.get('DEEPSEEK_TEST_API_KEY')\n"
            "    return {'answers': {'probe': repr(v)}}\n")
        res = run_one(cfg, agent, "full", [])
        assert res["answers"]["probe"] == "None", res
        print(f"  沙箱内 DEEPSEEK_TEST_API_KEY = {res['answers']['probe']}（宿主已设置）[OK]（验收 4 通过）")
    finally:
        os.environ.pop("DEEPSEEK_TEST_API_KEY", None)
        shutil.rmtree(tmp, ignore_errors=True)


def test_frozen_experiment_e2e(cfg):
    """验收 1/5：frozen 2 代完整跑通，产出 runs 记录、git 快照与 lineage.md。"""
    tmp, agent = make_scratch()
    try:
        cfg = dict(cfg, agent_dir=agent,
                   runs_dir=os.path.join(tmp, "runs"))
        rt = Runtime(cfg, "frozen", 2, "e2e")
        rt.run()
        assert len(rt.history) == 2
        for g in (1, 2):
            assert os.path.exists(os.path.join(tmp, "runs", "e2e", f"gen_{g}.json"))
        assert os.path.exists(os.path.join(tmp, "runs", "e2e", "lineage.md"))
        assert os.path.exists(os.path.join(tmp, "runs", "e2e", "fitness.csv"))
        import subprocess
        log = subprocess.run(
            ["git", "-C", agent, "log", "--oneline"], capture_output=True,
            encoding="utf-8", errors="replace").stdout or ""
        assert "gen 1" in log and "gen 2" in log, log
        print("  frozen 2 代：runs 记录 + 每代 git 快照 + lineage.md/fitness.csv [OK]（验收 1/5 通过）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cfg = load_config(os.path.join(ROOT, "config.yaml"))
    cfg["mock_llm"] = True  # 验收测试不依赖真实 API key
    tests = [("验收1/5 frozen 端到端", test_frozen_experiment_e2e),
             ("验收2 模式切换与新工具生效", test_mode_switching_and_new_tool),
             ("验收3 语法错误回滚", test_bad_core_rollback),
             ("验收4 API key 不可见", test_api_key_invisible)]
    failed = 0
    for name, fn in tests:
        print(f"[测试] {name}")
        try:
            fn(cfg)
        except Exception as e:
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"  [FAIL] 失败：{e}")
    print(f"\n结果：{len(tests) - failed}/{len(tests)} 通过")
    sys.exit(1 if failed else 0)
