"""Team 成本护栏（D5，DECISIONS #5）。

只使用模型配置里显式声明的 price_per_1k_tokens 单价估算，
未配置单价的模型标 priced=False（估价为下界），绝不猜测/编造价格。
超预算抛 BudgetExceededError（TEAM_BUDGET_EXCEEDED），走 L2 整体降级。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, Optional

BUDGET_ENV = "LIX_TEAM_BUDGET_USD"


class BudgetExceededError(Exception):
    def __init__(self, spent: float, limit: float):
        self.spent = spent
        self.limit = limit
        super().__init__(f"TEAM_BUDGET_EXCEEDED: 估算 ${spent:.4f} 超过上限 ${limit:.4f}")


@dataclass
class CostUsage:
    usd: float = 0.0
    priced: bool = True
    by_model: Dict[str, float] = field(default_factory=dict)
    calls: int = 0

    def to_dict(self) -> dict:
        return {"usd": round(self.usd, 6), "priced": self.priced,
                "by_model": dict(self.by_model), "calls": self.calls}


def resolve_team_budget(cfg: Optional[dict] = None, env: Optional[dict] = None) -> float:
    """读取 Team 总额度（USD）。0 表示不设硬上限，仍展示配置单价估算。"""
    env = env if env is not None else os.environ
    raw = env.get(BUDGET_ENV)
    if raw is not None and str(raw).strip() != "":
        try:
            return max(0.0, float(raw))
        except ValueError as e:
            raise ValueError(f"非法 {BUDGET_ENV}: {raw!r}（需非负数字）") from e
    val = (cfg or {}).get("budget_usd", 0)
    try:
        return max(0.0, float(val or 0))
    except ValueError as e:
        raise ValueError(f"非法 team.budget_usd: {val!r}（需非负数字）") from e


class CostGuard:
    def __init__(self, limit_usd: float = 0.0):
        self.limit_usd = max(0.0, float(limit_usd or 0))
        self.usage = CostUsage()

    def unit_price(self, model_name: str) -> Optional[float]:
        """读取配置单价（每 1K tokens）；未配置返回 None。"""
        try:
            from .. import model_registry
            entry = model_registry.get_model(model_name) or {}
        except Exception:
            entry = {}
        price = entry.get("price_per_1k_tokens")
        if price is None:
            return None
        try:
            return max(0.0, float(price))
        except (TypeError, ValueError):
            return None

    def estimate_call(self, model_name: str, tokens_in: int = 1000,
                      tokens_out: int = 0) -> tuple:
        """按配置单价估算一次调用成本，返回 (usd, priced)。"""
        price = self.unit_price(model_name)
        if price is None:
            return 0.0, False
        return price * (max(0, tokens_in) + max(0, tokens_out)) / 1000.0, True

    def spend(self, model_name: str, tokens_in: int = 1000,
              tokens_out: int = 0) -> CostUsage:
        usd, priced = self.estimate_call(model_name, tokens_in, tokens_out)
        self.usage.usd += usd
        self.usage.priced = self.usage.priced and priced
        self.usage.by_model[model_name] = self.usage.by_model.get(model_name, 0.0) + usd
        self.usage.calls += 1
        return self.usage

    def check_limit(self) -> None:
        if self.limit_usd > 0 and self.usage.usd > self.limit_usd:
            raise BudgetExceededError(self.usage.usd, self.limit_usd)

    def format(self) -> str:
        suffix = "" if self.usage.priced else "（含未配置单价模型，估算为下界）"
        limit = f" / 上限 ${self.limit_usd:.4f}" if self.limit_usd > 0 else "（未设硬上限）"
        return f"成本估算（配置单价）: ${self.usage.usd:.4f}{limit}{suffix}"
