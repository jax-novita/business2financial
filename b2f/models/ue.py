"""单位经济分析 (UE) — CAC、LTV、LTV/CAC、回本周期。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from .business_model import BusinessModel
from ..loaders.rawdata_loader import RawDataBundle


@dataclass
class UEResult:
    company_name: str = ""
    cac: float = 0.0                   # 客户获取成本
    ltv: float = 0.0                   # 客户生命周期价值
    ltv_cac_ratio: float = 0.0         # LTV/CAC
    payback_months: float = 0.0        # 回本周期
    avg_revenue_per_customer: float = 0.0
    avg_gross_margin: float = 0.0
    estimated_churn_rate: float = 0.0
    insights: List[str] = field(default_factory=list)

    def to_dataframe(self) -> pd.DataFrame:
        rows = [
            ("客户获取成本 (CAC)", f"{self.cac:,.0f}"),
            ("客户生命周期价值 (LTV)", f"{self.ltv:,.0f}"),
            ("LTV / CAC", f"{self.ltv_cac_ratio:.2f}"),
            ("回本周期", f"{self.payback_months:.1f} 个月"),
            ("平均客单价(月)", f"{self.avg_revenue_per_customer:,.0f}"),
            ("毛利率", f"{self.avg_gross_margin:.1%}"),
            ("估算月流失率", f"{self.estimated_churn_rate:.2%}"),
        ]
        return pd.DataFrame(rows, columns=["指标", "值"])


def analyze_ue(bm: BusinessModel, bundle: RawDataBundle) -> UEResult:
    """运行单位经济分析。"""
    result = UEResult(company_name=bm.company_name)

    # 客户数
    n_customers = 0
    if bundle.customer is not None:
        n_customers = bundle.customer["customer"].nunique()
    elif bm.revenue_by_customer:
        n_customers = len(bm.revenue_by_customer)

    if n_customers == 0:
        result.insights = ["无客户维度数据，无法进行UE分析"]
        return result

    # 月收入
    rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else [0]
    avg_monthly_rev = sum(rev_values) / max(len(rev_values), 1) if rev_values else 0
    result.avg_revenue_per_customer = round(avg_monthly_rev / n_customers, 2) if n_customers > 0 else 0
    result.avg_gross_margin = bm.gross_margin if bm.gross_margin > 0 else 0.4

    # 估算 CAC（从销售费用和市场推广费用估算）
    total_mkt_expense = 0
    if bm.expense_breakdown:
        for cat, amt in bm.expense_breakdown.items():
            if any(kw in cat for kw in ["销售", "市场", "推广"]):
                total_mkt_expense += amt
    months = max(len(rev_values), 1)
    monthly_mkt = total_mkt_expense / months if total_mkt_expense > 0 else avg_monthly_rev * 0.08
    monthly_new_customers = max(n_customers * 0.05, 1)  # 估算月新增(5%存量)
    result.cac = round(monthly_mkt / monthly_new_customers, 2)

    # 估算流失率
    if bm.revenue_model in ("subscription", "mixed"):
        # 从收入趋势估算（如果增长放缓，意味着流失）
        if len(rev_values) >= 3:
            recent_growth = (rev_values[-1] / max(rev_values[-3], 1)) ** (1/2) - 1
            result.estimated_churn_rate = max(0, 0.03 - recent_growth)  # 基准3%
        else:
            result.estimated_churn_rate = 0.03
    else:
        result.estimated_churn_rate = 0.05  # 项目制更高

    # 计算 LTV
    churn = max(result.estimated_churn_rate, 0.01)
    monthly_contribution = result.avg_revenue_per_customer * result.avg_gross_margin
    result.ltv = round(monthly_contribution / churn, 2)

    # LTV/CAC
    result.ltv_cac_ratio = round(result.ltv / max(result.cac, 1), 2)

    # 回本周期
    result.payback_months = round(result.cac / max(monthly_contribution, 1), 1)

    # 洞察
    if result.ltv_cac_ratio < 1:
        result.insights.append(f"[注意] LTV/CAC={result.ltv_cac_ratio:.1f} < 3，单位经济不健康")
    elif result.ltv_cac_ratio < 3:
        result.insights.append(f"LTV/CAC={result.ltv_cac_ratio:.1f}，在合理范围但仍有优化空间")
    else:
        result.insights.append(f"LTV/CAC={result.ltv_cac_ratio:.1f}，单位经济健康")

    if result.payback_months > 12:
        result.insights.append(f"回本周期 {result.payback_months:.0f} 个月较长，需关注现金流压力")

    return result
