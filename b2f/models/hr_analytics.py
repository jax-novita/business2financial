"""人效分析 — 人均创收/创利、人效趋势、人工成本结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from .business_model import BusinessModel
from ..loaders.rawdata_loader import RawDataBundle


@dataclass
class HRAnalyticsResult:
    company_name: str = ""
    avg_headcount: int = 0
    revenue_per_head: float = 0.0
    profit_per_head: float = 0.0
    labor_cost_ratio: float = 0.0
    monthly_trend: Dict[str, Dict[str, float]] = field(default_factory=dict)
    insights: List[str] = field(default_factory=list)

    def to_dataframe(self) -> pd.DataFrame:
        rows = [
            ("平均人数", self.avg_headcount),
            ("人均月创收", f"{self.revenue_per_head:,.0f}"),
            ("人均月创利", f"{self.profit_per_head:,.0f}"),
            ("人工成本占比", f"{self.labor_cost_ratio:.1%}"),
        ]
        return pd.DataFrame(rows, columns=["指标", "值"])

    def trend_dataframe(self) -> pd.DataFrame:
        """人效趋势（横向：月份为列）。"""
        if not self.monthly_trend:
            return pd.DataFrame()
        metrics = ["人数", "人均创收"]
        rows_list = []
        for metric in metrics:
            row_data = {}
            for month, vals in sorted(self.monthly_trend.items()):
                row_data[month] = vals.get(metric, 0)
            rows_list.append({"指标": metric, **row_data})
        return pd.DataFrame(rows_list)


def analyze_hr(bm: BusinessModel, bundle: RawDataBundle) -> HRAnalyticsResult:
    """运行人效分析。"""
    result = HRAnalyticsResult(company_name=bm.company_name)

    # 从 business model 获取数据
    result.avg_headcount = bm.avg_headcount or 0
    result.revenue_per_head = bm.revenue_per_head or 0

    # 计算人均创利
    rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else []
    total_rev = sum(rev_values) if rev_values else 0
    total_cogs = sum(bm.cogs_monthly.values()) if bm.cogs_monthly else 0
    total_exp = sum(bm.expense_breakdown.values()) if bm.expense_breakdown else 0
    months = max(len(rev_values), 1)
    avg_head = max(result.avg_headcount, 1)

    monthly_profit = (total_rev - total_cogs - total_exp) / months
    result.profit_per_head = round(monthly_profit / avg_head, 2) if avg_head > 0 else 0

    # 人工成本占比
    if bm.expense_breakdown:
        labor_related = sum(
            v for k, v in bm.expense_breakdown.items()
            if any(kw in k for kw in ["工资", "薪酬", "人力", "社保", "福利"])
        )
        if labor_related == 0:
            labor_related = total_exp * 0.55  # 估算55%为人工
        result.labor_cost_ratio = round(labor_related / max(total_rev, 1), 4)

    # 月度趋势
    if bundle.headcount is not None and "date" in bundle.headcount.columns and "headcount" in bundle.headcount.columns:
        hc_df = bundle.headcount.copy()
        hc_df["_month"] = pd.to_datetime(hc_df["date"]).dt.to_period("M").astype(str)
        monthly_hc = hc_df.groupby("_month")["headcount"].mean()

        # 从 sales 计算月度收入
        if bundle.sales is not None and "date" in bundle.sales.columns:
            s_df = bundle.sales.copy()
            s_df["_month"] = pd.to_datetime(s_df["date"]).dt.to_period("M").astype(str)
            monthly_rev = s_df.groupby("_month")["amount"].sum() if "amount" in s_df.columns else pd.Series(dtype=float)

            for m in sorted(set(list(monthly_hc.index) + list(monthly_rev.index))):
                hc = monthly_hc.get(m, 0)
                rev = monthly_rev.get(m, 0)
                if hc > 0:
                    result.monthly_trend[m] = {
                        "人数": round(hc, 0),
                        "人均创收": round(rev / hc, 2) if hc > 0 else 0,
                    }

    # 洞察
    if result.revenue_per_head < 10000:
        result.insights.append(f"人均创收 {result.revenue_per_head:,.0f} 偏低，需关注人效")
    elif result.revenue_per_head > 50000:
        result.insights.append(f"人均创收 {result.revenue_per_head:,.0f}，人效较高")

    if result.labor_cost_ratio > 0.5:
        result.insights.append(f"人工成本占比 {result.labor_cost_ratio:.1%} 偏高")

    return result
