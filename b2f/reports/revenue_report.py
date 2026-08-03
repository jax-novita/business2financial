"""收入模型报表生成器 — 把 RevenueModel 渲染为多 Sheet Excel + JSON。

报表结构（以"商业收入逻辑"为叙事主线）:
  1-收入模型总览   三层收入 / 收入价值链 / 盈利结构 / 关键洞察
  2-收入价值链     挂牌价→明细价→成交价 的两层折价与毛利率结构
  3-三层收入与月度 毛订单/有效/已收 + 月度有效收入序列
  4-产品毛利       8 大产品类别的 收入/成本/毛利/标称与实收毛利率
  5-客户结构       客户等级/信用/大区 分层 + 新老客户
  6-回款账期       回款率/DSO/应收 + 付款条件分层
  7-订单生命周期   各订单状态金额与交付履约
  8-销售团队       各大区销售额/回款率/人均
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..models.revenue_model import RevenueModel

_MONEY = "#,##0"
_MONEY0 = "#,##0"

# ---------------------------------------------------------------------------
# 表数据装配
# ---------------------------------------------------------------------------

def build_tables(rm: RevenueModel) -> Dict[str, pd.DataFrame]:
    """把 RevenueModel 转为一组可写 Excel/CSV 的表。"""
    L = rm.revenue_layers
    VC = rm.value_chain

    tables: Dict[str, pd.DataFrame] = {}

    # 1 总览
    tables["overview"] = rm.to_summary_rows()

    # 2 收入价值链
    tables["value_chain"] = pd.DataFrame([
        ("挂牌价总值（数量 x 目录售价）", VC.get("list_price_value", 0)),
        ("第一层折扣后（数量 x 明细单价）", VC.get("detail_value", 0)),
        ("第二层折扣后（数量 x 净成交价）", VC.get("net_value", 0)),
        ("第一层折扣系数（明细价 / 挂牌价）", VC.get("price_discount_ratio", 0)),
        ("第二层折扣系数（成交价 / 明细价）", VC.get("discount_ratio", 0)),
        ("累计折扣（1 - 成交/挂牌）", 1 - VC.get("net_price_ratio", 1)),
        ("标称毛利率（挂牌价口径）", rm.gross_margin_nominal),
        ("实收毛利率（折扣后口径）", rm.gross_margin_realized),
    ], columns=["环节", "值"])

    # 3 三层收入 + 月度
    layers = pd.DataFrame([
        ("① 毛订单额（含取消/退款）", L.get("gross_order_value", 0), L.get("gross_order_value", 0) / L.get("gross_order_value", 1)),
        ("② 有效订单额（剔除取消/退款）", L.get("valid_order_value", 0), L.get("valid_order_value", 0) / L.get("gross_order_value", 1)),
        ("   已交付确认收入", L.get("recognized_value", 0), L.get("recognized_value", 0) / L.get("gross_order_value", 1)),
        ("   在途未交付（接单未发）", L.get("pipeline_value", 0), L.get("pipeline_value", 0) / L.get("gross_order_value", 1)),
        ("③ 已收现金", L.get("collected_cash", 0), L.get("collection_rate", 0)),
        ("   应收余额 AR", L.get("receivables", 0), L.get("receivables", 0) / L.get("valid_order_value", 1)),
    ], columns=["口径", "金额(元)", "占比/回款率"])
    tables["revenue_layers"] = layers

    monthly = pd.DataFrame({
        "月份": list(rm.revenue_monthly.keys()),
        "有效收入(元)": list(rm.revenue_monthly.values()),
    }) if rm.revenue_monthly else pd.DataFrame({"月份": [], "有效收入(元)": []})
    tables["monthly"] = monthly

    # 4 产品毛利
    cats = rm.product_margin.get("by_category", [])
    if cats:
        pm = pd.DataFrame(cats)
        tables["product_margin"] = pm[
            ["category", "amount", "cost", "profit", "margin_nominal", "margin_realized", "share"]
        ].rename(columns={
            "category": "产品类别", "amount": "收入(元)", "cost": "成本(元)", "profit": "毛利(元)",
            "margin_nominal": "标称毛利率", "margin_realized": "实收毛利率", "share": "收入占比",
        })
    else:
        tables["product_margin"] = pd.DataFrame()

    # 5 客户结构
    cs = rm.customer_structure
    build_cust = lambda key: pd.DataFrame(cs.get(key, [])).rename(columns={
        "tier": "客户等级", "credit_rating": "信用等级", "region": "大区",
        "revenue": "收入(元)", "collected": "已收(元)", "n": "订单数",
        "share": "收入占比", "collection_rate": "回款率",
    }) if cs.get(key) else pd.DataFrame()
    tables["customer_tier"] = build_cust("by_tier")
    tables["customer_credit"] = build_cust("by_credit")
    tables["customer_region"] = build_cust("by_region")

    # 6 回款账期
    cl = rm.collection
    terms = pd.DataFrame(cl.get("by_payment_terms", [])).rename(columns={
        "payment_terms": "付款条件", "revenue": "收入(元)", "collected": "已收(元)",
        "n": "订单数", "collection_rate": "回款率",
    }) if cl.get("by_payment_terms") else pd.DataFrame()
    tables["collection_terms"] = terms
    tables["collection_summary"] = pd.DataFrame([
        ("有效订单收入", cl.get("collection_rate") and rm.revenue_layers.get("valid_order_value", 0) or 0),
        ("已收现金", rm.revenue_layers.get("collected_cash", 0)),
        ("应收余额 AR", cl.get("ar_balance", 0)),
        ("回款率", cl.get("collection_rate", 0)),
        ("估算 DSO(天)", cl.get("dso_days", 0)),
    ], columns=["指标", "值"])

    # 7 订单生命周期
    lc = rm.order_lifecycle
    if lc.get("by_status"):
        st = pd.DataFrame(lc["by_status"]).rename(columns={
            "order_status": "订单状态", "count": "订单数", "amount": "金额(元)",
            "collected": "已收(元)", "share": "金额占比",
        })
        tables["lifecycle"] = st
    tables["delivery"] = pd.DataFrame([
        ("按时交付率", lc.get("on_time_delivery_rate", None)),
        ("平均交付延迟(天)", lc.get("avg_delivery_delay_days", None)),
    ], columns=["指标", "值"])

    # 8 销售团队
    team = rm.team.get("by_region", [])
    if team:
        t = pd.DataFrame(team).rename(columns={
            "region": "大区", "headcount": "人数", "sales_total": "销售额(元)",
            "collected": "回款(元)", "orders": "订单数", "collection_rate": "回款率",
            "per_head": "人均销售额(元)",
        })
        tables["team"] = t

    return tables


# ---------------------------------------------------------------------------
# Excel 生成
# ---------------------------------------------------------------------------

def _style_float(val: Any) -> Any:
    return val

def generate_excel(rm: RevenueModel, tables: Dict[str, pd.DataFrame], path: str) -> str:
    """生成多 Sheet Excel 报告。"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    title_font = Font(bold=True, size=14, color="1F4E79")
    hdr_fill = PatternFill("solid", fgColor="1F4E79")
    hdr_font = Font(bold=True, color="FFFFFF")
    sec_fill = PatternFill("solid", fgColor="DDEBF7")
    warn_font = Font(color="C00000")

    sheet_titles = [
        ("overview", "1-收入模型总览"),
        ("value_chain", "2-收入价值链"),
        ("revenue_layers", "3-三层收入"),
        ("monthly", "3b-月度收入"),
        ("product_margin", "4-产品毛利"),
        ("customer_tier", "5a-客户等级"),
        ("customer_credit", "5b-客户信用"),
        ("customer_region", "5c-客户大区"),
        ("collection_summary", "6a-回款总览"),
        ("collection_terms", "6b-付款条件"),
        ("lifecycle", "7a-订单生命周期"),
        ("delivery", "7b-交付履约"),
        ("team", "8-销售团队"),
    ]

    for key, title in sheet_titles:
        df = tables.get(key)
        if df is None or df.empty:
            continue
        ws = wb.create_sheet(title=title[:31])
        # 标题
        ws.cell(row=1, column=1, value=f"{rm.company_name} — {title}").font = title_font
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(len(df.columns), 2))

        # 表头
        for c, col in enumerate(df.columns, start=1):
            cell = ws.cell(row=2, column=c, value=str(col))
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center")

        # 数据
        for r, (_, row) in enumerate(df.iterrows(), start=3):
            for c, col in enumerate(df.columns, start=1):
                v = row[col]
                if isinstance(v, (np.floating, float)) and not pd.isna(v) and abs(v) > 0.0001 and abs(v) < 1:
                    cell = ws.cell(row=r, column=c, value=round(float(v), 4))
                    cell.number_format = "0.0%"
                elif isinstance(v, (np.floating, float, np.integer)) and not pd.isna(v):
                    cell = ws.cell(row=r, column=c, value=float(v))
                    cell.number_format = _MONEY
                else:
                    cell = ws.cell(row=r, column=c, value="" if pd.isna(v) else str(v))
                # 洞察/注意行标红
                if col == "指标" and str(v).startswith("[注意]") or col == "值" and str(v).startswith("[注意]"):
                    cell.font = warn_font

        # 列宽
        for c in range(1, len(df.columns) + 1):
            ws.column_dimensions[get_column_letter(c)].width = 22

    # 洞察 sheet
    ws = wb.create_sheet(title="9-商业洞察")
    ws.cell(row=1, column=1, value=f"{rm.company_name} — 商业洞察").font = title_font
    for i, ins in enumerate(rm.insights, start=3):
        cell = ws.cell(row=i, column=1, value=ins)
        if ins.startswith("[注意]"):
            cell.font = warn_font

    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def generate_json(rm: RevenueModel, path: str) -> str:
    """生成结构化 JSON 摘要。"""
    data = rm.to_dict()
    # 规范化 numpy 类型
    data = json.loads(json.dumps(data, default=lambda o: None if isinstance(o, (np.integer, np.floating)) else str(o), ensure_ascii=False))
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return path


# ---------------------------------------------------------------------------
# 控制台输出
# ---------------------------------------------------------------------------

def render_console(rm: RevenueModel, tables: Dict[str, pd.DataFrame]) -> None:
    """终端打印收入模型摘要。"""
    print("\n" + "=" * 64)
    print(f"商业收入模型 — {rm.company_name}")
    print("=" * 64)
    L = rm.revenue_layers
    VC = rm.value_chain

    print("\n【三层收入口径】")
    print(f"  毛订单额      {L.get('gross_order_value',0):>15,.0f} 元")
    print(f"  有效订单额    {L.get('valid_order_value',0):>15,.0f} 元  (剔除取消/退款 {L.get('void_value',0):,.0f})")
    print(f"    ├ 已交付确认 {L.get('recognized_value',0):>15,.0f} 元")
    print(f"    └ 在途未交付 {L.get('pipeline_value',0):>15,.0f} 元")
    print(f"  已收现金      {L.get('collected_cash',0):>15,.0f} 元")
    print(f"  应收余额 AR   {L.get('receivables',0):>15,.0f} 元  回款率 {L.get('collection_rate',0):.1%}")

    print("\n【收入价值链（两层折价）】")
    if VC:
        print(f"  挂牌价 {VC.get('list_price_value',0):>13,.0f} →(×{VC.get('price_discount_ratio',1):.1%})→ 明细价 {VC.get('detail_value',0):>13,.0f} →(×{VC.get('discount_ratio',1):.1%})→ 成交价 {VC.get('net_value',0):>13,.0f}")
    print(f"  标称毛利率 {rm.gross_margin_nominal:.1%} → 实收毛利率 {rm.gross_margin_realized:.1%}")

    print("\n【回款账期】")
    cl = rm.collection
    print(f"  DSO≈{cl.get('dso_days',0):.0f} 天，AR {cl.get('ar_balance',0):,.0f} 元")

    cs = rm.customer_structure
    print("\n【客户】")
    print(f"  活跃客户 {cs.get('active_customers',0)} 家，Top5 集中度 {cs.get('top5_share',0):.1%}")
    cv = rm.customer_value
    print(f"  平均复购 {cv.get('avg_frequency',0):.2f} 次，重复客户 {cv.get('repeat_customers',0)} 家")

    print("\n【商业洞察】")
    for ins in rm.insights:
        print(f"  - {ins}")
    print()
