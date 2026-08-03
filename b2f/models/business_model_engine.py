"""商业模型引擎（v2 archetype 驱动）— 从标准化 bundle 建立商业模型。

与旧版 RevenueEngine（写死工业分销）的根本区别：
  - 输入带 template_id → registry 解析出 archetype → 按 archetype 分发分析器。
  - 通用逻辑（收入分层 gross→valid→recognized→collected、客户集中度、回款 DSO、
    月度序列）抽为共享模块，各 archetype 复用。
  - 每个 archetype 的分析器注册进 ANALYZERS，新业态 = 加一个分析器 + archetype YAML。

用法:
    from b2f.loaders.erp_loader import build_bundle
    from b2f.models.business_model_engine import BusinessModelEngine

    bundle = build_bundle("xxx.xlsx", mapping)
    bm = BusinessModelEngine(company_name="华强机电").analyze(bundle, template_id="industrial_distribution")
    bm.to_dict()   # 结构化商业模型
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Dict, List, Optional

import numpy as np
import pandas as pd

from ..business_models.registry import BusinessModelRegistry
from ..loaders.erp_loader import ERPDataBundle


# ---------------------------------------------------------------------------
# 统一商业模型容器
# ---------------------------------------------------------------------------

@dataclass
class BusinessModel:
    """商业模型结果（模板驱动，含收入/成本/客群/漏斗四组件）。"""

    company_name: str = ""
    template_id: str = ""
    template_name_zh: str = ""
    archetype_id: str = ""
    archetype_name_zh: str = ""
    mode: str = ""                    # 计算模式（order_based / subscription_based / ...）
    currency: str = "CNY"
    data_start: Optional[str] = None
    data_end: Optional[str] = None
    period_days: int = 0

    # 四组件（各 archetype 分析器填充）
    revenue: Dict[str, Any] = field(default_factory=dict)      # 收入逻辑 + 分层 + 核心驱动
    cost: Dict[str, Any] = field(default_factory=dict)          # 成本/毛利
    customer: Dict[str, Any] = field(default_factory=dict)      # 客户分析
    funnel: Dict[str, Any] = field(default_factory=dict)        # 漏斗

    # 通用
    insights: List[str] = field(default_factory=list)
    revenue_monthly: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# 共享分析模块（各 archetype 复用）
# ---------------------------------------------------------------------------

def _date_window(o: pd.DataFrame) -> tuple:
    """数据窗口：(start, end, days)。"""
    dates = o["date"].dropna()
    if dates.empty:
        return None, None, 0
    start = dates.min().strftime("%Y-%m")
    end = dates.max().strftime("%Y-%m")
    days = max((dates.max() - dates.min()).days, 1) + 1
    return start, end, days


def shared_revenue_layers(o: pd.DataFrame) -> Dict[str, Any]:
    """三层收入口径：毛订单 → 有效（剔取消退款）→ 已确认/在途 → 已收。"""
    o = o.copy()
    o["_amt"] = o["amount"].fillna(0)
    o["_collected"] = o["collected"].fillna(0)
    gross = o["_amt"].sum()
    void = o.loc[o["void"], "_amt"].sum() if "void" in o.columns else 0.0
    valid_mask = ~o["void"] if "void" in o.columns else pd.Series(True, index=o.index)
    valid = o.loc[valid_mask]
    valid_val = valid["_amt"].sum()
    recognized = o.loc[o["recognized"], "_amt"].sum() if "recognized" in o.columns else 0.0
    pipeline = o.loc[o["pipeline"], "_amt"].sum() if "pipeline" in o.columns else 0.0
    collected = valid["_collected"].sum()
    return {
        "gross_order_value": round(gross, 2),
        "void_value": round(void, 2),
        "valid_order_value": round(valid_val, 2),
        "recognized_value": round(recognized, 2),
        "pipeline_value": round(pipeline, 2),
        "collected_cash": round(collected, 2),
        "receivables": round(valid_val - collected, 2),
        "collection_rate": round(collected / valid_val, 4) if valid_val else 0.0,
    }


def shared_customer_concentration(valid: pd.DataFrame) -> Dict[str, Any]:
    """客户集中度：活跃数、Top5 占比、Top5 名单。"""
    if valid is None or valid.empty:
        return {}
    valid = valid.copy()
    if "_amt" not in valid.columns:
        valid["_amt"] = valid["amount"].fillna(0)
    cust_rev = valid.groupby("customer")["_amt"].sum().sort_values(ascending=False)
    return {
        "active_customers": int(len(cust_rev)),
        "top5_share": round(float(cust_rev.head(5).sum() / cust_rev.sum()), 4) if cust_rev.sum() else 0.0,
        "top5_customers": [f"{c}" for c in cust_rev.head(5).index],
    }


def shared_collection(valid: pd.DataFrame, period_days: int) -> Dict[str, Any]:
    """回款账期：DSO、AR、回款率、付款条件分层。"""
    if valid is None or valid.empty:
        return {}
    total_collected = valid["_collected"].sum()
    total_valid = valid["_amt"].sum()
    ar = total_valid - total_collected
    days = period_days if period_days else 30
    avg_daily = total_valid / days if days else 0
    res = {
        "dso_days": round(ar / avg_daily, 1) if avg_daily else 0.0,
        "ar_balance": round(ar, 2),
        "collection_rate": round(total_collected / total_valid, 4) if total_valid else 0.0,
    }
    if "payment_terms" in valid.columns:
        g = valid.groupby("payment_terms").agg(
            revenue=("_amt", "sum"), collected=("_collected", "sum"), n=("order_id", "count")
        ).sort_values("revenue", ascending=False)
        g["collection_rate"] = g["collected"] / g["revenue"].replace(0, np.nan)
        res["by_payment_terms"] = g.reset_index().to_dict(orient="records")
    return res


def shared_monthly(valid: pd.DataFrame) -> Dict[str, float]:
    """月度有效收入序列。"""
    if valid is None or valid.empty or "date" not in valid.columns:
        return {}
    valid = valid.copy()
    if "_amt" not in valid.columns:
        valid["_amt"] = valid["amount"].fillna(0)
    m = valid.set_index("date")["_amt"].resample("ME").sum()
    return {d.strftime("%Y-%m"): float(v) for d, v in m.items()} if not m.empty else {}


# ---------------------------------------------------------------------------
# 各 archetype 分析器
# ---------------------------------------------------------------------------

def analyze_order_based(bundle: ERPDataBundle, spec: dict) -> Dict[str, Any]:
    """一次性订单制（分销/制造/零售）：订单量×客单价，含收入价值链、产品毛利、订单生命周期。

    这是原 RevenueEngine 的工业分销逻辑，抽为共享 archetype 分析器。
    """
    o = bundle.orders
    ln = getattr(bundle, "lines", None)
    res: Dict[str, Any] = {}

    if o is None or o.empty:
        return {"insights": ["[警告] 无销售订单数据，无法建立收入模型。"]}

    o = o.copy()
    o["_amt"] = o["amount"].fillna(0)
    o["_collected"] = o["collected"].fillna(0)

    # ---- 数据窗口 ----
    res["_period_days"] = _date_window(o)[2] or 30

    # ---- 收入分层（共享） ----
    layers = shared_revenue_layers(o)
    res["layers"] = layers

    # ---- 核心驱动变量 ----
    valid = o.loc[~o["void"]] if "void" in o.columns else o
    res["core_drivers"] = {
        "order_volume": int(valid["order_id"].count()) if "order_id" in valid.columns else int(len(valid)),
        "avg_order_value": round(float(valid["_amt"].mean()), 2) if len(valid) else 0.0,
        "void_rate": round(float(layers["void_value"] / layers["gross_order_value"]), 4) if layers["gross_order_value"] else 0.0,
    }

    # ---- 价税 ----
    res["vat"] = {
        "vat_rate": bundle.notes.get("vat_rate", 0.13),
        "tax_amount": round(o["tax"].sum(), 2) if "tax" in o.columns else 0.0,
        "invoice_types": o["invoice_type"].value_counts().to_dict() if "invoice_type" in o.columns else {},
    }

    # ---- 收入价值链（两层折价） ----
    if ln is not None and not ln.empty:
        nz = ln.dropna(subset=["sale_price", "unit_price", "discount"])
        if len(nz):
            list_price_value = (nz["qty"] * nz["sale_price"]).sum()
            detail_value = (nz["qty"] * nz["unit_price"]).sum()
            net_value = nz["net_amount"].sum()
            res["value_chain"] = {
                "list_price_value": round(list_price_value, 2),
                "detail_value": round(detail_value, 2),
                "net_value": round(net_value, 2),
                "price_discount_ratio": round(detail_value / list_price_value, 4) if list_price_value else 0.0,
                "discount_ratio": round(net_value / detail_value, 4) if detail_value else 0.0,
                "net_price_ratio": round(net_value / list_price_value, 4) if list_price_value else 0.0,
            }

    # ---- 产品毛利 ----
    if ln is not None and not ln.empty:
        d = ln.dropna(subset=["category"])
        if not d.empty:
            d = d.groupby("category").agg(
                amount=("net_amount", "sum"), cost=("cost_amount", "sum"),
                profit=("gross_profit", "sum"), qty=("qty", "sum"),
            ).sort_values("amount", ascending=False)
            list_rev = ln.assign(list_rev=ln["qty"] * ln["sale_price"].fillna(0)).groupby("category")["list_rev"].sum()
            d["list_amount"] = list_rev.reindex(d.index).fillna(0)
            d["margin_realized"] = d["profit"] / d["amount"].replace(0, np.nan)
            d["margin_nominal"] = (d["list_amount"] - d["cost"]) / d["list_amount"].replace(0, np.nan)
            d["share"] = d["amount"] / d["amount"].sum()
            res["product_margin"] = {
                "by_category": d.reset_index().to_dict(orient="records"),
                "total_net_revenue": round(d["amount"].sum(), 2),
                "total_cost": round(d["cost"].sum(), 2),
                "total_gross_profit": round(d["profit"].sum(), 2),
                "top5_share": round(d["share"].head(5).sum(), 4),
            }

    # ---- 客户结构（共享集中度 + 分层） ----
    cs = shared_customer_concentration(valid)
    for dim, label in [("tier", "by_tier"), ("credit", "by_credit"), ("region", "by_region")]:
        if dim in valid.columns:
            g = valid.groupby(dim).agg(
                revenue=("_amt", "sum"), collected=("_collected", "sum"), n=("order_id", "count")
            ).sort_values("revenue", ascending=False)
            g["share"] = g["revenue"] / g["revenue"].sum()
            g["collection_rate"] = g["collected"] / g["revenue"].replace(0, np.nan)
            cs[label] = g.reset_index().to_dict(orient="records")
    if "is_new_customer" in valid.columns:
        new = valid.groupby("is_new_customer")["_amt"].sum()
        cs["new_customer_revenue_share"] = round(float(new.get(True, 0) / new.sum()), 4) if new.sum() else 0.0
        cs["new_customer_count"] = int(valid[valid["is_new_customer"] == True]["customer"].nunique())
        cs["old_customer_count"] = int(valid[valid["is_new_customer"] == False]["customer"].nunique())
    res["customer"] = cs

    # ---- 回款 ----
    res["collection"] = shared_collection(valid, res["_period_days"])

    # ---- 客户价值（频次/复购） ----
    freq = valid.groupby("customer")["order_id"].count()
    res["customer_value"] = {
        "avg_frequency": round(float(freq.mean()), 2) if len(freq) else 0.0,
        "one_time_customers": int((freq == 1).sum()),
        "repeat_customers": int((freq >= 2).sum()),
        "avg_order_value": round(float(valid["_amt"].mean()), 2) if len(valid) else 0.0,
    }

    # ---- 订单生命周期 ----
    if "order_status" in o.columns:
        g = o.groupby("order_status").agg(
            count=("order_id", "count"), amount=("_amt", "sum"), collected=("_collected", "sum")
        ).sort_values("amount", ascending=False)
        g["share"] = g["amount"] / g["amount"].sum()
        res["order_lifecycle"] = g.reset_index().to_dict(orient="records")

    # ---- 销售团队 ----
    emp = bundle.employees
    if emp is not None and not emp.empty and "region" in emp.columns:
        agg = {"headcount": ("employee", "count"), "collected": ("collected", "sum")}
        if "sales" in emp.columns:
            agg["sales_total"] = ("sales", "sum")
        g = emp.groupby("region").agg(**agg)
        if "sales_total" in g.columns:
            g = g.sort_values("sales_total", ascending=False)
            g["collection_rate"] = g["collected"] / g["sales_total"].replace(0, np.nan)
            g["per_head"] = g["sales_total"] / g["headcount"].replace(0, np.nan)
        res["team"] = {"by_region": g.reset_index().to_dict(orient="records")}

    # ---- 商业洞察 ----
    res["insights"] = _order_insights(res, spec)

    return res


def _order_insights(res: Dict[str, Any], spec: dict) -> List[str]:
    """订单制分析器的洞察生成。"""
    ins: List[str] = []
    L = res.get("layers", {})
    VC = res.get("value_chain", {})
    cs = res.get("customer", {})
    cl = res.get("collection", {})
    pm = res.get("product_margin", {})
    cv = res.get("customer_value", {})
    team = res.get("team", {}).get("by_region") or []

    if L:
        ins.append(
            f"收入三层口径：毛订单 {L.get('gross_order_value',0)/1e8:.2f}亿 → 有效订单 {L.get('valid_order_value',0)/1e8:.2f}亿"
            f"（剔除取消/退款 {L.get('void_value',0)/1e8:.2f}亿）→ 已收现金 {L.get('collected_cash',0)/1e8:.2f}亿。"
        )
        if L.get("void_value", 0) / L.get("gross_order_value", 1) > 0.15:
            ins.append(f"[注意] 取消/退款订单占毛订单 {L.get('void_value',0)/L.get('gross_order_value',1):.1%}，订单质量需关注。")

    if VC:
        ins.append(
            f"收入价值链：挂牌价 →(×{VC.get('price_discount_ratio',1):.0%})→ 明细单价 →(×{VC.get('discount_ratio',1):.0%})→ 成交价，"
            f"累计折扣 {1-VC.get('net_price_ratio',1):.0%}。"
        )

    if pm.get("total_gross_profit"):
        rev = pm.get("total_net_revenue", 0)
        margin = pm.get("total_gross_profit", 0) / rev if rev else 0
        ins.append(f"产品毛利：总收入 {rev/1e8:.2f}亿，毛利 {pm.get('total_gross_profit',0)/1e8:.2f}亿，实收毛利率 {margin:.1%}。")

    if cs.get("top5_share"):
        share = cs["top5_share"]
        if share > 0.6:
            ins.append(f"[注意] 客户集中度高（Top5 占 {share:.1%}），存在大客户依赖风险。")
        else:
            ins.append(f"客户分散度好（Top5 仅占 {share:.1%}），收入来源稳健。")

    if cl.get("collection_rate"):
        if cl["collection_rate"] < 0.6:
            ins.append(f"[注意] 回款率仅 {cl['collection_rate']:.1%}，应收 {cl.get('ar_balance',0)/1e8:.2f}亿，DSO≈{cl.get('dso_days',0):.0f} 天，营运资金压力大。")
        else:
            ins.append(f"回款率 {cl['collection_rate']:.1%}，DSO≈{cl.get('dso_days',0):.0f} 天，账期管理基本健康。")

    if pm.get("by_category"):
        top = pm["by_category"][0]
        ins.append(f"核心品类「{top['category']}」收入 {top['amount']/1e6:.0f}百万、实收毛利率 {top.get('margin_realized',0):.1%}。")

    if cv.get("avg_frequency"):
        ins.append(f"客户平均复购 {cv['avg_frequency']} 次/周期，重复客户 {cv.get('repeat_customers',0)} 家，靠复购+拉新双轮驱动。")

    if team:
        best = team[0]
        ins.append(f"销售团队：{best['region']} 销售额最高（{best['sales_total']/1e8:.2f}亿，回款率 {best.get('collection_rate',0):.1%}）。")

    return ins


def analyze_subscription_based(bundle: ERPDataBundle, spec: dict) -> Dict[str, Any]:
    """订阅制（SaaS）：MRR、付费客户、ARPU、NRR/流失（需订阅合同表）。"""
    sub = getattr(bundle, "subscriptions", None)
    res: Dict[str, Any] = {"insights": []}

    if sub is None or sub.empty:
        res["insights"].append("[警告] 无订阅合同表（subscriptions），无法计算 MRR。需要订阅数据视图。")
        return res

    sub = sub.copy()
    # 标准字段假设：customer, plan, mrr, start_date, end_date
    for num in ("mrr",):
        if num in sub.columns:
            sub[num] = pd.to_numeric(sub[num], errors="coerce")
    for col, fmt in (("start_date", None), ("end_date", None)):
        if col in sub.columns:
            sub[col] = pd.to_datetime(sub[col], errors="coerce")

    # 活跃订阅：无 end_date 或 end_date 在未来
    if "end_date" in sub.columns:
        active = sub[sub["end_date"].isna() | (sub["end_date"] >= pd.Timestamp.today())]
    else:
        active = sub
    mrr_total = active["mrr"].sum() if "mrr" in active.columns else 0.0
    paid_customers = active["customer"].nunique() if "customer" in active.columns else len(active)

    res["core_drivers"] = {
        "paid_customers": int(paid_customers),
        "mrr": round(float(mrr_total), 2),
        "arpu": round(float(mrr_total / paid_customers), 2) if paid_customers else 0.0,
    }
    res["layers"] = {
        "mrr_total": round(float(mrr_total), 2),
        "paid_customers": int(paid_customers),
        "arpu": round(float(mrr_total / paid_customers), 2) if paid_customers else 0.0,
    }

    # 月度 MRR 序列
    if "start_date" in sub.columns:
        m = sub.set_index("start_date")["mrr"].resample("ME").sum()
        if not m.empty:
            res["mrr_monthly"] = {d.strftime("%Y-%m"): float(v) for d, v in m.items()}

    # 流失：有 end_date 的订阅 = 已流失
    if "end_date" in sub.columns:
        churned = sub[sub["end_date"].notna()]
        res["churn"] = {
            "churned_customers": int(churned["customer"].nunique()) if not churned.empty else 0,
            "churned_mrr": round(float(churned["mrr"].sum()), 2) if not churned.empty else 0.0,
        }

    # 客户结构（按 plan）
    if "plan" in active.columns and "mrr" in active.columns:
        g = active.groupby("plan").agg(customers=("customer", "nunique"), mrr=("mrr", "sum"))
        g["share"] = g["mrr"] / g["mrr"].sum() if g["mrr"].sum() else 0
        res["customer"] = {"by_plan": g.reset_index().to_dict(orient="records")}

    res["insights"].append(
        f"订阅收入：MRR {mrr_total/1e4:.1f}万，付费客户 {paid_customers} 家，ARPU {mrr_total/paid_customers:,.0f} 元/月。"
        if paid_customers else "[警告] 无有效订阅数据。"
    )
    return res


def analyze_project_based(bundle: ERPDataBundle, spec: dict) -> Dict[str, Any]:
    """项目制（工程/服务）：单项目损益表。"""
    projects = getattr(bundle, "projects", None)
    res: Dict[str, Any] = {"insights": []}

    if projects is None or projects.empty:
        res["insights"].append("[警告] 无项目表（projects），无法建立单项目损益。需要项目数据视图。")
        return res

    p = projects.copy()
    # 标准字段假设：project, amount, cost, status, start_date, end_date
    for num in ("amount", "cost"):
        if num in p.columns:
            p[num] = pd.to_numeric(p[num], errors="coerce")
    if "profit" not in p.columns:
        if {"amount", "cost"}.issubset(p.columns):
            p["profit"] = p["amount"].fillna(0) - p["cost"].fillna(0)
            p["margin"] = p["profit"] / p["amount"].replace(0, np.nan)

    res["core_drivers"] = {
        "project_count": int(len(p)),
        "avg_project_value": round(float(p["amount"].mean()), 2) if "amount" in p.columns and len(p) else 0.0,
    }
    if "amount" in p.columns:
        res["project_pnl"] = {
            "total_revenue": round(float(p["amount"].sum()), 2),
            "total_cost": round(float(p["cost"].sum()), 2) if "cost" in p.columns else 0.0,
            "total_profit": round(float(p["profit"].sum()), 2) if "profit" in p.columns else 0.0,
            "avg_margin": round(float(p["margin"].mean()), 4) if "margin" in p.columns and p["margin"].notna().any() else 0.0,
            "profitable": int((p["profit"] > 0).sum()) if "profit" in p.columns else 0,
            "losing": int((p["profit"] < 0).sum()) if "profit" in p.columns else 0,
            "by_project": p[["project", "amount", "cost", "profit", "margin"]].to_dict(orient="records")
            if all(c in p.columns for c in ("project", "amount", "cost", "profit", "margin")) else [],
        }
    # 项目阶段漏斗
    if "status" in p.columns:
        g = p.groupby("status").agg(count=("project", "count"), amount=("amount", "sum"))
        res["funnel"] = {"by_status": g.reset_index().to_dict(orient="records")}

    res["insights"].append(f"项目制：项目 {len(p)} 个，平均金额 {res.get('core_drivers',{}).get('avg_project_value',0):,.0f} 元。")
    return res


def analyze_usage_based(bundle: ERPDataBundle, spec: dict) -> Dict[str, Any]:
    """用量计费（PaaS/API）：用量×单价。"""
    usage = getattr(bundle, "usage", None)
    res: Dict[str, Any] = {"insights": []}
    if usage is None or usage.empty:
        res["insights"].append("[警告] 无用报表（usage），无法计算用量收入。需要用量数据视图。")
        return res
    u = usage.copy()
    for num in ("calls", "price", "revenue"):
        if num in u.columns:
            u[num] = pd.to_numeric(u[num], errors="coerce")
    usage_vol = u["calls"].sum() if "calls" in u.columns else 0.0
    rev = u["revenue"].sum() if "revenue" in u.columns else (
        (u["calls"] * u["price"]).sum() if {"calls", "price"}.issubset(u.columns) else 0.0
    )
    res["core_drivers"] = {"usage_volume": round(float(usage_vol), 2), "usage_revenue": round(float(rev), 2)}
    res["insights"].append(f"用量制：调用 {usage_vol:,.0f} 次，用量收入 {rev:,.0f} 元。")
    return res


def analyze_gmv_based(bundle: ERPDataBundle, spec: dict) -> Dict[str, Any]:
    """平台佣金：GMV × 抽佣率。"""
    tx = getattr(bundle, "transactions", None)
    res: Dict[str, Any] = {"insights": []}
    if tx is None or tx.empty:
        res["insights"].append("[警告] 无交易表（transactions），无法计算平台佣金收入。")
        return res
    t = tx.copy()
    for num in ("gmv", "commission", "revenue"):
        if num in t.columns:
            t[num] = pd.to_numeric(t[num], errors="coerce")
    gmv = t["gmv"].sum() if "gmv" in t.columns else 0.0
    rev = t["revenue"].sum() if "revenue" in t.columns else (t["commission"].sum() if "commission" in t.columns else 0.0)
    res["core_drivers"] = {"gmv": round(float(gmv), 2), "commission_revenue": round(float(rev), 2)}
    res["take_rate"] = round(float(rev / gmv), 4) if gmv else 0.0
    res["insights"].append(f"平台佣金：GMV {gmv/1e8:.2f}亿，佣金收入 {rev/1e8:.2f}亿，抽佣率 {res['take_rate']:.1%}。")
    return res


# 分析器注册表：mode → 函数
ANALYZERS: Dict[str, Callable] = {
    "order_based": analyze_order_based,
    "subscription_based": analyze_subscription_based,
    "project_based": analyze_project_based,
    "usage_based": analyze_usage_based,
    "gmv_based": analyze_gmv_based,
    "ad_based": analyze_order_based,     # 广告暂按订单表处理（需 campaigns 视图时再拆分）
    "mixed": analyze_order_based,        # 混合业态默认按订单制，后续拆分多线
}


# ---------------------------------------------------------------------------
# 引擎主入口
# ---------------------------------------------------------------------------

class BusinessModelEngine:
    """模板驱动商业模型引擎：template_id → archetype → 分发分析器。"""

    def __init__(self, company_name: str = ""):
        self.company_name = company_name
        self.registry = BusinessModelRegistry()
        self.registry.load_all()

    def analyze(self, bundle: ERPDataBundle, template_id: str) -> BusinessModel:
        # ---- 解析 archetype ----
        tmpl = self.registry.get(template_id) or {}
        archetype_id = self.registry.resolve_archetype(template_id) or "one_time_b2b"
        arch = self.registry.get_archetype(archetype_id) or {}
        mode = (arch.get("revenue") or {}).get("mode") or "order_based"

        bm = BusinessModel(
            company_name=self.company_name,
            template_id=template_id,
            template_name_zh=tmpl.get("name_zh", template_id),
            archetype_id=archetype_id,
            archetype_name_zh=arch.get("name_zh", archetype_id),
            mode=mode,
        )

        # ---- 数据窗口（order 基础；无订单则跳过） ----
        o = bundle.orders
        if o is not None and not o.empty:
            bm.data_start, bm.data_end, bm.period_days = _date_window(o)

        # ---- 分发分析器 ----
        analyzer = ANALYZERS.get(mode, analyze_order_based)
        result = analyzer(bundle, arch) or {}
        result.setdefault("insights", [])

        # ---- 拆分到统一容器 ----
        # 收入部分
        bm.revenue = {
            "layers": result.get("layers", {}),
            "core_drivers": result.get("core_drivers", {}),
            "vat": result.get("vat", {}),
            "value_chain": result.get("value_chain", {}),
            "mrr_monthly": result.get("mrr_monthly", {}),
        }
        # 成本/毛利
        bm.cost = {
            "logic_zh": (arch.get("cost") or {}).get("logic_zh", ""),
            "margin_benchmark": (arch.get("cost") or {}).get("margin_benchmark", []),
            "product_margin": result.get("product_margin", {}),
            "project_pnl": result.get("project_pnl", {}),
            "take_rate": result.get("take_rate"),
            "churn": result.get("churn", {}),
        }
        # 客户
        bm.customer = {
            **(result.get("customer") or {}),
            **result.get("customer_value", {}),
            **result.get("collection", {}),
            "concentration": shared_customer_concentration(
                o.loc[~o["void"]] if o is not None and "void" in o.columns else o
            ) if o is not None and not o.empty else {},
        }
        # 漏斗
        bm.funnel = {
            "source": (arch.get("funnel") or {}).get("source", ""),
            "stages": (arch.get("funnel") or {}).get("stages", []),
            "key_metric_zh": (arch.get("funnel") or {}).get("key_metric_zh", ""),
            "order_lifecycle": result.get("order_lifecycle", []),
            "by_status": result.get("funnel", {}).get("by_status", []),
            "team": result.get("team", {}),
        }

        # ---- 月度序列 ----
        if "mrr_monthly" in result:
            bm.revenue_monthly = result["mrr_monthly"]
        elif o is not None and not o.empty:
            valid = o.loc[~o["void"]] if "void" in o.columns else o
            bm.revenue_monthly = shared_monthly(valid)

        # ---- 洞察：archetype 信息 + 分析器洞察 ----
        bm.insights = list(result.get("insights", []))
        if not bm.insights:
            bm.insights = []
        bm.insights.append(
            f"业态判定：{bm.template_name_zh}（原型 {bm.archetype_name_zh}，模式 {bm.mode}）。"
        )

        return bm
