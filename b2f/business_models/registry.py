"""Business Model Registry — 加载、校验、查询模板库与分析原型库。

用法:
    from b2f.business_models.registry import BusinessModelRegistry

    reg = BusinessModelRegistry()
    reg.load_all()                         # 加载全部模板
    reg.get("saas_b2b_subscription")       # 按 ID 取一个模板
    reg.resolve_archetype(template_id)     # 模板 → 分析原型
    reg.get_archetype("subscription_b2b")  # 按 ID 取一个原型
    reg.search(industry="software")        # 按条件搜索
    reg.list_taxonomy_classes()            # 列出所有分类标签值
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# ---------------------------------------------------------------------------
# 路径
# ---------------------------------------------------------------------------

TEMPLATES_DIR = Path(__file__).parent / "templates"
ARCHETYPES_DIR = Path(__file__).parent / "archetypes"

# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class BusinessModelRegistry:
    """商业模式模板注册表 — 加载、校验、查询模板库 + 分析原型库。"""

    def __init__(self, templates_dir: Optional[Path] = None, archetypes_dir: Optional[Path] = None):
        self._templates_dir = templates_dir or TEMPLATES_DIR
        self._archetypes_dir = archetypes_dir or ARCHETYPES_DIR
        self._templates: Dict[str, dict] = {}        # id -> template
        self._tags_index: Dict[str, List[str]] = {}  # tag -> [template_ids]
        self._archetypes: Dict[str, dict] = {}       # id -> archetype

    # ------------------------------------------------------------------
    # 加载
    # ------------------------------------------------------------------

    def load_all(self) -> int:
        """加载 templates/ 与 archetypes/ 下所有 YAML（排除 _schema*），返回模板数量。"""
        self._templates.clear()
        self._tags_index.clear()
        self._archetypes.clear()

        for path in sorted(self._templates_dir.glob("*.yaml")):
            if path.stem.startswith("_"):
                continue
            template = self._load_single(path)
            if template:
                self._register(template)

        for path in sorted(self._archetypes_dir.glob("*.yaml")):
            if path.stem.startswith("_"):
                continue
            archetype = self._load_single(path)
            if archetype:
                self._archetypes[archetype["id"]] = archetype

        return len(self._templates)

    def load_by_id(self, template_id: str) -> Optional[dict]:
        """按 ID 加载单个模板（从文件系统）。"""
        path = self._templates_dir / f"{template_id}.yaml"
        if not path.exists():
            return None
        template = self._load_single(path)
        if template:
            self._register(template)
        return template

    @staticmethod
    def _load_single(path: Path) -> Optional[dict]:
        """加载并校验单个 YAML 文件。"""
        if not path.exists():
            return None
        try:
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except Exception as e:
            print(f"[registry] WARN: failed to load {path.name}: {e}")
            return None

        if not isinstance(data, dict):
            print(f"[registry] WARN: {path.name} is not a valid dict")
            return None
        if "id" not in data:
            print(f"[registry] WARN: {path.name} missing 'id' field")
            return None

        return data

    def _register(self, template: dict) -> None:
        """将模板加入内存索引。"""
        tid = template["id"]
        self._templates[tid] = template

        # 建立标签索引 — taxonomy 中的每个字段值都作为标签
        tax = template.get("taxonomy", {})
        for key, value in tax.items():
            if isinstance(value, str):
                tag = f"{key}:{value}"
                self._tags_index.setdefault(tag, []).append(tid)
            elif isinstance(value, list):
                for v in value:
                    tag = f"{key}:{v}"
                    self._tags_index.setdefault(tag, []).append(tid)

        # industry_tags 额外做单独索引
        for ind in tax.get("industry_tags", []):
            self._tags_index.setdefault(f"industry:{ind}", []).append(tid)

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def get(self, template_id: str) -> Optional[dict]:
        """按 ID 获取模板（需先 load_all）。"""
        return self._templates.get(template_id)

    # ------------------------------------------------------------------
    # Archetype（分析原型）
    # ------------------------------------------------------------------

    def get_archetype(self, archetype_id: str) -> Optional[dict]:
        """按 ID 获取分析原型（需先 load_all）。"""
        return self._archetypes.get(archetype_id)

    def list_archetype_ids(self) -> List[str]:
        """列出所有已加载的原型 ID。"""
        return sorted(self._archetypes.keys())

    def list_all_archetypes(self) -> List[dict]:
        """列出所有已加载的原型。"""
        return list(self._archetypes.values())

    def resolve_archetype(self, template_id: str) -> Optional[str]:
        """模板 → 分析原型 ID。

        解析顺序：
          1. 模板显式声明 `archetype: xxx` → 直接采用（覆盖 taxonomy 推断）。
          2. 按模板 taxonomy 与各原型的 taxonomy_match 匹配：
             revenue_model + customer 命中，且（若声明 class）class 在集合内。
          3. 都匹配不到 → None（调用方处理，如降级 one_time_b2b）。
        """
        tmpl = self.get(template_id)
        if tmpl is None:
            return None

        # 1. 显式声明
        explicit = tmpl.get("archetype")
        if explicit:
            return explicit

        # 2. taxonomy 匹配
        tax = tmpl.get("taxonomy", {})
        rev = tax.get("revenue_model")
        cust = tax.get("customer")
        cls = tax.get("class")

        matches: List[tuple] = []  # (原型id, 命中数)
        for aid, arch in self._archetypes.items():
            m = arch.get("taxonomy_match") or {}
            score = 0
            m_rev = m.get("revenue_model")
            m_cust = m.get("customer")
            m_cls = m.get("class")

            # revenue_model 精确匹配
            if m_rev is not None:
                if isinstance(m_rev, list):
                    if rev in m_rev:
                        score += 2
                    else:
                        continue
                elif rev == m_rev:
                    score += 2
                else:
                    continue
            # customer 精确匹配
            if m_cust is not None:
                if isinstance(m_cust, list):
                    if cust in m_cust:
                        score += 2
                    else:
                        continue
                elif cust == m_cust:
                    score += 2
                else:
                    continue
            # class 白名单（声明才约束）
            if m_cls and cls not in (m_cls if isinstance(m_cls, list) else [m_cls]):
                continue
            matches.append((score, aid))

        if not matches:
            return None
        matches.sort(key=lambda x: x[0], reverse=True)
        # 若最高分候选存在并列歧义，返回最高分（引擎层可再细化）
        return matches[0][1]

    def list_ids(self) -> List[str]:
        """列出所有已加载的模板 ID。"""
        return sorted(self._templates.keys())

    def list_all(self) -> List[dict]:
        """列出所有已加载的模板。"""
        return list(self._templates.values())

    def search(
        self,
        *,
        taxonomy: Optional[Dict[str, str]] = None,
        industry: Optional[str] = None,
        keyword: Optional[str] = None,
        min_gross_margin: Optional[float] = None,
        max_gross_margin: Optional[float] = None,
    ) -> List[dict]:
        """按条件搜索模板。

        Args:
            taxonomy: 分类条件，如 {"class": "product", "customer": "b2b"}
            industry: 行业标签
            keyword: 在 name/name_zh/description 中模糊匹配
            min_gross_margin: 最低毛利率基准
            max_gross_margin: 最高毛利率基准
        """
        results = list(self._templates.values())

        # taxonomy 精确匹配
        if taxonomy:
            for key, val in taxonomy.items():
                tag = f"{key}:{val}"
                ids = set(self._tags_index.get(tag, []))
                results = [t for t in results if t["id"] in ids]

        # 行业匹配
        if industry:
            tag = f"industry:{industry}"
            ids = set(self._tags_index.get(tag, []))
            results = [t for t in results if t["id"] in ids]

        # 毛利率过滤
        if min_gross_margin is not None or max_gross_margin is not None:
            filtered = []
            for t in results:
                gm = t.get("benchmarks", {}).get("gross_margin")
                if gm is None:
                    continue
                if min_gross_margin is not None and gm < min_gross_margin:
                    continue
                if max_gross_margin is not None and gm > max_gross_margin:
                    continue
                filtered.append(t)
            results = filtered

        # 关键字模糊搜索
        if keyword:
            kw = keyword.lower()
            filtered = []
            for t in results:
                if (
                    kw in t.get("name", "").lower()
                    or kw in t.get("name_zh", "").lower()
                    or kw in t.get("description", "").lower()
                    or kw in t.get("description_zh", "").lower()
                    or kw in " ".join(t.get("signals", [])).lower()
                ):
                    filtered.append(t)
            results = filtered

        return results

    # ------------------------------------------------------------------
    # 元信息查询
    # ------------------------------------------------------------------

    def list_taxonomy_values(self, field: str) -> List[str]:
        """列出分类字段的所有取值（如 class、customer、revenue_model）。"""
        values = set()
        for t in self._templates.values():
            val = t.get("taxonomy", {}).get(field)
            if isinstance(val, str):
                values.add(val)
            elif isinstance(val, list):
                values.update(val)
        return sorted(values)

    def list_industry_tags(self) -> List[str]:
        """列出所有行业标签。"""
        return self.list_taxonomy_values("industry_tags")

    def list_classes(self) -> List[str]:
        """列出所有业务本质分类。"""
        return self.list_taxonomy_values("class")

    def list_customer_types(self) -> List[str]:
        """列出所有客户类型。"""
        return self.list_taxonomy_values("customer")

    def list_revenue_models(self) -> List[str]:
        """列出所有收入模式。"""
        return self.list_taxonomy_values("revenue_model")

    # ------------------------------------------------------------------
    # 摘要 / 统计
    # ------------------------------------------------------------------

    def summary(self) -> dict:
        """返回库的统计摘要。"""
        return {
            "total": len(self._templates),
            "by_class": self._count_by("class"),
            "by_customer": self._count_by("customer"),
            "by_revenue_model": self._count_by("revenue_model"),
            "industries": self.list_industry_tags(),
        }

    def _count_by(self, field: str) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for t in self._templates.values():
            val = t.get("taxonomy", {}).get(field)
            if isinstance(val, str):
                counts[val] = counts.get(val, 0) + 1
            elif isinstance(val, list):
                for v in val:
                    counts[v] = counts.get(v, 0) + 1
        return dict(sorted(counts.items()))


# ---------------------------------------------------------------------------
# 便利函数
# ---------------------------------------------------------------------------

def get_registry() -> BusinessModelRegistry:
    """加载全部模板并返回 Registry（单次调用不缓存，每次重新加载）。"""
    reg = BusinessModelRegistry()
    reg.load_all()
    return reg
