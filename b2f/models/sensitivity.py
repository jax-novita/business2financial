"""敏感性分析模块。

对财务模型的关键驱动变量做敏感性分析，输出：
  - 单变量敏感性表（每个变量在不同变动幅度下的净利润变化）
  - 双变量敏感性矩阵（收入增长率 × 毛利率）
  - 关键驱动因素排名
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from ..config import Config
from .business_model import BusinessModel
from .financial_model import FinancialModel, FinancialModelBuilder

@dataclass
class SensitivityResult:
    """敏感性分析结果。"""
    base_net_profit: float = 0.0
    single_var_tables: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    two_var_matrix: Optional[Dict[str, Any]] = None
    key_drivers: List[Dict[str, Any]] = field(default_factory=list)
    insights: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def single_var_dataframes(self) -> Dict[str, pd.DataFrame]:
        dfs = {}
        for var, info in self.single_var_tables.items():
            dfs[var] = pd.DataFrame(info["rows"], columns=["变动幅度", "净利润", "净利润变动%", "敏感系数"])
        return dfs

    def two_var_dataframe(self) -> pd.DataFrame:
        if not self.two_var_matrix:
            return pd.DataFrame()
        m = self.two_var_matrix
        rows = []
        for r_val in m["rows_var"]:
            row = [r_val]
            for c_val in m["cols_var"]:
                row.append(m["matrix"][f"{r_val}"][f"{c_val}"])
            rows.append(row)
        return pd.DataFrame(rows, columns=[m["row_var"]] + [str(c) for c in m["cols_var"]])

class SensitivityAnalyzer:
    """敏感性分析器。"""

    # 可调变量定义
    VAR_LABELS = {
        "revenue_growth": "收入增长率",
        "gross_margin": "毛利率",
        "sales_marketing_ratio": "销售费用率",
        "rd_ratio": "研发费用率",
        "general_admin_ratio": "管理费用率",
    }

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config()
        self.builder = FinancialModelBuilder(self.config)

    def analyze(
        self,
        bm: BusinessModel,
        variables: Optional[List[str]] = None,
        delta_range: Optional[List[float]] = None,
    ) -> SensitivityResult:
        variables = variables or self.config.sensitivity_vars
        delta_range = delta_range or self.config.sensitivity_range

        # 基准模型
        base_fm = self.builder.build(bm, forecast_months=12)
        base_net = sum(r["net_profit"] for r in base_fm.monthly_pl.values())

        result = SensitivityResult(base_net_profit=round(base_net, 2))

        # ---- 单变量分析 ----
        for var in variables:
            rows = []
            for delta in delta_range:
                custom = self._make_custom_assumptions(bm, var, delta)
                fm = self.builder.build(bm, forecast_months=12, custom_assumptions=custom)
                net = sum(r["net_profit"] for r in fm.monthly_pl.values())
                pct_change = (net - base_net) / abs(base_net) if base_net != 0 else 0
                sensitivity_coef = pct_change / delta if delta != 0 else 0
                rows.append({
                    "变动幅度": f"{delta:+.0%}",
                    "净利润": round(net, 2),
                    "净利润变动%": f"{pct_change:+.2%}",
                    "敏感系数": round(sensitivity_coef, 2),
                })
            result.single_var_tables[var] = {
                "label": self.VAR_LABELS.get(var, var),
                "rows": rows,
            }

        # ---- 双变量矩阵（收入增长率 × 毛利率）----
        result.two_var_matrix = self._two_var_sensitivity(
            bm, "revenue_growth", "gross_margin", delta_range, delta_range, base_net
        )

        # ---- 关键驱动因素排名 ----
        drivers = []
        for var, info in result.single_var_tables.items():
            # 取 +10% 时的敏感系数绝对值作为排名依据
            coef_10 = None
            for row in info["rows"]:
                if row["变动幅度"] == "+10%":
                    coef_10 = abs(row["敏感系数"])
                    break
            if coef_10 is None and info["rows"]:
                coef_10 = abs(info["rows"][-1]["敏感系数"])
            drivers.append({
                "变量": info["label"],
                "敏感系数": round(coef_10, 2),
                "影响程度": "高" if coef_10 > 1.0 else "中" if coef_10 > 0.3 else "低",
            })
        drivers.sort(key=lambda x: x["敏感系数"], reverse=True)
        result.key_drivers = drivers

        # ---- 洞察 ----
        result.insights = self._generate_insights(result, base_net)
        return result

    def _make_custom_assumptions(
        self, bm: BusinessModel, var: str, delta: float
    ) -> Dict[str, Any]:
        base_growth = bm.revenue_growth_rate if bm.revenue_growth_rate != 0 else 0.02
        base_gm = bm.gross_margin if bm.gross_margin > 0 else self.config.industry_gross_margin / 100
        ratios = self.config.expense_ratios

        if var == "revenue_growth":
            return {"revenue_growth": base_growth * (1 + delta)}
        elif var == "gross_margin":
            return {"gross_margin": max(base_gm + delta, 0.01)}
        elif var == "sales_marketing_ratio":
            return {"sales_marketing_ratio": max(ratios["sales_marketing"] + delta, 0)}
        elif var == "rd_ratio":
            return {"rd_ratio": max(ratios["rd"] + delta, 0)}
        elif var == "general_admin_ratio":
            return {"general_admin_ratio": max(ratios["general_admin"] + delta, 0)}
        return {}

    def _two_var_sensitivity(
        self,
        bm: BusinessModel,
        row_var: str,
        col_var: str,
        row_deltas: List[float],
        col_deltas: List[float],
        base_net: float,
    ) -> Dict[str, Any]:
        matrix: Dict[str, Dict[str, float]] = {}
        for r_delta in row_deltas:
            r_key = f"{r_delta:+.0%}"
            matrix[r_key] = {}
            row_custom = self._make_custom_assumptions(bm, row_var, r_delta)
            for c_delta in col_deltas:
                c_key = f"{c_delta:+.0%}"
                col_custom = self._make_custom_assumptions(bm, col_var, c_delta)
                merged = {**row_custom, **col_custom}
                fm = self.builder.build(bm, forecast_months=12, custom_assumptions=merged)
                net = sum(r["net_profit"] for r in fm.monthly_pl.values())
                pct_change = (net - base_net) / abs(base_net) if base_net != 0 else 0
                matrix[r_key][c_key] = round(pct_change, 4)

        return {
            "row_var": self.VAR_LABELS.get(row_var, row_var),
            "col_var": self.VAR_LABELS.get(col_var, col_var),
            "rows_var": [f"{d:+.0%}" for d in row_deltas],
            "cols_var": [f"{d:+.0%}" for d in col_deltas],
            "matrix": matrix,
        }

    def _generate_insights(self, result: SensitivityResult, base_net: float) -> List[str]:
        insights: List[str] = []
        if not result.key_drivers:
            return insights

        top = result.key_drivers[0]
        insights.append(
            f"最敏感的驱动因素为「{top['变量']}」（敏感系数 {top['敏感系数']}），"
            f"该变量每变动 10%，净利润将变动约 {abs(top['敏感系数']) * 10:.1f}%。"
        )

        if len(result.key_drivers) >= 2:
            second = result.key_drivers[1]
            insights.append(
                f"次要驱动因素为「{second['变量']}」（敏感系数 {second['敏感系数']}）。"
            )

        # 双变量矩阵极端值
        if result.two_var_matrix:
            m = result.two_var_matrix["matrix"]
            max_val = max(max(row.values()) for row in m.values())
            min_val = min(min(row.values()) for row in m.values())
            insights.append(
                f"在「收入增长率×毛利率」双变量分析中，净利润变动区间为 "
                f"{min_val:+.1%} ~ {max_val:+.1%}。"
            )

        if base_net < 0:
            insights.append("[注意] 基准情景下净利润为负，建议重点优化成本结构或收入策略。")

        return insights
