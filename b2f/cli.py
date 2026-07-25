"""Business2Financial CLI 命令行入口。

用法:
  # 完整流程（合并输出到一个 Excel）
  python -m b2f.cli run --company "XX公司" --industry saas \
    --sales sales.csv --cost cost.csv --output report.xlsx

  # 完整流程（分离输出，各模块独立 Excel）
  python -m b2f.cli run --split --company "XX公司" --sales sales.csv ...

  # 单独调用各模块
  python -m b2f.cli business-model --sales sales.csv
  python -m b2f.cli financial-model --sales sales.csv
  python -m b2f.cli sensitivity --sales sales.csv
  python -m b2f.cli rolling-forecast --sales sales.csv --budget budget.csv

  python -m b2f.cli demo              # 合并模式 demo
  python -m b2f.cli demo --split      # 分离模式 demo
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Dict, List, Optional

from .config import Config, ensure_dirs, OUTPUT_DIR
from .loaders.rawdata_loader import load_bundle, VALID_TYPES
from .models.business_model import BusinessModelAnalyzer
from .models.financial_model import FinancialModelBuilder
from .models.sensitivity import SensitivityAnalyzer
from .models.rolling_forecast import RollingForecastEngine
from .reports.excel_report import ExcelReportGenerator
from .reports.split_report import SplitReportGenerator
from .reports.table_registry import (
    render_tables, TableExporter, list_tables as _list_tables,
    list_modules, resolve_tables, required_analyses,
)
from .project import ProjectConfig, find_config, apply_column_mappings_to_bundle

def _build_file_map(args) -> Dict[str, str]:
    fm = {}
    for dtype in VALID_TYPES:
        fpath = getattr(args, dtype, None)
        if fpath:
            fm[dtype] = fpath
    return fm

def _load_and_analyze(args):
    """加载数据并分析商业模式，返回 (config, bundle, bm)。"""
    file_map = _build_file_map(args)
    if not file_map:
        print("错误: 至少需要提供一个 rawdata 文件 (如 --sales sales.csv)")
        sys.exit(1)
    print(f"加载 rawdata: {list(file_map.keys())}")
    bundle = load_bundle(file_map)
    print(bundle.summary())

    # 尝试加载项目配置（列映射 + 财务参数）
    project_cfg = None
    if not getattr(args, "skip_config", False):
        project_cfg = find_config(args.company)
        if project_cfg:
            print(f"发现项目配置: {args.company} (v{project_cfg.version})")
            # 应用列映射
            apply_column_mappings_to_bundle(bundle, project_cfg.column_mappings)
            print("  [OK] 已应用列映射")

    config = Config(
        company_name=args.company,
        industry=args.industry,
        currency=args.currency,
    )
    if project_cfg:
        config = project_cfg.apply_to_config(config)

    analyzer = BusinessModelAnalyzer(config)
    bm = analyzer.analyze(bundle)

    # 如果项目配置中有商业模式描述，补充到 bm
    if project_cfg and project_cfg.business_model:
        bm_desc = project_cfg.business_model.get("description", "")
        if bm_desc:
            bm.llm_description = bm_desc
            bm.insights.insert(0, f"[LLM 分析] {bm_desc}")

    return config, bundle, bm

def _add_common_args(parser):
    """添加公共 rawdata 参数。"""
    parser.add_argument("--company", default="Sample Co.", help="公司名称")
    parser.add_argument("--industry", default="default", help="行业类型")
    parser.add_argument("--currency", default="CNY", help="币种")
    parser.add_argument("--skip-config", action="store_true",
                        help="跳过项目配置（列映射/财务参数）")
    parser.add_argument("--sales", help="销售数据文件路径")
    parser.add_argument("--cost", help="成本数据文件路径")
    parser.add_argument("--expense", help="费用数据文件路径")
    parser.add_argument("--headcount", help="人员数据文件路径")
    parser.add_argument("--budget", help="预算数据文件路径")
    parser.add_argument("--customer", help="客户数据文件路径")
    parser.add_argument("--product", help="产品数据文件路径")
    parser.add_argument("--bs", help="资产负债表文件路径（xlsx/csv）")
    parser.add_argument("--cf", help="现金流量表文件路径（xlsx/csv）")

def cmd_run(args) -> None:
    """核心分析：商业模式 + Deep-dive。其他技能通过 b2f skill run <name> 调用。"""
    config, bundle, bm = _load_and_analyze(args)
    project_cfg = find_config(args.company)
    for insight in bm.insights:
        print(f"  {insight}")

    print("\n运行 Deep-dive 分析...")
    from .skills.registry import run_skill
    dd_result = run_skill("deep-dive", config, bundle, bm, args)
    dd = dd_result.get("dd", {})

    print("\n生成核心报告...")
    if args.split:
        from .reports.split_report import SplitReportGenerator
        gen = SplitReportGenerator(config)
        paths = gen.generate_business_model(bm)
        print(f"  [OK] 商业模式: {paths}")
    else:
        from .reports.excel_report import ExcelReportGenerator
        gen = ExcelReportGenerator(config)
        output_path = gen.generate(bm, output_path=args.output, bundle=bundle)
        print(f"  [OK] 报告: {output_path}")

    json_path = os.path.join(config.output_dir, f"{bm.company_name}_summary.json")
    summary = {"business_model": bm.to_dict()}
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, default=str)
    print(f"  [OK] JSON 摘要: {json_path}")

    # ---- 表级导出模式 ----
    if args.tables:
        needed = required_analyses(args.tables.split(","))
        results = {"bundle": bundle, "bm": bm, "project_cfg": project_cfg}
        # 按需运行技能
        skill_map = {"fm": "financial-model", "sr": "sensitivity", "rf": "rolling-forecast"}
        for short, skill_id in skill_map.items():
            if short in needed:
                print(f"运行 {skill_id}...")
                res = run_skill(skill_id, config, bundle, bm, args)
                results.update(res)

        tables_data = render_tables(args.tables.split(","), results)
        exporter = TableExporter(config)
        paths = exporter.export(tables_data, split=args.split_tables, prefix=f"{bm.company_name}_", fmt=args.format)
        for p in paths:
            print(f"  [OK] {p}")

def cmd_business_model(args) -> None:
    """仅生成商业模式分析。"""
    config, bundle, bm = _load_and_analyze(args)
    for insight in bm.insights:
        print(f"  {insight}")
    gen = SplitReportGenerator(config)
    path = gen.generate_business_model(bm)
    print(f"\n[OK] 商业模式分析: {path}")

def cmd_financial_model(args) -> None:
    """仅生成财务模型。"""
    config, bundle, bm = _load_and_analyze(args)
    fm = FinancialModelBuilder(config).build(bm, forecast_months=args.forecast_months)
    print(f"  预测期总收入: {fm.metrics['预测期总收入']:,.0f}")
    gen = SplitReportGenerator(config)
    path = gen.generate_financial_model(fm)
    print(f"\n[OK] 财务模型: {path}")

def cmd_sensitivity(args) -> None:
    """仅生成敏感性分析。"""
    config, bundle, bm = _load_and_analyze(args)
    sr = SensitivityAnalyzer(config).analyze(bm)
    for d in sr.key_drivers:
        print(f"  {d['变量']}: 敏感系数={d['敏感系数']} ({d['影响程度']})")
    gen = SplitReportGenerator(config)
    path = gen.generate_sensitivity(sr, company_name=bm.company_name)
    print(f"\n[OK] 敏感性分析: {path}")

def cmd_rolling_forecast(args) -> None:
    """仅生成滚动回测。"""
    config, bundle, bm = _load_and_analyze(args)
    rf = RollingForecastEngine(config).run(
        bm, budget_df=bundle.budget,
        actual_months=args.actual_months, rolling_months=args.rolling_months,
    )
    for insight in rf.insights:
        print(f"  {insight}")
    gen = SplitReportGenerator(config)
    path = gen.generate_rolling_forecast(rf)
    print(f"\n[OK] 滚动回测: {path}")

def cmd_table(args) -> None:
    """快速导出单个分析表（自动运行所需的最小分析流程）。"""
    tid = args.table_id.strip()
    from .reports.table_registry import get_table_def
    tdef = get_table_def(tid)
    if tdef is None:
        print(f"错误: 未知表 ID '{tid}'。使用 'b2f tables list' 查看可用表。")
        sys.exit(1)

    print(f"导出表: {tdef.name} ({tid})")
    print(f"所属模块: {tdef.module}  需要分析: {tdef.requires}")

    config, bundle, bm = _load_and_analyze(args)
    needed = tdef.requires

    # 加载项目配置（蒙特卡洛等表需要假设数据）
    from .project import find_config as _find_cfg
    project_cfg = _find_cfg(args.company)

    fm = None
    if "fm" in needed:
        print("构建财务模型...")
        fm = FinancialModelBuilder(config).build(bm, forecast_months=args.forecast_months)
        print(f"  预测期总收入: {fm.metrics['预测期总收入']:,.0f}")

    sr = None
    if "sr" in needed:
        print("敏感性分析...")
        sr = SensitivityAnalyzer(config).analyze(bm)

    rf = None
    if "rf" in needed:
        print("滚动回测与差异分析...")
        rf = RollingForecastEngine(config).run(
            bm, budget_df=bundle.budget,
            actual_months=args.actual_months, rolling_months=args.rolling_months,
        )

    results = {"bundle": bundle, "bm": bm, "fm": fm, "sr": sr, "rf": rf}
    tables_data = render_tables([tid], results)
    exporter = TableExporter(config)
    paths = exporter.export(tables_data, split=False, prefix=f"{bm.company_name}_", fmt=args.format)
    for p in paths:
        print(f"  [OK] {p}")


def cmd_tables_list(args) -> None:
    """列出所有可导出的分析表。"""
    tables = _list_tables(args.module)
    modules = list_modules()

    if args.module:
        print(f"\n模块「{args.module}」可用导出表 ({len(tables)}):")
    else:
        print(f"\n全部可用导出表 ({len(tables)} 个)，按模块分组:")
        print(f"模块: {' | '.join(modules)}")
    print()
    print(f"{'ID':28s} {'名称':22s} {'需分析':16s} {'说明'}")
    print("-" * 90)
    for t in tables:
        req = ",".join(t.requires) if t.requires else "无需"
        print(f"{t.id:28s} {t.name:22s} {req:16s} {t.description}")
    print()
    print("使用示例:")
    print("  python -m b2f.cli table <id> --sales sales.csv")
    print("  python -m b2f.cli table <id> --sales sales.csv --format csv")
    print("  python -m b2f.cli run --tables bm_summary,fm_monthly_pl --sales sales.csv --split-tables")
    print("  python -m b2f.cli run --tables bm_summary,fm_monthly_pl --sales sales.csv --format csv")


def cmd_init(args) -> None:
    """首次配置：用 LLM 分析数据格式并生成项目配置。"""
    from .skills.init_skill import run_init

    file_map = _build_file_map(args)
    if not file_map:
        print("错误: 至少需要提供一个 rawdata 文件 (如 --sales sales.csv)")
        sys.exit(1)

    run_init(
        file_map=file_map,
        company_name=args.company,
        industry=args.industry,
        output_dir=OUTPUT_DIR,
        skip_llm=args.skip_llm,
        non_interactive=args.non_interactive,
    )


def cmd_calibrate(args) -> None:
    """校准核心假设：基于滚动回测结果生成调整建议。"""
    from .models.calibration import run_calibration, apply_calibration
    from .models.assumptions import AssumptionSet

    config, bundle, bm = _load_and_analyze(args)
    project_cfg = find_config(args.company)
    if not project_cfg or not project_cfg.assumptions:
        print("错误: 未找到核心假设配置。请先运行 'b2f init --company \"{}\"'".format(args.company))
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"校准 — {args.company}")
    print(f"{'='*60}")

    # 运行滚动回测
    print("\n[1/3] 运行滚动回测...")
    rf = RollingForecastEngine(config).run(
        bm, budget_df=bundle.budget,
        actual_months=args.actual_months, rolling_months=args.rolling_months,
    )

    # 运行校准分析
    print("\n[2/3] 分析偏差...")
    cal = run_calibration(rf, current_assumptions=project_cfg.assumptions)

    if not cal.items:
        print("  所有假设与实际情况基本一致，无需校准。")
        return

    print(f"  发现 {len(cal.items)} 项假设需要校准：")
    for item in cal.items:
        direction = "↑" if item.suggested_value > item.old_value else "↓"
        print(f"    {item.display_name}: {item.old_value} → {item.suggested_value} {item.unit} {direction}")
        print(f"    原因: {item.reason}")

    # 交互确认
    print(f"\n[3/3] 确认校准项...")
    from .skills.questionnaire import Question, Option, run_interactive_loop
    cal_questions = []
    for i, item in enumerate(cal.items):
        cal_questions.append(Question(
            id=i + 1, category="calibration",
            question=f"{item.display_name}: {item.old_value} → {item.suggested_value} {item.unit}？（{item.reason}）",
            options=[Option("Y", "接受"), Option("N", "跳过")],
            llm_pick="Y", llm_confidence=item.confidence,
        ))

    answered = run_interactive_loop(cal_questions)
    accepted = []
    for q, item in zip(answered, cal.items):
        if q.user_answer == "Y":
            accepted.append(item.assumption_name)
            item.accepted = True

    if not accepted:
        print("  未接受任何校准建议。")
        return

    # 更新 config
    updated = apply_calibration(project_cfg.assumptions, cal, accepted_keys=accepted)
    project_cfg.assumptions = updated
    project_cfg.save()
    print(f"\n  [OK] 已接受 {len(accepted)} 项校准建议，config 已更新。")
    print(f"  运行 'b2f run --company \"{args.company}\"' 使用新假设重新预测。")


def cmd_tax(args) -> None:
    """税务分析：画像 + 全税种测算 + 申报日历。"""
    from .skills.tax_skill import run_tax_analysis

    config, bundle, bm = _load_and_analyze(args)

    result = run_tax_analysis(
        bm=bm,
        config=config,
        company_name=args.company,
        output_dir=OUTPUT_DIR,
        skip_llm=args.skip_llm,
        non_interactive=args.non_interactive,
    )

    # 导出税务表格
    if result.get("tax_calc"):
        from .reports.table_registry import render_tables, TableExporter
        # 构造虚拟 results 供税务表渲染
        tax_results = {"bm": bm, "bundle": bundle, "project_cfg": None}
        tables_data = render_tables(
            ["tax_profile", "tax_summary", "tax_monthly", "tax_calendar"],
            tax_results,
        )
        exporter = TableExporter(config)
        paths = exporter.export(tables_data, split=True, prefix=f"{args.company}_", fmt=args.format)
        for p in paths:
            print(f"  [OK] {p}")


def cmd_skill(args) -> None:
    """技能管理：列出或运行分析技能。"""
    from .skills.registry import list_skills, run_skill as _run_skill

    if args.action == "list":
        skills = list_skills()
        print(f"\n可用技能 ({len(skills)}):")
        print(f"{'ID':20s} {'名称':16s} {'前置依赖':12s} {'说明'}")
        print("-" * 70)
        for s in skills:
            req = ",".join(s.requires) if s.requires else "无"
            print(f"{s.id:20s} {s.name:16s} {req:12s} {s.description}")
        print()
        print("运行: b2f skill run <id> --company X --sales ...")
        return

    if args.action == "run" and args.skill_id:
        config, bundle, bm = _load_and_analyze(args)
        result = _run_skill(args.skill_id, config, bundle, bm, args)
        print(f"  [OK] 技能 '{args.skill_id}' 执行完成")

        # 只导出该技能相关的表
        if result and args.format:
            from .reports.table_registry import render_tables, TableExporter, list_tables
            from .skills.registry import get_skill
            skill_def = get_skill(args.skill_id)
            skill_outputs = skill_def.outputs if skill_def else []
            tables_data = render_tables(skill_outputs, {**result, "bundle": bundle, "bm": bm})
            exporter = TableExporter(config)
            paths = exporter.export(tables_data, split=True, prefix=f"{bm.company_name}_", fmt=args.format)
            if paths:
                print(f"  输出:")
                for p in paths:
                    print(f"    [OK] {p}")


def cmd_full(args) -> None:
    """一键全流程：初始化 + 所有分析技能按序执行。"""
    from .skills.init_skill import run_init
    from .skills.registry import run_skill as _run_skill

    print(f"\n{'#'*60}")
    print(f"# B2F Full — 全流程自动化分析")
    print(f"# 公司: {args.company}")
    print(f"{'#'*60}")

    file_map = _build_file_map(args)
    if not file_map:
        print("错误: 至少需要提供一个 rawdata 文件")
        sys.exit(1)

    # Step 1: 检查/生成项目配置
    project_cfg = find_config(args.company)
    if project_cfg is None:
        print("\n>>> [1/7] 项目配置未找到，运行 init...")
        run_init(file_map, args.company, args.industry, OUTPUT_DIR,
                 non_interactive=True)
        project_cfg = find_config(args.company)
    else:
        print(f"\n>>> [1/7] 发现项目配置 (v{project_cfg.version}) ✓")

    # 加载数据 + 商业模式分析
    bundle = load_bundle(file_map)
    if project_cfg:
        apply_column_mappings_to_bundle(bundle, project_cfg.column_mappings)
    config = Config(company_name=args.company, industry=args.industry, currency=args.currency)
    if project_cfg:
        config = project_cfg.apply_to_config(config)
    bm = BusinessModelAnalyzer(config).analyze(bundle)
    if project_cfg and project_cfg.business_model:
        desc = project_cfg.business_model.get("description", "")
        if desc:
            bm.insights.insert(0, f"[LLM 分析] {desc}")
    print(f"  商业模式: {bm.business_type} / {bm.revenue_model} / {bm.scalability}")

    # Step 2-7: 按序运行各技能
    all_results = {"bundle": bundle, "bm": bm, "project_cfg": project_cfg}
    skill_sequence = [
        ("deep-dive",       ">>> [2/7] Deep-dive 分析"),
        ("financial-model", ">>> [3/7] 财务模型"),
        ("sensitivity",     ">>> [4/7] 敏感性分析"),
        ("rolling-forecast",">>> [5/7] 滚动回测"),
        ("tax",             ">>> [6/7] 税务分析"),
    ]

    for skill_id, title in skill_sequence:
        print(f"\n{title}...")
        try:
            res = _run_skill(skill_id, config, bundle, bm, args)
            all_results.update(res)
        except Exception as e:
            print(f"  [跳过] {e}")

    # 生成报告
    print("\n>>> 生成报告...")
    results = {"bundle": bundle, "bm": bm, "fm": fm, "sr": sr, "rf": rf, "project_cfg": project_cfg}

    if args.split:
        from .reports.split_report import SplitReportGenerator
        gen = SplitReportGenerator(config)
        paths = gen.generate_split(bm, fm, sr, rf)
        for name, path in paths.items():
            print(f"  [OK] {name}: {path}")
    else:
        gen = ExcelReportGenerator(config)
        output_path = gen.generate(bm, fm, sr, rf, output_path=args.output, bundle=bundle)
        print(f"  [OK] 报告: {output_path}")

    # JSON 摘要
    import json
    json_path = os.path.join(OUTPUT_DIR, f"{args.company}_full_summary.json")
    summary = {
        "business_model": bm.to_dict(),
        "financial_model": fm.to_dict(),
        "sensitivity": sr.to_dict(),
        "rolling_forecast": rf.to_dict(),
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, default=str)
    print(f"  [OK] JSON 摘要: {json_path}")

    print(f"\n{'#'*60}")
    print(f"# 全流程完成！")
    print(f"{'#'*60}")


def cmd_config(args) -> None:
    """配置管理：查看/修改项目配置和核心假设。"""
    project_cfg = find_config(args.company)
    if project_cfg is None:
        print(f"错误: 未找到公司 '{args.company}' 的配置。请先运行 'b2f init'")
        sys.exit(1)

    import json
    cfg_dict = project_cfg.to_dict()

    if args.action == "list":
        key_filter = args.key
        print(f"\n项目配置: {args.company} (v{cfg_dict.get('version', '?')})\n")

        def _print_section(name, data, indent=0):
            prefix = "  " * indent
            if isinstance(data, dict):
                if indent > 0:
                    print(f"{prefix}{name}:")
                for k, v in data.items():
                    full_key = f"{name}.{k}" if indent > 0 else k
                    if key_filter and key_filter not in full_key:
                        continue
                    _print_section(full_key if indent > 0 else k, v, indent + 1)
            elif isinstance(data, list):
                if data and isinstance(data[0], dict):
                    print(f"{prefix}{name}: [{len(data)} items]")
                    for i, item in enumerate(data):
                        _print_section(f"{name}[{i}]", item, indent + 1)
                else:
                    print(f"{prefix}{name}: {data}")
            else:
                if key_filter and key_filter not in name:
                    return
                print(f"{prefix}{name}: {data}")

        # 定义展示顺序
        sections = ["company_name", "industry", "version",
                     "business_model", "financial_params",
                     "assumptions", "column_mappings", "data_notes"]
        for sec in sections:
            if sec in cfg_dict:
                _print_section(sec, cfg_dict[sec])

    elif args.action == "get":
        keys = args.key.split(".")
        val = cfg_dict
        try:
            for k in keys:
                if isinstance(val, list) and k.isdigit():
                    val = val[int(k)]
                else:
                    val = val[k]
            print(f"{args.key} = {json.dumps(val, ensure_ascii=False)}")
        except (KeyError, IndexError, TypeError):
            print(f"错误: 未找到 '{args.key}'")
            sys.exit(1)

    elif args.action == "set":
        keys = args.key.split(".")
        # 解析值的类型
        raw_val = args.value
        if args.type == "auto":
            if raw_val.lower() in ("true", "false"):
                typed_val = raw_val.lower() == "true"
            elif raw_val.isdigit():
                typed_val = int(raw_val)
            elif raw_val.replace(".", "").replace("-", "").isdigit() and "." in raw_val:
                typed_val = float(raw_val)
            else:
                typed_val = raw_val
        elif args.type == "int":
            typed_val = int(raw_val)
        elif args.type == "float":
            typed_val = float(raw_val)
        elif args.type == "bool":
            typed_val = raw_val.lower() == "true"
        else:
            typed_val = raw_val

        # 导航到目标位置
        parent = cfg_dict
        for k in keys[:-1]:
            if isinstance(parent, list) and k.isdigit():
                parent = parent[int(k)]
            else:
                parent = parent[k]

        last_key = keys[-1]
        if isinstance(parent, list) and last_key.isdigit():
            parent[int(last_key)] = typed_val
        else:
            if last_key not in parent:
                print(f"错误: 未找到 '{args.key}'")
                sys.exit(1)
            old_val = parent[last_key]
            parent[last_key] = typed_val

        # 写回 config
        project_cfg = ProjectConfig.from_dict(cfg_dict)
        project_cfg.save()
        print(f"  [OK] {args.key}: {old_val} → {typed_val}")
        print(f"  文件: output/projects/{args.company}_config.json")


def cmd_demo(args) -> None:
    """生成示例数据并运行完整流程。"""
    from .demo import run_demo
    output = args.output or os.path.join(OUTPUT_DIR, "demo_report.xlsx")
    run_demo(
        output_dir=os.path.dirname(output) if output else OUTPUT_DIR,
        output_file=output,
        split=args.split,
    )

def main():
    parser = argparse.ArgumentParser(
        prog="b2f",
        description="Business2Financial — 从业务rawdata到财务模型的自动化工具包",
    )
    sub = parser.add_subparsers(dest="command")

    # run
    p_run = sub.add_parser("run", help="核心分析：商业模式 + Deep-dive")
    _add_common_args(p_run)
    p_run.add_argument("--output", help="输出文件路径")
    p_run.add_argument("--split", action="store_true", help="分离输出")
    p_run.add_argument("--tables", help="表级导出：指定表 ID（逗号分隔）")
    p_run.add_argument("--split-tables", action="store_true", help="表级导出时拆分")
    p_run.add_argument("--format", default="xlsx", choices=["xlsx", "csv"],
                        help="输出格式")
    p_run.set_defaults(func=cmd_run)

    # skill — 技能管理
    p_skill = sub.add_parser("skill", help="技能管理：列出/运行分析技能")
    p_skill_sub = p_skill.add_subparsers(dest="action")
    p_skill_list = p_skill_sub.add_parser("list", help="列出所有可用技能")
    p_skill_list.set_defaults(func=cmd_skill)
    p_skill_run = p_skill_sub.add_parser("run", help="运行指定技能")
    _add_common_args(p_skill_run)
    p_skill_run.add_argument("skill_id", help="技能 ID（用 skill list 查看）")
    p_skill_run.add_argument("--forecast-months", type=int, default=12, help="预测月数")
    p_skill_run.add_argument("--rolling-months", type=int, default=6, help="滚动预测月数")
    p_skill_run.add_argument("--actual-months", type=int, default=6, help="实际数据月数")
    p_skill_run.add_argument("--format", default="xlsx", choices=["xlsx", "csv"], help="输出格式")
    p_skill_run.add_argument("--non-interactive", action="store_true", help="非交互模式")
    p_skill_run.add_argument("--skip-llm", action="store_true", help="跳过 LLM")
    p_skill_run.set_defaults(func=cmd_skill)

    # business-model
    p_bm = sub.add_parser("business-model", help="仅生成商业模式分析")
    _add_common_args(p_bm)
    p_bm.set_defaults(func=cmd_business_model)

    # financial-model
    p_fm = sub.add_parser("financial-model", help="仅生成财务模型")
    _add_common_args(p_fm)
    p_fm.add_argument("--forecast-months", type=int, default=12, help="预测月数")
    p_fm.set_defaults(func=cmd_financial_model)

    # sensitivity
    p_sr = sub.add_parser("sensitivity", help="仅生成敏感性分析")
    _add_common_args(p_sr)
    p_sr.set_defaults(func=cmd_sensitivity)

    # rolling-forecast
    p_rf = sub.add_parser("rolling-forecast", help="仅生成滚动回测")
    _add_common_args(p_rf)
    p_rf.add_argument("--rolling-months", type=int, default=6, help="滚动预测月数")
    p_rf.add_argument("--actual-months", type=int, default=6, help="实际数据月数")
    p_rf.set_defaults(func=cmd_rolling_forecast)

    # calibrate — 校准核心假设
    p_cal = sub.add_parser("calibrate", help="校准核心假设：基于回测偏差调整参数")
    _add_common_args(p_cal)
    p_cal.add_argument("--rolling-months", type=int, default=6, help="滚动预测月数")
    p_cal.add_argument("--actual-months", type=int, default=6, help="实际数据月数")
    p_cal.set_defaults(func=cmd_calibrate)

    # table — 快速导出单表
    p_t = sub.add_parser("table", help="快速导出单个分析表")
    _add_common_args(p_t)
    p_t.add_argument("table_id", help="表 ID，如 bm_summary（用 'b2f tables list' 查看所有表）")
    p_t.add_argument("--forecast-months", type=int, default=12, help="预测月数（仅财务模型相关表需要）")
    p_t.add_argument("--rolling-months", type=int, default=6, help="滚动预测月数（仅回测相关表需要）")
    p_t.add_argument("--actual-months", type=int, default=6, help="实际数据月数（仅回测相关表需要）")
    p_t.add_argument("--format", default="xlsx", choices=["xlsx", "csv"],
                      help="输出格式（默认 xlsx）")
    p_t.set_defaults(func=cmd_table)

    # tables list — 列出可用表
    p_tl = sub.add_parser("tables", help="列出可导出的分析表")
    p_tl.add_argument("action", nargs="?", default="list", choices=["list"],
                       help="操作（默认 list）")
    p_tl.add_argument("--module", help="按模块筛选：bm / fm / sr / rf / raw")
    p_tl.set_defaults(func=cmd_tables_list)

    # init — 首次配置（LLM 驱动）
    p_init = sub.add_parser("init", help="首次配置：用大模型分析数据格式并生成项目配置")
    _add_common_args(p_init)
    p_init.add_argument("--skip-llm", action="store_true",
                         help="跳过 LLM 调用，生成空白配置模板供手动填写")
    p_init.add_argument("--non-interactive", action="store_true",
                         help="非交互模式：LLM 直接生成配置，不经过人工确认")
    p_init.set_defaults(func=cmd_init)

    # tax — 税务分析
    p_tax = sub.add_parser("tax", help="税务分析：画像 + 全税种测算 + 申报日历")
    _add_common_args(p_tax)
    p_tax.add_argument("--skip-llm", action="store_true",
                        help="跳过 LLM，使用默认税务配置")
    p_tax.add_argument("--non-interactive", action="store_true",
                        help="非交互模式")
    p_tax.add_argument("--format", default="xlsx", choices=["xlsx", "csv"],
                        help="输出格式")
    p_tax.set_defaults(func=cmd_tax)

    # full — 一键全流程
    p_full = sub.add_parser("full", help="一键全流程：init → 税务 → 财务模型 → 蒙特卡洛 → 回测 → 校准")
    _add_common_args(p_full)
    p_full.add_argument("--forecast-months", type=int, default=12, help="预测月数")
    p_full.add_argument("--rolling-months", type=int, default=6, help="滚动预测月数")
    p_full.add_argument("--actual-months", type=int, default=6, help="实际数据月数")
    p_full.add_argument("--output", help="输出文件路径")
    p_full.add_argument("--split", action="store_true", help="分离输出")
    p_full.set_defaults(func=cmd_full)

    # config — 配置管理
    p_cfg = sub.add_parser("config", help="配置管理：查看/修改项目配置和核心假设")
    p_cfg_sub = p_cfg.add_subparsers(dest="action")

    p_cfg_list = p_cfg_sub.add_parser("list", help="列出所有配置项")
    p_cfg_list.add_argument("--company", default="Sample Co.", help="公司名称")
    p_cfg_list.add_argument("--key", help="按路径筛选，如 assumptions / business_model / column_mappings.sales")

    p_cfg_get = p_cfg_sub.add_parser("get", help="获取指定配置值")
    p_cfg_get.add_argument("--company", default="Sample Co.", help="公司名称")
    p_cfg_get.add_argument("--key", required=True, help="配置路径，如 assumptions.0.value")

    p_cfg_set = p_cfg_sub.add_parser("set", help="设置配置值")
    p_cfg_set.add_argument("--company", default="Sample Co.", help="公司名称")
    p_cfg_set.add_argument("--key", required=True, help="配置路径，如 assumptions.0.value")
    p_cfg_set.add_argument("--value", required=True, help="新值")
    p_cfg_set.add_argument("--type", default="auto", choices=["auto", "int", "float", "str", "bool"],
                            help="值类型（默认自动推断）")

    for p in [p_cfg_list, p_cfg_get, p_cfg_set]:
        p.set_defaults(func=cmd_config)

    # demo
    p_demo = sub.add_parser("demo", help="生成示例数据并运行完整流程")
    p_demo.add_argument("--output", help="输出文件路径")
    p_demo.add_argument("--split", action="store_true", help="分离输出")
    p_demo.set_defaults(func=cmd_demo)

    parsed = parser.parse_args()
    if not parsed.command:
        parser.print_help()
        sys.exit(0)
    parsed.func(parsed)

if __name__ == "__main__":
    main()
