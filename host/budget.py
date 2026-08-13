"""累计 token 预算。超限抛 BudgetExceeded，终止实验。"""


class BudgetExceeded(Exception):
    pass


class TokenBudget:
    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0

    def add(self, prompt_chars: int, completion_chars: int) -> int:
        """按字符数近似折算 token（4 字符 ≈ 1 token），累计并检查上限。"""
        tokens = max(1, (prompt_chars + completion_chars) // 4)
        self.used += tokens
        if self.used > self.limit:
            raise BudgetExceeded(
                f"token 预算超限：已用 {self.used} / 上限 {self.limit}，实验终止")
        return tokens
