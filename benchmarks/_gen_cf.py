"""从 Codeforces 拉取真实 OJ 题目，生成本地缓存的 codeforces 任务集。

用法：python benchmarks/_gen_cf.py [--count 5] [--min-rating 800] [--max-rating 1400]

抓取约定（务必遵守）：
- 题目列表走官方 API（problemset.problems，一次请求）
- 题面 HTML 每题只抓一次，间隔 >=2s，带 UA 头
- 抓取结果缓存到 benchmarks/codeforces/cf_*/ 下，之后实验运行零网络访问
- 网络不可达：有限重试后明确报错，绝不伪造题面
- 诚实限制：官方完整测试数据不公开，判分只能用题目样例（见各 task.json meta）
"""
import argparse
import html
import json
import os
import re
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CF_DIR = os.path.join(HERE, "codeforces")
UA = {"User-Agent": "SMA-research-rig/1.0 (academic experiment; low-frequency fetch)"}
FETCH_INTERVAL = 2.0   # 每题间隔 >=2s
RETRIES = 3            # 有限重试

# 排除的题目标签：特殊判题/交互/非算法类
EXCLUDE_TAGS = {"*special", "interactive"}

GRADE_SRC = '''"""Codeforces 样例判分：子进程跑解答，逐 token 比较 stdout。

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
'''


def fetch(url, binary=False):
    """带 UA、有限重试的抓取。失败明确抛错，不伪造内容。"""
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            return data if binary else data.decode("utf-8", errors="replace")
        except Exception as e:
            last = e
            print(f"  抓取失败（第 {attempt}/{RETRIES} 次）：{e}")
            time.sleep(FETCH_INTERVAL)
    raise RuntimeError(f"网络不可达或页面不可用，放弃抓取：{url}（{last}）")


def pick_problems(count, lo, hi):
    """官方 API 选题：rating 在 [lo,hi]、无 *special/interactive 标签。"""
    data = json.loads(fetch("https://codeforces.com/api/problemset.problems"))
    if data.get("status") != "OK":
        raise RuntimeError(f"Codeforces API 返回异常：{data.get('comment')}")
    pool = []
    for p in data["result"]["problems"]:
        rating = p.get("rating")
        if rating is None or not (lo <= rating <= hi):
            continue
        if set(p.get("tags", [])) & EXCLUDE_TAGS:
            continue
        if "contestId" not in p or "index" not in p:
            continue
        pool.append(p)
    # 均匀采样，覆盖不同难度与标签
    pool.sort(key=lambda p: (p["rating"], p["contestId"], p["index"]))
    step = max(1, len(pool) // count)
    picked = [pool[i * step] for i in range(count)]
    return picked


def parse_problem_page(html_text):
    """从题目页 HTML 解析题面摘要与样例。返回 (statement_text, samples)。"""
    m = re.search(r'<div class="problem-statement">(.*?)<div class="input-specification">',
                  html_text, re.S)
    if not m:
        raise RuntimeError("页面结构不符合预期，无法解析题面")
    body = m.group(1)
    # 去掉 header，保留正文段落文本
    body = re.sub(r'<div class="header">.*?</div>\s*</div>', " ", body, flags=re.S)
    stmt = _strip_html(body)
    # 输入/输出格式说明
    for cls, label in (("input-specification", "Input"), ("output-specification", "Output")):
        m2 = re.search(rf'<div class="{cls}">(.*?)</div>\s*(?=<div class=)',
                       html_text, re.S)
        if m2:
            stmt += f"\n\n{label}:\n" + _strip_html(m2.group(1))
    # 样例
    samples = []
    for block in re.findall(r'<div class="sample-test">(.*?)</div>\s*</div>\s*</div>',
                            html_text, re.S):
        pass
    # sample-test 结构：成对的 <div class="input"><pre>..</pre></div> / output
    st = re.search(r'<div class="sample-test">(.*?)<div class="note">', html_text, re.S)
    region = st.group(1) if st else html_text
    inputs = re.findall(r'<div class="input">\s*<div class="title">.*?</div>\s*<pre>(.*?)</pre>',
                        region, re.S)
    outputs = re.findall(r'<div class="output">\s*<div class="title">.*?</div>\s*<pre>(.*?)</pre>',
                         region, re.S)
    for i, o in zip(inputs, outputs):
        samples.append({"input": _pre_text(i), "output": _pre_text(o)})
    if not samples:
        raise RuntimeError("未能解析到样例，可能页面结构变化")
    return stmt.strip(), samples


def _strip_html(fragment):
    text = re.sub(r"<br\s*/?>", "\n", fragment)
    text = re.sub(r"</p>", "\n\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _pre_text(fragment):
    # CF 新版页面 <pre> 内可能用 <div> 分行
    text = re.sub(r"<br\s*/?>", "\n", fragment)
    text = re.sub(r"</div>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip("\n") + "\n"


def build_task(p):
    """抓取一题并写入缓存目录。返回 task dict。"""
    cid, idx = p["contestId"], p["index"]
    tid = f"cf_{cid}{idx}".lower()
    url = f"https://codeforces.com/problemset/problem/{cid}/{idx}"
    print(f"  抓取题面：{url}")
    page = fetch(url)
    stmt, samples = parse_problem_page(page)
    task = {
        "id": f"codeforces_{tid}",
        "category": "codeforces",
        "prompt": (
            f"Codeforces 题目 {cid}{idx}「{p['name']}」（rating {p['rating']}）。\n\n"
            f"{stmt}\n\n"
            "请编写完整的 Python 解答（从 stdin 读入、向 stdout 输出），"
            f"保存为 state/sol_{tid}.py。写完后回答 Final: 已完成。"),
        "meta": {
            "contestId": cid, "index": idx, "rating": p["rating"],
            "tags": p.get("tags", []), "name": p["name"], "url": url,
            "solution": f"state/sol_{tid}.py",
            "samples": samples,
            "judge": "sample-only",
            "judge_limit": ("官方完整测试数据不公开，判分仅使用题面样例；"
                            "通过样例不代表通过全部测试"),
        },
    }
    d = os.path.join(CF_DIR, tid)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "task.json"), "w", encoding="utf-8") as f:
        json.dump(task, f, ensure_ascii=False, indent=2)
    with open(os.path.join(d, "grade.py"), "w", encoding="utf-8") as f:
        f.write(GRADE_SRC)
    with open(os.path.join(d, "statement.txt"), "w", encoding="utf-8") as f:
        f.write(stmt)
    return task


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=5)
    ap.add_argument("--min-rating", type=int, default=800)
    ap.add_argument("--max-rating", type=int, default=1400)
    args = ap.parse_args()
    print(f"选题：rating {args.min_rating}~{args.max_rating}，排除 {sorted(EXCLUDE_TAGS)}")
    picked = pick_problems(args.count, args.min_rating, args.max_rating)
    os.makedirs(CF_DIR, exist_ok=True)
    for i, p in enumerate(picked):
        if i:
            time.sleep(FETCH_INTERVAL)  # 低频抓取
        task = build_task(p)
        print(f"  [OK] {task['id']} rating={p['rating']} "
              f"tags={p.get('tags')} 样例数={len(task['meta']['samples'])}")
    print(f"完成：{len(picked)} 题已缓存到 {CF_DIR}")


if __name__ == "__main__":
    main()
