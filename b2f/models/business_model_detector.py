"""商业模式识别器 — 从原始业务数据的表层特征识别商业模式。

原理：每个商业模式模板声明 detection_signals（标志性表名/列名关键词），
detector 只扫描原始文件的 sheet 名与列名（不读全量数据、不依赖列映射），
按关键词命中率对每个模板打分，输出候选 + 置信度 + 命中理由。

这是模板驱动流水线的第一步：识别出商业模式 → 定位模板 → 再回到原始数据找字段。

用法:
    from b2f.models.business_model_detector import BusinessModelDetector
    det = BusinessModelDetector()
    result = det.detect("企业业务数据_模拟导出.xlsx")
    result.top_template_id   # 最优匹配模板
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from ..business_models.registry import BusinessModelRegistry


# ---------------------------------------------------------------------------
# 结果对象
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    """单个候选模板的识别结果。"""
    template_id: str
    name_zh: str
    score: float = 0.0             # 0~1 原始命中分
    confidence: float = 0.0        # 相对最优候选的置信度
    table_hits: List[str] = field(default_factory=list)
    column_hits: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "template_id": self.template_id,
            "name_zh": self.name_zh,
            "score": round(self.score, 4),
            "confidence": round(self.confidence, 4),
            "table_hits": self.table_hits,
            "column_hits": self.column_hits,
        }


@dataclass
class DetectionResult:
    """识别结果汇总。"""
    source: str = ""
    tables: Dict[str, List[str]] = field(default_factory=dict)   # sheet -> 列名
    candidates: List[Candidate] = field(default_factory=list)

    @property
    def top_template_id(self) -> Optional[str]:
        return self.candidates[0].template_id if self.candidates else None

    @property
    def top_confidence(self) -> float:
        return self.candidates[0].confidence if self.candidates else 0.0

    def to_summary_df(self) -> pd.DataFrame:
        rows = []
        for c in self.candidates:
            rows.append((
                c.template_id, c.name_zh, f"{c.confidence:.0%}",
                ", ".join(c.table_hits), ", ".join(c.column_hits),
            ))
        return pd.DataFrame(rows, columns=["模板ID", "业态", "置信度", "命中表", "命中列"])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "top_template_id": self.top_template_id,
            "top_confidence": round(self.top_confidence, 4),
            "candidates": [c.to_dict() for c in self.candidates],
        }


# ---------------------------------------------------------------------------
# 元信息读取
# ---------------------------------------------------------------------------

def read_data_metadata(path: str) -> Dict[str, Any]:
    """读取文件的表层元信息：sheet/表名、列名、行数。

    不读全量数据，只读表头 + 行数 + 首行样例，用于识别信号。
    """
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    tables: Dict[str, List[str]] = {}
    rows: Dict[str, int] = {}
    if ext in ("xlsx", "xls"):
        xl = pd.ExcelFile(path)
        for sheet in xl.sheet_names:
            df = pd.read_excel(xl, sheet_name=sheet, nrows=5)
            tables[sheet] = [str(c).strip() for c in df.columns]
            rows[sheet] = _count_rows(path, sheet)
    else:
        # CSV：单表
        df = _read_csv_head(path)
        tables["data"] = [str(c).strip() for c in df.columns]
        rows["data"] = len(pd.read_csv(path))
    return {"tables": tables, "rows": rows, "path": path}


def _count_rows(path: str, sheet: Optional[str] = None) -> int:
    try:
        if sheet:
            return len(pd.read_excel(path, sheet_name=sheet, nrows=100000))
        return len(pd.read_csv(path, nrows=100000))
    except Exception:
        return 0


def _read_csv_head(path: str) -> pd.DataFrame:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return pd.read_csv(path, nrows=5, encoding=enc)
        except Exception:
            continue
    return pd.DataFrame()


# ---------------------------------------------------------------------------
# 识别器
# ---------------------------------------------------------------------------

class BusinessModelDetector:
    """基于模板 detection_signals 的商业模式识别器。"""

    def __init__(self):
        self.registry = BusinessModelRegistry()
        self.registry.load_all()

    # 信号权重
    TABLE_WEIGHT = 0.5
    COLUMN_WEIGHT = 0.5

    def detect(self, file_path: str) -> DetectionResult:
        meta = read_data_metadata(file_path)
        sheets = list(meta["tables"].keys())
        all_cols = {c for cols in meta["tables"].values() for c in cols}
        rows = meta["rows"]

        result = DetectionResult(source=file_path, tables=meta["tables"])
        scored: List[Candidate] = []

        for tmpl in self.registry.list_all():
            tid = tmpl.get("id")
            ds = tmpl.get("detection_signals") or {}
            table_names = ds.get("table_names") or []
            column_names = ds.get("column_names") or []
            if not table_names and not column_names:
                continue

            table_hits = [k for k in table_names if any(k in s for s in sheets)]
            column_hits = [k for k in column_names if any(k in c for c in all_cols)]

            t_rate = len(table_hits) / len(table_names) if table_names else 0.0
            c_rate = len(column_hits) / len(column_names) if column_names else 0.0
            score = self.TABLE_WEIGHT * t_rate + self.COLUMN_WEIGHT * c_rate

            scored.append(Candidate(
                template_id=tid,
                name_zh=tmpl.get("name_zh", tid),
                score=score,
                table_hits=table_hits,
                column_hits=column_hits,
            ))

        scored.sort(key=lambda c: c.score, reverse=True)
        best = scored[0].score if scored else 0.0
        for c in scored:
            c.confidence = (c.score / best) if best else 0.0
        result.candidates = [c for c in scored if c.score > 0]
        return result


# ---------------------------------------------------------------------------
# 控制台渲染
# ---------------------------------------------------------------------------

def render_detection(result: DetectionResult) -> None:
    print("\n" + "=" * 64)
    print(f"商业模式识别 — {result.source}")
    print("=" * 64)
    print(f"\n检测到 {len(result.tables)} 张表：")
    for sheet, cols in result.tables.items():
        print(f"  {sheet:12s} {len(cols):2d} 列: {', '.join(cols[:8])}{' ...' if len(cols)>8 else ''}")

    print("\n候选商业模式（按匹配度排序）：")
    for c in result.candidates:
        bar = "█" * int(c.confidence * 10)
        print(f"  {c.template_id:26s} {c.confidence:5.0%} {bar}")
        if c.table_hits:
            print(f"      命中表: {', '.join(c.table_hits)}")
        if c.column_hits:
            print(f"      命中列: {', '.join(c.column_hits[:10])}{' ...' if len(c.column_hits)>10 else ''}")
    print()
