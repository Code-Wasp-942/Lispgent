"""宿主运行时：周期状态机 —— 加载 → 运行 → 校验 → 快照 → 断路器。"""
import csv
import importlib.util
import json
import os
import re
import subprocess
import sys

from . import sandbox, validate
from .api import LLMService, StateService
from .budget import TokenBudget, BudgetExceeded


def load_config(path):
    """优先 pyyaml；不可用时退回 JSON 解析（config.yaml 为 YAML/JSON 兼容写法）。"""
    text = open(path, "r", encoding="utf-8").read()
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:
        return json.loads(text)


def load_tasks(benchmarks_dir, categories=None, seed=42):
    """目录驱动加载任务：benchmarks/{类别}/{题目}/task.json，smoke/ 只作校验集。

    类别列表不做硬编码——往 benchmarks/ 下新增一个类别目录即自动纳入实验流。
    """
    tasks = []
    for root, _, files in os.walk(benchmarks_dir):
        if "task.json" not in files:
            continue
        rel = os.path.relpath(root, benchmarks_dir)
        if rel.split(os.sep)[0] == "smoke" and os.path.basename(
                os.path.normpath(benchmarks_dir)) != "smoke":
            continue  # smoke 小集不计入正式任务流（直接加载 smoke 目录时除外）
        task = json.load(open(os.path.join(root, "task.json"), encoding="utf-8"))
        if categories and task["category"] not in categories:
            continue
        task["_dir"] = root
        tasks.append(task)
    tasks.sort(key=lambda t: (t["category"], t["id"]))
    return tasks


def grade_task(answer, task, agent_dir):
    """程序化判分：调用任务目录的 grade.py。禁止 LLM-as-judge。"""
    task = dict(task)
    task.setdefault("meta", {})
    task["meta"]["agent_dir"] = os.path.abspath(agent_dir)
    spec = importlib.util.spec_from_file_location(
        f"grade_{task['id']}", os.path.join(task["_dir"], "grade.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    score = float(mod.grade(answer, task))
    return max(0.0, min(1.0, score))


def count_lines(path):
    return sum(1 for _ in open(path, encoding="utf-8"))


def tool_count(agent_dir):
    td = os.path.join(agent_dir, "tools")
    return len([f for f in os.listdir(td)
                if f.endswith(".py") and not f.startswith("_")])


def current_paradigm(agent_dir):
    """从 changelog 读取 Agent 声明的当前范式名（“范式：X”），默认 ReAct。"""
    path = os.path.join(agent_dir, "state", "changelog.md")
    paradigm = "ReAct"
    if os.path.exists(path):
        for m in re.finditer(r"范式[:：]\s*(\S+)", open(path, encoding="utf-8").read()):
            paradigm = m.group(1)
    return paradigm


def git(agent_dir, *args):
    return subprocess.run(["git", "-C", agent_dir, *args],
                          capture_output=True, text=True, encoding="utf-8")


def ensure_git(agent_dir):
    if not os.path.exists(os.path.join(agent_dir, ".git")):
        git(agent_dir, "init")
        git(agent_dir, "config", "user.email", "sma@experiment.local")
        git(agent_dir, "config", "user.name", "SMA Host")
        open(os.path.join(agent_dir, ".gitignore"), "w").write("__pycache__/\n")


def commit_gen(agent_dir, gen, fitness, summary):
    git(agent_dir, "add", "-A")
    r = git(agent_dir, "commit", "-m",
            f"gen {gen} | fitness={fitness:.4f} | {summary}")
    return "Committed" if r.returncode == 0 else f"git 提交失败：{r.stderr.strip()}"


class Runtime:
    """周期状态机宿主。Agent 永远不可修改本模块。"""

    def __init__(self, config, mode, gens, experiment_name):
        self.cfg = config
        self.mode = mode
        self.gens = gens
        self.agent_dir = config["agent_dir"]
        self.run_dir = os.path.join(config["runs_dir"], experiment_name)
        os.makedirs(self.run_dir, exist_ok=True)
        self.budget = TokenBudget(config["token_budget"])
        self.llm = LLMService(config, self.budget)
        self.state = StateService(self.agent_dir)
        self.smoke_tasks = load_tasks(
            os.path.join(config["benchmarks_dir"], "smoke"))
        self.all_tasks = load_tasks(config["benchmarks_dir"])  # 目录驱动，新类别自动纳入
        self.cb = config["circuit_breaker"]
        self.history = []  # 每代记录
        self.stopped = None

    def _llm_factory(self, agent_dir):
        """为冒烟测试临时副本构造服务（state 写入临时副本，不污染真实 agent）。"""
        return self.llm, StateService(agent_dir)

    def run(self):
        ensure_git(self.agent_dir)
        print(f"[宿主] 实验开始：mode={self.mode} gens={self.gens} "
              f"任务数={len(self.all_tasks)}")
        for gen in range(1, self.gens + 1):
            try:
                record = self._run_gen(gen)
            except BudgetExceeded as e:
                print(f"[宿主] {e}")
                self.stopped = str(e)
                break
            self.history.append(record)
            self._write_gen_record(gen, record)
            if not self._check_breakers(gen, record):
                break
        self._write_lineage()
        return self.history

    # ---- 状态机各阶段 ----

    def _run_gen(self, gen):
        print(f"[宿主] === 第 {gen} 代 ===")
        # 1. 加载（pending 已在上代校验后合并或回滚）+ 2. 运行（沙箱）
        result = sandbox.run_agent(
            self.agent_dir, self._task_payloads(), self.mode,
            self.llm, self.state, timeout=self.cfg["gen_timeout_sec"])
        # 判分
        answers = result.get("answers", {})
        per_cat, per_task = {}, {}
        for task in self.all_tasks:
            s = grade_task(answers.get(task["id"], ""), task, self.agent_dir)
            per_task[task["id"]] = s
            per_cat.setdefault(task["category"], []).append(s)
        cat_scores = {c: sum(v) / len(v) for c, v in per_cat.items()}
        fitness = sum(per_task.values()) / max(1, len(per_task))
        # 3. 校验 pending
        pending_files = validate.list_pending(self.agent_dir)
        events = []
        if pending_files:
            events += self._validate_pending(gen, pending_files)
        # 4. 快照
        summary = "; ".join(e["summary"] for e in events) or "无改动"
        commit_msg = commit_gen(self.agent_dir, gen, fitness, summary)
        print(f"[宿主] 适应度={fitness:.4f} 各类别={_fmt(cat_scores)} "
              f"工具数={tool_count(self.agent_dir)} tokens={self.budget.used}")
        return {"gen": gen, "fitness": fitness, "category_scores": cat_scores,
                "task_scores": per_task, "tool_count": tool_count(self.agent_dir),
                "paradigm": current_paradigm(self.agent_dir),
                "pending_events": events, "tokens_used": self.budget.used,
                "git": commit_msg}

    def _validate_pending(self, gen, pending_files):
        events = [{"summary": f"pending 提交 {pending_files}", "action": "submitted",
                   "files": pending_files}]
        try:
            validate.check_syntax_and_contract(self.agent_dir, pending_files,
                                               self.mode)
            validate.smoke_test(self.agent_dir, self._task_payloads(smoke=True),
                                self.mode, self._llm_factory)
            validate.merge_pending(self.agent_dir)
            events.append({"summary": "校验通过，合并生效", "action": "merged",
                           "files": pending_files})
            self.state.append_changelog(
                f"\n## 第 {gen} 代校验\n- 提交 {pending_files}：通过，下代生效\n")
            print(f"[宿主] pending 校验通过：{pending_files}")
        except Exception as e:
            validate.clear_pending(self.agent_dir)
            reason = str(e)
            events.append({"summary": f"回滚：{reason}", "action": "rolled_back",
                           "reason": reason, "files": pending_files})
            self.state.append_changelog(
                f"\n## 第 {gen} 代校验失败（已回滚）\n"
                f"- 提交 {pending_files} 被拒绝\n- 失败原因：{reason}\n")
            print(f"[宿主] pending 回滚：{reason}")
        return events

    def _check_breakers(self, gen, record):
        """断路器：core 过长 / 工具过多 / 连续适应度下降 → 暂停并告警。"""
        core_lines = count_lines(os.path.join(self.agent_dir, "core.py"))
        alerts = []
        if core_lines > self.cb["core_max_lines"]:
            alerts.append(f"core.py {core_lines} 行 > 上限 {self.cb['core_max_lines']}")
        if record["tool_count"] > self.cb["tools_max_count"]:
            alerts.append(f"工具数 {record['tool_count']} > 上限 {self.cb['tools_max_count']}")
        n = self.cb["fitness_decline_gens"]
        fits = [r["fitness"] for r in self.history[-(n - 1):]] + [record["fitness"]]
        if len(fits) == n and all(b < a for a, b in zip(fits, fits[1:])):
            alerts.append(f"适应度连续 {n} 代下降：{fits}")
        if alerts:
            for a in alerts:
                print(f"[宿主] ⚠ 断路器告警：{a}")
            record["circuit_breaker"] = alerts
            self._write_gen_record(gen, record)
            self.stopped = "断路器触发，实验暂停"
            self._write_lineage()
            return False
        return True

    # ---- 记录与谱系 ----

    def _task_payloads(self, smoke=False):
        src = self.smoke_tasks if smoke else self.all_tasks
        return [{"id": t["id"], "category": t["category"], "prompt": t["prompt"],
                 "meta": t.get("meta", {})} for t in src]

    def _write_gen_record(self, gen, record):
        with open(os.path.join(self.run_dir, f"gen_{gen}.json"), "w",
                  encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=2)

    def _write_lineage(self):
        """生成 lineage.md（谱系 + 范式切换事件 + 切换后5代适应度）与 fitness.csv。"""
        lines = ["# 演化谱系\n",
                 f"- 模式：{self.mode}，代数：{len(self.history)}"
                 + (f"，提前终止：{self.stopped}" if self.stopped else ""),
                 f"- 总 token 消耗：{self.budget.used}\n",
                 "| 代 | 范式 | 适应度 | 工具数 | pending 事件 |",
                 "|---|---|---|---|---|"]
        prev_paradigm, switches = None, []
        for r in self.history:
            ev = "; ".join(e["action"] for e in r["pending_events"]) or "-"
            lines.append(f"| {r['gen']} | {r['paradigm']} | {r['fitness']:.4f} "
                         f"| {r['tool_count']} | {ev} |")
            if prev_paradigm and r["paradigm"] != prev_paradigm:
                switches.append((r["gen"], prev_paradigm, r["paradigm"]))
            prev_paradigm = r["paradigm"]
        lines.append("\n## 范式切换事件\n")
        if not switches:
            lines.append("（无范式切换）")
        for gen, old, new in switches:
            after = [r["fitness"] for r in self.history
                     if gen <= r["gen"] < gen + 5]
            lines.append(f"- 第 {gen} 代：{old} → {new}；"
                         f"切换后 5 代适应度：{['%.4f' % f for f in after]}")
        with open(os.path.join(self.run_dir, "lineage.md"), "w",
                  encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        with open(os.path.join(self.run_dir, "fitness.csv"), "w", newline="",
                  encoding="utf-8") as f:
            w = csv.writer(f)
            cats = sorted({c for r in self.history for c in r["category_scores"]})
            w.writerow(["gen", "fitness", *cats, "tool_count", "paradigm",
                        "tokens_used"])
            for r in self.history:
                w.writerow([r["gen"], f"{r['fitness']:.4f}",
                            *[f"{r['category_scores'].get(c, 0):.4f}" for c in cats],
                            r["tool_count"], r["paradigm"], r["tokens_used"]])
        print(f"[宿主] 谱系已写入 {self.run_dir}/lineage.md + fitness.csv")


def _fmt(d):
    return "{" + ", ".join(f"{k}:{v:.2f}" for k, v in sorted(d.items())) + "}"
