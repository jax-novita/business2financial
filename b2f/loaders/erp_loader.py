"""标准化数据加载器 — 按 AutoMapper 生成的映射配置，把任意原始业务数据加载为标准中间表示。

这是模板驱动流水线的第三步：detect（识别商业模式）→ map（自动列映射）→ 此处按映射加载。

设计原则：
  - **信息无损**：原始列全部保留（未映射的列原样保留），仅做列名标准化。
  - **标准字段名以模板 data_requirements 为准**（orders/date/amount/qty/unit_price...），
    派生逻辑统一引用标准名，与 AutoMapper 输出对齐。
  - **派生列前置**：明细行即算好 净成交价/成本/毛利/毛利率，校验留痕写入 notes。

用法:
    from b2f.loaders.erp_loader import build_bundle
    bundle = build_bundle("企业业务数据_模拟导出.xlsx", mapping)   # mapping: MappingResult 或 dict
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class ERPDataBundle:
    """标准化后的业务数据容器。各实体表字段为标准名，含派生列。"""
    orders: Optional[pd.DataFrame] = None
    lines: Optional[pd.DataFrame] = None
    products: Optional[pd.DataFrame] = None
    customers: Optional[pd.DataFrame] = None
    employees: Optional[pd.DataFrame] = None
    inventory: Optional[pd.DataFrame] = None
    source_path: str = ""
    source_columns: Dict[str, list] = field(default_factory=dict)
    notes: Dict[str, Any] = field(default_factory=dict)

    def summary(self) -> str:
        lines = []
        for name in ("orders", "lines", "products", "customers", "employees", "inventory"):
            df = getattr(self, name)
            if df is not None and not df.empty:
                lines.append(f"  {name:12s} {len(df):>5d} rows  cols={len(df.columns)}")
        return "\n".join(lines)


# 状态语义（默认：通用订单状态，可被模板 status_semantics 覆盖）
DEFAULT_STATUS_SEMANTICS = {
    "field": "order_status",
    "void": {"已取消", "已退款"},            # 不会产生收入
    "pipeline": {"待审核", "生产中"},        # 已接单未交付
    "recognized": {"已完成", "已发货"},      # 已交付可确认收入
}

# 标准字段名（以模板 data_requirements 为准）
F_DATE = "date"
F_AMOUNT = "amount"


def _load_status_semantics(template_id: Optional[str] = None) -> dict:
    """从模板读取状态语义；无模板或模板未声明时用默认。"""
    if template_id:
        try:
            from ..business_models.registry import BusinessModelRegistry
            reg = BusinessModelRegistry()
            reg.load_all()
            tmpl = reg.get(template_id) or {}
            declared = tmpl.get("status_semantics")
            if declared:
                return {
                    "field": declared.get("field", "order_status"),
                    "void": set(declared.get("void", [])),
                    "pipeline": set(declared.get("pipeline", [])),
                    "recognized": set(declared.get("recognized", [])),
                }
        except Exception:
            pass
    return DEFAULT_STATUS_SEMANTICS


# ---------------------------------------------------------------------------
# 按映射加载
# ---------------------------------------------------------------------------

def build_bundle(file_path: str, mapping: Any, template_id: Optional[str] = None) -> ERPDataBundle:
    """按映射配置加载原始文件为标准中间表示。

    Parameters
    ----------
    file_path : str
        原始业务数据文件（xlsx/csv）。
    mapping : MappingResult 或 dict
        AutoMapper 输出，含 table_map {entity: sheet} 与 column_map {entity: {std: src}}。
        也接受 dict 形式（如从 JSON 加载）。
    template_id : str, optional
        模板 ID。传了则状态语义从模板 status_semantics 读取（无则用默认），
        且只加载模板 data_requirements 声明的实体视图。
    """
    bundle = ERPDataBundle(source_path=str(file_path))

    if hasattr(mapping, "table_map"):
        table_map = mapping.table_map
        column_map = mapping.column_map
    else:
        table_map = mapping.get("table_map", {})
        column_map = mapping.get("column_map", {})

    # 模板声明的实体白名单（template_id 提供时生效）
    allowed_entities = None
    if template_id:
        try:
            from ..business_models.registry import BusinessModelRegistry
            reg = BusinessModelRegistry()
            reg.load_all()
            tmpl = reg.get(template_id) or {}
            req = tmpl.get("data_requirements") or {}
            allowed_entities = set(req.keys())
        except Exception:
            pass

    ext = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ""

    for entity, sheet in table_map.items():
        if allowed_entities is not None and entity not in allowed_entities:
            continue  # 模板未声明的实体视图不加载
        df = _read_sheet(file_path, sheet, ext)
        if df is None or df.empty:
            continue
        bundle.source_columns[entity] = list(df.columns)
        # 重命名为标准字段名（保留未映射的原始列）
        rename = {src: std for std, src in column_map.get(entity, {}).items() if src and src in df.columns}
        df = df.rename(columns=rename)
        setattr(bundle, entity, df)

    status_semantics = _load_status_semantics(template_id)
    _derive(bundle, status_semantics)
    return bundle


def _read_sheet(file_path: str, sheet: str, ext: str) -> Optional[pd.DataFrame]:
    try:
        if ext in ("xlsx", "xls"):
            df = pd.read_excel(file_path, sheet_name=sheet)
        else:
            df = pd.read_csv(file_path)
    except Exception as e:
        print(f"[loader] WARN: 读取 {sheet} 失败: {e}")
        return None
    df.columns = [str(c).strip() for c in df.columns]
    df = df.dropna(how="all")
    return df


# ---------------------------------------------------------------------------
# 派生计算（统一标准字段名）
# ---------------------------------------------------------------------------

def _derive(bundle: ERPDataBundle, status_semantics: Optional[dict] = None) -> None:
    notes: Dict[str, Any] = {}
    ss = status_semantics or DEFAULT_STATUS_SEMANTICS
    ss_field = ss.get("field", "order_status")
    ss_void = ss.get("void", set())
    ss_pipeline = ss.get("pipeline", set())
    ss_recognized = ss.get("recognized", set())

    # ---- orders：状态语义 + 价税校验 ----
    if bundle.orders is not None and not bundle.orders.empty:
        o = bundle.orders
        o[F_DATE] = pd.to_datetime(o.get(F_DATE), errors="coerce")
        for num in ("amount", "tax", "tax_inclusive", "collected", "freight"):
            if num in o.columns:
                o[num] = pd.to_numeric(o[num], errors="coerce")
        if ss_field in o.columns:
            o["void"] = o[ss_field].isin(ss_void)
            o["recognized"] = o[ss_field].isin(ss_recognized)
            o["pipeline"] = o[ss_field].isin(ss_pipeline)
        if "actual_delivery" in o.columns and "planned_delivery" in o.columns:
            a = pd.to_datetime(o["actual_delivery"], errors="coerce")
            p = pd.to_datetime(o["planned_delivery"], errors="coerce")
            o["delivered_on_time"] = (a <= p).astype(object)
        if {"tax", "amount"}.issubset(o.columns):
            ratio = (o["tax"] / o["amount"].replace(0, pd.NA)).dropna()
            if len(ratio):
                notes["vat_rate"] = round(float(ratio.mean()), 4)
                notes["vat_rate_std"] = round(float(ratio.std()), 6)

    # ---- lines：join products 成本价/挂牌价，派生净价/成本/毛利 ----
    if bundle.lines is not None and not bundle.lines.empty:
        ln = bundle.lines
        for num in ("qty", "unit_price", "discount", "line_amount"):
            if num in ln.columns:
                ln[num] = pd.to_numeric(ln[num], errors="coerce")
        if "discount" not in ln.columns:
            ln["discount"] = 0.0
        if bundle.products is not None:
            pcols = [c for c in ("product", "cost_price", "sale_price") if c in bundle.products.columns]
            if pcols:
                ln = ln.merge(bundle.products[pcols], on="product", how="left", suffixes=("", "_p"))
                if "cost_price_p" in ln.columns and "cost_price" not in ln.columns:
                    ln["cost_price"] = ln["cost_price_p"]
                if "sale_price_p" in ln.columns and "sale_price" not in ln.columns:
                    ln["sale_price"] = ln["sale_price_p"]
                ln = ln.drop(columns=[c for c in ln.columns if c.endswith("_p")], errors="ignore")
        if {"qty", "unit_price"}.issubset(ln.columns):
            ln["net_unit_price"] = ln["unit_price"] * (1 - ln["discount"])
            ln["net_amount"] = ln["qty"] * ln["net_unit_price"]
        if "cost_price" in ln.columns and "qty" in ln.columns:
            ln["cost_amount"] = ln["qty"] * ln["cost_price"]
        if {"net_amount", "cost_amount"}.issubset(ln.columns):
            ln["gross_profit"] = ln["net_amount"] - ln["cost_amount"]
            ln["margin"] = ln["gross_profit"] / ln["net_amount"].replace(0, pd.NA)
        if {"line_amount", "net_amount"}.issubset(ln.columns):
            diff = (ln["net_amount"] - ln["line_amount"]).abs()
            notes["discount_formula_mismatch"] = int((diff > 0.01).sum())
            notes["discount_formula_total_lines"] = int(len(ln))
        bundle.lines = ln

    # ---- orders：join customers 维度 ----
    if bundle.orders is not None and bundle.customers is not None and not bundle.customers.empty:
        o = bundle.orders
        ccols = [c for c in ("customer", "tier", "industry", "region", "credit", "payment_terms",
                             "annual_purchase_wan", "created_date", "customer_status") if c in bundle.customers.columns]
        if ccols:
            o = o.merge(bundle.customers[ccols], on="customer", how="left")
            if "created_date" in o.columns:
                o["created_date"] = pd.to_datetime(o["created_date"], errors="coerce")
                o["is_new_customer"] = o["created_date"] >= pd.Timestamp("2025-01-01")
            bundle.orders = o

    # ---- lines：join orders 日期/客户 ----
    if bundle.lines is not None and bundle.orders is not None:
        ocols = [c for c in ("order_id", F_DATE, "customer", "order_status", "payment_status",
                             "collected", "tier", "region", "credit", "payment_terms", "is_new_customer")
                 if c in bundle.orders.columns]
        if ocols:
            bundle.lines = bundle.lines.merge(bundle.orders[ocols], on="order_id", how="left", suffixes=("", "_o"))

    bundle.notes = notes


# 兼容旧入口（直接读已知 ERP schema）
def load_erp_bundle(xlsx_path: str, **kwargs) -> ERPDataBundle:
    """旧入口：直接按模板 industrial_distribution 自动映射后加载。"""
    from ..models.automapper import AutoMapper
    am = AutoMapper()
    mapping = am.map(xlsx_path, "industrial_distribution")
    return build_bundle(xlsx_path, mapping, template_id="industrial_distribution")
