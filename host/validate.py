"""周期校验：对 pending/ 中的改动做语法检查、契约检查、冒烟测试；失败回滚。"""
import ast
import os
import shutil
import tempfile

PROTECTED = ("state/history.jsonl", "state/changelog.md")


class ValidationError(Exception):
    pass


def list_pending(agent_dir):
    """返回 pending/ 下所有改动文件的相对路径（镜像路径）。"""
    pend = os.path.join(agent_dir, "pending")
    out = []
    for root, _, files in os.walk(pend):
        for fn in files:
            if fn == ".gitkeep":
                continue
            out.append(os.path.relpath(os.path.join(root, fn), pend)
                       .replace(os.sep, "/"))
    return sorted(out)


def check_syntax_and_contract(agent_dir, pending_files, mode):
    """ast.parse + 接口契约检查。mode 用于复查写入权限。"""
    for rel in pending_files:
        if rel in PROTECTED:
            raise ValidationError(f"pending 含 append-only 文件：{rel}")
        if mode == "tools-only" and rel == "core.py":
            raise ValidationError("tools-only 模式不允许修改 core.py")
        if mode == "frozen" and (rel == "core.py" or rel.startswith("tools/")):
            raise ValidationError("frozen 模式不允许修改 core.py 或 tools/")
        if not rel.endswith(".py"):
            continue
        path = os.path.join(agent_dir, "pending", rel)
        src = open(path, "r", encoding="utf-8").read()
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError as e:
            raise ValidationError(f"{rel} 语法错误：{e}")
        names = {n.name for n in ast.walk(tree)
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        assigns = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        assigns.add(t.id)
        if rel == "core.py":
            if "run" not in names:
                raise ValidationError("core.py 契约违反：必须导出 run(host, state)")
        elif rel.startswith("tools/"):
            missing = {"name", "description", "schema"} - assigns
            if missing or "run" not in names:
                raise ValidationError(
                    f"工具 {rel} 契约违反：缺 {sorted(missing) | ([] if 'run' in names else ['run'])}")


def apply_pending_to(src_agent_dir, dst_agent_dir):
    """把 src 的 pending/ 合并进 dst（dst 已是 agent 副本）。"""
    pend = os.path.join(src_agent_dir, "pending")
    for rel in list_pending(src_agent_dir):
        target = os.path.join(dst_agent_dir, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(os.path.join(pend, rel), target)


def merge_pending(agent_dir):
    """校验通过：pending 合并进 agent 文件夹并清空 pending/。"""
    apply_pending_to(agent_dir, agent_dir)
    clear_pending(agent_dir)


def clear_pending(agent_dir):
    """回滚：清空 pending/（保留 .gitkeep）。"""
    pend = os.path.join(agent_dir, "pending")
    for rel in list_pending(agent_dir):
        os.unlink(os.path.join(pend, rel))
    # 清理空目录
    for root, dirs, _ in os.walk(pend, topdown=False):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.listdir(p):
                os.rmdir(p)


def smoke_test(agent_dir, smoke_tasks, mode, llm_factory, timeout=120):
    """在 pending 合并后的临时副本上跑 smoke 基准，验证新核心/新工具可用。

    llm_factory(agent_dir) -> (llm_service, state_service)，避免污染真实 state。
    通过标准：不崩溃且返回含 answers 的 dict。
    """
    tmp = tempfile.mkdtemp(prefix="sma_smoke_")
    try:
        dst = os.path.join(tmp, "agent")
        shutil.copytree(agent_dir, dst,
                        ignore=shutil.ignore_patterns(".git", "pending"))
        os.makedirs(os.path.join(dst, "pending"), exist_ok=True)
        apply_pending_to(agent_dir, dst)
        llm_service, state_service = llm_factory(dst)
        from . import sandbox  # 延迟导入避免环
        result = sandbox.run_agent(dst, smoke_tasks, mode, llm_service,
                                   state_service, timeout=timeout)
        if not isinstance(result, dict) or "answers" not in result:
            raise ValidationError("冒烟测试：core.run 未返回含 answers 的 dict")
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
