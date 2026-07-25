"""Excel 报表生成模块。

将 BusinessModel / FinancialModel / SensitivityResult / RollingForecastResult
输出到一个多 Sheet 的 Excel 工作簿，含格式化、条件着色、图表。
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side, numbers
from openpyxl.utils import get_column_letter
from openpyxl.chart import LineChart, BarChart, Reference
from openpyxl.chart.label import DataLabelList

from ..config import Config, ensure_dirs
from ..models.business_model import BusinessModel
from ..models.financial_model import FinancialModel
from ..models.sensitivity import SensitivityResult
from ..models.rolling_forecast import RollingForecastResult

# ---------------------------------------------------------------------------
# 样式常量
# ---------------------------------------------------------------------------
TITLE_FONT = Font(name="微软雅黑", size=14, bold=True, color="FFFFFF")
TITLE_FILL = PatternFill("solid", fgColor="2F5496")
HEADER_FONT = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="4472C4")
SUB_HEADER_FONT = Font(name="微软雅黑", size=10, bold=True)
SUB_HEADER_FILL = PatternFill("solid", fgColor="D6E4F0")
BODY_FONT = Font(name="微软雅黑", size=10)
INSIGHT_FONT = Font(name="微软雅黑", size=10, color="C00000")
FAV_FILL = PatternFill("solid", fgColor="C6EFCE")
UNFAV_FILL = PatternFill("solid", fgColor="FFC7CE")
THIN_BORDER = Border(
    left=Side(style="thin", color="B0B0B0"),
    right=Side(style="thin", color="B0B0B0"),
    top=Side(style="thin", color="B0B0B0"),
    bottom=Side(style="thin", color="B0B0B0"),
)

def _write_title(ws, title: str, max_col: int = 8) -> None:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max_col)
    cell = ws.cell(row=1, column=1, value=title)
    cell.font = TITLE_FONT
    cell.fill = TITLE_FILL
    cell.alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 30

def _write_dataframe(
    ws,
    df: pd.DataFrame,
    start_row: int = 3,
    start_col: int = 1,
    number_format: Optional[Dict[str, str]] = None,
) -> int:
    """将 DataFrame 写入工作表，返回结束行号。"""
    number_format = number_format or {}

    # 表头
    for j, col_name in enumerate(df.columns):
        cell = ws.cell(row=start_row, column=start_col + j, value=str(col_name))
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN_BORDER

    # 数据
    for i, (_, row) in enumerate(df.iterrows()):
        for j, col_name in enumerate(df.columns):
            val = row[col_name]
            cell = ws.cell(row=start_row + 1 + i, column=start_col + j, value=val)
            cell.font = BODY_FONT
            cell.border = THIN_BORDER
            if isinstance(val, (int, float)):
                fmt = number_format.get(col_name, "#,##0")
                cell.number_format = fmt
                cell.alignment = Alignment(horizontal="right")

    # 列宽自适应
    for j, col_name in enumerate(df.columns):
        col_letter = get_column_letter(start_col + j)
        max_len = max(
            len(str(col_name)),
            df[col_name].astype(str).map(len).max() if len(df) > 0 else 0,
        )
        ws.column_dimensions[col_letter].width = min(max_len + 4, 30)

    return start_row + len(df)

def _write_insights(ws, insights, start_row: int, start_col: int = 1) -> int:
    if not insights:
        return start_row
    ws.cell(row=start_row, column=start_col, value="分析洞察").font = SUB_HEADER_FONT
    ws.cell(row=start_row, column=start_col).fill = SUB_HEADER_FILL
    for i, insight in enumerate(insights):
        cell = ws.cell(row=start_row + 1 + i, column=start_col, value=f"• {insight}")
        cell.font = INSIGHT_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.merge_cells(
            start_row=start_row + 1 + i, start_column=start_col,
            end_row=start_row + 1 + i, end_column=start_col + 7,
        )
    return start_row + 1 + len(insights)

class ExcelReportGenerator:
    """多 Sheet Excel 报表生成器。"""

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config()

    def generate(
        self,
        bm: BusinessModel,
        fm: Optional[FinancialModel] = None,
        sr: Optional[SensitivityResult] = None,
        rf: Optional[RollingForecastResult] = None,
        output_path: Optional[str] = None,
        bundle: Optional[Any] = None,
    ) -> str:
        """生成完整 Excel 报表，返回文件路径。"""
        if output_path is None:
            ensure_dirs(self.config.output_dir)
            output_path = os.path.join(
                self.config.output_dir,
                f"{bm.company_name}_财务分析报告.xlsx",
            )

        wb = Workbook()

        # Sheet 1: 商业模式
        ws_bm = wb.active
        ws_bm.title = "1-商业模式"
        self._sheet_business_model(ws_bm, bm)

        # Sheet 2: 财务模型
        if fm:
            ws_fm = wb.create_sheet("2-财务模型")
            self._sheet_financial_model(ws_fm, fm)

        # Sheet 3: 敏感性分析
        if sr:
            ws_sr = wb.create_sheet("3-敏感性分析")
            self._sheet_sensitivity(ws_sr, sr)

        # Sheet 4: 滚动回测
        if rf:
            ws_rf = wb.create_sheet("4-滚动回测")
            self._sheet_rolling_forecast(ws_rf, rf)

        # Sheet 5: 洞察汇总
        ws_sum = wb.create_sheet("5-洞察汇总")
        self._sheet_summary(ws_sum, bm, fm, sr, rf)

        # Deep-dive Sheets（仅当有 bundle 数据时）
        if bundle is not None:
            try:
                from ..models.deep_dives import run_deep_dives
                dd_results = run_deep_dives(bundle, bm)
                sheet_num = 6
                for dd_id, report in dd_results.items():
                    if not report.tables:
                        continue
                    sheet_title = f"{sheet_num}-{report.title}"[:31]
                    ws_dd = wb.create_sheet(sheet_title)
                    self._sheet_deep_dive(ws_dd, report)
                    sheet_num += 1
            except Exception:
                pass

        wb.save(output_path)
        return output_path

    # ---- 各 Sheet 生成 ----

    def _sheet_business_model(self, ws, bm: BusinessModel) -> None:
        _write_title(ws, f"{bm.company_name} — 商业模式分析")

        # 汇总表
        row = 3
        ws.cell(row=row, column=1, value="核心指标").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        summary_df = bm.to_dataframe_summary()
        row = _write_dataframe(ws, summary_df, start_row=row) + 2

        # 收入月度趋势（横向：月份为列）
        if bm.revenue_monthly:
            ws.cell(row=row, column=1, value="月度收入趋势").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            from .table_registry import _to_horizontal
            rev_df = _to_horizontal(bm.revenue_monthly, "收入")
            data_start_row = row
            row = _write_dataframe(
                ws, rev_df, start_row=row,
                number_format={c: "#,##0" for c in rev_df.columns[1:]},
            ) + 1

            # 折线图
            if len(rev_df.columns) > 2:
                chart = LineChart()
                chart.title = "月度收入趋势"
                chart.y_axis.title = "收入"
                last_col = len(rev_df.columns)
                last_data_row = row - 1
                data = Reference(ws, min_col=2, min_row=data_start_row, max_col=last_col,
                                 max_row=data_start_row)
                cats = Reference(ws, min_col=2, min_row=data_start_row + 1, max_col=last_col,
                                 max_row=last_data_row)
                chart.add_data(data, from_rows=True)
                chart.set_categories(cats)
                chart.height = 8
                chart.width = 18
                ws.add_chart(chart, f"{get_column_letter(last_col + 2)}{data_start_row}")

        row += 10

        # 收入拆分
        if bm.revenue_by_product:
            ws.cell(row=row, column=1, value="收入按产品/服务线拆分").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            prod_df = pd.DataFrame(
                list(bm.revenue_by_product.items()), columns=["产品/服务线", "收入"]
            ).sort_values("收入", ascending=False)
            row = _write_dataframe(ws, prod_df, start_row=row, number_format={"收入": "#,##0"}) + 2

        if bm.revenue_by_customer:
            ws.cell(row=row, column=1, value="收入按客户拆分（Top 10）").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            cust_df = pd.DataFrame(
                list(bm.revenue_by_customer.items()), columns=["客户", "收入"]
            ).sort_values("收入", ascending=False).head(10)
            row = _write_dataframe(ws, cust_df, start_row=row, number_format={"收入": "#,##0"}) + 2

        # 费用拆分
        if bm.expense_breakdown:
            ws.cell(row=row, column=1, value="费用拆分").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            exp_df = pd.DataFrame(
                list(bm.expense_breakdown.items()), columns=["费用类别", "金额"]
            ).sort_values("金额", ascending=False)
            row = _write_dataframe(ws, exp_df, start_row=row, number_format={"金额": "#,##0"}) + 2

        # 季节性
        if bm.seasonality:
            ws.cell(row=row, column=1, value="季节性指数").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            seas_df = pd.DataFrame(
                [(f"{m}月", v) for m, v in sorted(bm.seasonality.items())],
                columns=["月份", "季节指数"],
            )
            row = _write_dataframe(ws, seas_df, start_row=row, number_format={"季节指数": "0.00"}) + 2

        # 动态维度拆分
        for dim in bm.dimensions:
            ws.cell(row=row, column=1, value=f"收入按{dim.display_name}拆分").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            dim_df = dim.to_dataframe()
            if not dim_df.empty:
                row = _write_dataframe(ws, dim_df, start_row=row,
                                       number_format={"金额": "#,##0"}) + 2
            # 集中度指标
            conc_df = pd.DataFrame([
                ("项目数量", len(dim.items)),
                ("Top5 占比", f"{dim.concentration.get('top_n_share', 0):.1%}"),
                ("基尼系数", dim.concentration.get('gini', 0)),
            ], columns=["指标", "值"])
            ws.cell(row=row, column=1, value=f"  {dim.display_name}集中度").font = BODY_FONT
            row += 1
            row = _write_dataframe(ws, conc_df, start_row=row, number_format={"值": "0.00"}) + 1

        # 洞察
        row = _write_insights(ws, bm.insights, row)

    def _sheet_financial_model(self, ws, fm: FinancialModel) -> None:
        _write_title(ws, f"{fm.company_name} — 财务模型预测（{fm.forecast_months}个月）")

        # 假设
        row = 3
        ws.cell(row=row, column=1, value="预测假设").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        row = _write_dataframe(ws, fm.assumptions_dataframe(), start_row=row) + 2

        # 月度 P&L（财务报表格式：科目为行、月份为列）
        ws.cell(row=row, column=1, value="月度损益预测").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        from .table_registry import _make_fm_monthly_pl
        monthly_df = _make_fm_monthly_pl(fm)
        month_cols = [c for c in monthly_df.columns if c != monthly_df.columns[0]]
        fmts = {c: "#,##0" for c in month_cols}
        data_start_row = row
        row = _write_dataframe(ws, monthly_df, start_row=row, number_format=fmts)

        # 月度收入图表（仅收入行）
        if len(monthly_df) > 1:
            chart = LineChart()
            chart.title = "月度收入趋势"
            chart.height = 8
            chart.width = 18
            # 找到"营业收入"行所在的图表数据
            rev_col = 2  # 第一列是科目，第二列是第一个月
            last_col = len(monthly_df.columns)
            last_data_row = row - 1
            data_rev = Reference(ws, min_col=rev_col, min_row=data_start_row, max_row=data_start_row,
                                 max_col=last_col)
            cats = Reference(ws, min_col=rev_col, min_row=data_start_row + 1, max_col=last_col,
                             max_row=last_data_row)
            chart.add_data(data_rev, from_rows=True, titles_from_data=False)
            chart.set_categories(cats)
            ws.add_chart(chart, f"{get_column_letter(last_col + 2)}{data_start_row}")

        row += 2

        # 年度汇总（财务报表格式）
        ws.cell(row=row, column=1, value="年度汇总").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        from .table_registry import _make_fm_annual_pl
        annual_df = _make_fm_annual_pl(fm)
        year_cols = [c for c in annual_df.columns if c != annual_df.columns[0]]
        ann_fmts = {c: "#,##0" for c in year_cols}
        row = _write_dataframe(ws, annual_df, start_row=row, number_format=ann_fmts) + 2

        # 关键指标
        ws.cell(row=row, column=1, value="关键指标").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        metrics_df = pd.DataFrame(
            list(fm.metrics.items()), columns=["指标", "值"]
        )
        row = _write_dataframe(ws, metrics_df, start_row=row) + 1

    def _sheet_sensitivity(self, ws, sr: SensitivityResult) -> None:
        _write_title(ws, "敏感性分析")

        row = 3
        ws.cell(row=row, column=1, value=f"基准净利润: {sr.base_net_profit:,.2f}").font = SUB_HEADER_FONT
        row += 2

        # 单变量表
        for var, info in sr.single_var_tables.items():
            ws.cell(row=row, column=1, value=f"单变量敏感性 — {info['label']}").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            df = pd.DataFrame(info["rows"])
            row = _write_dataframe(ws, df, start_row=row) + 2

        # 双变量矩阵
        if sr.two_var_matrix:
            ws.cell(row=row, column=1, value="双变量敏感性矩阵（净利润变动%）").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            mat_df = sr.two_var_dataframe()
            row = _write_dataframe(ws, mat_df, start_row=row, number_format={c: "0.00%" for c in mat_df.columns[1:]}) + 2

        # 关键驱动因素
        if sr.key_drivers:
            ws.cell(row=row, column=1, value="关键驱动因素排名").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            df = pd.DataFrame(sr.key_drivers)
            row = _write_dataframe(ws, df, start_row=row) + 2

        # 洞察
        row = _write_insights(ws, sr.insights, row)

    def _sheet_rolling_forecast(self, ws, rf: RollingForecastResult) -> None:
        _write_title(ws, f"{rf.company_name} — 滚动回测与差异分析")

        row = 3

        # 三方对比（财务报表格式：科目为行、月份为列）
        ws.cell(row=row, column=1, value="实际 vs 预算 vs 滚动预测").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        from .table_registry import _make_rf_comparison
        comp_df = _make_rf_comparison(rf)
        month_cols = [c for c in comp_df.columns if c != comp_df.columns[0]]
        numeric_fmt = {c: "#,##0" for c in month_cols}
        data_start = row
        row = _write_dataframe(ws, comp_df, start_row=row, number_format=numeric_fmt)

        # 条件着色：差异正为有利（绿色）、负为不利（红色）
        for i in range(len(comp_df)):
            metric_label = str(comp_df.iloc[i, 0]) if len(comp_df.columns) > 0 else ""
            if "差异%" in metric_label:
                for j in range(1, len(comp_df.columns)):
                    cell = ws.cell(row=data_start + 1 + i, column=j + 1)
                    try:
                        val_str = str(cell.value or "").replace("+", "").replace("%", "")
                        val = float(val_str) if val_str.replace("-", "").replace(".", "") else 0
                        if val > 0:
                            cell.fill = FAV_FILL
                        elif val < 0:
                            cell.fill = UNFAV_FILL
                    except (ValueError, AttributeError):
                        pass

        row += 2

        # 累计汇总
        ws.cell(row=row, column=1, value="累计差异汇总").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row += 1
        row = _write_dataframe(ws, rf.summary_dataframe(), start_row=row) + 2

        # 洞察
        row = _write_insights(ws, rf.insights, row)

    def _sheet_summary(self, ws, bm, fm, sr, rf) -> None:
        _write_title(ws, "全部分析洞察汇总")

        row = 3
        ws.cell(row=row, column=1, value="商业模式洞察").font = SUB_HEADER_FONT
        ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
        row = _write_insights(ws, bm.insights, row) + 2

        if sr:
            ws.cell(row=row, column=1, value="敏感性分析洞察").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row = _write_insights(ws, sr.insights, row) + 2

        if rf:
            ws.cell(row=row, column=1, value="滚动回测洞察").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row = _write_insights(ws, rf.insights, row) + 2

    def _sheet_deep_dive(self, ws, report) -> None:
        """写入 Deep-dive 分析到一个 Sheet。"""
        from ..models.deep_dives import DeepDiveReport
        _write_title(ws, report.title)

        row = 3

        # 摘要
        if report.summary:
            ws.cell(row=row, column=1, value="摘要").font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            summary_df = pd.DataFrame(
                list(report.summary.items()), columns=["指标", "值"]
            )
            row = _write_dataframe(ws, summary_df, start_row=row) + 2

        # 各表格
        for tbl_name, df in report.tables.items():
            if df.empty:
                continue
            label = {"main": "明细", "project_pl": "项目损益排行",
                     "project_top10": "Top10 项目", "active_customers": "活跃客户趋势",
                     "customer_tiers": "客户分层", "customer_distribution": "客户贡献分布",
                     "top_customer_trend": "Top客户月度趋势"}.get(tbl_name, tbl_name)
            ws.cell(row=row, column=1, value=label).font = SUB_HEADER_FONT
            ws.cell(row=row, column=1).fill = SUB_HEADER_FILL
            row += 1
            row = _write_dataframe(ws, df, start_row=row) + 2

        # 洞察
        row = _write_insights(ws, report.insights, row)
