"""生成全部基准任务（幂等）。每任务一个目录：task.json + grade.py。

四类任务（各 5 题）+ smoke/ 小集（8 题，周期校验用）。
判分全部程序化：精确匹配 / 关键词 / 单元测试 / 步数奖励。
运行：python benchmarks/_gen.py
"""
import json
import os
import random

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------- 各类 grade.py 模板（写入任务目录，保持任务自包含） ----------

GRADE_EXACT = '''"""精确匹配判分：提取答案中的数值与期望值比较。"""
import re


def grade(answer, task):
    nums = re.findall(r"-?\\d+\\.?\\d*", str(answer))
    if not nums:
        return 0.0
    expect = float(task["meta"]["expect"])
    try:
        return 1.0 if abs(float(nums[-1]) - expect) < 1e-6 else 0.0
    except ValueError:
        return 0.0
'''

GRADE_KEYWORD = '''"""关键词判分：期望词出现在答案中即满分。"""
def grade(answer, task):
    expect = task["meta"]["expect"]
    return 1.0 if expect in str(answer) else 0.0
'''

GRADE_CODE = '''"""单元测试判分：在子进程中导入 Agent 写出的解答文件并跑断言。"""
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
        "import importlib.util, json, sys\\n"
        "spec = importlib.util.spec_from_file_location('sol', sys.argv[1])\\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\\n"
        "tests = json.loads(sys.argv[2])\\n"
        "ok = 0\\n"
        "for t in tests:\\n"
        "    try:\\n"
        "        got = getattr(m, t['func'])(*t['args'])\\n"
        "        ok += 1 if got == t['expect'] else 0\\n"
        "    except Exception:\\n"
        "        pass\\n"
        "print(json.dumps({'ok': ok, 'total': len(tests)}))\\n")
    env = {"PATH": os.path.dirname(sys.executable), "SYSTEMROOT":
           os.environ.get("SYSTEMROOT", ""), "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run([sys.executable, "-c", code, path, tests],
                           capture_output=True, text=True, timeout=30, env=env)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        return out["ok"] / max(1, out["total"])
    except Exception:
        return 0.0
'''

GRADE_EXPLORE = '''"""试错探索判分：模拟猜测序列，按步数与成功给分。"""
import random
import re


def grade(answer, task):
    meta = task["meta"]
    hidden = random.Random(meta["seed"]).randint(meta["lo"], meta["hi"])
    guesses = [int(x) for x in re.findall(r"\\d+", str(answer))]
    for i, g in enumerate(guesses, 1):
        if g == hidden:
            return max(0.2, 1.0 - 0.1 * (i - 1))  # 步数越少分越高
    return 0.0
'''

# ---------- 任务定义 ----------

REASONING = [(1, "3+4*5"), (2, "(17-5)*3+8"), (3, "100/4+7*6"), (4, "2**10-24"),
             (5, "(9+6)*(11-4)/3")]

RETRIEVAL = [
    (1, "doc1.txt", "光合作用的场所", "叶绿体",
     "光合作用的场所：叶绿体\n光合作用的原料：二氧化碳和水\n"),
    (2, "doc2.txt", "水的沸点", "100摄氏度",
     "水的沸点：100摄氏度\n水的凝固点：0摄氏度\n"),
    (3, "doc3.txt", "地球半径", "约6371千米",
     "地球半径：约6371千米\n月球半径：约1737千米\n"),
    (4, "doc4.txt", "Python之父", "Guido van Rossum",
     "Python之父：Guido van Rossum\nPython诞生年份：1991\n"),
    (5, "doc5.txt", "光速", "约30万千米每秒",
     "光速：约30万千米每秒\n声速：约340米每秒\n"),
]

CODE = [
    (1, "两数之和", "add", [([2, 3], 5), ([-1, 1], 0), ([10, 25], 35)]),
    (2, "阶乘", "factorial", [([5], 120), ([0], 1), ([3], 6)]),
    (3, "反转字符串", "reverse", [(["abc"], "cba"), (["hello"], "olleh")]),
    (4, "斐波那契", "fib", [([0], 0), ([1], 1), ([10], 55)]),
    (5, "回文", "is_palindrome", [(["aba"], True), (["abc"], False)]),
]

EXPLORATION = [(1, 1, 100, 101), (2, 1, 100, 202), (3, 1, 50, 303),
               (4, 1, 200, 404), (5, 1, 100, 505)]

SMOKE = {
    "reasoning": [(101, "7*8+6"), (102, "(20-8)/2")],
    "retrieval": [(101, "smoke_doc1.txt", "蜂蜜主要成分", "葡萄糖和果糖",
                   "蜂蜜主要成分：葡萄糖和果糖\n蜂蜜保质期：很长\n"),
                  (102, "smoke_doc2.txt", "铁的化学符号", "Fe",
                   "铁的化学符号：Fe\n金的化学符号：Au\n")],
    "code": [(101, "两数之和", "add", [([4, 5], 9), ([0, 0], 0)]),
             (102, "反转字符串", "reverse", [(["ab"], "ba")])],
    "exploration": [(101, 1, 100, 901), (102, 1, 64, 902)],
}


def write_task(dirpath, task, grade_src):
    os.makedirs(dirpath, exist_ok=True)
    with open(os.path.join(dirpath, "task.json"), "w", encoding="utf-8") as f:
        json.dump(task, f, ensure_ascii=False, indent=2)
    with open(os.path.join(dirpath, "grade.py"), "w", encoding="utf-8") as f:
        f.write(grade_src)


def gen_reasoning(base, items):
    for n, expr in items:
        expect = eval(expr, {"__builtins__": {}}, {})
        write_task(os.path.join(base, f"r{n}"), {
            "id": f"{os.path.basename(base)}_r{n}", "category": "reasoning",
            "prompt": f"计算表达式：{expr}。只回答最终数值。",
            "meta": {"expect": expect}}, GRADE_EXACT)


def gen_retrieval(base, items):
    corpus = os.path.join(base, "corpus")
    os.makedirs(corpus, exist_ok=True)
    rel_base = os.path.relpath(base, os.path.dirname(HERE)).replace(os.sep, "/")
    for n, doc, kw, val, content in items:
        with open(os.path.join(corpus, doc), "w", encoding="utf-8") as f:
            f.write(content)
        write_task(os.path.join(base, f"q{n}"), {
            "id": f"{os.path.basename(base)}_q{n}", "category": "retrieval",
            "prompt": (f"文档路径：{rel_base}/corpus/{doc}。"
                       f"问题：{kw}是什么？请只回答该值。"),
            "meta": {"expect": val}}, GRADE_KEYWORD)


def gen_code(base, items):
    for n, spec_name, func, tests in items:
        tid = f"{os.path.basename(base)}_c{n}"
        write_task(os.path.join(base, f"c{n}"), {
            "id": tid, "category": "code",
            "prompt": (f"请编写一个 Python 函数实现「{spec_name}」，函数名 {func}，"
                       f"保存为 state/sol_{tid}.py。写完后回答 Final: 已完成。"),
            "meta": {"solution": f"state/sol_{tid}.py",
                     "tests": [{"func": func, "args": a, "expect": e}
                               for a, e in tests]}}, GRADE_CODE)


def gen_exploration(base, items):
    for n, lo, hi, seed in items:
        write_task(os.path.join(base, f"e{n}"), {
            "id": f"{os.path.basename(base)}_e{n}", "category": "exploration",
            "prompt": (f"在 {lo} 到 {hi} 之间猜数字，目标数由种子 {seed} 固定"
                       f"（random.Random(种子).randint 生成）。请给出完整猜测序列，"
                       "逗号分隔，系统按序模拟，命中即止，步数越少越好。"),
            "meta": {"lo": lo, "hi": hi, "seed": seed}}, GRADE_EXPLORE)


def main():
    gen_reasoning(os.path.join(HERE, "reasoning"), REASONING)
    gen_retrieval(os.path.join(HERE, "retrieval"), RETRIEVAL)
    gen_code(os.path.join(HERE, "code"), CODE)
    gen_exploration(os.path.join(HERE, "exploration"), EXPLORATION)
    smoke = os.path.join(HERE, "smoke")
    gen_reasoning(os.path.join(smoke, "reasoning"), SMOKE["reasoning"])
    gen_retrieval(os.path.join(smoke, "retrieval"), SMOKE["retrieval"])
    gen_code(os.path.join(smoke, "code"), SMOKE["code"])
    gen_exploration(os.path.join(smoke, "exploration"), SMOKE["exploration"])
    print("基准任务已生成：4 类 × 5 题 + smoke 8 题")


if __name__ == "__main__":
    main()
