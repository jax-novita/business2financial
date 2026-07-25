"""反馈闭环 — 滚动回测结果校准核心假设。

流程：
  1. rolling_forecast 检测到连续偏差 → 生成校准建议
  2. 用户确认校准项
  3. 写入 config.json，下次预测用新参数
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from .rolling_forecast import RollingForecastResult


@dataclass
class CalibrationItem:
    """单条校准建议。"""

    assumption_name: str        # 对应 assumptions 中的 name
    display_name: str           # 显示名
    old_value: float            # 原值
    suggested_value: float      # 建议值
    unit: str = ""              # 单位
    reason: str = ""            # 校准原因
    confidence: float = 0.6     # 建议置信度
    accepted: bool = False      # 用户是否接受


@dataclass
class CalibrationResult:
    """校准结果。"""

    company_name: str = ""
    items: List[CalibrationItem] = field(default_factory=list)
    summary: Dict[str, Any] = field(default_factory=dict)
    accepted_count: int = 0
    skipped_count: int = 0

    def items_dataframe(self) -> pd.DataFrame:
        """校准建议表。"""
        rows = []
        for item in self.items:
            rows.append([
                item.display_name,
                item.old_value,
                item.suggested_value,
                item.unit,
                item.reason,
                "已接受" if item.accepted else "待确认",
            ])
        return pd.DataFrame(rows, columns=["假设", "原值", "建议值", "单位", "原因", "状态"])

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# 校准引擎
# ---------------------------------------------------------------------------

# 校准规则：{假设名: (反推函数, 阈值, 显示名, 单位)}
# 反推函数：从实际数据反推出该假设的实际值

_CALIBRATION_RULES: Dict[str, Tuple] = {
    "new_customers_per_month": (
        "月新增客户数", "个/月",
        lambda rf: _infer_new_customers(rf),
        0.15,  # 偏差超过 15% 就触发校准
    ),
    "monthly_churn_rate": (
        "月流失率", "%",
        lambda rf: _infer_churn_rate(rf),
        0.20,
    ),
    "avg_revenue_per_customer": (
        "平均客单价", "元",
        lambda rf: _infer_arpu(rf),
        0.10,
    ),
    "new_projects_per_month": (
        "月新签项目数", "个/月",
        lambda rf: _infer_new_projects(rf),
        0.15,
    ),
    "avg_project_value": (
        "平均项目金额", "元",
        lambda rf: _infer_avg_project_value(rf),
        0.15,
    ),
}


def _infer_new_customers(rf: RollingForecastResult) -> Optional[float]:
    """从实际收入反推月新增客户数。"""
    # 需要实际收入序列
    df = rf.comparison_dataframe()
    if df.empty:
        return None
    rev_data = df[df["metric"] == "收入"]
    if len(rev_data) < 2:
        return None
    actuals = rev_data["actual"].values
    # 简单估算：收入增长 ÷ 客单价 ≈ 新增客户数
    growth = actuals[-1] - actuals[0]
    # 用平均客单价估算（如果没有，取 50000 默认）
    arpu = 50000
    inferred = max(0, growth / max(arpu, 1) / max(len(actuals) - 1, 1))
    return round(inferred, 1)


def _infer_churn_rate(rf: RollingForecastResult) -> Optional[float]:
    """估算实际流失率。"""
    df = rf.comparison_dataframe()
    if df.empty:
        return None
    rev_data = df[df["metric"] == "收入"]
    if len(rev_data) < 3:
        return None
    actuals = rev_data["actual"].values
    # 月环比增长率
    changes = [(actuals[i] - actuals[i - 1]) / max(actuals[i - 1], 1)
               for i in range(1, len(actuals))]
    avg_change = np.mean(changes) if changes else 0
    # 如果增长放缓，可能是流失增加
    churn = max(0, 0.03 - avg_change)  # 基准 3% + 增长变化
    return round(min(churn, 0.2), 4)


def _infer_arpu(rf: RollingForecastResult) -> Optional[float]:
    """估算实际客单价。"""
    df = rf.comparison_dataframe()
    if df.empty:
        return None
    rev_data = df[df["metric"] == "收入"]
    if rev_data.empty:
        return None
    # 取最近 3 个月实际收入均值
    actuals = rev_data["actual"].values[-3:]
    if len(actuals) == 0:
        return None
    avg_monthly_rev = np.mean(actuals)
    # 假设客户数约 100（如果数据不足则用默认）
    est_customers = 100
    return round(avg_monthly_rev / max(est_customers, 1), 2)


def _infer_new_projects(rf: RollingForecastResult) -> Optional[float]:
    """估算月新签项目数。"""
    df = rf.comparison_dataframe()
    if df.empty:
        return None
    # 看收入变化幅度
    rev_data = df[df["metric"] == "收入"]
    if len(rev_data) < 2:
        return None
    actuals = rev_data["actual"].values
    changes = [abs(actuals[i] - actuals[i - 1]) / max(actuals[i - 1], 1)
               for i in range(1, len(actuals))]
    avg_change = np.mean(changes) if changes else 0
    # 大波动意味着项目制
    if avg_change > 0.15:
        avg_value = 500000
        inferred = np.mean([abs(actuals[i] - actuals[i - 1]) for i in range(1, len(actuals))])
        projects = max(1, round(inferred / max(avg_value, 1)))
        return float(projects)
    return 2.0


def _infer_avg_project_value(rf: RollingForecastResult) -> Optional[float]:
    """估算平均项目金额。"""
    df = rf.comparison_dataframe()
    if df.empty:
        return None
    rev_data = df[df["metric"] == "收入"]
    if len(rev_data) < 3:
        return None
    actuals = rev_data["actual"].values
    changes = [abs(actuals[i] - actuals[i - 1]) for i in range(1, len(actuals))]
    avg_change = np.mean(changes) if changes else 0
    return round(max(avg_change, 100000), 2)


# ---------------------------------------------------------------------------
# 外部接口
# ---------------------------------------------------------------------------

def run_calibration(
    rf_result: RollingForecastResult,
    current_assumptions: Optional[List[Dict[str, Any]]] = None,
    threshold_multiplier: float = 1.0,
) -> CalibrationResult:
    """根据滚动回测结果运行校准，生成假设调整建议。

    Parameters
    ----------
    rf_result : RollingForecastResult
        滚动回测结果（含实际 vs 预测对比）。
    current_assumptions : list of dict, optional
        当前 config 中的核心假设列表。
    threshold_multiplier : float
        阈值倍数，默认 1.0。

    Returns
    -------
    CalibrationResult
    """
    result = CalibrationResult(company_name=rf_result.company_name)

    if not rf_result.comparison_rows:
        return result

    # 将当前假设建成查找表
    current_values: Dict[str, float] = {}
    if current_assumptions:
        for a in current_assumptions:
            if isinstance(a, dict):
                current_values[a.get("name", "")] = a.get("value", 0)

    # 逐条规则校准
    for rule_key, (display_name, unit, infer_fn, threshold) in _CALIBRATION_RULES.items():
        suggested = infer_fn(rf_result)
        if suggested is None:
            continue

        old_val = current_values.get(rule_key, suggested)
        # 检查偏差是否超阈值
        if old_val > 0:
            deviation = abs(suggested - old_val) / old_val
            if deviation < threshold * threshold_multiplier:
                continue  # 偏差不够大，跳过

        # 生成原因
        direction = "上升" if suggested > old_val else "下降"
        pct = abs(suggested - old_val) / max(old_val, 1) * 100
        reason = f"实际数据反推建议{direction}（偏差 {pct:.0f}%）"

        item = CalibrationItem(
            assumption_name=rule_key,
            display_name=display_name,
            old_value=old_val,
            suggested_value=suggested,
            unit=unit,
            reason=reason,
        )
        result.items.append(item)

    result.summary = {
        "总校准项": len(result.items),
        "触发校准的假设数": len(result.items),
    }

    return result


def apply_calibration(
    assumptions_list: List[Dict[str, Any]],
    calibration_result: CalibrationResult,
    accepted_keys: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """将用户接受的校准项应用到假设列表中。

    Parameters
    ----------
    assumptions_list : list of dict
        当前假设列表。
    calibration_result : CalibrationResult
        校准结果。
    accepted_keys : list of str, optional
        用户接受的假设名列表。None 表示全部接受。

    Returns
    -------
    list of dict
        更新后的假设列表。
    """
    accepted = set(accepted_keys or [])
    updated = list(assumptions_list)

    for item in calibration_result.items:
        if accepted_keys is not None and item.assumption_name not in accepted:
            continue
        item.accepted = True
        # 更新假设列表
        for a in updated:
            if isinstance(a, dict) and a.get("name") == item.assumption_name:
                a["value"] = item.suggested_value
                a["source"] = "calibration"
                a["confidence"] = max(a.get("confidence", 0.5), item.confidence)
                break

    return updated
