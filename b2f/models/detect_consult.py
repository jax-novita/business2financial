"""Detect 问诊闸门 — 低置信识别时通过模板差异出题，增强 automapper 与真实业务的一致性。

触发条件：top 置信度 < CONSULT_THRESHOLD，或 top1 与 top2 差距 < GAP_THRESHOLD
（即候选分不清）。

出题方式（模板感知，无需 LLM）：
  从候选模板之间的 taxonomy 差异 + data_requirements 差异自动生成判断题。
  目标不是泛泛猜业务，而是消除候选之间的模糊。

  例：候选 = [工业分销(resale), 项目制(service), 专业服务(service)]
    Q1 [业务本质] 您的业务是「转售/贸易（进销差价）」还是「服务交付（人力/项目）」？
         A) 转售/贸易 → 偏向 工业分销   B) 服务交付 → 偏向 项目制/专业服务
    Q2 [数据特征] 数据里有没有「库存明细」表？
         A) 有 → 分销    B) 无 → 项目制/服务

用户答完后按答案给候选加权重、重排，输出最终模板。

三档模式：
  interactive（默认）    — 低置信必问诊
  non_interactive        — 低置信取 top1 + 降级标记（--non-interactive）
  no_consult             — 完全跳过问诊（--no-consult）

用法:
    from b2f.models.detect_consult import run_detect_with_consult
    result = run_detect_with_consult("企业业务数据_模拟导出.xlsx", mode="interactive")
    result.top_template_id  # 问诊后的最终模板
    result.consult_log      # 问诊记录（可追溯）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..business_models.registry import BusinessModelRegistry
from .business_model_detector import BusinessModelDetector, DetectionResult
from ..skills.questionnaire import Option, Question, run_interactive_loop

# 置信度阈值
CONSULT_THRESHOLD = 0.75     # top 低于此值触发问诊
GAP_THRESHOLD = 0.15         # top1 - top2 低于此值（候选分不清）触发问诊
TOP_CANDIDATES = 4           # 参与差异分析的候选数

# taxonomy 字段的中文说明（用于出题）
DIM_META: Dict[str, Dict[str, Any]] = {
    "class": {
        "question": "您的业务本质是？",
        "values": {
            "resale": "转售/贸易（低附加值进销差价）",
            "product": "产品制造/销售",
            "service": "服务交付（卖人力/专业能力）",
            "platform": "平台（连接供需双方）",
            "content": "内容/信息",
            "finance": "金融",
            "hybrid": "混合",
        },
    },
    "customer": {
        "question": "您的客户主要是哪类？",
        "values": {
            "b2b": "企业客户（B2B）",
            "b2c": "个人消费者（B2C）",
            "b2b2c": "企业服务、终端是消费者",
            "marketplace_multi": "平台双边（同时服务供需双方）",
            "mixed": "以上多种混合",
        },
    },
    "revenue_model": {
        "question": "您的收入模式是？",
        "values": {
            "one_time": "一次性（单次销售/项目制）",
            "subscription": "订阅/经常性",
            "transaction": "按交易抽佣/抽成",
            "advertising": "广告/流量变现",
            "usage_based": "按用量/消耗计费",
            "commission": "佣金/中介费",
            "licensing": "授权/许可费",
            "mixed": "多种模式混合",
        },
    },
}


@dataclass
class ConsultEntry:
    """一条问诊记录。"""
    dimension: str          # class / customer / revenue_model / data_view
    question: str
    answer_label: str       # 用户选择的中文标签
    favored_templates: List[str] = field(default_factory=list)   # 该答案偏向的模板
    weight: float = 0.0


@dataclass
class ConsultResult:
    """问诊后的识别结果。"""
    source: str = ""
    top_template_id: Optional[str] = None
    top_confidence: float = 0.0
    consulted: bool = False          # 是否发生了问诊
    degraded: bool = False           # 非交互模式下取了 top1 降级
    candidates_before: List[dict] = field(default_factory=list)
    candidates_after: List[dict] = field(default_factory=list)
    consult_log: List[dict] = field(default_factory=list)
    tables: Dict[str, List[str]] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# 问诊触发判断
# ---------------------------------------------------------------------------

def should_consult(result: DetectionResult) -> bool:
    """判断是否需要问诊：低置信 或 top1/top2 分不清。"""
    if not result.candidates:
        return False
    top = result.candidates[0]
    if top.confidence < CONSULT_THRESHOLD:
        return True
    if len(result.candidates) >= 2:
        gap = result.candidates[0].confidence - result.candidates[1].confidence
        if gap < GAP_THRESHOLD:
            return True
    return False


# ---------------------------------------------------------------------------
# 模板感知出题
# ---------------------------------------------------------------------------

def _taxonomy_value_zh(dim: str, value: Any) -> str:
    """taxonomy 字段值的中文说明。"""
    meta = DIM_META.get(dim, {})
    values = meta.get("values", {})
    if isinstance(value, list):
        return "/".join(values.get(v, str(v)) for v in value)
    return values.get(value, str(value))


def build_consult_questions(candidates: List[Any], registry: BusinessModelRegistry) -> Tuple[List[Question], List[ConsultEntry]]:
    """从候选模板的 taxonomy / data_requirements 差异生成判断题。

    对每个差异维度生成一道题：选项 = 该维度下的不同取值（taxonomy），
    每个选项标注偏向哪些模板。
    """
    if len(candidates) < 2:
        return [], []

    # 取候选模板的完整定义
    tmpls = []
    for c in candidates[:TOP_CANDIDATES]:
        t = registry.get(c.template_id)
        if t:
            tmpls.append((c.template_id, t))

    if len(tmpls) < 2:
        return [], []

    questions: List[Question] = []
    entries: List[ConsultEntry] = []
    qid = 1

    # ---- 维度 1：taxonomy 差异 ----
    for dim in ("class", "customer", "revenue_model"):
        # 各候选在该维度的取值
        dim_values: Dict[Any, List[str]] = {}   # value -> [template_ids]
        for tid, t in tmpls:
            v = (t.get("taxonomy") or {}).get(dim)
            if v is None:
                continue
            key = tuple(v) if isinstance(v, list) else v
            dim_values.setdefault(key, []).append(tid)

        if len(dim_values) < 2:
            continue  # 该维度所有候选取值相同，无区分度

        meta = DIM_META.get(dim, {})
        q_text = meta.get("question", f"您的{dim}属于哪类？")
        opts = []
        opt_key_to_favored = {}   # 选项字母 -> (label, favored_template_ids)
        for key, tids in dim_values.items():
            val = list(key) if isinstance(key, tuple) else key
            label = _taxonomy_value_zh(dim, val)
            opt_key = chr(ord("A") + len(opts))
            short_label = f"{label}（偏向: {', '.join(tids)}）"
            opt_key_to_favored[opt_key] = (label, tids)
            opts.append(Option(key=opt_key, label=short_label))

        q = Question(
            id=qid,
            category=f"taxonomy:{dim}",
            question=q_text,
            options=opts,
        )
        qid += 1
        questions.append(q)
        entries.append(ConsultEntry(
            dimension=f"taxonomy:{dim}",
            question=q_text,
            answer_label="",
            favored_templates=[],
        ))
        # 记录选项字母 → (中文标签, 偏向模板) 映射（交互后回填）
        q._favored_map = opt_key_to_favored  # type: ignore[attr-defined]

    # ---- 维度 2：data_requirements 差异（数据视图有无） ----
    # 找出部分候选需要、部分不需要的实体表，作为"数据里有没有 X"判断题
    entity_needs: Dict[str, List[str]] = {}   # entity -> [template_ids]
    entity_zh: Dict[str, str] = {}            # entity -> 中文名（取自 data_requirements.name_zh）
    for tid, t in tmpls:
        req = t.get("data_requirements") or {}
        for ent, spec in req.items():
            entity_needs.setdefault(ent, []).append(tid)
            if ent not in entity_zh and isinstance(spec, dict):
                entity_zh[ent] = spec.get("name_zh", ent)

    for ent, tids in entity_needs.items():
        if len(tids) >= len(tmpls):
            continue  # 所有候选都需要，无区分度
        absent = [tid for tid, _ in tmpls if tid not in tids]
        if not absent:
            continue
        ent_label = entity_zh.get(ent, ent)
        q_text = f"数据里有没有「{ent_label}」（{ent}）相关表？"
        opts = [
            Option(key="A", label=f"有 → 偏向 {', '.join(tids)}"),
            Option(key="B", label=f"没有 → 偏向 {', '.join(absent)}"),
        ]
        q = Question(id=qid, category=f"data_view:{ent}", question=q_text, options=opts)
        qid += 1
        questions.append(q)
        entries.append(ConsultEntry(
            dimension=f"data_view:{ent}",
            question=q_text,
            answer_label="",
            favored_templates=tids,
        ))
        q._favored_map = {  # type: ignore[attr-defined]
            "A": (f"有 {ent_label}", tids),
            "B": (f"没有 {ent_label}", absent),
        }

    return questions, entries


# ---------------------------------------------------------------------------
# 按答案加权重排
# ---------------------------------------------------------------------------

def _apply_answers(
    candidates: List[Any],
    questions: List[Question],
    entries: List[ConsultEntry],
) -> List[dict]:
    """按用户答案给候选加权重，重排。权重叠加在原始分数上。"""
    # 答案 → 偏向模板
    answer_bias: Dict[str, float] = {}
    for q, e in zip(questions, entries):
        if not q.user_answer:
            continue
        favored_map = getattr(q, "_favored_map", None)
        if not favored_map:
            continue
        key = q.user_answer
        if key not in favored_map:
            continue
        label, tids = favored_map[key]
        e.answer_label = label
        e.favored_templates = list(tids)
        # 选中的选项：该值下的模板 +2 权重；其他选项的模板保持
        for tid in tids:
            answer_bias[tid] = answer_bias.get(tid, 0.0) + 2.0

    # 重排：原始 confidence + 答案权重
    ranked = []
    for c in candidates:
        bias = answer_bias.get(c.template_id, 0.0)
        adjusted = c.confidence + bias
        ranked.append({
            "template_id": c.template_id,
            "name_zh": c.name_zh,
            "score": round(c.score, 4),
            "confidence": round(c.confidence, 4),
            "consult_boost": round(bias, 2),
            "final_score": round(adjusted, 4),
        })
    ranked.sort(key=lambda r: r["final_score"], reverse=True)
    return ranked


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_detect_with_consult(
    file_path: str,
    mode: str = "interactive",   # interactive / non_interactive / no_consult
) -> ConsultResult:
    """识别 + 可选问诊，返回最终结果。

    Parameters
    ----------
    file_path : str
        原始业务数据文件（xlsx/csv）。
    mode : str
        interactive（默认，低置信问诊）/ non_interactive（取top1降级）/ no_consult（跳过）。
    """
    detector = BusinessModelDetector()
    result = detector.detect(file_path)
    registry = detector.registry

    consult_result = ConsultResult(
        source=file_path,
        candidates_before=[c.to_dict() for c in result.candidates],
        tables=result.tables,
    )

    need = should_consult(result)

    if not need or mode == "no_consult":
        # 不问诊：直接取 top1
        if result.candidates:
            consult_result.top_template_id = result.candidates[0].template_id
            consult_result.top_confidence = result.candidates[0].confidence
            consult_result.candidates_after = [c.to_dict() for c in result.candidates]
        consult_result.degraded = need and mode == "non_interactive"
        return consult_result

    if mode == "non_interactive":
        # 低置信但非交互：取 top1 + 降级标记
        consult_result.top_template_id = result.candidates[0].template_id
        consult_result.top_confidence = result.candidates[0].confidence
        consult_result.candidates_after = [c.to_dict() for c in result.candidates]
        consult_result.degraded = True
        return consult_result

    # ---- interactive：出题 → 答题 → 重排 ----
    questions, entries = build_consult_questions(result.candidates, registry)
    if not questions:
        # 无可出题差异（极端情况），取 top1
        consult_result.top_template_id = result.candidates[0].template_id
        consult_result.top_confidence = result.candidates[0].confidence
        consult_result.candidates_after = [c.to_dict() for c in result.candidates]
        return consult_result

    print(f"\n{'='*60}")
    print(f"商业模式问诊 — {file_path}")
    print(f"{'='*60}")
    print(f"检测到 {len(result.candidates)} 个候选模板，置信度不足以确定，请确认以下 {len(questions)} 个问题：\n")

    answered = run_interactive_loop(questions)

    ranked = _apply_answers(result.candidates, answered, entries)

    # 回填 consult_log
    consult_result.consult_log = [
        {
            "dimension": e.dimension,
            "question": e.question,
            "answer": e.answer_label,
            "favored_templates": e.favored_templates,
        }
        for e in entries
    ]

    consult_result.top_template_id = ranked[0]["template_id"]
    consult_result.top_confidence = ranked[0]["final_score"]
    consult_result.candidates_after = ranked
    consult_result.consulted = True

    # 打印重排结果
    print(f"\n问诊后候选排序：")
    for r in ranked:
        print(f"  {r['template_id']:28s} 最终分 {r['final_score']:.2f}（原始 {r['confidence']:.0%} + 问诊 {r['consult_boost']:+.2f}）")

    return consult_result
