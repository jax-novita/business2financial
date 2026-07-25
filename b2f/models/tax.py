"""税务处理模块 — 税务画像、全税种测算、申报日历。

由 ``b2f tax`` 子命令驱动，独立的 LLM 问诊流程。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd


# ---------------------------------------------------------------------------
# 税务画像
# ---------------------------------------------------------------------------

@dataclass
class TaxProfile:
    """公司税务配置。"""

    company_name: str = ""

    # 增值税
    vat_rate: float = 0.06          # 税率 6%/9%/13%
    vat_filing: str = "monthly"     # monthly / quarterly
    input_ratio: float = 0.7        # 进项占成本比例（估算可抵扣部分）

    # 附加税（按增值税额）
    city_construction: float = 0.07    # 城建税 7%
    education_surcharge: float = 0.03  # 教育费附加 3%
    local_education: float = 0.02      # 地方教育附加 2%

    # 企业所得税
    cit_rate: float = 0.25            # 25%/15%(高新)/2.5%(小微)
    cit_filing: str = "quarterly"     # quarterly / yearly

    # 其他
    stamp_duty_rate: float = 0.0003   # 印花税（合同金额）
    is_small_scale_vat: bool = False  # 小规模纳税人
    has_withholding: bool = False     # 是否涉及代扣代缴

    # 优惠政策
    is_high_tech: bool = False        # 高新技术企业
    software_vat_refund: bool = False # 软件产品即征即退
    rd_deduction: bool = False        # 研发费用加计扣除

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_dataframe(self) -> pd.DataFrame:
        rows = [
            ("增值税税率", f"{self.vat_rate:.0%}"),
            ("增值税申报", "按月" if self.vat_filing == "monthly" else "按季"),
            ("附加税合计", f"{(self.city_construction + self.education_surcharge + self.local_education):.0%}"),
            ("企业所得税率", f"{self.cit_rate:.0%}"),
            ("所得税申报", "按季预缴" if self.cit_filing == "quarterly" else "按年"),
            ("印花税率", f"{self.stamp_duty_rate:.4%}"),
            ("进项抵扣比例", f"{self.input_ratio:.0%}"),
            ("高新技术企业", "是" if self.is_high_tech else "否"),
            ("软件即征即退", "是" if self.software_vat_refund else "否"),
            ("研发加计扣除", "是" if self.rd_deduction else "否"),
        ]
        return pd.DataFrame(rows, columns=["税种/项目", "配置"])


# ---------------------------------------------------------------------------
# 税务测算
# ---------------------------------------------------------------------------

@dataclass
class TaxCalculation:
    """月度税务测算结果。"""

    company_name: str = ""
    monthly_taxes: Dict[str, Dict[str, float]] = field(default_factory=dict)
    annual_summary: Dict[str, float] = field(default_factory=dict)

    def monthly_dataframe(self) -> pd.DataFrame:
        """税务月度明细表（科目为行，月份为列）。"""
        if not self.monthly_taxes:
            return pd.DataFrame()
        df = pd.DataFrame.from_dict(self.monthly_taxes, orient="index")
        df.index.name = "月份"
        # 转置成科目为行、月份为列
        df_t = df.T
        df_t.index.name = "税种"
        return df_t.reset_index()

    def summary_dataframe(self) -> pd.DataFrame:
        """年度税务汇总表。"""
        if not self.annual_summary:
            return pd.DataFrame()
        return pd.DataFrame(
            list(self.annual_summary.items()), columns=["税种", "全年金额"]
        )


def calculate_taxes(
    profile: TaxProfile,
    monthly_pl: Dict[str, Dict[str, float]],
) -> TaxCalculation:
    """基于税务画像和财务模型 P&L 计算各月税务。

    逐月计算：增值税、附加税、企业所得税（预缴）、印花税。
    """
    calc = TaxCalculation()
    calc.company_name = profile.company_name

    total_vat = 0.0
    total_surcharge = 0.0
    total_cit = 0.0
    total_stamp = 0.0
    monthly_taxes: Dict[str, Dict[str, float]] = {}
    # CIT 季度累计
    cit_accumulated_profit = 0.0
    cit_paid = 0.0

    for month_key in sorted(monthly_pl.keys()):
        pl = monthly_pl[month_key]
        revenue = pl.get("revenue", 0)
        cogs = pl.get("cogs", 0)
        operating_profit = pl.get("operating_profit", 0)

        # 增值税（简易计税）
        vat_output = revenue * profile.vat_rate
        if profile.is_small_scale_vat:
            vat = vat_output  # 小规模不能抵扣
        else:
            vat_input = cogs * profile.input_ratio * profile.vat_rate
            vat = max(vat_output - vat_input, 0)

        # 软件即征即退（增值税超 3% 部分退还）
        vat_refund = 0
        if profile.software_vat_refund:
            threshold = revenue * 0.03
            if vat > threshold:
                vat_refund = vat - threshold
                vat = threshold

        # 附加税
        surcharge_rate = profile.city_construction + profile.education_surcharge + profile.local_education
        surcharge = vat * surcharge_rate

        # 所得税（季度预缴）
        cit = 0.0
        if profile.cit_filing == "quarterly":
            month_num = int(month_key.split("-")[1])
            cit_accumulated_profit += operating_profit
            if month_num in (3, 6, 9, 12):
                cit_quarter = cit_accumulated_profit * profile.cit_rate
                cit = max(cit_quarter - cit_paid, 0)
                cit_paid = cit_quarter

        # 印花税（按收入估算）
        stamp = revenue * profile.stamp_duty_rate

        # 研发加计扣除（季度申报时调整应纳税所得额）
        rd_deduction_amount = 0
        if profile.rd_deduction and "rd_expense" in pl:
            rd = pl["rd_expense"]
            rd_deduction_amount = rd * 0.5  # 加计扣除 50%

        monthly_taxes[month_key] = {
            "收入": round(revenue, 2),
            "增值税销项": round(vat_output, 2),
            "增值税(实缴)": round(vat, 2),
            "软件即征即退": round(vat_refund, 2) if vat_refund else 0,
            "附加税": round(surcharge, 2),
            "企业所得税(预缴)": round(cit, 2),
            "印花税": round(stamp, 2),
            "研发加计扣除": round(rd_deduction_amount, 2),
            "税金合计": round(vat + surcharge + cit + stamp, 2),
        }

        total_vat += vat
        total_surcharge += surcharge
        total_cit += cit
        total_stamp += stamp

    calc.monthly_taxes = monthly_taxes
    calc.annual_summary = {
        "增值税(实缴)": round(total_vat, 2),
        "附加税": round(total_surcharge, 2),
        "企业所得税(预缴)": round(total_cit, 2),
        "印花税": round(total_stamp, 2),
        "税金合计": round(total_vat + total_surcharge + total_cit + total_stamp, 2),
    }

    return calc


# ---------------------------------------------------------------------------
# 税务日历
# ---------------------------------------------------------------------------

@dataclass
class TaxCalendarItem:
    """单条申报提醒。"""

    month: int          # 1-12
    day: int            # 申报截止日
    tax_type: str       # 增值税/附加税/所得税...
    period: str         # 所属期
    frequency: str      # monthly / quarterly / yearly
    notes: str = ""


@dataclass
class TaxCalendar:
    """全年税务申报日历。"""

    year: int = 2025
    items: List[TaxCalendarItem] = field(default_factory=list)

    def to_dataframe(self) -> pd.DataFrame:
        rows = []
        for item in self.items:
            rows.append({
                "月份": f"{self.year}-{item.month:02d}",
                "截止日": f"{self.year}-{item.month:02d}-{item.day:02d}",
                "税种": item.tax_type,
                "所属期": item.period,
                "频率": "月报" if item.frequency == "monthly" else "季报" if item.frequency == "quarterly" else "年报",
                "备注": item.notes,
            })
        return pd.DataFrame(rows).sort_values(["月份", "税种"])


def build_calendar(
    profile: TaxProfile,
    year: int = 2025,
    vat_day: int = 15,
    cit_month_days: Optional[Dict[int, int]] = None,
    annual_day: str = "05-31",
) -> TaxCalendar:
    """生成税务申报日历。

    Parameters
    ----------
    profile : TaxProfile
        税务配置。
    year : int
        日历年份。
    vat_day : int
        增值税/附加税每月截止日（默认 15 日）。
    cit_month_days : dict, optional
        季度预缴月份及截止日，如 {3: 15, 6: 15, 9: 15, 12: 15}。
    annual_day : str
        汇算清缴截止日，如 "05-31"。
    """
    cal = TaxCalendar(year=year)
    cit_days = cit_month_days or {3: 15, 6: 15, 9: 15, 12: 15}

    for month in range(1, 13):
        # 增值税（按月/按季）
        if profile.vat_filing == "monthly":
            cal.items.append(TaxCalendarItem(
                month=month, day=vat_day,
                tax_type="增值税", period=f"{year}年{month}月",
                frequency="monthly",
            ))
            cal.items.append(TaxCalendarItem(
                month=month, day=vat_day,
                tax_type="附加税", period=f"{year}年{month}月",
                frequency="monthly",
            ))
        elif month in (3, 6, 9, 12):
            q = month // 3
            cal.items.append(TaxCalendarItem(
                month=month, day=vat_day,
                tax_type="增值税", period=f"{year}年第{q}季度",
                frequency="quarterly",
            ))

        # 所得税预缴（按季）
        if profile.cit_filing == "quarterly" and month in cit_days:
            q = month // 3
            cal.items.append(TaxCalendarItem(
                month=month, day=cit_days[month],
                tax_type="企业所得税(预缴)", period=f"{year}年第{q}季度",
                frequency="quarterly",
            ))

    # 汇算清缴（年报）
    ann_month, ann_day = int(annual_day.split("-")[0]), int(annual_day.split("-")[1])
    cal.items.append(TaxCalendarItem(
        month=ann_month, day=ann_day,
        tax_type="企业所得税(汇算清缴)", period=f"{year}年度",
        frequency="yearly",
        notes="年度汇算清缴，次年5月31日前完成",
    ))

    return cal


# ---------------------------------------------------------------------------
# 税务仪表盘洞察
# ---------------------------------------------------------------------------

def generate_tax_insights(profile: TaxProfile, calc: TaxCalculation) -> List[str]:
    """生成税务分析洞察。"""
    insights = []

    if profile.is_high_tech:
        insights.append(f"高新技术企业适用 15% 所得税率（标准 25%），全年可节省企业所得税约 {calc.annual_summary.get('企业所得税(预缴)', 0) * (1 - 0.15/0.25):,.0f} 元")

    if profile.software_vat_refund:
        total_vat = calc.annual_summary.get("增值税(实缴)", 0)
        insights.append(f"软件产品即征即退政策适用，预计全年可退税约 {total_vat * 0.5:,.0f} 元（估算）")

    if profile.rd_deduction:
        insights.append("研发费用加计扣除可减少应纳税所得额，建议保留完整的研发项目台账")

    total_tax = calc.annual_summary.get("税金合计", 0)
    total_rev = sum(m.get("收入", 0) for m in calc.monthly_taxes.values())
    if total_rev > 0:
        tax_rate = total_tax / total_rev
        insights.append(f"综合税负率 {tax_rate:.1%}（全年税费 {total_tax:,.0f} / 收入 {total_rev:,.0f}）")

    return insights
