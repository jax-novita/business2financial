"""财务报表导入 — 适配常见ERP导出格式的资产负债表与现金流量表。

支持格式:
  - 标准格式: date/category(or account)/amount_current/amount_previous
  - 金蝶: 日期/科目名称/期末余额/期初余额
  - SAP: Posting_Date/GL_Account/Amount_LC/Previous_Amount
  - 用友: 会计期间/科目名称/期末余额/期初余额

导入后计算关键财务比率: DSO、DPO、现金转换周期、流动比率等。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


# 常见科目名称映射
BS_STANDARD_ITEMS = {
    # 资产
    "货币资金": "cash", "现金": "cash", "银行存款": "cash", "cash": "cash",
    "应收账款": "ar", "应收票据": "ar", "应收": "ar",
    "存货": "inventory", "库存": "inventory", "原材料": "inventory", "产成品": "inventory",
    "流动资产合计": "current_assets", "流动资产": "current_assets",
    "固定资产": "fixed_assets", "固定资产原价": "fixed_assets",
    "资产总计": "total_assets",
    # 负债
    "应付账款": "ap", "应付票据": "ap", "应付": "ap",
    "短期借款": "short_term_debt", "短期贷款": "short_term_debt",
    "流动负债合计": "current_liabilities", "流动负债": "current_liabilities",
    "长期借款": "long_term_debt", "长期贷款": "long_term_debt",
    "负债合计": "total_liabilities",
    # 权益
    "实收资本": "equity", "资本公积": "equity", "未分配利润": "equity",
    "所有者权益合计": "total_equity", "股东权益": "total_equity",
}

# 现金流量表标准项目
CF_STANDARD_ITEMS = {
    "销售商品收到的现金": "sales_cash_in",
    "经营活动现金流入": "operating_inflow",
    "购买商品支付的现金": "purchase_cash_out",
    "支付给职工的现金": "salary_cash_out",
    "经营活动现金流出": "operating_outflow",
    "经营活动现金流量净额": "operating_net",
    "投资活动现金流量净额": "investing_net",
    "筹资活动现金流量净额": "financing_net",
    "现金净增加额": "net_increase",
    "期初现金余额": "beginning_cash",
    "期末现金余额": "ending_cash",
}


@dataclass
class BSData:
    """资产负债表数据。"""
    company_name: str = ""
    date: str = ""
    items: Dict[str, float] = field(default_factory=dict)      # {标准科目: 期末余额}
    items_previous: Dict[str, float] = field(default_factory=dict)  # 期初

    def has_data(self) -> bool:
        return len(self.items) > 0

    def to_dataframe(self) -> pd.DataFrame:
        """汇总表。"""
        rows = []
        for cat, items in [
            ("资产", ["cash", "ar", "inventory", "current_assets", "fixed_assets", "total_assets"]),
            ("负债", ["ap", "short_term_debt", "current_liabilities", "long_term_debt", "total_liabilities"]),
            ("权益", ["equity", "total_equity"]),
        ]:
            for item in items:
                if item in self.items:
                    rows.append((cat, item, self.items.get(item, 0),
                                 self.items_previous.get(item, 0)))
        return pd.DataFrame(rows, columns=["类别", "科目", "期末余额", "期初余额"])


@dataclass
class CFData:
    """现金流量表数据。"""
    company_name: str = ""
    date: str = ""
    items: Dict[str, float] = field(default_factory=dict)
    items_previous: Dict[str, float] = field(default_factory=dict)

    def has_data(self) -> bool:
        return len(self.items) > 0

    def to_dataframe(self) -> pd.DataFrame:
        rows = []
        for item in ["operating_net", "investing_net", "financing_net",
                      "net_increase", "beginning_cash", "ending_cash"]:
            if item in self.items:
                rows.append((item, self.items.get(item, 0),
                             self.items_previous.get(item, 0)))
        return pd.DataFrame(rows, columns=["项目", "本期", "上期"])


@dataclass
class FinancialRatios:
    """财务比率分析。"""
    dso: float = 0.0           # 应收账款周转天数
    dpo: float = 0.0           # 应付账款周转天数
    inventory_days: float = 0.0  # 存货周转天数
    cash_conversion_cycle: float = 0.0  # 现金转换周期
    current_ratio: float = 0.0     # 流动比率
    quick_ratio: float = 0.0       # 速动比率
    debt_ratio: float = 0.0        # 资产负债率
    equity_multiplier: float = 0.0  # 权益乘数

    def to_dataframe(self) -> pd.DataFrame:
        rows = [
            ("应收账款周转天数(DSO)", f"{self.dso:.1f} 天"),
            ("应付账款周转天数(DPO)", f"{self.dpo:.1f} 天"),
            ("现金转换周期", f"{self.cash_conversion_cycle:.1f} 天"),
            ("流动比率", f"{self.current_ratio:.2f}"),
            ("速动比率", f"{self.quick_ratio:.2f}"),
            ("资产负债率", f"{self.debt_ratio:.1%}"),
        ]
        return pd.DataFrame(rows, columns=["指标", "值"])


def _auto_map_columns(df: pd.DataFrame) -> Dict[str, str]:
    """自动检测列映射。"""
    mapping = {}
    col_lower = {c: c.lower() for c in df.columns}

    for col, lower in col_lower.items():
        if any(kw in lower for kw in ["date", "日期", "期间", "period", "month"]):
            mapping["date"] = col
        elif any(kw in lower for kw in ["科目", "项目", "account", "item", "类别"]):
            mapping["category"] = col
        elif any(kw in lower for kw in ["期末余额", "期末", "本期金额", "current", "ending", "期末数"]):
            mapping["amount"] = col
        elif any(kw in lower for kw in ["期初余额", "期初", "上期金额", "previous", "beginning", "期初数"]):
            mapping["amount_prev"] = col

    return mapping


def _parse_bs(df: pd.DataFrame) -> BSData:
    """解析资产负债表。"""
    mapping = _auto_map_columns(df)
    if not mapping.get("date"):
        mapping["date"] = df.columns[0]  # fallback
    if not mapping.get("category"):
        mapping["category"] = df.columns[1] if len(df.columns) > 1 else df.columns[0]

    cat_col = mapping["category"]
    amt_col = mapping.get("amount")
    prev_col = mapping.get("amount_prev")

    result = BSData()
    if amt_col:
        for _, row in df.iterrows():
            key = _standardize_name(str(row.get(cat_col, "")))
            val = _to_float(row.get(amt_col))
            if key and val is not None:
                result.items[key] = result.items.get(key, 0) + val
    if prev_col:
        for _, row in df.iterrows():
            key = _standardize_name(str(row.get(cat_col, "")))
            val = _to_float(row.get(prev_col))
            if key and val is not None:
                result.items_previous[key] = result.items_previous.get(key, 0) + val

    return result


def _parse_cf(df: pd.DataFrame) -> CFData:
    """解析现金流量表。"""
    mapping = _auto_map_columns(df)
    if not mapping.get("date"):
        mapping["date"] = df.columns[0]
    if not mapping.get("category"):
        mapping["category"] = df.columns[1] if len(df.columns) > 1 else df.columns[0]

    cat_col = mapping["category"]
    amt_col = mapping.get("amount")
    prev_col = mapping.get("amount_prev")

    result = CFData()
    if amt_col:
        for _, row in df.iterrows():
            key = _standardize_cf(str(row.get(cat_col, "")))
            val = _to_float(row.get(amt_col))
            if key and val is not None:
                result.items[key] = result.items.get(key, 0) + val
    if prev_col:
        for _, row in df.iterrows():
            key = _standardize_cf(str(row.get(cat_col, "")))
            val = _to_float(row.get(prev_col))
            if key and val is not None:
                result.items_previous[key] = result.items_previous.get(key, 0) + val

    return result


def _standardize_name(name: str) -> str:
    """映射中文科目名到标准名。"""
    if not name:
        return ""
    name = name.strip()
    # 直接映射
    if name in BS_STANDARD_ITEMS:
        return BS_STANDARD_ITEMS[name]
    # 模糊匹配
    for cn, en in sorted(BS_STANDARD_ITEMS.items(), key=lambda x: -len(x[0])):
        if cn in name or name in cn:
            return en
    return ""


def _standardize_cf(name: str) -> str:
    name = name.strip()
    if name in CF_STANDARD_ITEMS:
        return CF_STANDARD_ITEMS[name]
    for cn, en in sorted(CF_STANDARD_ITEMS.items(), key=lambda x: -len(x[0])):
        if cn in name or name in cn:
            return en
    return ""


def _to_float(val) -> Optional[float]:
    try:
        return float(str(val).replace(",", "").replace(" ", ""))
    except (ValueError, TypeError, AttributeError):
        return None


def calculate_ratios(bs: BSData, cf: CFData, revenue: float = 0, cogs: float = 0) -> FinancialRatios:
    """基于BS/CF和P&L数据计算财务比率。"""
    ratios = FinancialRatios()

    # 流动比率
    ca = bs.items.get("current_assets", 0)
    cl = bs.items.get("current_liabilities", 0)
    if cl > 0:
        ratios.current_ratio = round(ca / cl, 2)

    # 速动比率
    inv = bs.items.get("inventory", 0)
    if cl > 0:
        ratios.quick_ratio = round((ca - inv) / cl, 2)

    # 资产负债率
    tl = bs.items.get("total_liabilities", 0)
    ta = bs.items.get("total_assets", 0)
    if ta > 0:
        ratios.debt_ratio = round(tl / ta, 4)

    # DSO（应收周转天数）
    ar = bs.items.get("ar", 0)
    if revenue > 0 and ar > 0:
        ratios.dso = round(ar / revenue * 365, 1)

    # DPO（应付周转天数）
    ap = bs.items.get("ap", 0)
    if cogs > 0 and ap > 0:
        ratios.dpo = round(ap / cogs * 365, 1)

    # 存货周转天数
    if cogs > 0 and inv > 0:
        ratios.inventory_days = round(inv / cogs * 365, 1)

    # 现金转换周期
    ratios.cash_conversion_cycle = round(ratios.dso + ratios.inventory_days - ratios.dpo, 1)

    return ratios


def analyze_fs(
    bs_df: Optional[pd.DataFrame],
    cf_df: Optional[pd.DataFrame],
    revenue: float = 0,
    cogs: float = 0,
    company_name: str = "",
) -> Dict[str, Any]:
    """分析财务报表。"""
    result = {"company_name": company_name}

    if bs_df is not None and not bs_df.empty:
        bs = _parse_bs(bs_df)
        result["bs"] = bs
    else:
        result["bs"] = BSData()

    if cf_df is not None and not cf_df.empty:
        cf = _parse_cf(cf_df)
        result["cf"] = cf
    else:
        result["cf"] = CFData()

    if result["bs"].has_data() or result["cf"].has_data():
        result["ratios"] = calculate_ratios(result["bs"], result["cf"], revenue, cogs)

    insights = []
    if result.get("ratios"):
        r = result["ratios"]
        if r.current_ratio < 1.5:
            insights.append(f"[注意] 流动比率 {r.current_ratio:.1f} < 1.5，短期偿债压力较大")
        elif r.current_ratio > 3:
            insights.append(f"流动比率 {r.current_ratio:.1f} 较高，资金利用效率可能偏低")
        if r.dso > 60:
            insights.append(f"DSO {r.dso:.0f} 天，回款周期偏长")
        if r.debt_ratio > 0.6:
            insights.append(f"资产负债率 {r.debt_ratio:.1%}，财务杠杆较高")
        if r.cash_conversion_cycle > 90:
            insights.append(f"现金转换周期 {r.cash_conversion_cycle:.0f} 天，运营资金压力较大")

    result["insights"] = insights
    return result
