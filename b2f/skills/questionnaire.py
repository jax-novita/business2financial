"""标准化问诊流程 — 问卷生成 + 交互式确认 + 最终合成。

三阶段流程:
  Phase 1 — LLM 扫描数据 → 生成选择题问卷
  Phase 2 — 交互式问答（支持回退）
  Phase 3 — LLM 综合数据+回答 → 输出最终 ProjectConfig
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..llm import call_llm_parse_json

# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class Option:
    key: str          # "A", "B", "C", ...
    label: str        # 显示文本

    def to_dict(self) -> Dict[str, str]:
        return {"key": self.key, "label": self.label}


@dataclass
class Question:
    id: int
    category: str            # customer_type / revenue_model / pricing / …
    question: str            # 问题文本
    options: List[Option]    # 选项列表
    llm_pick: str = ""       # LLM 认为最可能的选项 key
    llm_confidence: float = 0.0   # LLM 置信度 0~1
    free_text: bool = False  # 是否允许用户自由输入
    user_answer: str = ""    # 用户选择的 key
    user_label: str = ""     # 用户选择的文本

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "question": self.question,
            "options": [o.to_dict() for o in self.options],
            "llm_pick": self.llm_pick,
            "llm_confidence": self.llm_confidence,
            "free_text": self.free_text,
            "user_answer": self.user_answer,
            "user_label": self.user_label,
        }


# ---------------------------------------------------------------------------
# Phase 1: LLM 生成问卷
# ---------------------------------------------------------------------------

QUESTIONNAIRE_SYSTEM_PROMPT = """你是一位资深财务数据分析师。你的任务是分析一家公司的业务数据元信息，
识别出其中不确定或需要用户确认的方面，生成一套选择题问卷。

你需要覆盖以下维度中你把握不大的方向:
1. 客户类型（B2B / B2C / B2B2C / 平台模式 / 其他）
2. 收入模式（订阅制 / 一次性项目 / 混合 / 用量计费 / 其他）
3. 定价方式（按席位 / 按层级 / 按用量 / 固定价格 / 其他）
4. 销售渠道（直销 / 自助注册 / 渠道代理 / 内部销售 / 其他）
5. 成本结构（重资产 / 轻资产 / 平台成本 / 其他）
6. 可扩展性（高 / 中 / 低）
7. 增长阶段（初创 / 快速增长 / 成熟稳定 / 衰退 / 其他）
8. 季节性与周期（强季节性 / 中等 / 无明显季节性）
9. 客户集中度（高度集中 / 适度分散 / 完全分散）
10. 其他你认为重要的维度

规则:
- 置信度 < 0.8 的维度必须出题
- 置信度 >= 0.95 且信息明确的维度可以不出题
- 题目数量控制在 3~8 题，不是越多越好
- 每个选项要简短、清晰、互斥
- 如果某个维度你的判断很确定（置信度 > 0.9），可以用"确认题"快速过一遍

请始终以 JSON 格式输出。"""


QUESTIONNAIRE_USER_TEMPLATE = """公司名称: {company_name}
行业: {industry}

=== 数据文件元信息 ===
{metadata}

=== 数据基本统计 ===
{stats}

请根据以上信息生成一套选择题问卷，用于确认商业模式的关键维度。
要求输出一个 JSON 对象，格式如下:
{{
  "questions": [
    {{
      "id": 1,
      "category": "customer_type",
      "question": "客户数量约XX家，属于哪种客户模式？",
      "options": [
        {{"key": "A", "label": "面向企业客户（B2B）"}},
        {{"key": "B", "label": "通过平台触达消费者（B2B2C）"}},
        {{"key": "C", "label": "直接面向消费者（B2C）"}}
      ],
      "llm_pick": "A",
      "llm_confidence": 0.85,
      "free_text": false
    }}
  ]
}}

注意: free_text 为 true 表示允许用户输入自定义答案（用于"其他"类选项）。
置信度是你对该判断的把握程度，0~1 之间的小数。"""


def generate_questions(
    metadata: Dict[str, Any],
    stats: Dict[str, Any],
    company_name: str,
    industry: str,
) -> List[Question]:
    """Phase 1: 调用 LLM 生成问卷。"""
    user_prompt = QUESTIONNAIRE_USER_TEMPLATE.format(
        company_name=company_name or "(未指定)",
        industry=industry or "(未指定)",
        metadata=_format_metadata(metadata),
        stats=_format_stats(stats),
    )

    result = call_llm_parse_json(QUESTIONNAIRE_SYSTEM_PROMPT, user_prompt)

    questions_data = result.get("questions", [])
    questions: List[Question] = []
    for qd in questions_data:
        opts = [Option(key=o["key"], label=o["label"]) for o in qd.get("options", [])]
        questions.append(Question(
            id=qd.get("id", len(questions) + 1),
            category=qd.get("category", ""),
            question=qd.get("question", ""),
            options=opts,
            llm_pick=qd.get("llm_pick", ""),
            llm_confidence=qd.get("llm_confidence", 0.0),
            free_text=qd.get("free_text", False),
        ))

    return questions


# ---------------------------------------------------------------------------
# Phase 2: 交互式问答
# ---------------------------------------------------------------------------

def run_interactive_loop(questions: List[Question]) -> List[Question]:
    """Phase 2: 逐题展示，用户选择，支持回退。"""
    if not questions:
        print("  [Info] 没有需要确认的问题，跳过交互环节。")
        return questions

    current = 0
    total = len(questions)

    def _get_cmds(q: Question):
        """动态确定命令键，避免与选项键冲突。"""
        keys = {o.key for o in q.options}
        return {
            "back": "B" if "B" not in keys else "BK",
            "repeat": "R" if "R" not in keys else "RR",
            "quit": "Q" if "Q" not in keys else "QT",
        }

    # 首题确定命令键显示
    first_cmds = _get_cmds(questions[0])
    print("\n" + "=" * 60)
    print(f"商业模式确认 - 共 {total} 题")
    print("=" * 60)
    print(f"  输入选项字母选择，命令: {first_cmds['back']}=回退 {first_cmds['repeat']}=重看 {first_cmds['quit']}=退出")
    print()

    while 0 <= current < total:
        q = questions[current]
        answered = q.user_answer != ""
        cmds = _get_cmds(q)
        back_cmd = cmds["back"]
        repeat_cmd = cmds["repeat"]
        quit_cmd = cmds["quit"]

        # 显示进度
        status = f"第 {current+1}/{total} 题"
        if answered:
            status += " [已答]"
        print(f"\n--- {status} ---")

        if answered:
            print(f"  之前选择: {q.user_answer}) {q.user_label}")
            print(f"  (直接回车使用之前的选择，或重新选择)")

        # 显示 LLM 置信度
        conf_bar = _confidence_bar(q.llm_confidence)
        print(f"\n{q.question}")
        print(f"  [LLM预判: {q.llm_pick}) {_opt_label(q, q.llm_pick)} | 置信度 {conf_bar}]")

        # 显示选项
        for opt in q.options:
            marker = " <- LLM" if opt.key == q.llm_pick else ""
            print(f"  {opt.key}) {opt.label}{marker}")

        if q.free_text:
            print(f"  Z) 其他（自定义输入）")

        # 读取输入
        valid_keys_str = _valid_keys(q)
        cmd_hint = f"{back_cmd}=回退 {repeat_cmd}=重看 {quit_cmd}=退出"
        prompt_text = f"\n请选择 [{valid_keys_str}] ({cmd_hint}): "
        if answered:
            prompt_text = f"\n请选择 (回车保持[{q.user_answer}]) [{valid_keys_str}] ({cmd_hint}): "

        try:
            user_input = input(prompt_text).strip().upper()
        except (EOFError, KeyboardInterrupt):
            print("\n  [注意] 终端不支持交互输入，自动使用 LLM 预判作为答案。")
            print("  可用 --non-interactive 或 --skip-llm 跳过交互。")
            for remaining in questions[current:]:
                if not remaining.user_answer:
                    remaining.user_answer = remaining.llm_pick
                    remaining.user_label = _opt_label(remaining, remaining.llm_pick)
            break

        # 退出
        if user_input == quit_cmd:
            print("  退出确认流程。将使用 LLM 预判作为答案。")
            for remaining in questions[current:]:
                if not remaining.user_answer:
                    remaining.user_answer = remaining.llm_pick
                    remaining.user_label = _opt_label(remaining, remaining.llm_pick)
            break

        # 回退
        if user_input == back_cmd:
            if current > 0:
                current -= 1
                continue
            else:
                print("  已经是第一题了。")
                continue

        # 重看
        if user_input == repeat_cmd:
            continue

        # 已答 + 回车 = 保持
        if user_input == "" and answered:
            current += 1
            continue

        # 自定义输入
        valid_keys_set = _valid_key_set(q)
        if user_input == "Z" and q.free_text:
            try:
                custom = input("  请输入自定义描述: ").strip()
            except (EOFError, KeyboardInterrupt):
                custom = ""
                q.user_answer = q.llm_pick
                q.user_label = _opt_label(q, q.llm_pick)
            q.user_answer = "Z"
            q.user_label = custom or "自定义"
            current += 1
        elif user_input in valid_keys_set:
            q.user_answer = user_input
            q.user_label = _opt_label(q, user_input)
            current += 1
        else:
            print(f"  无效输入。请输入选项 [{valid_keys_str}] 或命令 {back_cmd}/{repeat_cmd}/{quit_cmd}")
            continue

    print("\n" + "=" * 60)
    print("所有问题已回答完毕！")
    print("=" * 60)
    return questions


# ---------------------------------------------------------------------------
# Phase 3: LLM 综合合成
# ---------------------------------------------------------------------------

SYNTHESIS_SYSTEM_PROMPT = """你是一位资深财务数据分析师。以下是某公司的业务数据统计信息
以及用户对关键问题的确认回答。请综合所有信息，生成标准化的项目配置文件。

输出必须严格按照 JSON 格式，包含以下字段:
1. column_mappings: 列名映射（源列名→标准列名）
   **标准列名只能使用下面列出的名称，不允许自己发明:**
   - date: 日期列
   - amount: 金额/收入/成本列
   - category: 费用类别/科目列
   - customer: 客户名称/ID列
   - product: 产品名称列
   - headcount: 人数列
   每个数据文件只需映射该文件实际包含的列，不要添加不存在的列。

2. business_model: 商业模式（type, revenue_model, scalability, description）
3. financial_params: 财务参数建议（gross_margin, expense_ratios, tax_rate）
4. data_notes: 数据注意事项列表"""


SYNTHESIS_USER_TEMPLATE = """公司名称: {company_name}
行业: {industry}

=== 数据元信息 ===
{metadata}

=== 数据统计 ===
{stats}

=== 用户确认 ===
{qa_summary}

请综合以上信息，输出标准化的 JSON 配置文件。"""


def synthesize_config(
    metadata: Dict[str, Any],
    stats: Dict[str, Any],
    questions: List[Question],
    company_name: str,
    industry: str,
) -> Dict[str, Any]:
    """Phase 3: 综合数据 + 用户回答，生成最终配置。"""
    # 生成 Q&A 摘要
    qa_lines = []
    for q in questions:
        if q.user_answer:
            qa_lines.append(f"  Q: {q.question}")
            qa_lines.append(f"  A: {q.user_answer}) {q.user_label}")
            qa_lines.append("")
    qa_summary = "\n".join(qa_lines) if qa_lines else "  (无交互确认，使用 LLM 默认判断)"

    user_prompt = SYNTHESIS_USER_TEMPLATE.format(
        company_name=company_name or "(未指定)",
        industry=industry or "(未指定)",
        metadata=_format_metadata(metadata),
        stats=_format_stats(stats),
        qa_summary=qa_summary,
    )

    result = call_llm_parse_json(SYNTHESIS_SYSTEM_PROMPT, user_prompt)

    # 确保关键字段存在
    result.setdefault("column_mappings", {})
    result.setdefault("business_model", {})
    result.setdefault("financial_params", {})
    result.setdefault("data_notes", [])

    return result


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------

def _format_metadata(metadata: Dict[str, Any]) -> str:
    """格式化为可读文本。"""
    lines = []
    for dtype, info in metadata.items():
        if "error" in info:
            lines.append(f"  [{dtype}] {info.get('file')} — 读取失败: {info['error']}")
            continue
        lines.append(f"  [{dtype}] 文件: {info.get('file', '?')}")
        lines.append(f"         行数: {info.get('rows', '?')}")
        lines.append(f"         列名: {info.get('columns', [])}")
        for i, row in enumerate(info.get("sample", [])):
            lines.append(f"         样例{i+1}: {row}")
    return "\n".join(lines)


def _format_stats(stats: Dict[str, Any]) -> str:
    if not stats:
        return "  (无统计信息)"
    return "\n".join(f"  {k}: {v}" for k, v in stats.items())


def _opt_label(q: Question, key: str) -> str:
    """获取选项的显示文本。"""
    for opt in q.options:
        if opt.key == key:
            return opt.label
    return ""


def _valid_keys(q: Question) -> str:
    """返回有效输入提示。"""
    keys = [o.key for o in q.options]
    if q.free_text:
        keys.append("Z")
    return "/".join(keys)


def _valid_key_set(q: Question) -> set:
    keys = {o.key for o in q.options}
    if q.free_text:
        keys.add("Z")
    return keys


def _confidence_bar(confidence: float) -> str:
    """置信度可视化。"""
    bar_len = 10
    filled = round(confidence * bar_len)
    filled = max(0, min(filled, bar_len))
    bar = "#" * filled + "-" * (bar_len - filled)
    return f"[{bar}] {confidence:.0%}"


def load_questions_from_dict(data: List[Dict[str, Any]]) -> List[Question]:
    """从字典列表恢复 Question 对象（用于恢复会话）。"""
    questions = []
    for qd in data:
        opts = [Option(key=o["key"], label=o["label"]) for o in qd.get("options", [])]
        q = Question(
            id=qd.get("id", 0),
            category=qd.get("category", ""),
            question=qd.get("question", ""),
            options=opts,
            llm_pick=qd.get("llm_pick", ""),
            llm_confidence=qd.get("llm_confidence", 0.0),
            free_text=qd.get("free_text", False),
            user_answer=qd.get("user_answer", ""),
            user_label=qd.get("user_label", ""),
        )
        questions.append(q)
    return questions
