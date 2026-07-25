"""财务模型构建模块。

基于 BusinessModel 生成未来 12-36 个月的预测利润表（P&L），
包括收入预测、成本预测、费用预测、利润预测，以及关键财务指标。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..config import Config
from .business_model import BusinessModel
from .assumptions import AssumptionSet, project_revenue_by_assumptions

# ---------------------------------------------------------------------------
# FinancialModel 数据对象
# ---------------------------------------------------------------------------

@dataclass
class FinancialModel:
    """财务模型预测结果。"""

    company_name: str = ""
    currency: str = "CNY"
    forecast_months: int = 12
    start_month: str = ""

    # 预测假设
    assumptions: Dict[str, Any] = field(default_factory=dict)

    # 月度预测明细
    monthly_pl: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # 年度汇总
    annual_pl: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # 关键指标
    metrics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def monthly_dataframe(self) -> pd.DataFrame:
        """月度 P&L DataFrame。"""
        if not self.monthly_pl:
            return pd.DataFrame()
        df = pd.DataFrame.from_dict(self.monthly_pl, orient="index")
        df.index.name = "month"
        return df.reset_index()

    def annual_dataframe(self) -> pd.DataFrame:
        """年度汇总 DataFrame。"""
        if not self.annual_pl:
            return pd.DataFrame()
        df = pd.DataFrame.from_dict(self.annual_pl, orient="index")
        df.index.name = "year"
        return df.reset_index()

    def assumptions_dataframe(self) -> pd.DataFrame:
        """假设汇总 DataFrame。"""
        if not self.assumptions:
            return pd.DataFrame()
        return pd.DataFrame(
            [(k, v) for k, v in self.assumptions.items()],
            columns=["假设项", "值"],
        )

# ---------------------------------------------------------------------------
# 财务模型构建器
# ---------------------------------------------------------------------------

class FinancialModelBuilder:
    """从 BusinessModel 构建财务预测模型。"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config()

    def build(
        self,
        bm: BusinessModel,
        forecast_months: int = 12,
        custom_assumptions: Optional[Dict[str, Any]] = None,
        assumptions: Optional[Any] = None,
    ) -> FinancialModel:
        fm = FinancialModel(
            company_name=bm.company_name,
            currency=bm.currency,
            forecast_months=forecast_months,
        )

        # ---- 基础假设 ----
        rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else [0]
        last_revenue = rev_values[-1] if rev_values else 0
        base_growth = bm.revenue_growth_rate if bm.revenue_growth_rate != 0 else 0.02
        base_gm = bm.gross_margin if bm.gross_margin > 0 else self.config.industry_gross_margin / 100
        exp_ratios = self.config.expense_ratios

        assumptions: Dict[str, Any] = {
            "起始月收入": f"{last_revenue:,.0f}",
            "月收入增长率": f"{base_growth:.2%}",
            "毛利率": f"{base_gm:.2%}",
            "销售费用率": f"{exp_ratios['sales_marketing']:.2%}",
            "研发费用率": f"{exp_ratios['rd']:.2%}",
            "管理费用率": f"{exp_ratios['general_admin']:.2%}",
            "预测月数": forecast_months,
        }
        if custom_assumptions:
            for k, v in custom_assumptions.items():
                assumptions[k] = v
                if k == "revenue_growth":
                    base_growth = float(v)
                elif k == "gross_margin":
                    base_gm = float(v)
                elif k == "sales_marketing_ratio":
                    exp_ratios["sales_marketing"] = float(v)
                elif k == "rd_ratio":
                    exp_ratios["rd"] = float(v)
                elif k == "general_admin_ratio":
                    exp_ratios["general_admin"] = float(v)

        fm.assumptions = assumptions

        # ---- 月度预测 ----
        # 确定起始月份
        if bm.revenue_monthly:
            start_dt = pd.Timestamp(list(bm.revenue_monthly.keys())[-1]) + pd.DateOffset(months=1)
        else:
            start_dt = pd.Timestamp.now().normalize()

        fm.start_month = start_dt.strftime("%Y-%m")

        monthly_pl: Dict[str, Dict[str, float]] = {}

        # ---- 根据收入模式选择预测方式 ----
        use_driver_forecast = (assumptions is not None
                               and bm.revenue_model in ("subscription", "one_time", "mixed"))

        if use_driver_forecast and isinstance(assumptions, AssumptionSet):
            # 自底向上：用核心假设驱动
            rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else [0]
            existing_rev = rev_values[-1] if rev_values else 0
            existing_cust = len(bm.revenue_by_customer) if bm.revenue_by_customer else 0

            monthly_pl = project_revenue_by_assumptions(
                assumptions, forecast_months,
                existing_revenue=existing_rev,
                existing_customers=existing_cust,
                seasonality=bm.seasonality,
            )
            fm.metrics = {
                "预测期总收入": sum(r["revenue"] for r in monthly_pl.values()),
                "预测期净利润": sum(r["net_profit"] for r in monthly_pl.values()),
                "预测方法": f"自底向上（{bm.revenue_model}）",
            }
            fm.start_month = list(monthly_pl.keys())[0] if monthly_pl else ""
            fm.assumptions["预测方法"] = f"自底向上（{bm.revenue_model}）"
            return fm

        # ---- 自顶向下：传统增长率外推 ----
        current_revenue = last_revenue if last_revenue > 0 else 1_000_000

        for i in range(forecast_months):
            month_dt = start_dt + pd.DateOffset(months=i)
            month_key = month_dt.strftime("%Y-%m")
            month_num = month_dt.month

            # 收入：基础增长 + 季节性调整
            seasonality_factor = bm.seasonality.get(month_num, 1.0)
            if i > 0:
                current_revenue = current_revenue * (1 + base_growth)
            seasonal_revenue = current_revenue * seasonality_factor

            # 成本
            cogs = seasonal_revenue * (1 - base_gm)

            # 费用
            sales_exp = seasonal_revenue * exp_ratios["sales_marketing"]
            rd_exp = seasonal_revenue * exp_ratios["rd"]
            ga_exp = seasonal_revenue * exp_ratios["general_admin"]
            total_exp = sales_exp + rd_exp + ga_exp

            # 利润
            gross_profit = seasonal_revenue - cogs
            operating_profit = gross_profit - total_exp
            # 简化税率
            tax = max(operating_profit, 0) * 0.25
            net_profit = operating_profit - tax

            monthly_pl[month_key] = {
                "revenue": round(seasonal_revenue, 2),
                "cogs": round(cogs, 2),
                "gross_profit": round(gross_profit, 2),
                "sales_expense": round(sales_exp, 2),
                "rd_expense": round(rd_exp, 2),
                "admin_expense": round(ga_exp, 2),
                "total_expense": round(total_exp, 2),
                "operating_profit": round(operating_profit, 2),
                "tax": round(tax, 2),
                "net_profit": round(net_profit, 2),
                "gross_margin": round(base_gm, 4),
                "operating_margin": round(operating_profit / seasonal_revenue, 4) if seasonal_revenue else 0,
                "net_margin": round(net_profit / seasonal_revenue, 4) if seasonal_revenue else 0,
            }

        fm.monthly_pl = monthly_pl

        # ---- 年度汇总 ----
        annual_pl: Dict[str, Dict[str, float]] = {}
        for month_key, row in monthly_pl.items():
            year = month_key[:4]
            if year not in annual_pl:
                annual_pl[year] = {k: 0.0 for k in row.keys()}
                annual_pl[year]["months_count"] = 0
            for k, v in row.items():
                if isinstance(v, (int, float)):
                    annual_pl[year][k] += v
            annual_pl[year]["months_count"] += 1

        # 年度比率
        for year, row in annual_pl.items():
            rev = row.get("revenue", 0)
            if rev > 0:
                row["gross_margin"] = round(row["gross_profit"] / rev, 4)
                row["operating_margin"] = round(row["operating_profit"] / rev, 4)
                row["net_margin"] = round(row["net_profit"] / rev, 4)
            row["months_count"] = int(row["months_count"])

        fm.annual_pl = annual_pl

        # ---- 关键指标 ----
        total_rev = sum(r["revenue"] for r in monthly_pl.values())
        total_net = sum(r["net_profit"] for r in monthly_pl.values())
        total_op = sum(r["operating_profit"] for r in monthly_pl.values())

        fm.metrics = {
            "预测期总收入": round(total_rev, 2),
            "预测期营业利润": round(total_op, 2),
            "预测期净利润": round(total_net, 2),
            "平均月收入": round(total_rev / forecast_months, 2),
            "终月收入": round(list(monthly_pl.values())[-1]["revenue"], 2),
            "终月净利率": round(list(monthly_pl.values())[-1]["net_margin"], 4),
            "收入增长(首月→末月)": f"{(list(monthly_pl.values())[-1]['revenue'] / max(list(monthly_pl.values())[0]['revenue'], 1) - 1):.2%}",
        }

        return fm

    def build_driver_based(
        self,
        bm: BusinessModel,
        assumptions: Any,
        forecast_months: int = 12,
    ) -> FinancialModel:
        """基于核心假设的自底向上预测。

        Parameters
        ----------
        bm : BusinessModel
            商业模式分析结果（提供季节性等参考）。
        assumptions : AssumptionSet
            核心假设集。
        forecast_months : int
            预测月数。
        """
        from .assumptions import project_revenue_by_assumptions

        fm = FinancialModel(
            company_name=bm.company_name,
            currency=bm.currency,
            forecast_months=forecast_months,
        )

        # 假设清单
        fm.assumptions = {"预测方法": "自底向上（驱动因素）"}
        for a in assumptions.assumptions:
            fm.assumptions[a.display_name] = f"{a.value} {a.unit}"

        # 获取现有数据
        rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else [0]
        existing_revenue = rev_values[-1] if rev_values else 0
        existing_customers = 0
        if bm.revenue_by_customer:
            existing_customers = len(bm.revenue_by_customer)

        # 驱动因素预测
        monthly_pl = project_revenue_by_assumptions(
            assumptions=assumptions,
            forecast_months=forecast_months,
            existing_revenue=existing_revenue,
            existing_customers=existing_customers,
            seasonality=bm.seasonality,
        )

        fm.monthly_pl = monthly_pl

        # 确定起始月份
        if monthly_pl:
            fm.start_month = list(monthly_pl.keys())[0]

        # 年度汇总
        annual_pl: Dict[str, Dict[str, float]] = {}
        for month_key, row in monthly_pl.items():
            year = month_key[:4]
            if year not in annual_pl:
                annual_pl[year] = {k: 0.0 for k in row.keys()}
                annual_pl[year]["months_count"] = 0
            for k, v in row.items():
                if isinstance(v, (int, float)):
                    annual_pl[year][k] += v
            annual_pl[year]["months_count"] += 1
        for year, row in annual_pl.items():
            rev = row.get("revenue", 0)
            if rev > 0:
                row["gross_margin"] = round(row["gross_profit"] / rev, 4)
                row["operating_margin"] = round(row["operating_profit"] / rev, 4)
                row["net_margin"] = round(row["net_profit"] / rev, 4)
        fm.annual_pl = annual_pl

        # 关键指标
        total_rev = sum(r["revenue"] for r in monthly_pl.values())
        total_net = sum(r["net_profit"] for r in monthly_pl.values())
        total_op = sum(r["operating_profit"] for r in monthly_pl.values())
        fm.metrics = {
            "预测期总收入": round(total_rev, 2),
            "预测期营业利润": round(total_op, 2),
            "预测期净利润": round(total_net, 2),
            "平均月收入": round(total_rev / forecast_months, 2),
            "终月收入": round(list(monthly_pl.values())[-1]["revenue"], 2),
            "预测方法": "自底向上（驱动因素）",
        }

        return fm
