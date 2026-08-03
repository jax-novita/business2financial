"""商业模型报表生成器（v2 archetype 驱动）— 把 BusinessModel 渲染为多 Sheet Excel + JSON。

按 archetype 输出对应分析板块：
  - 通用：商业模型总览 / 收入结构 / 核心驱动变量 / 客户 / 漏斗 / 洞察
  - order_based（分销/零售）：收入价值链 / 产品毛利 / 订单生命周期 / 销售团队
  - project_based（项目制）：单项目损益表
  - subscription_based（SaaS）：MRR / 流失 / plan 结构

用法:
    from b2f.reports.business_model_report import build_tables, generate_excel, generate_json, render_console
    tables = build_tables(bm)
    generate_excel(bm, tables, "output/xxx.xlsx")
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..models.business_model_engine import BusinessModel


# ---------------------------------------------------------------------------
# 表数据装配
# ---------------------------------------------------------------------------

def build_tables(bm: BusinessModel) -> Dict[str, pd.DataFrame]:
    """把 BusinessModel 转为一组可写 Excel/CSV 的表。"""
    tables: Dict[str, pd.DataFrame] = {}

    # 1 总览
    tables["overview"] = _overview(bm)

    # 2 收入结构（分层）
    tables["revenue_layers"] = _revenue_layers(bm)

    # 3 核心驱动变量
    tables["core_drivers"] = _core_drivers(bm)

    # 4 客户
    tables["customer"] = _customer(bm)

    # 5 漏斗
    tables["funnel"] = _funnel(bm)

    # 6 月度序列
    monthly = pd.DataFrame({
        "月份": list(bm.revenue_monthly.keys()),
        "收入(元)": list(bm.revenue_monthly.values()),
    }) if bm.revenue_monthly else pd.DataFrame({"月份": [], "收入(元)": []})
    tables["monthly"] = monthly

    # ---- archetype 专属板块 ----
    mode = bm.mode
    cost = bm.cost or {}

    if mode in ("order_based", "mixed", "ad_based"):
        vc = bm.revenue.get("value_chain") or {}
        if vc:
            tables["value_chain"] = pd.DataFrame([
                ("挂牌价总值（数量 x 目录售价）", vc.get("list_price_value", 0)),
                ("第一层折扣后（数量 x 明细单价）", vc.get("detail_value", 0)),
                ("第二层折扣后（数量 x 净成交价）", vc.get("net_value", 0)),
                ("第一层折扣系数", vc.get("price_discount_ratio", 0)),
                ("第二层折扣系数", vc.get("discount_ratio", 0)),
                ("累计折扣（1 - 成交/挂牌）", 1 - vc.get("net_price_ratio", 1)),
            ], columns=["环节", "值"])

        pm = (cost or {}).get("product_margin", {})
        cats = pm.get("by_category", []) if isinstance(pm, dict) else []
        if cats:
            df = pd.DataFrame(cats)
            keep = [c for c in ("category", "amount", "cost", "profit", "margin_nominal", "margin_realized", "share") if c in df.columns]
            tables["product_margin"] = df[keep].rename(columns={
                "category": "类别", "amount": "收入(元)", "cost": "成本(元)", "profit": "毛利(元)",
                "margin_nominal": "标称毛利率", "margin_realized": "实收毛利率", "share": "收入占比",
            })

        lc = bm.funnel.get("order_lifecycle") or []
        if lc:
            tables["order_lifecycle"] = pd.DataFrame(lc).rename(columns={
                "order_status": "订单状态", "count": "订单数", "amount": "金额(元)",
                "collected": "已收(元)", "share": "金额占比",
            })

        team = bm.funnel.get("team") or {}
        tr = team.get("by_region") if isinstance(team, dict) else None
        if tr:
            tables["team"] = pd.DataFrame(tr).rename(columns={
                "region": "大区", "headcount": "人数", "sales_total": "销售额(元)",
                "collected": "回款(元)", "collection_rate": "回款率", "per_head": "人均销售额(元)",
            })

    if mode == "project_based":
        pnl = (cost or {}).get("project_pnl", {})
        if pnl.get("by_project"):
            tables["project_pnl"] = pd.DataFrame(pnl["by_project"]).rename(columns={
                "project": "项目", "amount": "收入(元)", "cost": "成本(元)",
                "profit": "毛利(元)", "margin": "毛利率",
            })
        if pnl:
            tables["project_pnl_summary"] = pd.DataFrame([
                ("项目总数", pnl.get("project_count", bm.revenue.get("core_drivers", {}).get("project_count", 0))),
                ("总收入", pnl.get("total_revenue", 0)),
                ("总成本", pnl.get("total_cost", 0)),
                ("总毛利", pnl.get("total_profit", 0)),
                ("平均毛利率", pnl.get("avg_margin", 0)),
                ("盈利项目", pnl.get("profitable", 0)),
                ("亏损项目", pnl.get("losing", 0)),
            ], columns=["指标", "值"])

    if mode == "subscription_based":
        churn = (cost or {}).get("churn", {})
        if churn:
            tables["subscription_churn"] = pd.DataFrame([
                ("MRR 总额", bm.revenue.get("layers", {}).get("mrr_total", 0)),
                ("付费客户数", bm.revenue.get("layers", {}).get("paid_customers", 0)),
                ("ARPU", bm.revenue.get("layers", {}).get("arpu", 0)),
                ("流失客户数", churn.get("churned_customers", 0)),
                ("流失 MRR", churn.get("churned_mrr", 0)),
            ], columns=["指标", "值"])
        by_plan = bm.customer.get("by_plan") if bm.customer else None
        if by_plan:
            tables["subscription_plan"] = pd.DataFrame(by_plan).rename(columns={
                "plan": "套餐", "customers": "客户数", "mrr": "MRR(元)", "share": "MRR占比",
            })

    return tables


def _overview(bm: BusinessModel) -> pd.DataFrame:
    layers = bm.revenue.get("layers", {})
    rows = [
        ("公司名称", bm.company_name),
        ("业态模板", bm.template_name_zh),
        ("分析原型", bm.archetype_name_zh),
        ("计算模式", bm.mode),
        ("数据窗口", f"{bm.data_start} ~ {bm.data_end}（{bm.period_days} 天）"),
        ("货币", bm.currency),
    ]
    # 收入分层（按 archetype 声明）
    for k, v in layers.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            rows.append((f"收入 · {k}", v))
    return pd.DataFrame(rows, columns=["指标", "值"])


def _revenue_layers(bm: BusinessModel) -> pd.DataFrame:
    layers = bm.revenue.get("layers", {})
    if not layers:
        return pd.DataFrame(columns=["口径", "值"])
    if "gross_order_value" in layers:
        g = layers.get("gross_order_value", 0)
        return pd.DataFrame([
            ("① 毛订单额（含取消/退款）", g),
            ("② 有效订单额（剔除取消/退款）", layers.get("valid_order_value", 0)),
            ("   已交付确认收入", layers.get("recognized_value", 0)),
            ("   在途未交付", layers.get("pipeline_value", 0)),
            ("③ 已收现金", layers.get("collected_cash", 0)),
            ("   应收余额 AR", layers.get("receivables", 0)),
            ("   回款率", layers.get("collection_rate", 0)),
        ], columns=["口径", "值"])
    # 订阅制
    return pd.DataFrame([
        ("MRR 总额", layers.get("mrr_total", 0)),
        ("付费客户数", layers.get("paid_customers", 0)),
        ("ARPU", layers.get("arpu", 0)),
    ], columns=["口径", "值"])


def _core_drivers(bm: BusinessModel) -> pd.DataFrame:
    drivers = bm.revenue.get("core_drivers", {})
    if not drivers:
        return pd.DataFrame(columns=["驱动变量", "值"])
    return pd.DataFrame([(k, v) for k, v in drivers.items()], columns=["驱动变量", "值"])


def _customer(bm: BusinessModel) -> pd.DataFrame:
    c = bm.customer or {}
    rows = []
    for k, v in c.items():
        if isinstance(v, (int, float, str)) and not isinstance(v, bool):
            rows.append((k, v))
    # 分层
    for label, key in [("客户等级", "by_tier"), ("客户信用", "by_credit"), ("客户大区", "by_region")]:
        group = c.get(key)
        if isinstance(group, list) and group:
            df = pd.DataFrame(group)
            keep = [col for col in df.columns if col in ("tier", "credit", "region", "revenue", "collected", "n", "share", "collection_rate")]
            if keep:
                return pd.concat([
                    pd.DataFrame(rows, columns=["指标", "值"]) if rows else pd.DataFrame(columns=["指标", "值"]),
                    pd.DataFrame(df[keep]),
                ], ignore_index=True) if False else _grouped_customer_df(label, df, key)
    if rows:
        return pd.DataFrame(rows, columns=["指标", "值"])
    return pd.DataFrame(columns=["指标", "值"])


def _grouped_customer_df(label: str, df: pd.DataFrame, key: str) -> pd.DataFrame:
    dim_col = {"by_tier": "tier", "by_credit": "credit", "by_region": "region"}[key]
    keep = [c for c in ("tier", "credit", "region", "revenue", "collected", "n", "share", "collection_rate") if c in df.columns]
    return df[keep].rename(columns={
        dim_col: "维度值", "revenue": "收入(元)", "collected": "已收(元)",
        "n": "订单数", "share": "收入占比", "collection_rate": "回款率",
    })


def _funnel(bm: BusinessModel) -> pd.DataFrame:
    f = bm.funnel or {}
    rows = [("漏斗来源", f.get("source", "")), ("关键转化", f.get("key_metric_zh", ""))]
    stages = f.get("stages", [])
    if stages:
        rows.append(("漏斗阶段", " → ".join(stages)))
    by_status = f.get("by_status") or []
    if by_status:
        df = pd.DataFrame(by_status)
        return df.rename(columns={"status": "阶段", "count": "数量", "amount": "金额(元)"})
    if rows:
        return pd.DataFrame(rows, columns=["指标", "值"])
    return pd.DataFrame(columns=["指标", "值"])


# ---------------------------------------------------------------------------
# Excel / JSON 生成
# ---------------------------------------------------------------------------

def generate_excel(bm: BusinessModel, tables: Dict[str, pd.DataFrame], path: str) -> str:
    """生成多 Sheet Excel 报告。"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    title_font = Font(bold=True, size=14, color="1F4E79")
    hdr_fill = PatternFill("solid", fgColor="1F4E79")
    hdr_font = Font(bold=True, color="FFFFFF")
    warn_font = Font(color="C00000")

    sheet_titles = [
        ("overview", "1-商业模型总览"),
        ("revenue_layers", "2-收入结构"),
        ("core_drivers", "3-核心驱动变量"),
        ("value_chain", "4-收入价值链"),
        ("product_margin", "5-产品毛利"),
        ("project_pnl", "5a-单项目损益"),
        ("project_pnl_summary", "5b-项目损益汇总"),
        ("subscription_churn", "5c-订阅与流失"),
        ("subscription_plan", "5d-套餐结构"),
        ("customer", "6-客户分析"),
        ("funnel", "7-用户漏斗"),
        ("order_lifecycle", "8-订单生命周期"),
        ("team", "9-销售团队"),
        ("monthly", "10-月度收入"),
    ]

    for key, title in sheet_titles:
        df = tables.get(key)
        if df is None or df.empty:
            continue
        ws = wb.create_sheet(title=title[:31])
        ws.cell(row=1, column=1, value=f"{bm.company_name} — {title}").font = title_font
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(len(df.columns), 2))

        for c, col in enumerate(df.columns, start=1):
            cell = ws.cell(row=2, column=c, value=str(col))
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center")

        for r, (_, row) in enumerate(df.iterrows(), start=3):
            for c, col in enumerate(df.columns, start=1):
                v = row[col]
                if isinstance(v, (np.floating, float)) and not pd.isna(v) and abs(v) > 0.0001 and abs(v) < 1:
                    cell = ws.cell(row=r, column=c, value=round(float(v), 4))
                    cell.number_format = "0.0%"
                elif isinstance(v, (np.floating, float, np.integer)) and not pd.isna(v):
                    cell = ws.cell(row=r, column=c, value=float(v))
                    cell.number_format = "#,##0"
                else:
                    cell = ws.cell(row=r, column=c, value="" if pd.isna(v) else str(v))
                if col == "指标" and str(v).startswith("[注意]") or col == "值" and str(v).startswith("[注意]"):
                    cell.font = warn_font

        for c in range(1, len(df.columns) + 1):
            ws.column_dimensions[get_column_letter(c)].width = 22

    ws = wb.create_sheet(title="11-商业洞察")
    ws.cell(row=1, column=1, value=f"{bm.company_name} — 商业洞察").font = title_font
    for i, ins in enumerate(bm.insights, start=3):
        cell = ws.cell(row=i, column=1, value=ins)
        if ins.startswith("[注意]"):
            cell.font = warn_font

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def generate_json(bm: BusinessModel, path: str) -> str:
    """生成结构化 JSON 摘要。"""
    data = bm.to_dict()
    data = json.loads(json.dumps(data, default=lambda o: None if isinstance(o, (np.integer, np.floating)) else str(o), ensure_ascii=False))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


# ---------------------------------------------------------------------------
# 控制台输出
# ---------------------------------------------------------------------------

def render_console(bm: BusinessModel, tables: Optional[Dict[str, pd.DataFrame]] = None) -> None:
    """终端打印商业模型摘要。"""
    print("\n" + "=" * 64)
    print(f"商业模型 — {bm.company_name}（{bm.template_name_zh} / {bm.archetype_name_zh}）")
    print("=" * 64)

    layers = bm.revenue.get("layers", {})
    if layers:
        print("\n【收入结构】")
        for k, v in layers.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                print(f"  {k:24s} {v:>15,.2f}" if abs(v) > 1000 else f"  {k:24s} {v}")
    else:
        print("\n【收入】无分层数据（依赖数据视图，见洞察）")

    drivers = bm.revenue.get("core_drivers", {})
    if drivers:
        print("\n【核心驱动变量】")
        for k, v in drivers.items():
            print(f"  {k:24s} {v:>15,.2f}" if isinstance(v, (int, float)) and abs(v) > 1000 else f"  {k:24s} {v}")

    c = bm.customer or {}
    if c.get("concentration"):
        conc = c["concentration"]
        print("\n【客户】")
        print(f"  活跃客户 {conc.get('active_customers', 0)} 家，Top5 集中度 {conc.get('top5_share', 0):.1%}")

    print("\n【商业洞察】")
    for ins in bm.insights:
        print(f"  - {ins}")
    print()
