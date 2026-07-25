"""滚动回测与差异分析模块。

基于 BusinessModel + 年度预算，生成：
  - 滚动预测（从最近实际数据外推）
  - 预算 vs 实际 vs 滚动预测 三方对比
  - 差异分析（金额差异、百分比差异、有利/不利判定）
  - 月度与累计差异汇总
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from ..config import Config
from .business_model import BusinessModel
from .financial_model import FinancialModelBuilder

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class VarianceRow:
    """单行差异记录。"""
    month: str
    metric: str
    actual: float
    budget: float
    forecast: float
    variance_vs_budget: float        # actual - budget
    variance_pct_vs_budget: float    # (actual - budget) / budget
    variance_vs_forecast: float
    variance_pct_vs_forecast: float
    flag: str                        # favorable / unfavorable / neutral

@dataclass
class RollingForecastResult:
    """滚动回测结果。"""
    company_name: str = ""
    rolling_months: int = 12
    actual_months: List[str] = field(default_factory=list)
    forecast_months: List[str] = field(default_factory=list)

    # 三方对比明细
    comparison_rows: List[Dict[str, Any]] = field(default_factory=list)

    # 累计差异汇总
    cumulative_summary: Dict[str, Any] = field(default_factory=dict)

    # 差异分析洞察
    insights: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def comparison_dataframe(self) -> pd.DataFrame:
        if not self.comparison_rows:
            return pd.DataFrame()
        return pd.DataFrame(self.comparison_rows)

    def summary_dataframe(self) -> pd.DataFrame:
        if not self.cumulative_summary:
            return pd.DataFrame()
        return pd.DataFrame(
            [(k, v) for k, v in self.cumulative_summary.items()],
            columns=["指标", "值"],
        )

# ---------------------------------------------------------------------------
# 滚动回测引擎
# ---------------------------------------------------------------------------

class RollingForecastEngine:
    """滚动回测 + 差异分析。"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config()
        self.fm_builder = FinancialModelBuilder(self.config)

    def run(
        self,
        bm: BusinessModel,
        budget_df: Optional[pd.DataFrame] = None,
        actual_months: int = 6,
        rolling_months: int = 6,
    ) -> RollingForecastResult:
        """执行滚动回测。

        Parameters
        ----------
        bm : BusinessModel
            商业模式分析结果。
        budget_df : DataFrame, optional
            年度预算数据，需含 date / category / amount 列。
        actual_months : int
            已有实际数据的月数（从最近往前数）。
        rolling_months : int
            滚动预测的月数。
        """
        result = RollingForecastResult(
            company_name=bm.company_name,
            rolling_months=rolling_months,
        )

        # ---- 提取实际月度数据 ----
        rev_monthly = bm.revenue_monthly  # dict: "YYYY-MM" -> float
        cogs_monthly = bm.cogs_monthly    # dict: "YYYY-MM" -> float

        all_months = sorted(rev_monthly.keys()) if rev_monthly else []
        if len(all_months) == 0:
            result.insights = ["[注意] 无实际收入数据，无法进行滚动回测。"]
            return result

        actual_keys = all_months[-actual_months:] if len(all_months) >= actual_months else all_months
        result.actual_months = actual_keys

        # ---- 滚动预测 ----
        fm = self.fm_builder.build(bm, forecast_months=rolling_months)
        forecast_keys = sorted(fm.monthly_pl.keys())
        result.forecast_months = forecast_keys

        # ---- 预算数据处理 ----
        budget_monthly: Dict[str, Dict[str, float]] = {}
        if budget_df is not None and not budget_df.empty:
            bdf = budget_df.copy()
            bdf["date"] = pd.to_datetime(bdf["date"], errors="coerce")
            bdf["_month"] = bdf["date"].dt.to_period("M").astype(str)
            for cat, group in bdf.groupby("category"):
                cat_monthly = group.groupby("_month")["amount"].sum()
                for m, v in cat_monthly.items():
                    if m not in budget_monthly:
                        budget_monthly[m] = {}
                    budget_monthly[m][cat] = float(v)

        # ---- 构建三方对比 ----
        comparison: List[Dict[str, Any]] = []

        all_compare_months = sorted(set(actual_keys + forecast_keys))

        for m in all_compare_months:
            actual_rev = rev_monthly.get(m, 0)
            actual_cogs = cogs_monthly.get(m, 0)
            actual_gp = actual_rev - actual_cogs

            fc_row = fm.monthly_pl.get(m, {})
            forecast_rev = fc_row.get("revenue", 0)
            forecast_cogs = fc_row.get("cogs", 0)
            forecast_gp = fc_row.get("gross_profit", 0)

            b_row = budget_monthly.get(m, {})
            budget_rev = b_row.get("revenue", 0)
            budget_cogs = b_row.get("cogs", 0)
            budget_gp = budget_rev - budget_cogs

            # 收入行
            comparison.append(self._make_row(m, "收入", actual_rev, budget_rev, forecast_rev))
            # 成本行
            comparison.append(self._make_row(m, "成本", actual_cogs, budget_cogs, forecast_cogs, cost_flag=True))
            # 毛利行
            comparison.append(self._make_row(m, "毛利", actual_gp, budget_gp, forecast_gp))

        result.comparison_rows = comparison

        # ---- 累计差异汇总 ----
        result.cumulative_summary = self._cumulative_summary(actual_keys, rev_monthly, cogs_monthly, budget_monthly, fm)

        # ---- 洞察 ----
        result.insights = self._generate_insights(result, actual_keys, rev_monthly, budget_monthly)

        return result

    def _make_row(
        self, month: str, metric: str,
        actual: float, budget: float, forecast: float,
        cost_flag: bool = False,
    ) -> Dict[str, Any]:
        var_b = actual - budget
        pct_b = (var_b / budget) if budget != 0 else 0
        var_f = actual - forecast
        pct_f = (var_f / forecast) if forecast != 0 else 0

        # 对成本项，实际>预算是不利
        if cost_flag:
            flag = "unfavorable" if var_b > 0 else "favorable" if var_b < 0 else "neutral"
        else:
            flag = "favorable" if var_b > 0 else "unfavorable" if var_b < 0 else "neutral"

        return {
            "month": month,
            "metric": metric,
            "actual": round(actual, 2),
            "budget": round(budget, 2),
            "forecast": round(forecast, 2),
            "variance_vs_budget": round(var_b, 2),
            "variance_pct_vs_budget": f"{pct_b:+.2%}",
            "variance_vs_forecast": round(var_f, 2),
            "variance_pct_vs_forecast": f"{pct_f:+.2%}",
            "flag": flag,
        }

    def _cumulative_summary(
        self,
        actual_keys: List[str],
        rev_monthly: Dict[str, float],
        cogs_monthly: Dict[str, float],
        budget_monthly: Dict[str, Dict[str, float]],
        fm: Any,
    ) -> Dict[str, Any]:
        total_actual_rev = sum(rev_monthly.get(m, 0) for m in actual_keys)
        total_budget_rev = sum(budget_monthly.get(m, {}).get("revenue", 0) for m in actual_keys)
        total_actual_cogs = sum(cogs_monthly.get(m, 0) for m in actual_keys)
        total_budget_cogs = sum(budget_monthly.get(m, {}).get("cogs", 0) for m in actual_keys)

        actual_gp = total_actual_rev - total_actual_cogs
        budget_gp = total_budget_rev - total_budget_cogs

        rev_var = total_actual_rev - total_budget_rev
        cogs_var = total_actual_cogs - total_budget_cogs
        gp_var = actual_gp - budget_gp

        return {
            "累计实际收入": round(total_actual_rev, 2),
            "累计预算收入": round(total_budget_rev, 2),
            "累计收入差异": f"{rev_var:+,.2f} ({rev_var / total_budget_rev:+.1%})" if total_budget_rev else "N/A",
            "累计实际成本": round(total_actual_cogs, 2),
            "累计预算成本": round(total_budget_cogs, 2),
            "累计成本差异": f"{cogs_var:+,.2f} ({cogs_var / total_budget_cogs:+.1%})" if total_budget_cogs else "N/A",
            "累计实际毛利": round(actual_gp, 2),
            "累计预算毛利": round(budget_gp, 2),
            "累计毛利差异": f"{gp_var:+,.2f}",
            "实际月数": len(actual_keys),
        }

    def _generate_insights(
        self,
        result: RollingForecastResult,
        actual_keys: List[str],
        rev_monthly: Dict[str, float],
        budget_monthly: Dict[str, Dict[str, float]],
    ) -> List[str]:
        insights: List[str] = []
        s = result.cumulative_summary

        rev_diff_str = str(s.get("累计收入差异", ""))
        if "不利" in rev_diff_str or ("+" in rev_diff_str and "-" not in rev_diff_str.split("(")[1]):
            pass
        # 收入差异方向
        actual_rev = s.get("累计实际收入", 0)
        budget_rev = float(s.get("累计预算收入", 0))
        if budget_rev > 0:
            rev_pct = (actual_rev - budget_rev) / budget_rev
            if rev_pct > 0.05:
                insights.append(f"累计收入超预算 {rev_pct:.1%}，表现良好。")
            elif rev_pct < -0.05:
                insights.append(f"[注意] 累计收入低于预算 {abs(rev_pct):.1%}，需关注。")
            else:
                insights.append(f"累计收入与预算基本持平（偏差 {rev_pct:+.1%}）。")

        # 成本差异
        actual_cogs = s.get("累计实际成本", 0)
        budget_cogs = float(s.get("累计预算成本", 0))
        if budget_cogs > 0:
            cogs_pct = (actual_cogs - budget_cogs) / budget_cogs
            if cogs_pct > 0.05:
                insights.append(f"[注意] 累计成本超预算 {cogs_pct:.1%}，需控制成本。")
            elif cogs_pct < -0.05:
                insights.append(f"累计成本低于预算 {abs(cogs_pct):.1%}，成本控制有效。")

        # 毛利差异
        actual_gp = s.get("累计实际毛利", 0)
        budget_gp = float(s.get("累计预算毛利", 0))
        if budget_gp > 0:
            gp_pct = (actual_gp - budget_gp) / budget_gp
            if gp_pct > 0.05:
                insights.append(f"毛利超预算 {gp_pct:.1%}，盈利能力优于预期。")
            elif gp_pct < -0.05:
                insights.append(f"[注意] 毛利低于预算 {abs(gp_pct):.1%}，建议排查收入与成本两端。")

        # 月度波动
        rev_values = [rev_monthly.get(m, 0) for m in actual_keys]
        if len(rev_values) >= 3:
            cv = np.std(rev_values) / (np.mean(rev_values) + 1e-9)
            if cv > 0.3:
                insights.append(f"[注意] 实际收入波动较大（变异系数 {cv:.2f}），建议加强月度预测。")

        return insights
