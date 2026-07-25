"""商业模式分析与生成模块。

从 rawdata 中自动推断商业模式要素：
  - 收入结构（按产品线 / 客户 / 渠道）
  - 成本结构（COGS vs 运营费用）
  - 客户集中度
  - 增长趋势
  - 季节性
  - 盈亏平衡特征

最终输出一个 BusinessModel 数据对象 + 可序列化 dict，供后续
financial_model 和 rolling_forecast 模块使用。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..config import Config
from ..loaders.rawdata_loader import RawDataBundle
from .dimensions import auto_detect_dimensions, DimensionBreakdown

# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _monthly_series(df: pd.DataFrame, value_col: str = "amount", date_col: str = "date") -> pd.Series:
    """将明细 DataFrame 聚合为月度时间序列。"""
    if df is None or df.empty:
        return pd.Series(dtype=float)
    s = df.copy()
    s["_month"] = s[date_col].dt.to_period("M")
    monthly = s.groupby("_month")[value_col].sum()
    monthly.index = monthly.index.to_timestamp()
    return monthly.sort_index()

def _growth_rate(series: pd.Series) -> float:
    """计算复合月增长率。"""
    if len(series) < 2:
        return 0.0
    start, end = series.iloc[0], series.iloc[-1]
    if start <= 0:
        return 0.0
    n = len(series) - 1
    return (end / start) ** (1 / n) - 1

def _seasonality_index(monthly: pd.Series) -> Dict[int, float]:
    """计算各月季节性指数（1.0 = 平均）。"""
    if monthly.empty:
        return {}
    df = monthly.reset_index()
    df.columns = ["date", "value"]
    df["month"] = df["date"].dt.month
    monthly_avg = df.groupby("month")["value"].mean()
    overall_avg = monthly_avg.mean()
    if overall_avg == 0:
        return {}
    return {int(m): round(v / overall_avg, 4) for m, v in monthly_avg.items()}

def _concentration(series: pd.Series, top_n: int = 5) -> Dict[str, Any]:
    """计算 Top-N 集中度。"""
    if series.empty:
        return {"top_n_share": 0, "top_n_names": []}
    sorted_s = series.sort_values(ascending=False)
    top = sorted_s.head(top_n)
    total = series.sum()
    return {
        "top_n_share": round(float(top.sum() / total), 4) if total > 0 else 0,
        "top_n_names": top.index.tolist(),
    }

# ---------------------------------------------------------------------------
# BusinessModel 数据对象
# ---------------------------------------------------------------------------

@dataclass
class BusinessModel:
    """商业模式分析结果。"""

    company_name: str = ""
    industry: str = "default"
    currency: str = "CNY"

    # 时间范围
    data_start: Optional[str] = None
    data_end: Optional[str] = None

    # 收入
    revenue_monthly: Dict[str, float] = field(default_factory=dict)
    revenue_growth_rate: float = 0.0
    revenue_trend: str = "stable"          # growing / declining / stable

    # 成本
    cogs_monthly: Dict[str, float] = field(default_factory=dict)
    gross_margin: float = 0.0
    gross_margin_trend: str = "stable"

    # 费用
    expense_breakdown: Dict[str, float] = field(default_factory=dict)
    operating_margin: float = 0.0

    # 结构分析（保留向后兼容）
    revenue_by_product: Dict[str, float] = field(default_factory=dict)
    revenue_by_customer: Dict[str, float] = field(default_factory=dict)
    customer_concentration: Dict[str, Any] = field(default_factory=dict)
    product_concentration: Dict[str, Any] = field(default_factory=dict)

    # 动态维度拆分（替代上述固定维度）
    dimensions: List[Any] = field(default_factory=list)

    # 季节性
    seasonality: Dict[int, float] = field(default_factory=dict)

    # 人员
    avg_headcount: int = 0
    revenue_per_head: float = 0.0

    # 模式标签（自动推断）
    business_type: str = "b2b"             # b2b / b2c / b2b2c
    revenue_model: str = "one_time"        # one_time / subscription / mixed
    scalability: str = "medium"            # low / medium / high

    # 诊断说明
    insights: List[str] = field(default_factory=list)

    # LLM 补充描述（由 init skill 提供）
    llm_description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_dataframe_summary(self) -> pd.DataFrame:
        """输出关键指标的汇总表（适合写入 Excel）。"""
        rows = [
            ("公司名称", self.company_name),
            ("行业", self.industry),
            ("数据起始", self.data_start),
            ("数据截止", self.data_end),
            ("月均收入", sum(self.revenue_monthly.values()) / max(len(self.revenue_monthly), 1)),
            ("收入月增长率(CMR)", f"{self.revenue_growth_rate:.2%}"),
            ("收入趋势", self.revenue_trend),
            ("平均毛利率", f"{self.gross_margin:.2%}"),
            ("毛利率趋势", self.gross_margin_trend),
            ("平均营业利润率", f"{self.operating_margin:.2%}"),
            ("平均人数", self.avg_headcount),
            ("人均创收", f"{self.revenue_per_head:,.0f}"),
            ("商业模式类型", self.business_type),
            ("收入模式", self.revenue_model),
            ("可扩展性", self.scalability),
        ]
        # 维度摘要
        for dim in self.dimensions:
            conc = dim.concentration
            share = conc.get("top_n_share", 0)
            rows.append((f"{dim.display_name} 维度", f"{len(dim.items)} 项, Top5占比 {share:.1%}"))

        if self.llm_description:
            rows.append(("LLM 商业模式描述", self.llm_description))
        return pd.DataFrame(rows, columns=["指标", "值"])

# ---------------------------------------------------------------------------
# 主分析器
# ---------------------------------------------------------------------------

class BusinessModelAnalyzer:
    """从 RawDataBundle 推断商业模式。"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config()

    def analyze(self, bundle: RawDataBundle) -> BusinessModel:
        bm = BusinessModel(
            company_name=self.config.company_name,
            industry=self.config.industry,
            currency=self.config.currency,
        )

        # ---- 收入 ----
        rev_monthly = _monthly_series(bundle.sales)
        if not rev_monthly.empty:
            bm.revenue_monthly = {d.strftime("%Y-%m"): float(v) for d, v in rev_monthly.items()}
            bm.data_start = rev_monthly.index[0].strftime("%Y-%m")
            bm.data_end = rev_monthly.index[-1].strftime("%Y-%m")
            bm.revenue_growth_rate = _growth_rate(rev_monthly)
            if bm.revenue_growth_rate > 0.02:
                bm.revenue_trend = "growing"
            elif bm.revenue_growth_rate < -0.02:
                bm.revenue_trend = "declining"
            else:
                bm.revenue_trend = "stable"
            bm.seasonality = _seasonality_index(rev_monthly)

        # ---- 收入拆分 ----
        if bundle.product is not None and not bundle.product.empty:
            rev_by_product = bundle.product.groupby("product")["amount"].sum()
            bm.revenue_by_product = {str(k): float(v) for k, v in rev_by_product.items()}
            bm.product_concentration = _concentration(rev_by_product)

        if bundle.customer is not None and not bundle.customer.empty:
            rev_by_cust = bundle.customer.groupby("customer")["amount"].sum()
            bm.revenue_by_customer = {str(k): float(v) for k, v in rev_by_cust.items()}
            bm.customer_concentration = _concentration(rev_by_cust)

        # ---- 成本 ----
        cogs_monthly = _monthly_series(bundle.cost)
        if not cogs_monthly.empty:
            bm.cogs_monthly = {d.strftime("%Y-%m"): float(v) for d, v in cogs_monthly.items()}

        # 毛利率
        if not rev_monthly.empty and not cogs_monthly.empty:
            aligned = pd.concat([rev_monthly, cogs_monthly], axis=1, keys=["rev", "cogs"]).fillna(0)
            gm = (aligned["rev"] - aligned["cogs"]) / aligned["rev"].replace(0, np.nan)
            gm = gm.dropna()
            bm.gross_margin = float(gm.mean()) if not gm.empty else self.config.industry_gross_margin / 100
            if len(gm) >= 2:
                gm_change = gm.iloc[-1] - gm.iloc[0]
                if gm_change > 0.02:
                    bm.gross_margin_trend = "improving"
                elif gm_change < -0.02:
                    bm.gross_margin_trend = "declining"
        else:
            bm.gross_margin = self.config.industry_gross_margin / 100

        # ---- 费用 ----
        if bundle.expense is not None and not bundle.expense.empty:
            exp_breakdown = bundle.expense.groupby("category")["amount"].sum()
            bm.expense_breakdown = {str(k): float(v) for k, v in exp_breakdown.items()}
            total_exp = float(exp_breakdown.sum())
            total_rev = float(rev_monthly.sum()) if not rev_monthly.empty else 0
            if total_rev > 0:
                bm.operating_margin = float((total_rev - cogs_monthly.sum() - total_exp) / total_rev)
            else:
                bm.operating_margin = 0.0
        else:
            # 用默认费率估算
            total_rev = float(rev_monthly.sum()) if not rev_monthly.empty else 0
            est_exp = total_rev * sum(self.config.expense_ratios.values())
            bm.operating_margin = float((total_rev * bm.gross_margin - est_exp) / total_rev) if total_rev > 0 else 0

        # ---- 人员 ----
        if bundle.headcount is not None and not bundle.headcount.empty:
            bm.avg_headcount = int(bundle.headcount["headcount"].mean())
            total_rev = float(rev_monthly.sum()) if not rev_monthly.empty else 0
            months = max(len(rev_monthly), 1)
            bm.revenue_per_head = total_rev / months / max(bm.avg_headcount, 1)

        # ---- 动态维度分析 ----
        bm.dimensions = auto_detect_dimensions(bundle)

        # ---- 模式推断 ----
        self._infer_business_type(bm, bundle)
        self._infer_revenue_model(bm, bundle)
        self._infer_scalability(bm)

        # ---- 洞察 ----
        self._generate_insights(bm)

        return bm

    # ----- 推断逻辑 -----

    def _infer_business_type(self, bm: BusinessModel, bundle: RawDataBundle) -> None:
        """推断 B2B / B2C / B2B2C。"""
        if bundle.customer is not None and not bundle.customer.empty:
            n_customers = bundle.customer["customer"].nunique()
            if n_customers <= 50:
                bm.business_type = "b2b"
            elif n_customers <= 500:
                bm.business_type = "b2b2c"
            else:
                bm.business_type = "b2c"
        else:
            bm.business_type = "b2b"

    def _infer_revenue_model(self, bm: BusinessModel, bundle: RawDataBundle) -> None:
        """推断收入模式：一次性 / 订阅 / 混合。"""
        if not bm.revenue_monthly:
            bm.revenue_model = "one_time"
            return
        revs = list(bm.revenue_monthly.values())
        if len(revs) < 3:
            bm.revenue_model = "one_time"
            return
        rev_arr = np.array(revs)
        cv = float(np.std(rev_arr) / (np.mean(rev_arr) + 1e-9))  # 变异系数
        if cv < 0.15 and bm.revenue_growth_rate > 0:
            bm.revenue_model = "subscription"
        elif cv > 0.4:
            bm.revenue_model = "one_time"
        else:
            bm.revenue_model = "mixed"

    def _infer_scalability(self, bm: BusinessModel) -> None:
        """推断可扩展性。"""
        if bm.gross_margin > 0.6 and bm.revenue_growth_rate > 0.03:
            bm.scalability = "high"
        elif bm.gross_margin > 0.3 and bm.revenue_growth_rate > 0:
            bm.scalability = "medium"
        else:
            bm.scalability = "low"

    def _generate_insights(self, bm: BusinessModel) -> None:
        """生成自动洞察文本。"""
        insights: List[str] = []

        # 收入趋势
        if bm.revenue_trend == "growing":
            insights.append(f"收入呈增长态势，月复合增长率 {bm.revenue_growth_rate:.1%}。")
        elif bm.revenue_trend == "declining":
            insights.append(f"[注意] 收入呈下降态势，月复合增长率 {bm.revenue_growth_rate:.1%}，需关注。")
        else:
            insights.append("收入基本平稳。")

        # 毛利率
        if bm.gross_margin > 0.5:
            insights.append(f"毛利率较高（{bm.gross_margin:.1%}），具备定价能力或成本优势。")
        elif bm.gross_margin < 0.2:
            insights.append(f"[注意] 毛利率偏低（{bm.gross_margin:.1%}），需关注成本控制。")

        # 毛利率趋势
        if bm.gross_margin_trend == "improving":
            insights.append("毛利率持续改善，经营效率提升。")
        elif bm.gross_margin_trend == "declining":
            insights.append("[注意] 毛利率呈下降趋势，建议排查原材料成本或价格策略。")

        # 集中度
        top5_share = bm.customer_concentration.get("top_n_share", 0)
        if top5_share > 0.6:
            insights.append(f"[注意] 客户集中度高（Top5 占比 {top5_share:.1%}），存在大客户依赖风险。")
        elif top5_share > 0 and top5_share < 0.3:
            insights.append(f"客户分散度好（Top5 占比仅 {top5_share:.1%}），收入来源稳健。")

        # 营业利润率
        if bm.operating_margin < 0:
            insights.append(f"[注意] 营业利润率为负（{bm.operating_margin:.1%}），当前处于亏损状态。")
        elif bm.operating_margin > 0.15:
            insights.append(f"营业利润率健康（{bm.operating_margin:.1%}），盈利能力良好。")

        # 季节性
        if bm.seasonality:
            peak_month = max(bm.seasonality, key=bm.seasonality.get)
            trough_month = min(bm.seasonality, key=bm.seasonality.get)
            insights.append(f"收入存在季节性：{peak_month}月最高、{trough_month}月最低。")

        # 动态维度洞察
        for dim in bm.dimensions:
            for ins in dim.insights:
                insights.append(f"[{dim.display_name}] {ins}")

        # 模式
        insights.append(
            f"推断商业模式：{bm.business_type.upper()} / {bm.revenue_model} / 可扩展性={bm.scalability}"
        )

        bm.insights = insights
