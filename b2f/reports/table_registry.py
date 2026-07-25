"""表级注册与灵活导出系统。

每个可导出的「表」注册为一个 ``TableDef``，包含：
  - id         唯一标识（如 ``bm_summary``）
  - name       中文显示名（如 ``核心指标汇总``）
  - module     所属模块分组（bm / fm / sr / rf / raw）
  - requires   需要运行哪些分析阶段
  - render     从分析结果字典渲染为 DataFrame

``TableExporter`` 接收 {table_id: DataFrame} 并输出 Excel，
支持「每表一文件」或「多表同文件」两种模式。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from ..config import Config, ensure_dirs

# ---------------------------------------------------------------------------
# Excel 样式（与 excel_report.py 保持一致）
# ---------------------------------------------------------------------------
TITLE_FONT = Font(name="微软雅黑", size=14, bold=True, color="FFFFFF")
TITLE_FILL = PatternFill("solid", fgColor="2F5496")
HEADER_FONT = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
HEADER_FILL = PatternFill("solid", fgColor="4472C4")
BODY_FONT = Font(name="微软雅黑", size=10)
THIN_BORDER = Border(
    left=Side(style="thin", color="B0B0B0"),
    right=Side(style="thin", color="B0B0B0"),
    top=Side(style="thin", color="B0B0B0"),
    bottom=Side(style="thin", color="B0B0B0"),
)


def _write_title(ws, title: str, max_col: int = 10) -> None:
    """写入带样式的标题行。"""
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

    # 数据行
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
        ws.column_dimensions[col_letter].width = min(max_len + 6, 36)

    return start_row + len(df)


# ---------------------------------------------------------------------------
# TableDef — 单个可导出表的定义
# ---------------------------------------------------------------------------

@dataclass
class TableDef:
    """单个可导出表的定义。"""
    id: str                           # 唯一标识，如 "bm_summary"
    name: str                         # 中文名，如 "核心指标汇总"
    module: str                       # 模块分组: bm / fm / sr / rf / raw
    description: str                  # 简要说明
    requires: List[str]               # 需要哪些分析阶段结果: "bm","fm","sr","rf"
    render: Callable[[Dict[str, Any]], pd.DataFrame]  # 从 results dict → DataFrame


# ---------------------------------------------------------------------------
# 注册表构建
# ---------------------------------------------------------------------------

def _build_registry() -> Dict[str, TableDef]:
    """构建全部可导出表的注册表。"""
    R: Dict[str, TableDef] = {}

    def reg(id: str, name: str, module: str, desc: str,
            requires: List[str], fn: Callable[[Dict[str, Any]], pd.DataFrame]) -> None:
        R[id] = TableDef(id, name, module, desc, requires, fn)

    # ====== ① 商业模式 (bm) ======
    reg("bm_summary", "核心指标汇总", "bm",
        "商业模式关键指标汇总表", ["bm"],
        lambda r: r["bm"].to_dataframe_summary())

    reg("bm_revenue_trend", "月度收入趋势", "bm",
        "逐月收入金额与增长趋势（月份为列）", ["bm"],
        lambda r: _to_horizontal(r["bm"].revenue_monthly, "收入"))

    reg("bm_product_split", "收入按产品拆分", "bm",
        "各产品/服务线收入占比", ["bm"],
        lambda r: pd.DataFrame(
            list(r["bm"].revenue_by_product.items()), columns=["产品/服务线", "收入"]
        ).sort_values("收入", ascending=False)
        if r["bm"].revenue_by_product else pd.DataFrame({"产品/服务线": [], "收入": []}))

    reg("bm_customer_split", "收入按客户拆分(Top10)", "bm",
        "收入按客户维度拆分及集中度", ["bm"],
        lambda r: pd.DataFrame(
            list(r["bm"].revenue_by_customer.items()), columns=["客户", "收入"]
        ).sort_values("收入", ascending=False).head(10)
        if r["bm"].revenue_by_customer else pd.DataFrame({"客户": [], "收入": []}))

    reg("bm_expense_split", "费用拆分", "bm",
        "各类运营费用明细", ["bm"],
        lambda r: pd.DataFrame(
            list(r["bm"].expense_breakdown.items()), columns=["费用类别", "金额"]
        ).sort_values("金额", ascending=False)
        if r["bm"].expense_breakdown else pd.DataFrame({"费用类别": [], "金额": []}))

    reg("bm_seasonality", "季节性指数", "bm",
        "各月收入季节性因子（1.0 = 月均水平）", ["bm"],
        lambda r: pd.DataFrame(
            [(f"{m}月", v) for m, v in sorted(r["bm"].seasonality.items())],
            columns=["月份", "季节指数"]
        ) if r["bm"].seasonality else pd.DataFrame({"月份": [], "季节指数": []}))

    reg("bm_insights", "商业模式洞察", "bm",
        "商业模式自动分析结论与风险提示", ["bm"],
        lambda r: pd.DataFrame({"洞察": r["bm"].insights})
        if r["bm"].insights else pd.DataFrame({"洞察": []}))

    # ====== ② 财务模型 (fm) ======
    reg("fm_assumptions", "预测假设", "fm",
        "财务模型预测基础假设参数", ["bm", "fm"],
        lambda r: r["fm"].assumptions_dataframe())

    reg("fm_monthly_pl", "月度损益预测", "fm",
        "预测期月度利润表明细（科目为行、月份为列）", ["bm", "fm"],
        lambda r: _make_fm_monthly_pl(r["fm"]))

    reg("fm_annual_pl", "年度损益汇总", "fm",
        "预测期年度利润表汇总（科目为行、年份为列）", ["bm", "fm"],
        lambda r: _make_fm_annual_pl(r["fm"]))

    reg("fm_metrics", "关键财务指标", "fm",
        "财务模型核心指标汇总", ["bm", "fm"],
        lambda r: pd.DataFrame(
            list(r["fm"].metrics.items()), columns=["指标", "值"]
        ))

    # ====== ③ 敏感性分析 (sr) ======
    reg("sr_single_var", "单变量敏感性分析", "sr",
        "各关键变量在不同变动幅度下的净利润影响", ["bm", "sr"],
        lambda r: _render_single_var_sensitivity(r["sr"]))

    reg("sr_two_var", "双变量敏感性矩阵", "sr",
        "收入增长率 × 毛利率双变量敏感性矩阵", ["bm", "sr"],
        lambda r: r["sr"].two_var_dataframe())

    reg("sr_drivers", "关键驱动因素排名", "sr",
        "各驱动变量敏感系数排名", ["bm", "sr"],
        lambda r: pd.DataFrame(r["sr"].key_drivers)
        if r["sr"].key_drivers else pd.DataFrame({"变量": [], "敏感系数": [], "影响程度": []}))

    reg("sr_insights", "敏感性洞察", "sr",
        "敏感性分析结论与建议", ["bm", "sr"],
        lambda r: pd.DataFrame({"洞察": r["sr"].insights})
        if r["sr"].insights else pd.DataFrame({"洞察": []}))

    # ====== ④ 滚动回测 (rf) ======
    reg("rf_comparison", "三方对比明细", "rf",
        "实际 vs 预算 vs 滚动预测逐月对比（按科目分组，月份为列）", ["bm", "rf"],
        lambda r: _make_rf_comparison(r["rf"]))

    reg("rf_summary", "累计差异汇总", "rf",
        "累计收入/成本/毛利差异汇总", ["bm", "rf"],
        lambda r: r["rf"].summary_dataframe())

    reg("rf_insights", "回测洞察", "rf",
        "滚动回测与差异分析结论", ["bm", "rf"],
        lambda r: pd.DataFrame({"洞察": r["rf"].insights})
        if r["rf"].insights else pd.DataFrame({"洞察": []}))

    # ====== ⑤ 原始明细数据 (raw) ======
    reg("raw_sales", "销售明细", "raw",
        "原始销售数据明细", [],
        lambda r: r["bundle"].sales
        if r["bundle"].sales is not None else pd.DataFrame())

    reg("raw_cost", "成本明细", "raw",
        "原始成本数据明细", [],
        lambda r: r["bundle"].cost
        if r["bundle"].cost is not None else pd.DataFrame())

    reg("raw_expense", "费用明细", "raw",
        "原始费用数据明细", [],
        lambda r: r["bundle"].expense
        if r["bundle"].expense is not None else pd.DataFrame())

    reg("raw_headcount", "人员明细", "raw",
        "原始人员数量数据", [],
        lambda r: r["bundle"].headcount
        if r["bundle"].headcount is not None else pd.DataFrame())

    reg("raw_budget", "预算明细", "raw",
        "原始预算数据明细", [],
        lambda r: r["bundle"].budget
        if r["bundle"].budget is not None else pd.DataFrame())

    reg("raw_customer", "客户收入明细", "raw",
        "原始客户维度收入数据", [],
        lambda r: r["bundle"].customer
        if r["bundle"].customer is not None else pd.DataFrame())

    reg("raw_product", "产品收入明细", "raw",
        "原始产品维度收入数据", [],
        lambda r: r["bundle"].product
        if r["bundle"].product is not None else pd.DataFrame())

    # ====== ⑥ Deep-dive 分析 ======
    reg("dd_project_pl", "B2B项目损益测算", "dd",
        "各项目/客户的收入、成本、利润与毛利率", ["bm"],
        lambda r: _run_dd("project_pl", r))

    reg("dd_saas_active", "SaaS活跃客户趋势", "dd",
        "月度活跃客户数与收入趋势", ["bm"],
        lambda r: _run_dd("saas", r, "active_customers"))

    reg("dd_saas_tiers", "SaaS客户分层", "dd",
        "客户分层分布（大型/中型/小型/微小）", ["bm"],
        lambda r: _run_dd("saas", r, "customer_tiers"))

    reg("dd_customer_trend", "Top客户月度趋势", "dd",
        "前5大客户月度收入趋势", ["bm"],
        lambda r: _run_dd("customer", r, "top_customer_trend"))

    reg("dd_customer_dist", "客户贡献分布", "dd",
        "全部客户的累计收入占比曲线", ["bm"],
        lambda r: _run_dd("customer", r, "customer_distribution"))

    # ====== ⑦ 蒙特卡洛模拟 ======
    reg("mc_summary", "蒙特卡洛模拟汇总", "mc",
        "P10/P50/P90 三个情景的关键指标对比", ["bm"],
        lambda r: _run_mc(r, "summary"))

    reg("mc_monthly", "蒙特卡洛月度区间", "mc",
        "各月收入的 P10/P50/P90 区间", ["bm"],
        lambda r: _run_mc(r, "monthly"))

    # ====== ⑧ 校准建议 ======
    reg("calibration_items", "校准建议明细", "cal",
        "基于滚动回测偏差生成的核心假设校准建议", ["bm"],
        lambda r: _run_cal(r))

    # ====== ⑨ 税务 ======
    reg("tax_profile", "税务配置", "tax",
        "公司税务画像（税率、优惠政策、申报频率）", ["bm"],
        lambda r: _tax_profile_table(r))

    reg("tax_summary", "税务年度汇总", "tax",
        "全年分税种汇总（增值税/附加税/所得税/印花税）", ["bm"],
        lambda r: _tax_table(r, "summary"))

    reg("tax_monthly", "税务月度明细", "tax",
        "逐月税金计算明细（科目为行，月份为列）", ["bm"],
        lambda r: _tax_table(r, "monthly"))

    reg("tax_calendar", "税务申报日历", "tax",
        "全年税务申报提醒（按月/按季/按年）", ["bm"],
        lambda r: _tax_table(r, "calendar"))

    # ====== ⑩ 本量利分析 (cvp) ======
    reg("cvp_summary", "本量利分析", "cvp",
        "盈亏平衡点、安全边际率、经营杠杆", ["bm"],
        lambda r: _run_analysis_table(r, "cvp", "cvp"))

    # ====== ⑪ 单位经济分析 (ue) ======
    reg("ue_summary", "单位经济分析", "ue",
        "CAC、LTV、LTV/CAC、回本周期", ["bm"],
        lambda r: _run_analysis_table(r, "ue", "ue"))

    # ====== ⑫ 人效分析 (hr) ======
    reg("hr_summary", "人效汇总", "hr",
        "人均创收/创利、人工成本占比", ["bm"],
        lambda r: _run_analysis_table(r, "hr", "hr"))
    reg("hr_trend", "人效趋势", "hr",
        "月度人数与人均创收趋势（月份为列）", ["bm"],
        lambda r: _run_analysis_table(r, "hr", "trend"))

    # ====== ⑬ 预算执行看板 (bd) ======
    reg("bd_summary", "预算执行汇总", "bd",
        "预算总额、实际发生、执行率", ["bm"],
        lambda r: _run_analysis_table(r, "bd", "summary"))
    reg("bd_category", "预算执行分科目", "bd",
        "分科目预算执行明细", ["bm"],
        lambda r: _run_analysis_table(r, "bd", "category"))

    return R


_REGISTRY = _build_registry()


# ---------------------------------------------------------------------------
# 辅助: 单变量敏感性 → 合并 DataFrame
# ---------------------------------------------------------------------------

def _render_single_var_sensitivity(sr) -> pd.DataFrame:
    """将各变量的单变量敏感性合并为一个 DataFrame。"""
    from ..models.sensitivity import SensitivityAnalyzer
    dfs = sr.single_var_dataframes()
    if not dfs:
        return pd.DataFrame()
    combined: List[pd.DataFrame] = []
    for var, df in dfs.items():
        label = SensitivityAnalyzer.VAR_LABELS.get(var, var)
        d = df.copy()
        d.insert(0, "变量", label)
        combined.append(d)
    return pd.concat(combined, ignore_index=True)


# ---------------------------------------------------------------------------
# 辅助: 财务报表格式转换（科目为行 × 时间段为列）
# ---------------------------------------------------------------------------

# 损益表科目的中文名与排列顺序
_METRIC_LABELS: Dict[str, str] = {
    "revenue": "一、营业收入",
    "cogs": "减：营业成本",
    "gross_profit": "二、毛利",
    "sales_expense": "减：销售费用",
    "rd_expense": "减：研发费用",
    "admin_expense": "减：管理费用",
    "total_expense": "三、费用合计",
    "operating_profit": "四、营业利润",
    "tax": "减：所得税",
    "net_profit": "五、净利润",
    "gross_margin": "毛利率",
    "operating_margin": "营业利润率",
    "net_margin": "净利率",
}

# 关键财务指标中文名
_METRIC_METRICS_LABELS: Dict[str, str] = {
    "预测期总收入": "预测期总收入",
    "预测期营业利润": "预测期营业利润",
    "预测期净利润": "预测期净利润",
    "平均月收入": "平均月收入",
    "终月收入": "终月收入",
    "终月净利率": "终月净利率",
    "收入增长(首月→末月)": "收入增长(首月→末月)",
}


def _transpose_pl_to_statement(
    df: pd.DataFrame,
    time_col: str = "month",
    label_col: str = "科目",
) -> pd.DataFrame:
    """将 P&L 从「月份为行、指标为列」转为「科目为行、月份为列」。

    Input（原格式）::

        month    revenue  cogs  gross_profit ...
        2025-01  100000   30000  70000
        2025-02  105000   31500  73500

    Output（财务报表格式）::

        科目          2025-01  2025-02  ...
        一、营业收入   100000   105000   ...
        减：营业成本   30000    31500    ...
        二、毛利       70000    73500    ...
    """
    if df.empty:
        return df

    # 排除纯标识列和计数/非财务列
    exclude_cols = {time_col, "months_count"}
    value_cols = [c for c in df.columns if c not in exclude_cols]

    if not value_cols:
        return df

    # 转置：月份为列，指标为行
    tdf = df[[time_col] + value_cols].set_index(time_col).T
    tdf.index.name = label_col

    # 翻译科目名
    tdf.index = [_METRIC_LABELS.get(idx, str(idx)) for idx in tdf.index]

    return tdf.reset_index()


def _make_fm_monthly_pl(fm) -> pd.DataFrame:
    """生成月度损益预测表（财务报表格式）。"""
    df = fm.monthly_dataframe()
    if df.empty:
        return pd.DataFrame()
    return _transpose_pl_to_statement(df, time_col="month", label_col="科目")


def _make_fm_annual_pl(fm) -> pd.DataFrame:
    """生成年度损益汇总表（财务报表格式）。"""
    df = fm.annual_dataframe()
    if df.empty:
        return pd.DataFrame()
    return _transpose_pl_to_statement(df, time_col="year", label_col="科目")


def _make_rf_comparison(rf) -> pd.DataFrame:
    """将三方对比转为财务报表格式：按科目分组，月份为列。

    每组包含：实际收入、预算收入、预测收入、差异金额、差异百分比 五行。
    """
    df = rf.comparison_dataframe()
    if df.empty or "month" not in df.columns:
        return df

    # 为每个 metric 构建一个子表（按财务报表顺序）
    metric_names = ["收入", "成本", "毛利"]
    result_parts: List[pd.DataFrame] = []

    for metric in metric_names:
        sub = df[df["metric"] == metric].copy()
        if sub.empty:
            continue

        # 按月份排序
        sub = sub.sort_values("month")

        rows_data = {
            "月份": sub["month"].tolist(),
            f"{metric}: 实际": sub["actual"].tolist(),
            f"{metric}: 预算": sub["budget"].tolist(),
            f"{metric}: 预测": sub["forecast"].tolist(),
            f"{metric}: 差异(实际-预算)": sub["variance_vs_budget"].tolist(),
            f"{metric}: 差异%(实际-预算)": [f"{v:+.2%}" if isinstance(v, float) else v
                                            for v in sub["variance_pct_vs_budget"]],
        }

        part = pd.DataFrame(rows_data)

        # 转置：月份为列，指标行为行
        part_t = part.set_index("月份").T
        part_t.index.name = "科目"
        part_t = part_t.reset_index()

        # 添加空行分隔不同科目
        result_parts.append(part_t)

    if not result_parts:
        return df

    return pd.concat(result_parts, ignore_index=True)


# ---------------------------------------------------------------------------
# 公共查询函数
# ---------------------------------------------------------------------------

def get_table_def(table_id: str) -> Optional[TableDef]:
    """按 ID 查找表定义。"""
    return _REGISTRY.get(table_id)


def list_tables(module: Optional[str] = None) -> List[TableDef]:
    """列出所有（或某模块下的）可导出表。"""
    if module:
        return [t for t in _REGISTRY.values() if t.module == module]
    return list(_REGISTRY.values())


def list_modules() -> List[str]:
    """列出所有模块分组。"""
    return sorted({t.module for t in _REGISTRY.values()})


def resolve_tables(table_ids: List[str]) -> Dict[str, TableDef]:
    """解析表 ID 列表，返回 {id: TableDef}。遇到未知 ID 则抛出 ValueError。"""
    result: Dict[str, TableDef] = {}
    for tid in table_ids:
        tid = tid.strip()
        if tid not in _REGISTRY:
            raise ValueError(
                f"未知表 ID: '{tid}'。使用 'b2f tables list' 查看可用的表。"
            )
        result[tid] = _REGISTRY[tid]
    return result


def required_analyses(table_ids: List[str]) -> set:
    """根据表 ID 列表，确定需要运行哪些分析阶段。"""
    needed: set = set()
    for tid in table_ids:
        tid = tid.strip()
        if tid in _REGISTRY:
            needed.update(_REGISTRY[tid].requires)
    return needed


def render_tables(table_ids: List[str], results: Dict[str, Any]) -> Dict[str, pd.DataFrame]:
    """渲染选中的表，返回 {table_id: DataFrame}。"""
    resolved = resolve_tables(table_ids)
    output: Dict[str, pd.DataFrame] = {}
    for tid, tdef in resolved.items():
        try:
            df = tdef.render(results)
            if df is None:
                df = pd.DataFrame()
            output[tid] = df
        except Exception as e:
            output[tid] = pd.DataFrame({"错误": [f"渲染表 '{tid}' 失败: {e}"]})
    return output


# ---------------------------------------------------------------------------
# TableExporter — 灵活的表级 Excel 导出器
# ---------------------------------------------------------------------------

class TableExporter:
    """表级 Excel 导出器。

    用法::

        exporter = TableExporter(config)
        exporter.export({"bm_summary": df}, split=True)   # 每表一文件
        exporter.export({"a": df1, "b": df2}, split=False) # 多表同一文件
    """

    def __init__(self, config: Optional[Config] = None):
        self.config = config or Config()

    def export(
        self,
        tables: Dict[str, pd.DataFrame],
        output_dir: Optional[str] = None,
        split: bool = False,
        prefix: str = "",
        fmt: str = "xlsx",
    ) -> List[str]:
        """导出表到 Excel 或 CSV 文件。

        Parameters
        ----------
        tables : dict
            {table_id: DataFrame} 待导出的数据。
        output_dir : str, optional
            输出目录，默认 config.output_dir。
        split : bool
            True → 每个表独立文件；False → 合并在一个文件内（多 sheet）。
            注：单表时无论 split 如何都只生成一个文件。
        prefix : str
            文件名前缀，如公司名。
        fmt : str
            输出格式: "xlsx"（默认）或 "csv"。

        Returns
        -------
        list[str]
            生成的文件路径列表。
        """
        output_dir = output_dir or self.config.output_dir
        ensure_dirs(output_dir)

        if not tables:
            return []

        # CSV 模式：每表一个独立 CSV 文件
        if fmt == "csv":
            paths = []
            for tid, df in tables.items():
                tdef = get_table_def(tid)
                name = tdef.name if tdef else tid
                safe = _safe_filename(name)
                path = os.path.join(output_dir, f"{prefix}{safe}.csv")
                if df is not None and not df.empty:
                    df.to_csv(path, index=False, encoding="utf-8-sig")
                else:
                    pd.DataFrame().to_csv(path, index=False, encoding="utf-8-sig")
                paths.append(path)
            return paths

        # Excel 模式
        if split or len(tables) == 1:
            paths = []
            for tid, df in tables.items():
                tdef = get_table_def(tid)
                name = tdef.name if tdef else tid
                safe = _safe_filename(name)
                ext = "xlsx"
                path = os.path.join(output_dir, f"{prefix}{safe}.{ext}")
                self._write_single(path, name, df)
                paths.append(path)
            return paths
        else:
            path = os.path.join(output_dir, f"{prefix}多表导出.xlsx")
            self._write_multi(path, tables)
            return [path]

    # ---- 内部写入方法 ----

    def _write_single(self, path: str, sheet_title: str, df: pd.DataFrame) -> None:
        """写单个 Excel 文件（一个 sheet）。"""
        wb = Workbook()
        ws = wb.active
        ws.title = sheet_title[:31]

        _write_title(ws, sheet_title)

        if df is not None and not df.empty:
            # 自动识别数字格式
            fmts = _guess_number_formats(df)
            _write_dataframe(ws, df, start_row=3, number_format=fmts)
        else:
            ws.cell(row=3, column=1, value="（暂无数据）").font = BODY_FONT

        wb.save(path)

    def _write_multi(self, path: str, tables: Dict[str, pd.DataFrame]) -> None:
        """写单个 Excel 文件（多个 sheet，每个表一个 sheet）。"""
        wb = Workbook()
        first_sheet = True

        for tid, df in tables.items():
            tdef = get_table_def(tid)
            sheet_title = (tdef.name if tdef else tid)[:31]

            if first_sheet:
                ws = wb.active
                ws.title = sheet_title
                first_sheet = False
            else:
                ws = wb.create_sheet(sheet_title)

            _write_title(ws, sheet_title)

            if df is not None and not df.empty:
                fmts = _guess_number_formats(df)
                _write_dataframe(ws, df, start_row=3, number_format=fmts)
            else:
                ws.cell(row=3, column=1, value="（暂无数据）").font = BODY_FONT

        wb.save(path)


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _run_mc(results: Dict[str, Any], mode: str = "summary") -> pd.DataFrame:
    """运行蒙特卡洛模拟返回指定表。"""
    try:
        from ..models.monte_carlo import run_monte_carlo
        from ..models.assumptions import AssumptionSet
        bm = results.get("bm")
        # 尝试从 project config 获取假设
        assumptions = AssumptionSet()
        project_cfg = results.get("project_cfg")
        if project_cfg and hasattr(project_cfg, "assumptions") and project_cfg.assumptions:
            assumptions = AssumptionSet.from_dict(project_cfg.assumptions)

        mc = run_monte_carlo(bm, assumptions, forecast_months=12, trials=500)
        if mode == "monthly":
            return mc.monthly_dataframe()
        return mc.to_dataframe()
    except Exception:
        return pd.DataFrame({"信息": ["蒙特卡洛模拟需要核心假设，请先运行 init"]})


def _tax_profile_table(results: Dict[str, Any]) -> pd.DataFrame:
    """返回税务配置表。"""
    try:
        import json, os
        from ..models.tax import TaxProfile
        company = results.get("bm", "").company_name if results.get("bm") else ""
        cfg_path = os.path.join("output", "projects", f"{company}_tax_config.json")
        if os.path.exists(cfg_path):
            with open(cfg_path) as f:
                data = json.load(f)
            profile = TaxProfile(**data.get("tax_profile", {}))
            return profile.to_dataframe()
    except Exception:
        pass
    return pd.DataFrame({"信息": ["请先运行 b2f tax 生成税务配置"]})


def _tax_table(results: Dict[str, Any], table: str) -> pd.DataFrame:
    """返回税务测算/日历表。"""
    try:
        import json, os
        from ..models.tax import TaxProfile, TaxCalendar, calculate_taxes, build_calendar
        from ..models.financial_model import FinancialModelBuilder

        bm = results.get("bm")
        if not bm:
            return pd.DataFrame()
        company = bm.company_name
        cfg_path = os.path.join("output", "projects", f"{company}_tax_config.json")
        if not os.path.exists(cfg_path):
            return pd.DataFrame({"信息": ["请先运行 b2f tax 生成税务配置"]})

        with open(cfg_path) as f:
            data = json.load(f)

        profile = TaxProfile(**data.get("tax_profile", {}))
        cal_cfg = data.get("calendar_config", {})

        if table == "calendar":
            calendar = build_calendar(
                profile,
                year=cal_cfg.get("year", 2025),
                vat_day=cal_cfg.get("vat_day", 15),
                cit_month_days={int(k): v for k, v in cal_cfg.get("cit_month_days", {}).items()},
            )
            return calendar.to_dataframe()

        # 需要先构建财务模型
        from ..config import Config
        config = Config(company_name=company)
        fm = FinancialModelBuilder(config).build(bm, forecast_months=12)
        calc = calculate_taxes(profile, fm.monthly_pl)

        if table == "summary":
            return calc.summary_dataframe()
        elif table == "monthly":
            return calc.monthly_dataframe()
    except Exception:
        pass
    return pd.DataFrame({"信息": ["请先运行 b2f tax"]})


def _run_analysis_table(results: Dict[str, Any], skill_id: str, table: str) -> pd.DataFrame:
    """运行新分析技能并返回指定表。"""
    try:
        bm = results.get("bm")
        bundle = results.get("bundle")
        if not bm or not bundle:
            return pd.DataFrame()
        from ..config import Config
        config = Config(company_name=bm.company_name)
        from .registry import run_skill
        res = run_skill(skill_id, config, bundle, bm, None)
        obj = res.get(skill_id)
        if obj is None:
            return pd.DataFrame()
        if table == "summary":
            return obj.to_dataframe()
        elif table == "category":
            return obj.category_dataframe()
        elif table == "trend":
            return obj.trend_dataframe() if hasattr(obj, 'trend_dataframe') else obj.to_dataframe()
        return obj.to_dataframe()
    except Exception as e:
        return pd.DataFrame({"信息": [f"请先运行 b2f skill run {skill_id}"]})


def _run_cal(results: Dict[str, Any]) -> pd.DataFrame:
    """运行校准建议生成。"""
    try:
        from ..models.calibration import run_calibration
        rf = results.get("rf")
        project_cfg = results.get("project_cfg")
        ass = project_cfg.assumptions if project_cfg and hasattr(project_cfg, "assumptions") else None
        cal = run_calibration(rf, current_assumptions=ass)
        return cal.items_dataframe()
    except Exception:
        return pd.DataFrame({"信息": ["校准需要滚动回测结果"]})


def _run_dd(dd_id: str, results: Dict[str, Any], table_name: str = "main") -> pd.DataFrame:
    """运行 Deep-dive 分析并返回指定表格。"""
    try:
        from ..models.deep_dives import run_deep_dives
        dd_results = run_deep_dives(results.get("bundle"), results.get("bm"))
        report = dd_results.get(dd_id)
        if report:
            df = report.to_dataframe(table_name)
            return df if df is not None else pd.DataFrame()
    except Exception as e:
        pass
    return pd.DataFrame({"信息": ["暂无数据"]})


def _to_horizontal(data: Dict[str, float], label: str) -> pd.DataFrame:
    """将 {月份: 金额} 格式转为横向表。

    Input:  {"2024-01": 100000, "2024-02": 105000}
    Output:
        科目     2024-01  2024-02  2024-03  ...
        收入    100000   105000   110250   ...
    """
    if not data:
        return pd.DataFrame()
    sorted_items = sorted(data.items())
    months = [m for m, _ in sorted_items]
    values = [v for _, v in sorted_items]
    row = {"科目": label}
    row.update(dict(zip(months, values)))
    return pd.DataFrame([row])


def _safe_filename(name: str) -> str:
    """去除文件名中的非法字符。"""
    for ch in r'\/:*?"<>|':
        name = name.replace(ch, "_")
    return name.strip(" .")


def _guess_number_formats(df: pd.DataFrame) -> Dict[str, str]:
    """根据列名和内容猜测数字格式。"""
    fmts: Dict[str, str] = {}
    for col in df.columns:
        col_lower = col.lower()
        if "margin" in col_lower or "率" in col or "指数" in col or "季节" in col:
            fmts[col] = "0.00%"
        elif any(kw in col_lower for kw in ("变动%", "百分比", "pct", "比例")):
            fmts[col] = "0.00%"
        elif any(kw in col_lower for kw in ("变动幅度", "敏感系数", "系数")):
            fmts[col] = "0.00"
        elif any(kw in col for kw in ("收入", "成本", "费用", "利润", "金额", "本月", "累计")):
            fmts[col] = "#,##0"
        elif any(kw in col_lower for kw in ("revenue", "profit", "expense", "amount", "actual", "budget", "forecast")):
            fmts[col] = "#,##0"
    return fmts
