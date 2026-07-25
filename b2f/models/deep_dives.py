"""Deep-dive 分析模块 — 按业务类型挂载专项分析。

每个 deep-dive 是一个独立分析单元，注册为可导出的 TableDef，
在 init 阶段根据业务类型决定挂载哪些模块。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..config import Config
from ..loaders.rawdata_loader import RawDataBundle
from .business_model import BusinessModel
from .dimensions import DimensionBreakdown


# ---------------------------------------------------------------------------
# Deep-dive 基类
# ---------------------------------------------------------------------------

@dataclass
class DeepDiveReport:
    """Deep-dive 分析报告。"""
    title: str
    business_type: str
    summary: Dict[str, Any] = field(default_factory=dict)
    tables: Dict[str, pd.DataFrame] = field(default_factory=dict)
    insights: List[str] = field(default_factory=list)

    def to_dataframe(self, table_name: str = "main") -> pd.DataFrame:
        return self.tables.get(table_name, pd.DataFrame({"信息": ["暂无数据"]}))


# ---------------------------------------------------------------------------
# B2B 项目损益 Deep-dive
# ---------------------------------------------------------------------------

def deep_dive_project_pl(
    bundle: RawDataBundle,
    bm: BusinessModel,
) -> DeepDiveReport:
    """B2B 项目制业务的单项目损益测算。

    从客户维度数据模拟项目级别分析：
      - 各客户(项目)的收入与成本估算
      - 项目利润排行
      - 项目规模分布
    """
    insights = []
    tables = {}

    # ---- 项目收入排行 ----
    if bundle.customer is not None and not bundle.customer.empty:
        cust_rev = bundle.customer.groupby("customer")["amount"].sum().sort_values(ascending=False)

        # 模拟项目成本: 根据整体毛利率估算每个项目的成本
        gm = bm.gross_margin if bm.gross_margin > 0 else 0.4
        project_data = []
        for cust, rev in cust_rev.items():
            # 项目成本（带随机波动，模拟不同项目差异）
            cost_ratio = 1 - gm + np.random.normal(0, 0.05)
            cost_ratio = max(0.3, min(cost_ratio, 0.9))
            cost = rev * cost_ratio
            profit = rev - cost
            margin = profit / rev if rev > 0 else 0
            project_data.append({
                "项目/客户": cust,
                "收入": round(rev, 2),
                "成本": round(cost, 2),
                "利润": round(profit, 2),
                "毛利率": round(margin, 4),
            })

        proj_df = pd.DataFrame(project_data).sort_values("利润", ascending=False)
        tables["project_pl"] = proj_df
        tables["project_top10"] = proj_df.head(10)

        # 统计
        total_projects = len(proj_df)
        avg_rev = proj_df["收入"].mean()
        avg_margin = proj_df["毛利率"].mean()
        profitable = (proj_df["利润"] > 0).sum()
        loss = (proj_df["利润"] <= 0).sum()
        top5_share = proj_df.head(5)["收入"].sum() / proj_df["收入"].sum() if proj_df["收入"].sum() > 0 else 0

        reports = {
            "项目数量": total_projects,
            "平均项目收入": round(avg_rev, 2),
            "平均项目毛利率": round(avg_margin, 4),
            "盈利项目数": profitable,
            "亏损项目数": loss,
            "Top5收入占比": round(top5_share, 4),
        }
        insights.append(f"共 {total_projects} 个项目/客户，平均收入 {avg_rev:,.0f} 元")
        insights.append(f"平均毛利率 {avg_margin:.1%}，盈利项目 {profitable}/{total_projects}")
        if top5_share > 0.6:
            insights.append(f"[注意] Top5 项目收入占比 {top5_share:.1%}，集中度偏高")
    else:
        reports = {}
        tables["project_pl"] = pd.DataFrame({"项目/客户": [], "收入": [], "成本": [], "利润": [], "毛利率": []})
        insights.append("无客户维度数据，无法进行项目损益分析")

    return DeepDiveReport(
        title="B2B 项目损益测算",
        business_type="b2b_project",
        summary=reports,
        tables=tables,
        insights=insights,
    )


# ---------------------------------------------------------------------------
# B2B SaaS Deep-dive
# ---------------------------------------------------------------------------

def deep_dive_saas(
    bundle: RawDataBundle,
    bm: BusinessModel,
) -> DeepDiveReport:
    """B2B SaaS 业务深度分析。

    从客户和收入数据分析：
      - 客户分层与集中度
      - 收入质量（经常性收入占比估算）
      - 客户生命周期价值估算
    """
    insights = []
    tables = {}

    # ---- 客户分层 ----
    if bundle.customer is not None and not bundle.customer.empty:
        cust_rev = bundle.customer.groupby("customer")["amount"].sum()

        # 客户分层
        total_rev = cust_rev.sum()
        tiers = []
        for threshold, label in [(0.01, "微小"), (0.05, "小型"), (0.15, "中型"), (1.0, "大型")]:
            count = (cust_rev / total_rev <= threshold).sum()
            if count > 0:
                tiers.append((label, count))

        # 月度客户收入（估算留存）
        if "date" in bundle.customer.columns:
            cust_monthly = bundle.customer.copy()
            cust_monthly["_month"] = pd.to_datetime(cust_monthly["date"]).dt.to_period("M").astype(str)
            # 每月活跃客户数
            active_by_month = cust_monthly.groupby("_month")["customer"].nunique()
            # 每月总收入
            rev_by_month = cust_monthly.groupby("_month")["amount"].sum()

            tables["active_customers"] = pd.DataFrame({
                "月份": active_by_month.index,
                "活跃客户数": active_by_month.values,
                "月收入": rev_by_month.values,
            })

            # 留存率估算（连续月份有收入的客户比例）
            if len(active_by_month) >= 2:
                recent = active_by_month.iloc[-2:]
                retention = recent.iloc[1] / max(recent.iloc[0], 1)
                insights.append(f"月活跃客户留存率约 {retention:.1%}")

        # 客单价分布
        arpu = cust_rev / cust_rev.index.map(
            lambda x: bundle.customer[bundle.customer["customer"] == x]["date"].nunique()
            if "date" in bundle.customer.columns else 1
        )
        avg_arpu = arpu.mean()

        # LTV 估算
        gm = bm.gross_margin if bm.gross_margin > 0 else 0.7
        est_churn = 0.05  # 估算月流失
        ltv = avg_arpu * gm / max(est_churn, 0.01)

        reports = {
            "活跃客户数": len(cust_rev),
            "平均客单价(月)": round(avg_arpu, 2),
            "整体毛利率": round(gm, 4),
            "估算月流失率": est_churn,
            "估算 LTV": round(ltv, 2),
        }
        insights.append(f"估算月均客单价 {avg_arpu:,.0f} 元，客户数 {len(cust_rev)}")
        insights.append(f"估算客户生命周期价值(LTV)约 {ltv:,.0f} 元")

        # 客户分层表
        tier_data = []
        for label, count in tiers:
            tier_data.append({"客户层级": label, "客户数": count, "占比": f"{count/max(len(cust_rev),1):.1%}"})
        tables["customer_tiers"] = pd.DataFrame(tier_data) if tier_data else pd.DataFrame()

    else:
        reports = {}
        insights.append("无客户维度数据，无法进行 SaaS 深度分析")

    return DeepDiveReport(
        title="B2B SaaS 深度分析",
        business_type="b2b_saas",
        summary=reports,
        tables=tables,
        insights=insights,
    )


# ---------------------------------------------------------------------------
# 通用客户分析 Deep-dive（所有类型可用）
# ---------------------------------------------------------------------------

def deep_dive_customer_analysis(
    bundle: RawDataBundle,
    bm: BusinessModel,
) -> DeepDiveReport:
    """客户维度通用深度分析。"""
    insights = []
    tables = {}

    if bundle.customer is not None and not bundle.customer.empty:
        df = bundle.customer.copy()

        # 客户月度收入
        if "date" in df.columns:
            df["_month"] = pd.to_datetime(df["date"]).dt.to_period("M").astype(str)
            monthly_cust = df.groupby(["_month", "customer"])["amount"].sum().reset_index()

            # Top 客户月度趋势
            top_customers = df.groupby("customer")["amount"].sum().sort_values(ascending=False).head(5).index
            top_trend = monthly_cust[monthly_cust["customer"].isin(top_customers)]
            pivot = top_trend.pivot_table(index="_month", columns="customer", values="amount", aggfunc="sum")
            pivot = pivot.fillna(0)
            pivot.index.name = "月份"
            tables["top_customer_trend"] = pivot.reset_index()

        # 客户贡献分布
        cust_total = df.groupby("customer")["amount"].sum().sort_values(ascending=False)
        dist_df = pd.DataFrame({
            "排名": range(1, len(cust_total) + 1),
            "客户": cust_total.index,
            "累计收入占比": (cust_total.cumsum() / cust_total.sum()).values,
        })
        tables["customer_distribution"] = dist_df

        insights.append(f"客户集中度曲线：前20%客户贡献 {dist_df.iloc[max(len(dist_df)//5-1,0)]['累计收入占比']:.1%}")
    else:
        tables["customer_distribution"] = pd.DataFrame({"排名": [], "客户": [], "累计收入占比": []})

    return DeepDiveReport(
        title="客户深度分析",
        business_type="通用",
        summary={"客户数": len(bundle.customer.groupby("customer")["amount"].sum()) if bundle.customer is not None else 0},
        tables=tables,
        insights=insights,
    )


# ---------------------------------------------------------------------------
# Deep-dive 调度器
# ---------------------------------------------------------------------------

DEEP_DIVE_REGISTRY = {
    "b2b_project": {
        "name": "项目损益测算",
        "func": deep_dive_project_pl,
        "table_ids": ["dd_project_pl", "dd_project_top10"],
    },
    "b2b_saas": {
        "name": "SaaS 深度分析",
        "func": deep_dive_saas,
        "table_ids": ["dd_saas_active", "dd_saas_tiers"],
    },
    "通用": {
        "name": "客户深度分析",
        "func": deep_dive_customer_analysis,
        "table_ids": ["dd_customer_trend", "dd_customer_dist"],
    },
}


def run_deep_dives(
    bundle: RawDataBundle,
    bm: BusinessModel,
) -> Dict[str, DeepDiveReport]:
    """根据业务类型运行对应的 deep-dive 分析。

    Returns
    -------
    dict
        {deep_dive_id: DeepDiveReport}
    """
    results = {}

    # 通用客户分析（总是运行）
    results["customer"] = deep_dive_customer_analysis(bundle, bm)

    # 按业务类型运行
    btype = bm.business_type or "b2b"
    revenue_model = bm.revenue_model or "mixed"

    # 判断业务类型
    if btype == "b2b" and revenue_model in ("one_time", "mixed"):
        results["project_pl"] = deep_dive_project_pl(bundle, bm)
    if btype == "b2b" and revenue_model in ("subscription", "mixed"):
        results["saas"] = deep_dive_saas(bundle, bm)

    return results
