"""商业收入逻辑引擎 — 从 ERP 全量数据建立真实的收入模型。

与旧版 business_model（只做月度金额求和）的根本区别：
  1. **收入价值链**：挂牌价 →(第一层折扣)→ 明细单价 →(第二层折扣)→ 成交价 → 有效订单额 → 已收现金。
  2. **三层收入口径**：毛订单额 / 有效订单额(剔除取消退款) / 已收现金，避免注水。
  3. **价税分离**：增值税率、税额单独计提。
  4. **实收毛利率**：按 折扣后成交价 vs 成本价 计算，而非标称挂牌价毛利。
  5. **回款账期**：应收余额、回款率、DSO、付款条件/信用等级分层。
  6. **多维拆分**：产品类别 / 客户等级 / 信用 / 大区 / 新老客户 / 销售团队。

用法:
    from b2f.loaders.erp_loader import load_erp_bundle
    from b2f.models.revenue_model import RevenueEngine

    bundle = load_erp_bundle("xxx.xlsx")
    rm = RevenueEngine(company_name="华强机电").analyze(bundle)
    rm.insights  # 商业洞察
    rm.to_dict() # 结构化摘要
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ..loaders.erp_loader import ERPDataBundle


# ---------------------------------------------------------------------------
# 数据对象
# ---------------------------------------------------------------------------

@dataclass
class RevenueModel:
    """商业收入模型结果。"""

    company_name: str = ""
    industry: str = "industrial_distribution"
    currency: str = "CNY"
    data_start: Optional[str] = None
    data_end: Optional[str] = None
    period_days: int = 0

    # A. 三层收入口径
    revenue_layers: Dict[str, float] = field(default_factory=dict)

    # B. 价税
    vat: Dict[str, Any] = field(default_factory=dict)

    # C. 收入价值链（两层折价）
    value_chain: Dict[str, Any] = field(default_factory=dict)

    # D. 产品毛利
    product_margin: Dict[str, Any] = field(default_factory=dict)
    gross_margin_realized: float = 0.0
    gross_margin_nominal: float = 0.0

    # E. 客户结构
    customer_structure: Dict[str, Any] = field(default_factory=dict)

    # F. 回款账期
    collection: Dict[str, Any] = field(default_factory=dict)

    # G. 订单生命周期
    order_lifecycle: Dict[str, Any] = field(default_factory=dict)

    # H. 销售团队
    team: Dict[str, Any] = field(default_factory=dict)

    # I. 客户价值
    customer_value: Dict[str, Any] = field(default_factory=dict)

    # J. 洞察
    insights: List[str] = field(default_factory=list)

    # 月度收入序列（兼容下游）
    revenue_monthly: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_summary_rows(self) -> pd.DataFrame:
        """关键指标汇总表。"""
        L = self.revenue_layers
        VC = self.value_chain
        rows = [
            ("公司名称", self.company_name),
            ("业态", "工业品分销（Industrial Distribution）"),
            ("数据窗口", f"{self.data_start} ~ {self.data_end}（{self.period_days} 天）"),
            ("--- 收入三层口径 ---", ""),
            ("① 毛订单额(含取消/退款)", f"{L.get('gross_order_value', 0):,.0f}"),
            ("② 有效订单额(剔除取消退款)", f"{L.get('valid_order_value', 0):,.0f}"),
            ("   其中已交付确认收入", f"{L.get('recognized_value', 0):,.0f}"),
            ("   在途未交付(接单未发)", f"{L.get('pipeline_value', 0):,.0f}"),
            ("③ 已收现金", f"{L.get('collected_cash', 0):,.0f}"),
            ("   应收余额(AR)", f"{L.get('receivables', 0):,.0f}"),
            ("   回款率", f"{L.get('collection_rate', 0):.1%}"),
            ("--- 收入价值链 ---", ""),
            ("挂牌价总值", f"{VC.get('list_price_value', 0):,.0f}"),
            ("第一层折扣系数(明细价/挂牌价)", f"{VC.get('price_discount_ratio', 0):.2%}"),
            ("第二层折扣系数(成交价/明细价)", f"{VC.get('discount_ratio', 0):.2%}"),
            ("净成交系数(成交价/挂牌价)", f"{VC.get('net_price_ratio', 0):.2%}"),
            ("--- 盈利结构 ---", ""),
            ("标称毛利率(挂牌价口径)", f"{self.gross_margin_nominal:.1%}"),
            ("实收毛利率(折扣后口径)", f"{self.gross_margin_realized:.1%}"),
            ("毛利额(实收口径)", f"{self.product_margin.get('total_gross_profit', 0):,.0f}"),
            ("增值税率", f"{self.vat.get('vat_rate', 0):.0%}"),
            ("--- 回款与账期 ---", ""),
            ("估算 DSO(天)", f"{self.collection.get('dso_days', 0):.0f}"),
            ("--- 客户 ---", ""),
            ("活跃客户数", f"{self.customer_structure.get('active_customers', 0)}"),
            ("平均复购频次(7个月)", f"{self.customer_value.get('avg_frequency', 0):.2f}"),
            ("新客户收入占比", f"{self.customer_value.get('new_customer_revenue_share', 0):.1%}"),
            ("Top5 客户集中度", f"{self.customer_structure.get('top5_share', 0):.1%}"),
        ]
        return pd.DataFrame(rows, columns=["指标", "值"])


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------

class RevenueEngine:
    """从 ERPDataBundle 建立商业收入逻辑模型。"""

    def __init__(self, company_name: str = "", industry: str = "industrial_distribution"):
        self.company_name = company_name
        self.industry = industry

    # ------------------------------------------------------------
    def analyze(self, bundle: ERPDataBundle) -> RevenueModel:
        rm = RevenueModel(company_name=self.company_name, industry=self.industry)
        o = bundle.orders
        ln = getattr(bundle, "lines", None)

        if o is None or o.empty:
            rm.insights.append("[警告] 无销售订单数据，无法建立收入模型。")
            return rm

        o = o.copy()
        o["_amt"] = o["amount"].fillna(0)
        o["_collected"] = o["collected"].fillna(0)
        o["_tax"] = o["tax"].fillna(0)

        # 数据窗口
        dates = o["date"].dropna()
        if not dates.empty:
            rm.data_start = dates.min().strftime("%Y-%m")
            rm.data_end = dates.max().strftime("%Y-%m")
            rm.period_days = max((dates.max() - dates.min()).days, 1) + 1

        # ---- A. 三层收入 ----
        gross = o["_amt"].sum()
        void = o.loc[o["void"], "_amt"].sum()
        valid_mask = ~o["void"]
        valid = o.loc[valid_mask]
        valid_val = valid["_amt"].sum()
        recognized = o.loc[o["recognized"], "_amt"].sum()
        pipeline = o.loc[o["pipeline"], "_amt"].sum()
        collected = valid["_collected"].sum()
        receivables = valid_val - collected
        rm.revenue_layers = {
            "gross_order_value": round(gross, 2),
            "void_value": round(void, 2),
            "valid_order_value": round(valid_val, 2),
            "recognized_value": round(recognized, 2),
            "pipeline_value": round(pipeline, 2),
            "collected_cash": round(collected, 2),
            "receivables": round(receivables, 2),
            "collection_rate": round(collected / valid_val, 4) if valid_val else 0.0,
        }

        # ---- B. 价税 ----
        rm.vat = {
            "vat_rate": bundle.notes.get("vat_rate", 0.13),
            "tax_amount": round(o["_tax"].sum(), 2),
            "amount_net": round(gross, 2),
            "amount_tax": round(o["tax_inclusive"].sum(), 2) if "tax_inclusive" in o else None,
            "invoice_types": o["invoice_type"].value_counts().to_dict() if "invoice_type" in o else {},
        }

        # ---- C. 收入价值链（两层折价，行级聚合） ----
        if ln is not None and not ln.empty:
            nz = ln.dropna(subset=["sale_price", "unit_price", "discount"])
            if len(nz):
                list_price_value = (nz["qty"] * nz["sale_price"]).sum()
                detail_value = (nz["qty"] * nz["unit_price"]).sum()
                net_value = nz["net_amount"].sum()
                rm.value_chain = {
                    "list_price_value": round(list_price_value, 2),
                    "detail_value": round(detail_value, 2),
                    "net_value": round(net_value, 2),
                    # 第一层：明细单价 / 挂牌价（<1 表示已折价）
                    "price_discount_ratio": round(detail_value / list_price_value, 4) if list_price_value else 0.0,
                    # 第二层：成交价 / 明细单价
                    "discount_ratio": round(net_value / detail_value, 4) if detail_value else 0.0,
                    # 净成交系数
                    "net_price_ratio": round(net_value / list_price_value, 4) if list_price_value else 0.0,
                }

        # ---- D. 产品毛利 ----
        if ln is not None and not ln.empty:
            ln = ln.dropna(subset=["category"])
            d = ln.groupby("category").agg(
                amount=("net_amount", "sum"),
                cost=("cost_amount", "sum"),
                profit=("gross_profit", "sum"),
                qty=("qty", "sum"),
            ).sort_values("amount", ascending=False)
            # 标称口径：按挂牌价总值
            list_rev = ln.assign(list_rev=ln["qty"] * ln["sale_price"].fillna(0)).groupby("category")["list_rev"].sum()
            d["list_amount"] = list_rev.reindex(d.index).fillna(0)
            d["margin_realized"] = d["profit"] / d["amount"].replace(0, np.nan)
            d["margin_nominal"] = (d["list_amount"] - d["cost"]) / d["list_amount"].replace(0, np.nan)
            d["share"] = d["amount"] / d["amount"].sum()
            rm.product_margin = {
                "by_category": d.reset_index().to_dict(orient="records"),
                "total_net_revenue": round(d["amount"].sum(), 2),
                "total_cost": round(d["cost"].sum(), 2),
                "total_gross_profit": round(d["profit"].sum(), 2),
                "top5_share": round(d["share"].head(5).sum(), 4),
            }
            rm.gross_margin_realized = float(d["profit"].sum() / d["amount"].sum()) if d["amount"].sum() else 0.0
            # 标称毛利率：按挂牌价
            lp = (ln["qty"] * ln["sale_price"]).sum()
            cost = ln["cost_amount"].sum()
            rm.gross_margin_nominal = float((lp - cost) / lp) if lp else 0.0

        # ---- E. 客户结构 ----
        rm.customer_structure = self._customer_structure(valid, ln)

        # ---- F. 回款账期 ----
        rm.collection = self._collection(valid, rm)

        # ---- G. 订单生命周期 ----
        rm.order_lifecycle = self._lifecycle(o)

        # ---- H. 销售团队 ----
        rm.team = self._team(bundle)

        # ---- I. 客户价值 ----
        rm.customer_value = self._customer_value(valid)

        # ---- 月度收入序列（有效口径） ----
        m = valid.set_index("date")["_amt"].resample("ME").sum()
        if not m.empty:
            rm.revenue_monthly = {d.strftime("%Y-%m"): float(v) for d, v in m.items()}

        # ---- 洞察 ----
        self._generate_insights(rm)

        return rm

    # ------------------------------------------------------------
    def _customer_structure(self, valid: pd.DataFrame, ln: pd.DataFrame) -> Dict[str, Any]:
        res: Dict[str, Any] = {}
        if valid is None or valid.empty:
            return res
        cust_rev = valid.groupby("customer")["_amt"].sum().sort_values(ascending=False)
        res["active_customers"] = int(len(cust_rev))
        res["top5_share"] = round(float(cust_rev.head(5).sum() / cust_rev.sum()), 4) if cust_rev.sum() else 0.0
        res["top5_customers"] = [f"{c}" for c in cust_rev.head(5).index]

        # 等级 / 信用 / 大区 / 新老客户 的收入与回款
        for dim, label in [("tier", "by_tier"), ("credit", "by_credit"), ("region", "by_region")]:
            if dim not in valid.columns:
                continue
            g = valid.groupby(dim).agg(
                revenue=("_amt", "sum"), collected=("_collected", "sum"), n=("order_id", "count")
            ).sort_values("revenue", ascending=False)
            g["share"] = g["revenue"] / g["revenue"].sum()
            g["collection_rate"] = g["collected"] / g["revenue"].replace(0, np.nan)
            res[label] = g.reset_index().to_dict(orient="records")

        if "is_new_customer" in valid.columns:
            new = valid.groupby("is_new_customer")["_amt"].sum()
            res["new_customer_revenue_share"] = round(float(new.get(True, 0) / new.sum()), 4) if new.sum() else 0.0
            res["new_customer_count"] = int(valid[valid["is_new_customer"] == True]["customer"].nunique())
            res["old_customer_count"] = int(valid[valid["is_new_customer"] == False]["customer"].nunique())
        return res

    def _collection(self, valid: pd.DataFrame, rm: RevenueModel) -> Dict[str, Any]:
        res: Dict[str, Any] = {}
        if valid is None or valid.empty:
            return res
        total_collected = valid["_collected"].sum()
        total_valid = valid["_amt"].sum()
        ar = total_valid - total_collected
        # DSO 估算：应收 / (有效收入/周期天数)
        days = rm.period_days if rm.period_days else 30
        avg_daily = total_valid / days if days else 0
        res["dso_days"] = round(ar / avg_daily, 1) if avg_daily else 0.0
        res["ar_balance"] = round(ar, 2)
        res["collection_rate"] = round(total_collected / total_valid, 4) if total_valid else 0.0

        if "payment_terms" in valid.columns:
            g = valid.groupby("payment_terms").agg(
                revenue=("_amt", "sum"), collected=("_collected", "sum"), n=("order_id", "count")
            ).sort_values("revenue", ascending=False)
            g["collection_rate"] = g["collected"] / g["revenue"].replace(0, np.nan)
            res["by_payment_terms"] = g.reset_index().to_dict(orient="records")
        return res

    def _lifecycle(self, o: pd.DataFrame) -> Dict[str, Any]:
        res: Dict[str, Any] = {}
        g = o.groupby("order_status").agg(
            count=("order_id", "count"), amount=("_amt", "sum"), collected=("_collected", "sum")
        ).sort_values("amount", ascending=False)
        g["share"] = g["amount"] / g["amount"].sum()
        res["by_status"] = g.reset_index().to_dict(orient="records")

        # 交付履约
        if "delivered_on_time" in o.columns and "recognized" in o.columns:
            rec = o[o["recognized"]]
            if len(rec):
                ot = rec["delivered_on_time"].astype(object).eq(True).sum()
                res["on_time_delivery_rate"] = round(ot / len(rec), 4)
                delay = (pd.to_datetime(rec["actual_delivery"]) - pd.to_datetime(rec["planned_delivery"])).dt.days
                res["avg_delivery_delay_days"] = round(float(delay.mean()), 1)
        return res

    def _team(self, bundle: ERPDataBundle) -> Dict[str, Any]:
        emp = bundle.employees
        if emp is None or emp.empty:
            return {}
        # 销售业绩表：销售总额/已回款 列名标"万元"但实为"元"（探索确认），按元处理
        agg = {"headcount": ("employee", "count"), "collected": ("collected", "sum")}
        if "sales" in emp.columns:
            agg["sales_total"] = ("sales", "sum")
        g = emp.groupby("region").agg(**agg)
        if "sales_total" in g.columns:
            g = g.sort_values("sales_total", ascending=False)
            g["collection_rate"] = g["collected"] / g["sales_total"].replace(0, np.nan)
            g["per_head"] = g["sales_total"] / g["headcount"].replace(0, np.nan)
        return {"by_region": g.reset_index().to_dict(orient="records")}

    def _customer_value(self, valid: pd.DataFrame) -> Dict[str, Any]:
        res: Dict[str, Any] = {}
        if valid is None or valid.empty:
            return res
        freq = valid.groupby("customer")["order_id"].count()
        res["avg_frequency"] = round(float(freq.mean()), 2)
        res["one_time_customers"] = int((freq == 1).sum())
        res["repeat_customers"] = int((freq >= 2).sum())
        if valid["_amt"].sum():
            res["avg_order_value"] = round(float(valid["_amt"].mean()), 2)
        return res

    # ------------------------------------------------------------
    def _generate_insights(self, rm: RevenueModel) -> None:
        L = rm.revenue_layers
        VC = rm.value_chain
        ins: List[str] = []

        # 三层收入
        ins.append(
            f"收入三层口径：毛订单 {L.get('gross_order_value',0)/1e8:.2f}亿 → 有效订单 {L.get('valid_order_value',0)/1e8:.2f}亿（剔除取消/退款 {L.get('void_value',0)/1e8:.2f}亿）→ 已收现金 {L.get('collected_cash',0)/1e8:.2f}亿。"
        )
        if L.get("void_value", 0) / L.get("gross_order_value", 1) > 0.15:
            ins.append(f"[注意] 取消/退款订单占毛订单 {L.get('void_value',0)/L.get('gross_order_value',1):.1%}，订单质量需关注。")

        # 收入价值链
        if VC:
            ins.append(
                f"收入价值链：挂牌价 →(×{VC.get('price_discount_ratio',1):.0%})→ 明细单价 →(×{VC.get('discount_ratio',1):.0%})→ 成交价，累计折扣 {1-VC.get('net_price_ratio',1):.0%}。"
            )
        if rm.gross_margin_nominal and rm.gross_margin_realized:
            erosion = rm.gross_margin_nominal - rm.gross_margin_realized
            ins.append(
                f"毛利率被折扣侵蚀：标称 {rm.gross_margin_nominal:.1%} → 实收 {rm.gross_margin_realized:.1%}（相差 {erosion:.1%}pp）。"
            )

        # 客户集中度
        cs = rm.customer_structure
        if cs.get("top5_share"):
            share = cs["top5_share"]
            if share > 0.6:
                ins.append(f"[注意] 客户集中度高（Top5 占 {share:.1%}），存在大客户依赖风险。")
            else:
                ins.append(f"客户分散度好（Top5 仅占 {share:.1%}），收入来源稳健。")

        # 回款
        cl = rm.collection
        if cl.get("collection_rate"):
            if cl["collection_rate"] < 0.6:
                ins.append(f"[注意] 回款率仅 {cl['collection_rate']:.1%}，应收 {cl.get('ar_balance',0)/1e8:.2f}亿，DSO≈{cl.get('dso_days',0):.0f} 天，营运资金压力大。")
            else:
                ins.append(f"回款率 {cl['collection_rate']:.1%}，DSO≈{cl.get('dso_days',0):.0f} 天，账期管理基本健康。")

        # 产品毛利
        pm = rm.product_margin
        if pm.get("by_category"):
            top = pm["by_category"][0]
            ins.append(f"核心品类「{top['category']}」收入 {top['amount']/1e6:.0f}百万、实收毛利率 {top['margin_realized']:.1%}。")

        # 新老客户
        cv = rm.customer_value
        if cv.get("avg_frequency"):
            ins.append(f"客户平均复购 {cv['avg_frequency']} 次/周期，重复客户 {cv.get('repeat_customers',0)} 家，靠复购+拉新双轮驱动。")

        # 团队
        team = rm.team.get("by_region") or []
        if team:
            best = team[0]
            ins.append(f"销售团队：{best['region']} 销售额最高（{best['sales_total']/1e8:.2f}亿，回款率 {best['collection_rate']:.1%}）。")

        ins.append(f"业态判定：工业品分销 / B2B / 一次性订单收入，匹配模板 industrial_distribution（毛利率典型 10-25%，实收 {rm.gross_margin_realized:.1%}）。")

        rm.insights = ins
