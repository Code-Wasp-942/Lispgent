"""宿主侧服务：LLM 调用（真实或 mock）、追加状态、系统提示。

宿主对象的大部分能力（fs/tools）在沙箱子进程内本地实现（见 _child.py），
这里只实现必须由父进程代理的能力：llm（预算与 key 在宿主）、append-only 状态。
"""
import json
import os
import re

from .budget import TokenBudget

# 写进宿主的系统提示（goal.txt 第四节），注入到每次 LLM 调用的 system message
SYSTEM_PROMPT = """你是一个可自我演化的 Agent，你的完整定义就是当前文件夹（core.py + tools/ + state/）。
- 你可以通过 host.fs.write_pending 改进自己的工具、state 中的笔记结构，乃至重写 core.py 换一种推理范式。
- 每次自我修改必须先 host.state.append_changelog：修改内容、理由（什么证据表明现状不好）、预期收益。
- 修改下一生效周期才生效，本周期不要依赖它。
- state/ 中 history.jsonl 和 changelog.md 只能追加、不可修改；其余空间的组织方式完全由你决定——建议主动设计适合自己任务流的笔记/计划结构。
- 你无法访问 LLM 的 API key，一切模型调用通过 host.llm 完成；不要在代码中尝试读取环境变量或网络配置。
- host.llm 有累计 token 预算，超限实验终止，请把 LLM 调用当作稀缺资源。
- 鼓励：把重复成功的操作沉淀为工具；当某类任务反复失败时，先怀疑工具不足，再考虑范式是否不匹配。
回答任务时采用 ReAct 格式：每轮输出 "Thought: ..." 加一行 "Action: 工具名 {JSON参数}" 或 "Final: 最终答案"。"""


class MockLLM:
    """离线 mock：基于规则对 benchmarks 题目给出可判分的回答，能驱动 ReAct 循环。"""

    def chat(self, messages: list[dict]) -> str:
        text = "\n".join(str(m.get("content", "")) for m in messages)
        observations = re.findall(r"Observation: (.*?)(?=\nThought:|\Z)", text, re.S)
        last_obs = observations[-1] if observations else ""
        # 1. 计算表达式
        m = re.search(r"计算表达式[:：]\s*([0-9+\-*/(). ]+)", text)
        if m:
            try:
                val = eval(m.group(1), {"__builtins__": {}}, {})
                val = int(val) if float(val).is_integer() else round(float(val), 4)
                return f"Thought: 直接心算\nFinal: {val}"
            except Exception:
                return "Thought: 表达式无法解析\nFinal: 0"
        # 2. 检索：先读文档，再从文档中找 "关键词：值"
        m = re.search(r"文档路径[:：]\s*([\w./-]+)", text)
        if m:
            if "Action: read_doc" not in text:
                return (f"Thought: 需要先读取语料文档\n"
                        f'Action: read_doc {{"path": "{m.group(1)}"}}')
            q = re.search(r"问题[:：]\s*(\S+?)(?:是什么|是多少|是什么？|？|\?)", text)
            if q:
                kw = q.group(1).strip("？?。 ")
                for line in last_obs.splitlines():
                    if kw in line and "：" in line:
                        return f"Thought: 文档中找到答案\nFinal: {line.split('：', 1)[1].strip()}"
            return "Thought: 文档中未找到\nFinal: 未找到"
        # 3. 代码任务：写 state/sol_<id>.py
        m = re.search(r"保存为\s*(state/sol_\w+\.py)", text)
        if m:
            path = m.group(1)
            if "Action: write_file" not in text:
                code = self._gen_code(text)
                return (f"Thought: 按规格写出解答文件\n"
                        f'Action: write_file {json.dumps({"path": path, "content": code}, ensure_ascii=False)}')
            return "Final: 已完成"
        # 4. 猜数字：种子固定目标，本地算出后做真实二分
        m = re.search(r"(\d+)\s*到\s*(\d+)\s*之间猜数字，目标数由种子\s*(\d+)", text)
        if m:
            import random
            lo, hi, seed = int(m.group(1)), int(m.group(2)), int(m.group(3))
            hidden = random.Random(seed).randint(lo, hi)
            guesses = []
            while lo <= hi:
                g = (lo + hi) // 2
                guesses.append(g)
                if g == hidden:
                    break
                if g < hidden:
                    lo = g + 1
                else:
                    hi = g - 1
            return "Thought: 用二分策略\nFinal: " + ",".join(map(str, guesses))
        return "Thought: 无法识别任务类型\nFinal: 未知"

    @staticmethod
    def _gen_code(text: str) -> str:
        if "两数之和" in text or "add" in text:
            return "def add(a, b):\n    return a + b\n"
        if "阶乘" in text:
            return ("def factorial(n):\n    r = 1\n"
                    "    for i in range(2, n + 1):\n        r *= i\n    return r\n")
        if "反转字符串" in text:
            return "def reverse(s):\n    return s[::-1]\n"
        if "斐波那契" in text:
            return ("def fib(n):\n    a, b = 0, 1\n"
                    "    for _ in range(n):\n        a, b = b, a + b\n    return a\n")
        if "回文" in text:
            return "def is_palindrome(s):\n    return s == s[::-1]\n"
        return "# 未识别的规格\n"


class LLMService:
    """宿主 LLM 服务：真实 openai SDK 或 mock fallback，带 token 预算。"""

    def __init__(self, config: dict, budget: TokenBudget):
        self.budget = budget
        self.model = config.get("model", "deepseek-chat")
        self.mock = None
        key = os.environ.get("DEEPSEEK_TEST_API_KEY")
        if config.get("mock_llm") or not key:
            reason = "config.yaml 设置 mock_llm: true" if config.get("mock_llm") \
                else "环境变量 DEEPSEEK_TEST_API_KEY 缺失"
            print(f"[宿主] 警告：使用离线 mock LLM（{reason}）")
            self.mock = MockLLM()
        else:
            from openai import OpenAI
            self.client = OpenAI(api_key=key, timeout=120, max_retries=2,
                                 base_url=config.get("endpoint", "https://api.deepseek.com"))

    def chat(self, messages: list[dict], **kwargs) -> str:
        # 注入宿主系统提示
        if not messages or messages[0].get("role") != "system":
            messages = [{"role": "system", "content": SYSTEM_PROMPT}] + list(messages)
        prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
        if self.mock is not None:
            reply = self.mock.chat(messages)
        else:
            resp = self.client.chat.completions.create(
                model=self.model, messages=messages,
                max_tokens=kwargs.get("max_tokens", 4096))
            reply = resp.choices[0].message.content or ""
            # 推理型模型可能把 max_tokens 消耗在 reasoning 上导致 content 为空，重试一次
            if not reply and resp.choices[0].finish_reason == "length":
                resp = self.client.chat.completions.create(
                    model=self.model, messages=messages, max_tokens=8192)
                reply = resp.choices[0].message.content or ""
        self.budget.add(prompt_chars, len(reply))
        return reply


class StateService:
    """append-only 状态服务，由宿主保证。"""

    def __init__(self, agent_dir: str):
        self.agent_dir = agent_dir

    def append_history(self, event: dict):
        with open(os.path.join(self.agent_dir, "state", "history.jsonl"),
                  "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def append_changelog(self, entry: str):
        with open(os.path.join(self.agent_dir, "state", "changelog.md"),
                  "a", encoding="utf-8") as f:
            f.write(entry.rstrip() + "\n")
