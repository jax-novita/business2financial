"""蒙特卡洛模拟 — 基于核心假设的概率分布生成预测区间。

对每个核心假设施加正态分布扰动，运行 N 次模拟，
输出 P10（悲观）、P50（中位）、P90（乐观）三个情景。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .assumptions import AssumptionSet, project_revenue_by_assumptions
from .business_model import BusinessModel


@dataclass
class SimulationResult:
    """蒙特卡洛模拟结果。"""

    company_name: str = ""
    forecast_months: int = 12
    trials: int = 0

    # P10 / P50 / P90 三个情景的各指标
    scenarios: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # 月度模拟区间
    monthly_range: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # 各指标分布统计
    metrics: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # 模拟使用的假设不确定性
    assumption_stds: Dict[str, float] = field(default_factory=dict)

    def to_dataframe(self) -> pd.DataFrame:
        """转成可读的对比表。"""
        rows = []
        for metric in ["预测期总收入", "预测期净利润", "终月收入"]:
            base = self.metrics.get(metric, {})
            rows.append([
                metric,
                base.get("p10", 0),
                base.get("p50", 0),
                base.get("p90", 0),
                base.get("std", 0),
            ])
        return pd.DataFrame(rows, columns=["指标", "P10(悲观)", "P50(基准)", "P90(乐观)", "标准差"])

    def monthly_dataframe(self) -> pd.DataFrame:
        """月度收入区间表。"""
        if not self.monthly_range:
            return pd.DataFrame()
        rows = []
        for month, values in sorted(self.monthly_range.items()):
            rows.append({
                "月份": month,
                "P10": values.get("p10", 0),
                "P50": values.get("p50", 0),
                "P90": values.get("p90", 0),
            })
        return pd.DataFrame(rows)


def run_monte_carlo(
    bm: BusinessModel,
    assumptions: AssumptionSet,
    forecast_months: int = 12,
    trials: int = 1000,
    seed: int = 42,
    uncertainty_std: float = 0.15,
) -> SimulationResult:
    """运行蒙特卡洛模拟。

    Parameters
    ----------
    bm : BusinessModel
        商业模式（提供季节性等参考）。
    assumptions : AssumptionSet
        核心假设集。
    forecast_months : int
        预测月数。
    trials : int
        模拟次数。
    seed : int
        随机种子。
    uncertainty_std : float
        假设不确定性的默认标准差比例（相对值）。

    Returns
    -------
    SimulationResult
    """
    np.random.seed(seed)

    result = SimulationResult(
        company_name=bm.company_name,
        forecast_months=forecast_months,
        trials=trials,
    )

    if not assumptions.assumptions:
        return result

    # ---- 提取假设的值和不确定性 ----
    assumption_values: Dict[str, float] = {}
    assumption_stds: Dict[str, float] = {}

    for a in assumptions.assumptions:
        assumption_values[a.name] = a.value
        # 不确定性：置信度越高，标准差越小
        conf = a.confidence if hasattr(a, "confidence") else 0.5
        std_ratio = max(0.05, uncertainty_std * (1 - conf) * 2)
        assumption_stds[a.name] = max(a.value * std_ratio, a.value * 0.01)
        # 钳制防止负值
        if a.min_value is not None:
            assumption_stds[a.name] = min(assumption_stds[a.name], (a.value - a.min_value) / 2)
        if a.max_value is not None:
            assumption_stds[a.name] = min(assumption_stds[a.name], (a.max_value - a.value) / 2)

    result.assumption_stds = {a.display_name: s for a, s in zip(assumptions.assumptions, assumption_stds.values())}

    # ---- 收集所有模拟结果 ----
    all_results: List[Dict[str, float]] = []
    monthly_all: Dict[str, List[float]] = {}

    existing_customers = len(bm.revenue_by_customer) if bm.revenue_by_customer else 0
    rev_values = list(bm.revenue_monthly.values()) if bm.revenue_monthly else [0]
    existing_revenue = rev_values[-1] if rev_values else 0

    for _ in range(trials):
        # 对每个假设加正态扰动
        perturbed = {}
        for a in assumptions.assumptions:
            std = assumption_stds.get(a.name, a.value * 0.1)
            val = np.random.normal(a.value, std)
            # 钳制到合理范围
            if a.min_value is not None:
                val = max(val, a.min_value)
            if a.max_value is not None:
                val = min(val, a.max_value)
            perturbed[a.name] = max(val, 0)

        # 创建扰动后的假设集
        trial_set = AssumptionSet(assumptions=[
            type(a)(**{**a.__dict__, "value": perturbed.get(a.name, a.value)})
            for a in assumptions.assumptions
        ])

        # 运行预测
        try:
            monthly = project_revenue_by_assumptions(
                trial_set, forecast_months,
                existing_revenue=existing_revenue,
                existing_customers=existing_customers,
                seasonality=bm.seasonality,
            )
            total_rev = sum(m["revenue"] for m in monthly.values())
            total_net = sum(m["net_profit"] for m in monthly.values())
            final_rev = list(monthly.values())[-1]["revenue"] if monthly else 0

            all_results.append({
                "总收入": total_rev,
                "净利润": total_net,
                "终月收入": final_rev,
            })

            for month_key, row in monthly.items():
                if month_key not in monthly_all:
                    monthly_all[month_key] = []
                monthly_all[month_key].append(row["revenue"])
        except Exception:
            continue

    if not all_results:
        return result

    # ---- 统计汇总 ----
    df = pd.DataFrame(all_results)

    for metric in ["总收入", "净利润", "终月收入"]:
        if metric in df.columns:
            values = df[metric].dropna()
            result.metrics[metric] = {
                "mean": float(values.mean()),
                "std": float(values.std()),
                "p10": float(values.quantile(0.1)),
                "p50": float(values.quantile(0.5)),
                "p90": float(values.quantile(0.9)),
                "min": float(values.min()),
                "max": float(values.max()),
            }

    result.scenarios = {
        "p10": {k: round(v["p10"], 2) for k, v in result.metrics.items()},
        "p50": {k: round(v["p50"], 2) for k, v in result.metrics.items()},
        "p90": {k: round(v["p90"], 2) for k, v in result.metrics.items()},
    }

    # 月度区间
    for month_key in sorted(monthly_all.keys()):
        values = monthly_all[month_key]
        result.monthly_range[month_key] = {
            "p10": round(float(np.percentile(values, 10)), 2),
            "p50": round(float(np.percentile(values, 50)), 2),
            "p90": round(float(np.percentile(values, 90)), 2),
        }

    return result
