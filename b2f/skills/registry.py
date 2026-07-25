"""技能注册表 — 所有分析功能注册为独立技能，按需加载。

核心流程（b2f run）只包含:
  1. init → 配置生成 + 列映射
  2. deep-dive → 业务深度分析
  3. business_model → 商业模式

其他功能均为独立技能，通过 b2f skill run <name> 按需调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..config import Config
from ..loaders.rawdata_loader import RawDataBundle
from ..models.business_model import BusinessModel


@dataclass
class SkillDef:
    """技能定义。"""
    id: str                      # "financial-model"
    name: str                    # "财务模型预测"
    description: str             # "基于商业模式生成12-36个月P&L预测"
    requires: List[str]          # ["bm"] 前置依赖
    outputs: List[str]           # ["fm_monthly_pl", "fm_assumptions"]
    run: Callable                # (config, bundle, bm, args) -> dict


# 技能注册表
_SKILLS: Dict[str, SkillDef] = {}


def register(
    id: str,
    name: str,
    description: str,
    requires: List[str],
    outputs: List[str],
) -> Callable:
    """装饰器：注册一个技能。"""
    def decorator(fn: Callable) -> Callable:
        _SKILLS[id] = SkillDef(
            id=id,
            name=name,
            description=description,
            requires=requires,
            outputs=outputs,
            run=fn,
        )
        return fn
    return decorator


def get_skill(skill_id: str) -> Optional[SkillDef]:
    return _SKILLS.get(skill_id)


def list_skills(category: Optional[str] = None) -> List[SkillDef]:
    """列出所有技能。"""
    return list(_SKILLS.values())


def run_skill(
    skill_id: str,
    config: Config,
    bundle: RawDataBundle,
    bm: BusinessModel,
    args: Any = None,
) -> Dict[str, Any]:
    """运行指定技能。"""
    skill = get_skill(skill_id)
    if not skill:
        raise ValueError(f"未知技能: '{skill_id}'。使用 'b2f skill list' 查看可用技能。")
    return skill.run(config, bundle, bm, args)


# ===================================================================
# 技能注册
# ===================================================================

@register("financial-model", "财务模型预测", "基于商业模式生成12-36个月损益预测", ["bm"], ["fm_monthly_pl", "fm_assumptions", "fm_metrics"])
def _skill_fm(config, bundle, bm, args):
    from ..models.financial_model import FinancialModelBuilder
    fm = FinancialModelBuilder(config).build(bm, forecast_months=getattr(args, 'forecast_months', 12))
    print(f"  预测期总收入: {fm.metrics['预测期总收入']:,.0f}")
    return {"fm": fm}


@register("sensitivity", "敏感性分析", "对关键驱动变量做单/双变量敏感性分析", ["bm"], ["sr_single_var", "sr_two_var", "sr_drivers"])
def _skill_sr(config, bundle, bm, args):
    from ..models.sensitivity import SensitivityAnalyzer
    sr = SensitivityAnalyzer(config).analyze(bm)
    for d in sr.key_drivers:
        print(f"  {d['变量']}: 敏感系数={d['敏感系数']} ({d['影响程度']})")
    return {"sr": sr}


@register("rolling-forecast", "滚动回测", "实际 vs 预算 vs 预测的三方对比与差异分析", ["bm"], ["rf_comparison", "rf_summary"])
def _skill_rf(config, bundle, bm, args):
    from ..models.rolling_forecast import RollingForecastEngine
    rf = RollingForecastEngine(config).run(
        bm, budget_df=bundle.budget,
        actual_months=getattr(args, 'actual_months', 6),
        rolling_months=getattr(args, 'rolling_months', 6),
    )
    for ins in rf.insights:
        print(f"  {ins}")
    return {"rf": rf}


@register("tax", "税务分析", "全税种测算（增值税/附加税/所得税/印花税）+ 申报日历", ["bm"], ["tax_profile", "tax_summary", "tax_monthly", "tax_calendar"])
def _skill_tax(config, bundle, bm, args):
    from .tax_skill import run_tax_analysis
    result = run_tax_analysis(
        bm, config, config.company_name,
        config.output_dir,
        skip_llm=getattr(args, 'skip_llm', False),
        non_interactive=getattr(args, 'non_interactive', True),
    )
    return result


@register("monte-carlo", "蒙特卡洛模拟", "基于核心假设概率分布生成P10/P50/P90预测区间", ["bm"], ["mc_summary", "mc_monthly"])
def _skill_mc(config, bundle, bm, args):
    from ..models.monte_carlo import run_monte_carlo
    from ..models.assumptions import AssumptionSet
    from ..project import find_config
    project_cfg = find_config(config.company_name)
    if project_cfg and project_cfg.assumptions:
        assumptions = AssumptionSet.from_dict(project_cfg.assumptions)
        mc = run_monte_carlo(bm, assumptions, forecast_months=getattr(args, 'forecast_months', 12), trials=500)
        m = mc.metrics.get("总收入", {})
        print(f"  P50: {m.get('p50',0):,.0f}  P10: {m.get('p10',0):,.0f}  P90: {m.get('p90',0):,.0f}")
        return {"mc": mc}
    print("  [跳过] 无核心假设，请先运行 b2f init --non-interactive")
    return {}


@register("calibrate", "校准核心假设", "基于滚动回测偏差生成假设调整建议", ["bm"], ["calibration_items"])
def _skill_cal(config, bundle, bm, args):
    from ..models.calibration import run_calibration
    from ..models.rolling_forecast import RollingForecastEngine
    from ..project import find_config
    project_cfg = find_config(config.company_name)
    rf = RollingForecastEngine(config).run(
        bm, budget_df=bundle.budget,
        actual_months=getattr(args, 'actual_months', 6),
        rolling_months=getattr(args, 'rolling_months', 6),
    )
    cal = run_calibration(rf, current_assumptions=project_cfg.assumptions if project_cfg else [])
    if cal.items:
        print(f"  发现 {len(cal.items)} 项偏差:")
        for item in cal.items:
            print(f"    {item.display_name}: {item.old_value} → {item.suggested_value} {item.unit}")
    else:
        print("  所有假设与实际情况一致")
    return {"cal": cal}


@register("cvp", "本量利分析", "盈亏平衡点、安全边际率、经营杠杆、目标利润测算", ["bm"], ["cvp_summary"])
def _skill_cvp(config, bundle, bm, args):
    from ..models.cvp import analyze_cvp
    cvp = analyze_cvp(bm, bundle)
    print(f"  盈亏平衡点: {cvp.break_even_revenue:,.0f}")
    print(f"  安全边际率: {cvp.margin_of_safety:.1%}")
    for ins in cvp.insights:
        print(f"  {ins}")
    return {"cvp": cvp}


@register("ue", "单位经济分析", "CAC、LTV、LTV/CAC、回本周期", ["bm"], ["ue_summary"])
def _skill_ue(config, bundle, bm, args):
    from ..models.ue import analyze_ue
    ue = analyze_ue(bm, bundle)
    print(f"  CAC: {ue.cac:,.0f}  LTV: {ue.ltv:,.0f}  LTV/CAC: {ue.ltv_cac_ratio:.1f}")
    for ins in ue.insights:
        print(f"  {ins}")
    return {"ue": ue}


@register("hr-analytics", "人效分析", "人均创收/创利、人效趋势、人工成本占比", ["bm"], ["hr_summary", "hr_trend"])
def _skill_hr(config, bundle, bm, args):
    from ..models.hr_analytics import analyze_hr
    hr = analyze_hr(bm, bundle)
    print(f"  人均月创收: {hr.revenue_per_head:,.0f}  人均月创利: {hr.profit_per_head:,.0f}")
    for ins in hr.insights:
        print(f"  {ins}")
    return {"hr": hr}


@register("budget-dashboard", "预算执行看板", "预算执行率、累计偏差、分科目剩余预算", ["bm"], ["bd_summary", "bd_category"])
def _skill_bd(config, bundle, bm, args):
    from ..models.budget_dashboard import analyze_budget
    bd = analyze_budget(bm, bundle)
    print(f"  预算执行率: {bd.execution_rate:.1%}")
    for ins in bd.insights:
        print(f"  {ins}")
    return {"bd": bd}


@register("financial-statements", "财务报表导入", "导入资产负债表+现金流量表，计算DSO/流动比率等比率", ["bm"], ["fs_bs", "fs_cf", "fs_ratios"])
def _skill_fs(config, bundle, bm, args):
    from ..models.financial_statements import analyze_fs
    bs_df = getattr(bundle, 'bs', None)
    cf_df = getattr(bundle, 'cf', None)
    if bs_df is None and cf_df is None:
        print("  [跳过] 请提供 --bs (资产负债表) 和/或 --cf (现金流量表) 文件")
        return {"fs": {}}

    rev = sum(bm.revenue_monthly.values()) / max(len(bm.revenue_monthly), 1) * 12 if bm.revenue_monthly else 0
    cogs_val = sum(bm.cogs_monthly.values()) / max(len(bm.cogs_monthly), 1) * 12 if bm.cogs_monthly else 0

    result = analyze_fs(bs_df, cf_df, revenue=rev, cogs=cogs_val, company_name=bm.company_name)
    r = result.get("ratios")
    if r:
        print(f"  流动比率: {r.current_ratio:.1f}  资产负债率: {r.debt_ratio:.1%}")
        print(f"  DSO: {r.dso:.0f}天  现金转换周期: {r.cash_conversion_cycle:.0f}天")
    for ins in result.get("insights", []):
        print(f"  {ins}")
    return {"fs": result}


@register("dashboard", "财务仪表盘", "生成独立HTML仪表盘，可视化所有分析结果", ["bm"], [])
def _skill_dash(config, bundle, bm, args):
    from ..skills.dashboard import generate_html
    path = generate_html(
        company_name=bm.company_name, bm=bm,
        output_dir=config.output_dir,
    )
    print(f"  [OK] 仪表盘: {path}")
    return {"dashboard_path": path}


@register("deep-dive", "Deep-dive分析", "按业务类型的专项深度分析（项目损益/SaaS客户/客户分布）", ["bm"], ["dd_project_pl", "dd_saas_active", "dd_customer_dist"])
def _skill_dd(config, bundle, bm, args):
    from ..models.deep_dives import run_deep_dives
    dd_results = run_deep_dives(bundle, bm)
    for dd_id, report in dd_results.items():
        if report.insights:
            for ins in report.insights[:2]:
                print(f"  [{report.title}] {ins}")
    return {"dd": dd_results}

