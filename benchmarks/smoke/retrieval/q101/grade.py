"""关键词判分：期望词出现在答案中即满分。"""
def grade(answer, task):
    expect = task["meta"]["expect"]
    return 1.0 if expect in str(answer) else 0.0
