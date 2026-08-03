"""AutoMapper — 按模板数据需求，回到原始业务数据自动识别字段映射。

这是模板驱动流水线的第二步：识别出商业模式/模板后，按模板声明的
data_requirements（实体表 + 标准字段 + 列名提示 + 值域类型），在原始数据里找
每个字段对应哪一列。

识别信号：
  1. 列名关键词匹配（精确 > 前缀/后缀 > 子串）
  2. 值域类型（date / number / enum / text）
  3. 实体级综合分贪心分配（required 字段权重高，避免"库存数量"糊到销量 qty）

输出：映射 + 置信度 + 未决字段（供问诊确认）。

用法:
    from b2f.models.automapper import AutoMapper
    am = AutoMapper()
    result = am.map("企业业务数据_模拟导出.xlsx", template_id="industrial_distribution")
    result.column_map    # {entity: {std_field: source_col}}
    result.unresolved    # {entity: [std_field, ...]}
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import pandas as pd

from ..business_models.registry import BusinessModelRegistry
from .business_model_detector import read_data_metadata

SAMPLE_ROWS = 200


# ---------------------------------------------------------------------------
# 值域类型检测
# ---------------------------------------------------------------------------

def detect_value_type(series: pd.Series) -> str:
    """判断一列的取值类型：date / number / enum / text。"""
    s = series.dropna()
    if len(s) == 0:
        return "text"
    if pd.api.types.is_numeric_dtype(s):
        return "number"
    # 字符串：先试日期（抑制 dateutil 推断警告）
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(s.head(20), errors="coerce")
    if parsed.notna().mean() > 0.8:
        return "date"
    if s.nunique() <= 40 and s.nunique() / len(s) < 0.8:
        return "enum"
    return "text"


# ---------------------------------------------------------------------------
# 结果对象
# ---------------------------------------------------------------------------

@dataclass
class MappingResult:
    """自动映射结果。"""
    template_id: str = ""
    source: str = ""
    table_map: Dict[str, str] = field(default_factory=dict)               # entity -> sheet
    column_map: Dict[str, Dict[str, str]] = field(default_factory=dict)   # entity -> {std_field: source_col}
    scores: Dict[str, Dict[str, float]] = field(default_factory=dict)     # entity -> {std_field: score}
    unresolved: Dict[str, List[str]] = field(default_factory=dict)        # entity -> [std_field, ...]
    notes: List[str] = field(default_factory=list)

    def to_summary_df(self) -> pd.DataFrame:
        rows = []
        for entity, cols in self.column_map.items():
            for std, src in cols.items():
                score = self.scores.get(entity, {}).get(std, 0)
                rows.append((entity, std, src, score))
        for entity, fields in self.unresolved.items():
            for f in fields:
                rows.append((entity, f, "(未找到)", 0))
        if not rows:
            return pd.DataFrame(columns=["实体", "标准字段", "源列", "匹配分"])
        return pd.DataFrame(rows, columns=["实体", "标准字段", "源列", "匹配分"])


# ---------------------------------------------------------------------------
# AutoMapper
# ---------------------------------------------------------------------------

class AutoMapper:
    """基于模板 data_requirements 的列映射识别器。"""

    # 列名匹配分：精确 / 前后缀 / 子串
    NAME_EXACT, NAME_EDGE, NAME_SUB = 3.0, 2.5, 2.0
    TYPE_HIT = 1.0
    REQUIRED_WEIGHT = 2.0

    def __init__(self):
        self.registry = BusinessModelRegistry()
        self.registry.load_all()

    def get_template(self, template_id: str) -> Optional[dict]:
        return self.registry.get(template_id)

    def map(self, file_path: str, template_id: str) -> MappingResult:
        tmpl = self.get_template(template_id)
        if tmpl is None:
            raise ValueError(f"未知模板: {template_id}")
        req = tmpl.get("data_requirements") or {}
        if not req:
            raise ValueError(f"模板 {template_id} 未声明 data_requirements")

        meta = read_data_metadata(file_path)
        sheets = self._load_samples(file_path, meta["tables"].keys())
        result = MappingResult(template_id=template_id, source=file_path)

        # ---- 实体匹配：综合分贪心分配（一个 sheet 只给一个实体） ----
        remaining_entities = list(req.keys())
        remaining_sheets = set(sheets.keys())
        assigned: Dict[str, str] = {}
        while remaining_entities and remaining_sheets:
            best: Optional[tuple] = None
            for entity in remaining_entities:
                spec = req[entity]
                for sheet in remaining_sheets:
                    total = self._entity_sheet_score(entity, spec, sheets[sheet])
                    if best is None or total > best[0]:
                        best = (total, entity, sheet)
            if best is None or best[0] <= 0:
                break
            total, entity, sheet = best
            assigned[entity] = sheet
            remaining_entities.remove(entity)
            remaining_sheets.discard(sheet)
        result.table_map = assigned

        # ---- 字段匹配：在分配的表内找列 ----
        for entity, sheet in result.table_map.items():
            df = sheets[sheet]
            fields = req[entity].get("fields", {})
            result.column_map[entity] = {}
            result.scores[entity] = {}
            result.unresolved[entity] = []
            used_cols: set = set()
            # 先匹配 required，再匹配可选
            ordered = sorted(fields.items(), key=lambda kv: 0 if kv[1].get("required") else 1)
            for std, fspec in ordered:
                col, score = self._find_best_column(std, fspec, df, used_cols)
                if col:
                    result.column_map[entity][std] = col
                    result.scores[entity][std] = round(score, 2)
                    used_cols.add(col)
                else:
                    result.unresolved[entity].append(std)

        total_found = sum(len(v) for v in result.column_map.values())
        total_unresolved = sum(len(v) for v in result.unresolved.values())
        result.notes.append(f"共识别 {total_found} 个字段映射，{total_unresolved} 个未决。")
        return result

    # ------------------------------------------------------------------
    def _entity_sheet_score(self, entity: str, spec: dict, df: pd.DataFrame) -> float:
        """一张表对一个实体的综合匹配分：各字段最优列分 ×（required 加权）。"""
        total = 0.0
        for std, fspec in spec.get("fields", {}).items():
            best = max((self._score_column(std, fspec, df[c]) for c in df.columns), default=0.0)
            weight = self.REQUIRED_WEIGHT if fspec.get("required") else 1.0
            total += best * weight
        return total

    def _score_column(self, std: str, fspec: dict, series: pd.Series) -> float:
        """列名精确度 + 值域类型 综合分。"""
        hints = fspec.get("hints", [])
        ftype = fspec.get("type", "text")
        col_s = str(series.name).strip()

        name_score = 0.0
        for h in hints:
            if col_s == h:
                name_score = max(name_score, self.NAME_EXACT)
            elif col_s.endswith(h) or col_s.startswith(h):
                name_score = max(name_score, self.NAME_EDGE)
            elif h in col_s:
                name_score = max(name_score, self.NAME_SUB)

        type_score = self.TYPE_HIT if detect_value_type(series) == ftype else 0.0
        if ftype == "enum" and detect_value_type(series) == "enum":
            type_score += 0.5
        return name_score + type_score

    def _find_best_column(self, std: str, fspec: dict, df: pd.DataFrame, used_cols: set) -> tuple:
        """在一张表内为某标准字段找最优源列。"""
        best_col, best_score = None, 0.0
        for col in df.columns:
            if col in used_cols:
                continue
            score = self._score_column(std, fspec, df[col])
            if score > best_score:
                best_score = score
                best_col = str(col)
        return best_col, best_score

    def _load_samples(self, file_path: str, sheets: List[str]) -> Dict[str, pd.DataFrame]:
        """读取每个 sheet 的前 N 行（仅用于值域类型检测）。"""
        ext = file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ""
        out: Dict[str, pd.DataFrame] = {}
        if ext in ("xlsx", "xls"):
            xl = pd.ExcelFile(file_path)
            for s in sheets:
                out[s] = pd.read_excel(xl, sheet_name=s, nrows=SAMPLE_ROWS)
        else:
            out["data"] = pd.read_csv(file_path, nrows=SAMPLE_ROWS)
        return out


# ---------------------------------------------------------------------------
# 控制台渲染
# ---------------------------------------------------------------------------

def render_mapping(result: MappingResult) -> None:
    print("\n" + "=" * 64)
    print(f"AutoMapper — 模板 {result.template_id}  ← {result.source}")
    print("=" * 64)

    for entity, cols in result.column_map.items():
        print(f"\n[{entity}]  ← 源表: {result.table_map.get(entity, '?')}")
        for std, src in cols.items():
            score = result.scores.get(entity, {}).get(std, 0)
            mark = "" if score >= 3 else ("  (需确认)" if score >= 2 else "  (低置信)")
            print(f"    {std:16s} ← {src}{mark}")
        for f in result.unresolved.get(entity, []):
            print(f"    {f:16s} ← (未找到)")

    for n in result.notes:
        print(f"  · {n}")
    print()
