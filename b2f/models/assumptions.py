"""核心假设模块 — 驱动因素预测的基础。

核心假设是自底向上预测的输入参数，每个假设有名称、值、单位、置信度。
假设由 LLM 在 init 阶段根据历史数据生成，经用户交互确认后保存到项目配置。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


@dataclass
class Assumption:
    """单个核心假设。"""

    name: str                      # "new_customers_per_month"
    display_name: str              # "月新增客户数"
    value: float                   # 5.0
    unit: str                      # "个/月"
    description: str               # "每月预计新增企业客户数量"
    category: str                  # "growth" / "revenue" / "cost" / "macro"
    source: str = "llm"            # "llm" / "user" / "data"
    confidence: float = 0.5        # 0~1
    min_value: Optional[float] = None   # 合理范围下限
    max_value: Optional[float] = None   # 合理范围上限

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_dataframe_row(self) -> List[Any]:
        return [
            self.display_name,
            self.value,
            self.unit,
            self.description,
            self.category,
            f"{self.confidence:.0%}",
        ]


@dataclass
class AssumptionSet:
    """一组核心假设，构成预测基础。"""

    assumptions: List[Assumption] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> List[Dict[str, Any]]:
        return [a.to_dict() for a in self.assumptions]

    @classmethod
    def from_dict(cls, data: List[Dict[str, Any]]) -> "AssumptionSet":
        return cls(
            assumptions=[Assumption(**a) for a in data],
        )

    def to_dataframe(self):
        """返回适合表格展示的 DataFrame。"""
        import pandas as pd
        rows = [a.to_dataframe_row() for a in self.assumptions]
        return pd.DataFrame(rows, columns=["假设", "值", "单位", "说明", "类别", "置信度"])

    def get(self, name: str) -> Optional[Assumption]:
        for a in self.assumptions:
            if a.name == name:
                return a
        return None

    def value_of(self, name: str, default: float = 0.0) -> float:
        a = self.get(name)
        return a.value if a else default


# ---------------------------------------------------------------------------
# 预设假设模板（按业务类型）
# ---------------------------------------------------------------------------

def assumptions_for_b2b_project() -> AssumptionSet:
    """B2B 项目制业务的默认假设。"""
    return AssumptionSet(
        description="B2B 项目制核心假设",
        assumptions=[
            Assumption("new_projects_per_month", "月新签项目数", 2, "个/月",
                       "每月新签项目数量", "growth", "data", 0.6, 0, 10),
            Assumption("avg_project_value", "平均项目金额", 500000, "元",
                       "单个项目平均合同金额", "revenue", "data", 0.5, 100000, 2000000),
            Assumption("project_gross_margin", "项目毛利率", 0.35, "%",
                       "项目平均毛利率", "cost", "data", 0.6, 0.2, 0.6),
            Assumption("sales_cycle_months", "销售周期", 3, "月",
                       "从线索到签约平均周期", "growth", "data", 0.5, 1, 12),
            Assumption("utilization_rate", "人员利用率", 0.75, "%",
                       "交付团队利用率", "cost", "data", 0.5, 0.5, 0.95),
        ],
    )


def assumptions_for_b2b_saas() -> AssumptionSet:
    """B2B SaaS 业务的默认假设。"""
    return AssumptionSet(
        description="B2B SaaS 核心假设",
        assumptions=[
            Assumption("new_customers_per_month", "月新增客户数", 10, "个/月",
                       "每月新增付费客户数", "growth", "data", 0.6, 0, 100),
            Assumption("avg_revenue_per_customer", "平均客单价", 50000, "元/月",
                       "每客户月均收入", "revenue", "data", 0.5, 5000, 500000),
            Assumption("monthly_churn_rate", "月流失率", 0.02, "%",
                       "客户月流失率", "revenue", "data", 0.6, 0, 0.15),
            Assumption("gross_margin", "毛利率", 0.75, "%",
                       "SaaS 产品毛利率", "cost", "data", 0.7, 0.5, 0.95),
            Assumption("cac", "客户获取成本", 80000, "元",
                       "单个客户平均获客成本", "cost", "data", 0.4, 10000, 300000),
        ],
    )


def assumptions_for_b2c() -> AssumptionSet:
    """B2C 业务的默认假设。"""
    return AssumptionSet(
        description="B2C 核心假设",
        assumptions=[
            Assumption("new_users_per_month", "月新增用户", 10000, "个/月",
                       "每月新增注册用户数", "growth", "data", 0.5, 0, 100000),
            Assumption("conversion_rate", "付费转化率", 0.05, "%",
                       "注册用户→付费用户转化率", "revenue", "data", 0.5, 0.01, 0.3),
            Assumption("avg_revenue_per_user", "ARPU", 50, "元/月",
                       "每付费用户月均收入", "revenue", "data", 0.5, 10, 500),
            Assumption("churn_rate", "月流失率", 0.08, "%",
                       "付费用户月流失率", "revenue", "data", 0.5, 0.02, 0.2),
        ],
    )


# ---------------------------------------------------------------------------
# 驱动因素预测器
# ---------------------------------------------------------------------------

def project_revenue_by_assumptions(
    assumptions: AssumptionSet,
    forecast_months: int = 12,
    existing_revenue: float = 0,
    existing_customers: int = 0,
    seasonality: Optional[Dict[int, float]] = None,
) -> Dict[str, Dict[str, float]]:
    """基于核心假设的自底向上收入预测。

    根据假设集中的参数，逐月预测：
      - B2B 项目制: 新项目数 × 平均项目金额（按销售周期延迟确认）
      - B2B SaaS: (存量客户×留存率 + 新增客户) × 客单价
      - B2C: (存量用户×留存率 + 新增用户) × 转化率 × ARPU
    """
    monthly_pl: Dict[str, Dict[str, float]] = {}
    seasonality = seasonality or {}

    # 检测假设类型
    has_new_customers = assumptions.get("new_customers_per_month") is not None
    has_new_projects = assumptions.get("new_projects_per_month") is not None
    has_new_users = assumptions.get("new_users_per_month") is not None

    # 初始化存量
    customers = existing_customers
    if assumptions.get("new_projects_per_month"):
        customers = 0  # 项目制按项目数计算

    import pandas as pd
    import numpy as np

    start_dt = pd.Timestamp.now().normalize().replace(day=1)
    if start_dt.month == 12:
        start_dt = start_dt.replace(year=start_dt.year + 1, month=1)
    else:
        start_dt = start_dt.replace(month=start_dt.month + 1)

    for i in range(forecast_months):
        month_dt = start_dt + pd.DateOffset(months=i)
        month_key = month_dt.strftime("%Y-%m")
        month_num = month_dt.month
        seasonal = seasonality.get(month_num, 1.0)

        revenue = 0.0
        cogs = 0.0
        sales_exp = 0.0
        rd_exp = 0.0
        admin_exp = 0.0

        if has_new_customers:
            # SaaS 模式
            new_customers = assumptions.value_of("new_customers_per_month")
            churn_rate = assumptions.value_of("monthly_churn_rate", 0.02)
            arpu = assumptions.value_of("avg_revenue_per_customer")

            # 存量客户: 上月留存
            customers = int(customers * (1 - churn_rate) + new_customers)
            revenue = customers * arpu * seasonal

            # 成本
            gm = assumptions.value_of("gross_margin", 0.75)
            cogs = revenue * (1 - gm)

        elif has_new_projects:
            # 项目制模式
            new_projects = assumptions.value_of("new_projects_per_month")
            avg_value = assumptions.value_of("avg_project_value")
            project_gm = assumptions.value_of("project_gross_margin", 0.35)
            sales_cycle = int(assumptions.value_of("sales_cycle_months", 1))

            # 销售周期延迟：当月签约的项目延迟确认收入
            backlog = new_projects * avg_value
            # 简化：当月签当月确认一部分，其余递延
            recognized = backlog / max(sales_cycle, 1) * seasonal
            revenue = recognized
            cogs = revenue * (1 - project_gm)

        elif has_new_users:
            # B2C 模式
            new_users = assumptions.value_of("new_users_per_month")
            conversion = assumptions.value_of("conversion_rate", 0.05)
            arpu = assumptions.value_of("avg_revenue_per_user")
            churn = assumptions.value_of("churn_rate", 0.08)

            customers = int(customers * (1 - churn) + new_users * conversion)
            revenue = customers * arpu * seasonal

        else:
            # 兜底：用现有收入+增长率简单外推
            if i == 0:
                revenue = existing_revenue
            else:
                growth = assumptions.value_of("revenue_growth_rate", 0.03)
                prev_rev = list(monthly_pl.values())[-1]["revenue"]
                revenue = prev_rev * (1 + growth) * seasonal
            gm = assumptions.value_of("gross_margin", 0.4)
            cogs = revenue * (1 - gm)

        # 运营费用（按比例估算）
        sales_exp = revenue * assumptions.value_of("sales_marketing_ratio", 0.18)
        rd_exp = revenue * assumptions.value_of("rd_ratio", 0.12)
        admin_exp = revenue * assumptions.value_of("admin_ratio", 0.08)
        total_exp = sales_exp + rd_exp + admin_exp
        gross_profit = revenue - cogs
        operating_profit = gross_profit - total_exp
        tax = max(operating_profit, 0) * 0.25
        net_profit = operating_profit - tax

        monthly_pl[month_key] = {
            "revenue": round(revenue, 2),
            "cogs": round(cogs, 2),
            "gross_profit": round(gross_profit, 2),
            "sales_expense": round(sales_exp, 2),
            "rd_expense": round(rd_exp, 2),
            "admin_expense": round(admin_exp, 2),
            "total_expense": round(total_exp, 2),
            "operating_profit": round(operating_profit, 2),
            "tax": round(tax, 2),
            "net_profit": round(net_profit, 2),
        }

    return monthly_pl
