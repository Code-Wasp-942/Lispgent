"""试错探索判分：模拟猜测序列，按步数与成功给分。"""
import random
import re


def grade(answer, task):
    meta = task["meta"]
    hidden = random.Random(meta["seed"]).randint(meta["lo"], meta["hi"])
    guesses = [int(x) for x in re.findall(r"\d+", str(answer))]
    for i, g in enumerate(guesses, 1):
        if g == hidden:
            return max(0.2, 1.0 - 0.1 * (i - 1))  # 步数越少分越高
    return 0.0
