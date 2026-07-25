"""动态维度分析框架。

根据可用数据自动检测并挂载分析维度，每个维度生成：
  - 拆分明细（各项目金额）
  - 集中度指标
  - 时序趋势（如有）
  - 自动洞察文本
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass
class DimensionBreakdown:
    """单个维度的分析结果。"""

    dimension_name: str                # 内部名: "product", "customer", "region"
    display_name: str                  # 显示名: "产品线", "客户", "区域"
    items: Dict[str, float]            # {项目名: 金额}
    concentration: Dict[str, Any]      # top_n_share, top_n_names, 基尼系数
    monthly_trend: Optional[Dict[str, Dict[str, float]]] = None  # {项目: {月份: 金额}}
    insights: List[str] = field(default_factory=list)

    def to_dataframe(self) -> pd.DataFrame:
        """返回排序后的拆分明细表。"""
        if not self.items:
            return pd.DataFrame({self.display_name: [], "金额": []})
        df = pd.DataFrame(
            list(self.items.items()),
            columns=[self.display_name, "金额"],
        ).sort_values("金额", ascending=False)
        return df

    def to_summary_dict(self) -> Dict[str, Any]:
        return {
            "dimension": self.display_name,
            "item_count": len(self.items),
            "concentration": self.concentration,
            "insights": self.insights,
        }


# ---------------------------------------------------------------------------
# 维度检测与分析
# ---------------------------------------------------------------------------

def _concentration_analysis(series: pd.Series, top_n: int = 5) -> Dict[str, Any]:
    """计算集中度指标。"""
    if series.empty:
        return {"top_n_share": 0, "top_n_names": [], "gini": 0}
    sorted_desc = series.sort_values(ascending=False)
    top = sorted_desc.head(top_n)
    total = series.sum()

    # 基尼系数（按升序排列计算）
    values = np.sort(series.values)  # 从小到大
    n = len(values)
    if n > 1 and total > 0:
        # Gini = (2 * sum(i * y_i)) / (n * sum(y)) - (n+1)/n
        weights = np.arange(1, n + 1)
        gini = (2 * np.sum(weights * values) / (n * values.sum())) - (n + 1) / n
        gini = max(0, min(gini, 1))  # 钳制到 [0, 1]
    else:
        gini = 0

    return {
        "top_n_share": round(float(top.sum() / total), 4) if total > 0 else 0,
        "top_n_names": top.index.tolist()[:top_n],
        "gini": round(float(gini), 4),
    }


def analyze_product_dimension(
    product_df: pd.DataFrame,
    amount_col: str = "amount",
    name_col: str = "product",
    date_col: str = "date",
) -> DimensionBreakdown:
    """产品/服务线维度分析。"""
    total = product_df.groupby(name_col)[amount_col].sum()
    conc = _concentration_analysis(total)

    # 月度趋势
    trend: Optional[Dict[str, Dict[str, float]]] = None
    if date_col in product_df.columns:
        df = product_df.copy()
        df["_month"] = pd.to_datetime(df[date_col]).dt.to_period("M").astype(str)
        # 每个产品各月的趋势（取Top5）
        top5 = total.sort_values(ascending=False).head(5).index.tolist()
        top5_df = df[df[name_col].isin(top5)]
        trend = {}
        for prod in top5:
            s = top5_df[top5_df[name_col] == prod].groupby("_month")[amount_col].sum()
            trend[prod] = s.to_dict()

    insights = []
    share = conc["top_n_share"]
    if share > 0.6:
        insights.append(f"产品集中度较高，Top5 占 {share:.1%}")
    elif share < 0.3 and share > 0:
        insights.append(f"产品结构分散，Top5 仅占 {share:.1%}")

    return DimensionBreakdown(
        dimension_name="product",
        display_name="产品线",
        items=total.to_dict(),
        concentration=conc,
        monthly_trend=trend,
        insights=insights,
    )


def analyze_customer_dimension(
    customer_df: pd.DataFrame,
    amount_col: str = "amount",
    name_col: str = "customer",
    date_col: str = "date",
) -> DimensionBreakdown:
    """客户维度分析。"""
    total = customer_df.groupby(name_col)[amount_col].sum()
    conc = _concentration_analysis(total)

    insights = []
    share = conc["top_n_share"]
    if share > 0.6:
        insights.append(f"客户集中度高，Top5 占 {share:.1%}，存在大客户依赖风险")
    elif share < 0.3 and share > 0:
        insights.append(f"客户分散度好，Top5 仅占 {share:.1%}")
    n = len(total)
    insights.append(f"共有 {n} 个活跃客户")

    return DimensionBreakdown(
        dimension_name="customer",
        display_name="客户",
        items=total.to_dict(),
        concentration=conc,
        insights=insights,
    )


def _detect_categorical_columns(df: pd.DataFrame, exclude: set) -> Dict[str, str]:
    """检测 DataFrame 中可能的分组列（唯一值少、非数值的列）。"""
    candidates = {}
    for col in df.columns:
        if col in exclude:
            continue
        if pd.api.types.is_numeric_dtype(df[col]):
            continue
        unique_count = df[col].nunique()
        total_count = len(df)
        # 分类列条件：唯一值适中（2~50）且不全是唯一值
        if 2 <= unique_count <= 50 and unique_count < total_count * 0.8:
            label = col
            candidates[col] = label
    return candidates


def auto_detect_dimensions(
    bundle: Any,
) -> List[DimensionBreakdown]:
    """根据 bundle 中的数据自动检测可用维度并进行分析。

    目前支持的维度:
      - product:  如果 bundle.product 存在
      - customer: 如果 bundle.customer 存在
    """
    dimensions: List[DimensionBreakdown] = []

    if bundle.product is not None and not bundle.product.empty:
        dim = analyze_product_dimension(bundle.product)
        dimensions.append(dim)

    if bundle.customer is not None and not bundle.customer.empty:
        dim = analyze_customer_dimension(bundle.customer)
        dimensions.append(dim)

    return dimensions
