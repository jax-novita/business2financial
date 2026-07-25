"""本量利分析 (CVP) — 盈亏平衡点、安全边际、目标利润测算。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from .business_model import BusinessModel
from ..loaders.rawdata_loader import RawDataBundle


@dataclass
class CVPResult:
    company_name: str = ""
    break_even_revenue: float = 0.0       # 盈亏平衡收入
    break_even_units: float = 0.0         # 盈亏平衡销量（如适用）
    margin_of_safety: float = 0.0         # 安全边际率
    fixed_cost: float = 0.0               # 固定成本
    variable_cost_ratio: float = 0.0      # 变动成本率
    contribution_margin_ratio: float = 0.0 # 边际贡献率
    operating_leverage: float = 0.0       # 经营杠杆
    target_profit_revenue: Dict[str, float] = field(default_factory=dict)
    insights: List[str] = field(default_factory=list)

    def to_dataframe(self) -> pd.DataFrame:
        rows = [
            ("盈亏平衡点(收入)", f"{self.break_even_revenue:,.0f}"),
            ("盈亏平衡点(销量)", f"{self.break_even_units:.0f}" if self.break_even_units > 0 else "N/A"),
            ("安全边际率", f"{self.margin_of_safety:.1%}"),
            ("固定成本", f"{self.fixed_cost:,.0f}"),
            ("变动成本率", f"{self.variable_cost_ratio:.1%}"),
            ("边际贡献率", f"{self.contribution_margin_ratio:.1%}"),
            ("经营杠杆系数", f"{self.operating_leverage:.2f}"),
        ]
        for target, rev in self.target_profit_revenue.items():
            rows.append((f"目标利润 {target}", f"{rev:,.0f}"))
        return pd.DataFrame(rows, columns=["指标", "值"])


def analyze_cvp(bm: BusinessModel, bundle: RawDataBundle) -> CVPResult:
    """运行本量利分析。"""
    result = CVPResult(company_name=bm.company_name)

    # 计算总收入和总成本
    rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else [0]
    total_revenue = sum(rev_values) if rev_values else 0
    avg_monthly_rev = total_revenue / max(len(rev_values), 1)

    # 从费用表估算固定/变动成本
    total_expense = sum(bm.expense_breakdown.values()) if bm.expense_breakdown else 0

    # 成本结构拆分
    cogs_values = list(bm.cogs_monthly.values()) if bm.cogs_monthly else [0]
    total_cogs = sum(cogs_values)

    # 变动成本 = COGS + 变动费用（销售费用、市场推广估算为变动）
    variable_cogs = total_cogs
    variable_expense = 0
    fixed_expense = 0
    if bm.expense_breakdown:
        for cat, amt in bm.expense_breakdown.items():
            if any(kw in cat for kw in ["销售", "市场", "推广", "差旅", "物流"]):
                variable_expense += amt * 0.7  # 70% 可变
                fixed_expense += amt * 0.3
            else:
                fixed_expense += amt  # 研发、管理为固定

    total_variable = variable_cogs + variable_expense
    total_fixed = fixed_expense

    if total_revenue > 0:
        variable_cost_ratio = total_variable / total_revenue
        contribution_ratio = 1 - variable_cost_ratio

        result.fixed_cost = round(total_fixed / max(len(rev_values), 1), 2)
        result.variable_cost_ratio = round(variable_cost_ratio, 4)
        result.contribution_margin_ratio = round(contribution_ratio, 4)

        # 盈亏平衡点
        if contribution_ratio > 0:
            be_revenue = total_fixed / max(len(rev_values), 1) / contribution_ratio
            result.break_even_revenue = round(be_revenue, 2)
            result.margin_of_safety = round((avg_monthly_rev - be_revenue) / max(avg_monthly_rev, 1), 4)

            # 经营杠杆
            op_profit = avg_monthly_rev - (total_variable + total_fixed) / max(len(rev_values), 1)
            if op_profit > 0:
                contribution = avg_monthly_rev * contribution_ratio
                result.operating_leverage = round(contribution / op_profit, 2)

            # 目标利润
            for target_name, target_value in [("+10%", avg_monthly_rev * 1.1), ("+20%", avg_monthly_rev * 1.2)]:
                needed_rev = (result.fixed_cost + target_value) / contribution_ratio if contribution_ratio > 0 else 0
                result.target_profit_revenue[target_name] = round(needed_rev, 2)

        # 洞察
        if result.margin_of_safety < 0:
            result.insights.append(f"[注意] 当前收入低于盈亏平衡点，安全边际为负 ({result.margin_of_safety:.1%})")
        elif result.margin_of_safety < 0.2:
            result.insights.append(f"安全边际率 {result.margin_of_safety:.1%}，处于盈亏平衡边缘")
        else:
            result.insights.append(f"安全边际率 {result.margin_of_safety:.1%}，经营安全")

        if result.operating_leverage > 3:
            result.insights.append(f"经营杠杆系数 {result.operating_leverage:.1f}，收入波动对利润影响较大")

    return result
