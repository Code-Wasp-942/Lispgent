"""精确匹配判分：提取答案中的数值与期望值比较。"""
import re


def grade(answer, task):
    nums = re.findall(r"-?\d+\.?\d*", str(answer))
    if not nums:
        return 0.0
    expect = float(task["meta"]["expect"])
    try:
        return 1.0 if abs(float(nums[-1]) - expect) < 1e-6 else 0.0
    except ValueError:
        return 0.0
