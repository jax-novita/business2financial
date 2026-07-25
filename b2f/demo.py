"""示例数据生成与演示流程。

生成一套模拟 SaaS 公司的 rawdata（销售/成本/费用/人员/预算/客户/产品），
然后跑完整分析流程，输出 Excel 报表 + JSON 摘要。
"""

from __future__ import annotations

import os
import random
from typing import Optional

import numpy as np
import pandas as pd

from .config import Config, ensure_dirs, OUTPUT_DIR, EXAMPLES_DIR
from .loaders.rawdata_loader import load_bundle
from .models.business_model import BusinessModelAnalyzer
from .models.financial_model import FinancialModelBuilder
from .models.sensitivity import SensitivityAnalyzer
from .models.rolling_forecast import RollingForecastEngine
from .reports.excel_report import ExcelReportGenerator

def generate_demo_data(output_dir: Optional[str] = None, months: int = 18) -> dict:
    """生成模拟 rawdata 文件，返回 {data_type: file_path}。"""
    output_dir = output_dir or EXAMPLES_DIR
    ensure_dirs(output_dir)

    random.seed(42)
    np.random.seed(42)

    start_date = pd.Timestamp("2024-01-01")
    dates = [start_date + pd.DateOffset(months=i) for i in range(months)]

    # 基础收入：逐月增长 + 季节性
    base_revenue = 2_000_000
    growth = 0.05  # 月增长 5%
    seasonality = {1: 0.85, 2: 0.80, 3: 0.95, 4: 1.0, 5: 1.05, 6: 1.10,
                   7: 0.90, 8: 0.95, 9: 1.10, 10: 1.15, 11: 1.20, 12: 1.25}

    products = ["企业版SaaS", "专业版SaaS", "增值服务", "培训咨询"]
    customers = [f"客户{i:03d}" for i in range(1, 31)]
    expense_cats = ["销售费用", "研发费用", "管理费用", "市场推广", "差旅费"]

    sales_rows = []
    cost_rows = []
    expense_rows = []
    headcount_rows = []
    budget_rows = []
    customer_rows = []
    product_rows = []

    headcount = 45

    for i, dt in enumerate(dates):
        month_num = dt.month
        seasonal_factor = seasonality.get(month_num, 1.0)
        month_revenue = base_revenue * ((1 + growth) ** i) * seasonal_factor
        month_revenue *= np.random.normal(1.0, 0.05)

        # 销售明细
        sales_rows.append({"date": dt.strftime("%Y-%m-%d"), "amount": round(month_revenue, 2)})

        # 成本（毛利率约 70%）
        cogs = month_revenue * 0.30 * np.random.normal(1.0, 0.03)
        cost_rows.append({"date": dt.strftime("%Y-%m-%d"), "amount": round(cogs, 2)})

        # 费用明细
        for cat in expense_cats:
            if cat == "销售费用":
                amt = month_revenue * 0.15
            elif cat == "研发费用":
                amt = month_revenue * 0.12
            elif cat == "管理费用":
                amt = month_revenue * 0.06
            elif cat == "市场推广":
                amt = month_revenue * 0.05
            else:
                amt = month_revenue * 0.02
            amt *= np.random.normal(1.0, 0.08)
            expense_rows.append({"date": dt.strftime("%Y-%m-%d"), "category": cat, "amount": round(amt, 2)})

        # 人员
        headcount = int(headcount * 1.01) + random.choice([0, 1])
        headcount_rows.append({"date": dt.strftime("%Y-%m-%d"), "headcount": headcount})

        # 预算（基于年初计划，略有偏差）
        budget_revenue = base_revenue * ((1 + growth * 0.8) ** i) * seasonal_factor
        budget_rows.append({"date": dt.strftime("%Y-%m-%d"), "category": "revenue", "amount": round(budget_revenue, 2)})
        budget_rows.append({"date": dt.strftime("%Y-%m-%d"), "category": "cogs", "amount": round(budget_revenue * 0.32, 2)})

        # 客户拆分
        n_active = random.randint(8, 15)
        selected = random.sample(customers, n_active)
        portions = np.random.dirichlet(np.ones(n_active))
        for cust, portion in zip(selected, portions):
            customer_rows.append({
                "date": dt.strftime("%Y-%m-%d"),
                "customer": cust,
                "amount": round(month_revenue * portion, 2),
            })

        # 产品拆分
        prod_portions = np.random.dirichlet(np.ones(len(products)))
        for prod, portion in zip(products, prod_portions):
            product_rows.append({
                "date": dt.strftime("%Y-%m-%d"),
                "product": prod,
                "amount": round(month_revenue * portion, 2),
            })

    # 写文件
    file_map = {}
    for name, rows in [
        ("sales", sales_rows),
        ("cost", cost_rows),
        ("expense", expense_rows),
        ("headcount", headcount_rows),
        ("budget", budget_rows),
        ("customer", customer_rows),
        ("product", product_rows),
    ]:
        fpath = os.path.join(output_dir, f"demo_{name}.csv")
        pd.DataFrame(rows).to_csv(fpath, index=False, encoding="utf-8-sig")
        file_map[name] = fpath
        print(f"  生成 {name}: {fpath} ({len(rows)} rows)")

    return file_map

def run_demo(
    output_dir: Optional[str] = None,
    output_file: Optional[str] = None,
    data_dir: Optional[str] = None,
    split: bool = False,
) -> str:
    """生成示例数据并跑完整流程，返回报告路径。"""
    output_dir = output_dir or OUTPUT_DIR
    data_dir = data_dir or EXAMPLES_DIR
    ensure_dirs(output_dir, data_dir)

    print("=" * 60)
    print("Business2Financial DEMO — 模拟 SaaS 公司全流程分析")
    print("=" * 60)

    print("\n[1/7] 生成示例 rawdata...")
    file_map = generate_demo_data(data_dir)

    print("\n[2/7] 加载 rawdata...")
    bundle = load_bundle(file_map)
    print(bundle.summary())

    config = Config(
        company_name="Demo SaaS Co.",
        industry="saas",
        currency="CNY",
    )

    print("\n[3/7] 分析商业模式...")
    analyzer = BusinessModelAnalyzer(config)
    bm = analyzer.analyze(bundle)
    for ins in bm.insights:
        print(f"  {ins}")

    print("\n[4/7] 构建财务模型 (12个月预测)...")
    fm_builder = FinancialModelBuilder(config)
    fm = fm_builder.build(bm, forecast_months=12)
    print(f"  预测期总收入: {fm.metrics['预测期总收入']:,.0f}")
    print(f"  预测期净利润: {fm.metrics['预测期净利润']:,.0f}")

    print("\n[5/7] 敏感性分析...")
    sa = SensitivityAnalyzer(config)
    sr = sa.analyze(bm)
    for d in sr.key_drivers:
        print(f"  {d['变量']}: 敏感系数={d['敏感系数']} ({d['影响程度']})")

    print("\n[6/7] 滚动回测与差异分析...")
    rf_engine = RollingForecastEngine(config)
    rf = rf_engine.run(bm, budget_df=bundle.budget, actual_months=6, rolling_months=6)
    for ins in rf.insights:
        print(f"  {ins}")

    print("\n[7/7] 生成 Excel 报表...")
    if split:
        from .reports.split_report import SplitReportGenerator
        gen = SplitReportGenerator(config)
        paths = gen.generate_split(bm, fm, sr, rf)
        report_path = paths.get("business_model", "")
        for name, path in paths.items():
            print(f"  [OK] {name}: {path}")
    else:
        gen = ExcelReportGenerator(config)
        report_path = gen.generate(bm, fm, sr, rf, output_path=output_file)
        print(f"  [OK] Excel 报告: {report_path}")

    # JSON 摘要
    import json
    json_path = os.path.splitext(report_path)[0] + "_summary.json"
    summary = {
        "business_model": bm.to_dict(),
        "financial_model": fm.to_dict(),
        "sensitivity": sr.to_dict(),
        "rolling_forecast": rf.to_dict(),
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, default=str)

    print(f"[OK] JSON 摘要: {json_path}")
    print("=" * 60)
    return report_path
