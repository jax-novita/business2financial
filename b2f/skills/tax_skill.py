"""税务技能 — 税务画像 + 全税种测算 + 申报日历（独立子命令）。

流程:
  1. LLM 根据商业模型推断税务画像
  2. 用户交互确认（税率、优惠政策、申报日期）
  3. 基于财务模型 P&L 计算逐月税务
  4. 生成税务日历
  5. 保存税务配置到项目文件
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..config import Config, ensure_dirs
from ..llm import call_llm_parse_json
from ..models.financial_model import FinancialModel, FinancialModelBuilder
from ..models.business_model import BusinessModel
from ..models.tax import (
    TaxProfile,
    TaxCalculation,
    TaxCalendar,
    calculate_taxes,
    build_calendar,
    generate_tax_insights,
)
from ..project import find_config, ProjectConfig

# ---------------------------------------------------------------------------
# Phase 1: LLM 推断税务画像
# ---------------------------------------------------------------------------

TAX_SYSTEM_PROMPT = """你是一位税务专家。请根据公司的商业模式信息，
推断其适用的税务配置，包括增值税税率、附加税、企业所得税税率、优惠政策等。

请输出 JSON 格式，包含以下字段：
- vat_rate: 增值税税率（0.06/0.09/0.13）
- vat_filing: 申报频率（"monthly"/"quarterly"）
- input_ratio: 进项抵扣比例（0~1）
- cit_rate: 企业所得税率（0.25/0.15/0.025）
- cit_filing: 所得税申报方式（"quarterly"/"yearly"）
- is_high_tech: 是否高新技术企业
- software_vat_refund: 是否适用软件即征即退
- rd_deduction: 是否适用研发加计扣除
- is_small_scale_vat: 是否小规模纳税人
- tax_description: 一段中文的税务情况说明"""


TAX_USER_TEMPLATE = """公司名称: {company_name}
行业: {industry}

=== 商业模式信息 ===
业务类型: {business_type}
收入模式: {revenue_model}
可扩展性: {scalability}
商业模式描述: {bm_description}

请根据以上信息推断该公司的税务配置。"""


def run_tax_analysis(
    bm: BusinessModel,
    config: Config,
    company_name: str,
    output_dir: str,
    skip_llm: bool = False,
    non_interactive: bool = False,
) -> Dict[str, Any]:
    """执行税务分析全流程。

    Parameters
    ----------
    bm : BusinessModel
        商业模式分析结果。
    config : Config
        项目配置。
    company_name : str
        公司名称。
    output_dir : str
        输出目录。
    skip_llm : bool
        跳过 LLM，使用默认税务配置。
    non_interactive : bool
        非交互模式，不经过人工确认。

    Returns
    -------
    dict
        包含 {tax_profile, tax_calc, tax_calendar, tax_insights}。
    """
    print(f"\n{'='*60}")
    print(f"税务分析 — {company_name}")
    print(f"{'='*60}")

    # ---- 加载或创建税务画像 ----
    profile = TaxProfile(company_name=company_name)

    if skip_llm:
        print("\n使用默认税务配置（25%所得税、6%增值税、按月申报）")
        print("如需调整税务参数，请编辑 output/projects/xxx_tax_config.json")
    else:
        print(f"\n[1/4] LLM 分析税务画像...")
        user_prompt = TAX_USER_TEMPLATE.format(
            company_name=company_name,
            industry=config.industry,
            business_type=bm.business_type,
            revenue_model=bm.revenue_model,
            scalability=bm.scalability,
            bm_description=getattr(bm, "llm_description", ""),
        )

        try:
            result = call_llm_parse_json(TAX_SYSTEM_PROMPT, user_prompt)

            profile.vat_rate = result.get("vat_rate", 0.06)
            profile.vat_filing = result.get("vat_filing", "monthly")
            profile.input_ratio = result.get("input_ratio", 0.7)
            profile.cit_rate = result.get("cit_rate", 0.25)
            profile.cit_filing = result.get("cit_filing", "quarterly")
            profile.is_high_tech = result.get("is_high_tech", False)
            profile.software_vat_refund = result.get("software_vat_refund", False)
            profile.rd_deduction = result.get("rd_deduction", False)
            profile.is_small_scale_vat = result.get("is_small_scale_vat", False)

            tax_desc = result.get("tax_description", "")
            print(f"  LLM 推断结果: {tax_desc[:80]}...")
        except Exception as e:
            print(f"  [注意] LLM 分析失败: {e}，使用默认配置")

    # ---- 交互确认 ----
    if not skip_llm and not non_interactive:
        print(f"\n[2/4] 税务配置确认...")
        profile = _interactive_tax_config(profile)

    # ---- 构建财务模型并计算税务 ----
    print(f"\n[3/4] 计算税务...")
    fm = FinancialModelBuilder(config).build(bm, forecast_months=12)
    tax_calc = calculate_taxes(profile, fm.monthly_pl)

    # ---- 税务日历 ----
    print(f"\n[4/4] 生成税务日历...")
    vat_day = _ask_vat_day() if not non_interactive else 15
    cit_days = _ask_cit_days() if not non_interactive else {3: 15, 6: 15, 9: 15, 12: 15}

    calendar = build_calendar(
        profile, year=2025,
        vat_day=vat_day,
        cit_month_days=cit_days,
    )

    # ---- 洞察 ----
    tax_insights = generate_tax_insights(profile, tax_calc)

    # ---- 保存税务配置 ----
    project_dir = os.path.join(output_dir, "projects")
    ensure_dirs(project_dir)
    tax_config = {
        "company_name": company_name,
        "tax_profile": profile.to_dict(),
        "calendar_config": {
            "year": 2025,
            "vat_day": vat_day,
            "cit_month_days": {str(k): v for k, v in cit_days.items()},
        },
    }
    import json
    path = os.path.join(project_dir, f"{company_name}_tax_config.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tax_config, f, ensure_ascii=False, indent=2)

    # ---- 输出 ----
    print(f"\n  [OK] 税务配置已保存: {path}")
    print(f"\n  === 税务测算 === ")
    summary = tax_calc.annual_summary
    for k, v in summary.items():
        print(f"    {k}: {v:,.2f}")
    print(f"\n  === 洞察 ===")
    for ins in tax_insights:
        print(f"    {ins}")

    print(f"\n{'='*60}")
    print(f"税务分析完成！可通过以下命令导出明细:")
    print(f"  b2f table tax_summary --company \"{company_name}\"")
    print(f"  b2f table tax_monthly --company \"{company_name}\"")
    print(f"  b2f table tax_calendar --company \"{company_name}\"")
    print(f"{'='*60}")

    return {
        "tax_profile": profile,
        "tax_calc": tax_calc,
        "tax_calendar": calendar,
        "tax_insights": tax_insights,
    }


# ---------------------------------------------------------------------------
# 交互确认
# ---------------------------------------------------------------------------

def _interactive_tax_config(profile: TaxProfile) -> TaxProfile:
    """交互式税务配置确认。"""
    from .questionnaire import Question, Option, run_interactive_loop

    questions = [
        Question(1, "vat_rate", f"增值税税率？",
                 [Option("A", "6%（服务/软件）"), Option("B", "9%（工程/运输）"),
                  Option("C", "13%（货物/贸易）"), Option("D", "3%（小规模）")],
                 llm_pick="A", llm_confidence=0.8),
        Question(2, "cit_rate", f"企业所得税税率？",
                 [Option("A", "25%（标准）"), Option("B", "15%（高新技术企业）"),
                  Option("C", "2.5%（小型微利企业）")],
                 llm_pick="A", llm_confidence=0.7),
        Question(3, "vat_filing", f"增值税申报频率？",
                 [Option("A", "按月申报"), Option("B", "按季申报")],
                 llm_pick="A", llm_confidence=0.9),
        Question(4, "benefits", f"是否适用以下优惠政策？（可多选）",
                 [Option("A", "高新技术企业(15%所得税)"),
                  Option("B", "软件即征即退"),
                  Option("C", "研发费用加计扣除"),
                  Option("D", "以上都不适用")],
                 llm_pick="D", llm_confidence=0.5, free_text=True),
    ]

    answered = run_interactive_loop(questions)

    for q in answered:
        if q.user_answer == "A":
            if q.id == 1:
                profile.vat_rate = 0.06
            elif q.id == 2:
                profile.cit_rate = 0.25
            elif q.id == 3:
                profile.vat_filing = "monthly"
        elif q.user_answer == "B":
            if q.id == 1:
                profile.vat_rate = 0.09
            elif q.id == 2:
                profile.cit_rate = 0.15
                profile.is_high_tech = True
            elif q.id == 3:
                profile.vat_filing = "quarterly"
        elif q.user_answer == "C":
            if q.id == 1:
                profile.vat_rate = 0.13
            elif q.id == 2:
                profile.cit_rate = 0.025
        elif q.user_answer == "D":
            if q.id == 1:
                profile.is_small_scale_vat = True
                profile.vat_rate = 0.03
        # 优惠政策
        if q.id == 4:
            if q.user_answer == "A":
                profile.is_high_tech = True
                profile.cit_rate = 0.15
            elif q.user_answer == "B":
                profile.software_vat_refund = True
            elif q.user_answer == "C":
                profile.rd_deduction = True

    return profile


def _ask_vat_day() -> int:
    """询问增值税申报截止日。"""
    try:
        line = input("\n请设置增值税申报截止日（每月几号，默认 15）: ").strip()
        return int(line) if line else 15
    except (ValueError, EOFError, KeyboardInterrupt):
        return 15


def _ask_cit_days() -> Dict[int, int]:
    """询问所得税预缴截止日。"""
    print("\n请设置企业所得税预缴截止日（季度结束后第几天）：")
    days = {}
    for q_month, q_name in [(3, "第一季度(1-3月)"), (6, "第二季度(4-6月)"),
                             (9, "第三季度(7-9月)"), (12, "第四季度(10-12月)")]:
        try:
            d = input(f"  {q_name} 截止日（默认 15）: ").strip()
            days[q_month] = int(d) if d else 15
        except (ValueError, EOFError):
            days[q_month] = 15
    return days
