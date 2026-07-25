"""预算执行看板 — 预算执行率、累计偏差、分科目剩余预算。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from .business_model import BusinessModel
from ..loaders.rawdata_loader import RawDataBundle


@dataclass
class BudgetDashboardResult:
    company_name: str = ""
    execution_rate: float = 0.0
    total_budget: float = 0.0
    total_actual: float = 0.0
    total_variance: float = 0.0
    by_category: List[Dict[str, Any]] = field(default_factory=list)
    monthly_execution: Dict[str, Dict[str, float]] = field(default_factory=dict)
    insights: List[str] = field(default_factory=list)

    def summary_dataframe(self) -> pd.DataFrame:
        rows = [
            ("预算总额", f"{self.total_budget:,.0f}"),
            ("实际发生", f"{self.total_actual:,.0f}"),
            ("差异", f"{self.total_variance:+,.0f}"),
            ("预算执行率", f"{self.execution_rate:.1%}"),
        ]
        return pd.DataFrame(rows, columns=["指标", "值"])

    def category_dataframe(self) -> pd.DataFrame:
        if not self.by_category:
            return pd.DataFrame()
        return pd.DataFrame(self.by_category)


def analyze_budget(bm: BusinessModel, bundle: RawDataBundle) -> BudgetDashboardResult:
    """运行预算执行分析。"""
    result = BudgetDashboardResult(company_name=bm.company_name)

    if bundle.budget is None or bundle.budget.empty:
        result.insights = ["无预算数据，无法分析"]
        return result

    df = bundle.budget.copy()
    if "date" in df.columns:
        df["_month"] = pd.to_datetime(df["date"], errors="coerce").dt.to_period("M").astype(str)

    # 预算按类别汇总
    cat_col = "category" if "category" in df.columns else None
    amt_col = "amount" if "amount" in df.columns else None
    if cat_col is None or amt_col is None:
        result.insights = ["预算表缺少 category 或 amount 列"]
        return result

    budget_by_cat = df.groupby(cat_col)[amt_col].sum()

    # 实际数据（从 bundle 中获取各类型的实际发生）
    actual_data = {}
    if bundle.expense is not None and amt_col in bundle.expense.columns:
        if cat_col in bundle.expense.columns:
            actual_exp = bundle.expense.groupby(cat_col)[amt_col].sum()
            for cat, amt in actual_exp.items():
                actual_data[cat] = amt

    if bundle.sales is not None and amt_col in bundle.sales.columns:
        actual_data["revenue"] = bundle.sales[amt_col].sum()
    if bundle.cost is not None and amt_col in bundle.cost.columns:
        actual_data["cogs"] = bundle.cost[amt_col].sum()

    # 按类别汇总
    by_cat = []
    total_budget = 0.0
    total_actual = 0.0

    for cat, budget_amt in budget_by_cat.items():
        actual_amt = actual_data.get(cat, 0)
        variance = actual_amt - budget_amt
        rate = actual_amt / max(budget_amt, 1)
        total_budget += budget_amt
        total_actual += actual_amt
        by_cat.append({
            "科目": cat,
            "预算金额": round(budget_amt, 2),
            "实际金额": round(actual_amt, 2),
            "差异": round(variance, 2),
            "执行率": round(rate, 4),
        })

    result.by_category = sorted(by_cat, key=lambda x: abs(x["差异"]), reverse=True)
    result.total_budget = round(total_budget, 2)
    result.total_actual = round(total_actual, 2)
    result.total_variance = round(total_actual - total_budget, 2)
    result.execution_rate = round(total_actual / max(total_budget, 1), 4)

    # 月度执行趋势
    if "_month" in df.columns:
        budget_monthly = df.groupby("_month")[amt_col].sum()
        for m in sorted(budget_monthly.index):
            result.monthly_execution[m] = {"预算": round(budget_monthly.get(m, 0), 2)}

    # 洞察
    if result.execution_rate > 1.1:
        result.insights.append(f"总执行率 {result.execution_rate:.0%}，超预算 {result.total_variance:+,.0f}")
    elif result.execution_rate < 0.8:
        result.insights.append(f"总执行率 {result.execution_rate:.0%}，低于预算")

    for item in result.by_category[:3]:
        if item["执行率"] > 1.2:
            result.insights.append(f"[{item['科目']}] 执行率 {item['执行率']:.0%}，超预算 {item['差异']:+,.0f}")

    return result
