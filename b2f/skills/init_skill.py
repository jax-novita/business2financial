"""Init Skill — 三阶段标准化配置生成。

Phase 1 — LLM 扫描数据 → 生成选择题问卷
Phase 2 — 交互式问答确认（支持回退）
Phase 3 — LLM 综合数据 + 用户回答 → 输出 ProjectConfig

用法:
    b2f init --company "XX" --sales sales.csv            # 交互模式（默认）
    b2f init --company "XX" --sales sales.csv --non-interactive  # 纯 LLM
    b2f init --company "XX" --sales sales.csv --skip-llm         # 空白模板
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..config import ensure_dirs
from ..llm import call_llm_parse_json
from ..project import ProjectConfig
from .qa_logger import save_init_log
from .questionnaire import (
    Option,
    Question,
    generate_questions,
    run_interactive_loop,
    synthesize_config,
)

# ---------------------------------------------------------------------------
# 元信息读取
# ---------------------------------------------------------------------------


def _read_metadata(file_map: Dict[str, str]) -> Dict[str, Any]:
    """读取各文件的元信息（列名、样例、行数）。"""
    metadata: Dict[str, Any] = {}
    for dtype, fpath in file_map.items():
        try:
            fname = os.path.basename(fpath)
            ext = os.path.splitext(fpath)[1].lower()
            if ext in (".xlsx", ".xls"):
                df = pd.read_excel(fpath, nrows=3)
            else:
                df = pd.read_csv(fpath, nrows=3, encoding="utf-8-sig")
            metadata[dtype] = {
                "file": fname,
                "rows": _count_rows(fpath),
                "columns": list(df.columns),
                "sample": df.head(3).to_dict(orient="records"),
            }
        except Exception as e:
            metadata[dtype] = {"file": os.path.basename(fpath), "error": str(e)}
    return metadata


def _count_rows(fpath: str) -> int:
    """快速统计行数（不含表头）。"""
    ext = os.path.splitext(fpath)[1].lower()
    if ext in (".xlsx", ".xls"):
        return len(pd.read_excel(fpath, nrows=10000))
    else:
        try:
            with open(fpath, "r", encoding="utf-8-sig") as f:
                return sum(1 for _ in f) - 1
        except Exception:
            return 0


def _compute_quick_stats(file_map: Dict[str, str]) -> Dict[str, Any]:
    """快速扫描数据获取基本统计（用于商业模式推断）。"""
    stats: Dict[str, Any] = {}
    try:
        if "sales" in file_map:
            df = pd.read_csv(file_map["sales"], encoding="utf-8-sig", nrows=10000)
            for col in df.columns:
                col_lower = col.lower()
                # 找金额列
                if any(kw in col_lower for kw in ["amount", "金额", "收入", "rev", "销售额", "销售收入"]):
                    stats["sales_total"] = round(df[col].sum(), 2)
                    stats["sales_count"] = len(df)
                    break
        if "customer" in file_map:
            df = pd.read_csv(file_map["customer"], encoding="utf-8-sig", nrows=10000)
            for col in df.columns:
                if any(kw in col.lower() for kw in ["customer", "客户", "顾客"]):
                    stats["unique_customers"] = df[col].nunique()
                    break
        if "product" in file_map:
            df = pd.read_csv(file_map["product"], encoding="utf-8-sig", nrows=10000)
            for col in df.columns:
                if any(kw in col.lower() for kw in ["product", "产品", "项目"]):
                    stats["unique_products"] = df[col].nunique()
                    break
        if "cost" in file_map:
            df = pd.read_csv(file_map["cost"], encoding="utf-8-sig", nrows=10000)
            for col in df.columns:
                if any(kw in col.lower() for kw in ["amount", "金额", "成本"]):
                    stats["cost_total"] = round(df[col].sum(), 2)
                    break
    except Exception:
        pass
    return stats


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_init(
    file_map: Dict[str, str],
    company_name: str,
    industry: str = "default",
    output_dir: Optional[str] = None,
    skip_llm: bool = False,
    non_interactive: bool = False,
) -> ProjectConfig:
    """三阶段初始化流程。

    Parameters
    ----------
    file_map : dict
        {数据类型: 文件路径} 映射。
    company_name : str
        公司名称。
    industry : str
        行业类型。
    output_dir : str, optional
        配置文件输出目录。
    skip_llm : bool
        跳过 LLM，只生成空白配置模板。
    non_interactive : bool
        非交互模式：LLM 直接生成配置，不经过人工确认。

    Returns
    -------
    ProjectConfig
        生成的配置。
    """
    from ..config import OUTPUT_DIR as _DEF_OUT
    output_dir = output_dir or _DEF_OUT

    print(f"\n{'='*60}")
    print(f"B2F Init — {company_name}")
    print(f"{'='*60}")

    # ---- 1. 读取元信息 ----
    print("\n[1/4] 读取文件元信息...")
    metadata = _read_metadata(file_map)
    for dtype, info in metadata.items():
        if "error" in info:
            print(f"  [注意] {dtype}: 读取失败 - {info['error']}")
        else:
            cols = ", ".join(info.get("columns", []))
            print(f"  {dtype:12s} {info.get('rows', '?'):>6d} 行  列: {cols}")

    # ---- 统计 ----
    print("\n[2/4] 扫描数据基础统计...")
    stats = _compute_quick_stats(file_map)
    for k, v in stats.items():
        print(f"  {k}: {v}")

    # ---- skip-llm 模式 ----
    if skip_llm:
        print("\n[跳过 LLM] 生成空白配置模板...")
        config = ProjectConfig.create_template(company_name, industry)
        project_dir = os.path.join(output_dir, "projects")
        ensure_dirs(project_dir)
        path = config.save(os.path.join(project_dir, f"{company_name}_config.json"))
        print(f"\n  已保存: {path}")
        print(f"  请编辑该文件填写列映射和参数后，运行 'b2f run --company \"{company_name}\"'")
        return config

    # ---- Phase 1: LLM 生成问卷 ----
    print("\n[3/4] 调用大模型分析数据...")

    if non_interactive:
        # 非交互模式：直接生成完整配置
        print("  [非交互模式] LLM 直接生成配置...")
        # 先给 LLM 一个综合 prompt 一次性出配置
        from .questionnaire import SYNTHESIS_USER_TEMPLATE, SYNTHESIS_SYSTEM_PROMPT
        user_prompt = SYNTHESIS_USER_TEMPLATE.format(
            company_name=company_name or "(未指定)",
            industry=industry or "(未指定)",
            metadata=_format_metadata(metadata),
            stats=_format_stats(stats),
            qa_summary="  (非交互模式，无人工确认)",
        )
        try:
            llm_result = call_llm_parse_json(SYNTHESIS_SYSTEM_PROMPT, user_prompt)
        except Exception as e:
            print(f"  [注意] LLM 调用失败: {e}")
            print("  降级为空白模板。")
            llm_result = {"column_mappings": {}, "business_model": {}, "financial_params": {}, "data_notes": []}
    else:
        # 交互模式：生成问卷 → 人工确认 → 合成
        try:
            questions = generate_questions(metadata, stats, company_name, industry)

            # 显示生成的问卷概览
            if questions:
                print(f"\n  LLM 生成了 {len(questions)} 个需要确认的问题：")
                for q in questions:
                    conf_pct = f"{q.llm_confidence:.0%}"
                    print(f"    {q.id}. [{conf_pct}] {q.question[:60]}...")
            else:
                print("  LLM 认为所有维度都很确定，无需确认。")

            # Phase 2: 交互问答
            questions = run_interactive_loop(questions)

            # Phase 3: 综合合成
            print("\n  [综合] 基于数据 + 您的回答生成最终配置...")
            llm_result = synthesize_config(
                metadata, stats, questions, company_name, industry
            )
        except Exception as e:
            print(f"\n  [注意] LLM 分析失败: {e}")
            print("  降级为生成空白配置模板。")
            questions = []
            llm_result = {"column_mappings": {}, "business_model": {}, "financial_params": {}, "data_notes": []}

    # ---- 核心假设生成（基于业务类型，仅交互模式） ----
    assumptions_data: List[Dict[str, Any]] = []
    if not skip_llm and not non_interactive:
        bm_type = llm_result.get("business_model", {}).get("type", "")
        try:
            from ..models.assumptions import (
                assumptions_for_b2b_project, assumptions_for_b2b_saas, assumptions_for_b2c
            )
            as_set = None
            bm_type_lower = bm_type.lower() + " " + str(llm_result.get("business_model", {}).get("revenue_model", "")).lower()
            if "project" in bm_type_lower or "one_time" in bm_type_lower:
                as_set = assumptions_for_b2b_project()
            elif "saas" in bm_type_lower or "subscription" in bm_type_lower:
                as_set = assumptions_for_b2b_saas()
            else:
                as_set = assumptions_for_b2b_saas()

            if as_set:
                as_questions = []
                for i, a in enumerate(as_set.assumptions):
                    as_questions.append(Question(
                        id=i + 1,
                        category="assumption",
                        question=f"核心假设: {a.display_name}（当前建议: {a.value} {a.unit}，{a.description}）",
                        options=[
                            Option("Y", f"保持 {a.value} {a.unit}"),
                            Option("N", "需要调整"),
                        ],
                        llm_pick="Y",
                        llm_confidence=a.confidence,
                        free_text=True,
                    ))

                print(f"\n=== 核心假设确认（{as_set.description}）===")
                answered = run_interactive_loop(as_questions)

                for q, a in zip(as_set.assumptions, answered):
                    if q.user_answer == "N":
                        try:
                            new_val = input(f"  请输入 {a.display_name} 新值 ({a.unit}): ").strip()
                        except (EOFError, KeyboardInterrupt):
                            new_val = ""
                            if new_val:
                                a.value = float(new_val)
                                a.source = "user"
                        except (ValueError, TypeError):
                            pass

                assumptions_data = as_set.to_dict()
                print(f"  [OK] 已记录 {len(assumptions_data)} 项核心假设")
        except Exception as e:
            print(f"  [注意] 核心假设生成失败: {e}")

    # ---- 构建 ProjectConfig ----
    config = ProjectConfig(
        company_name=company_name,
        industry=industry,
    )
    # 清洗列映射：LLM 可能输出不同格式，统一为 {类型: {标准: 源}}
    raw_mappings = llm_result.get("column_mappings", {})
    config.column_mappings = _normalize_column_mappings(raw_mappings, metadata)
    config.business_model = llm_result.get("business_model", {})
    config.financial_params = llm_result.get("financial_params", {})
    config.assumptions = assumptions_data
    config.data_notes = llm_result.get("data_notes", [])

    # ---- 校验列映射 ----
    _validate_mappings(config.column_mappings, metadata, file_map)

    # ---- 保存配置 + 日志 ----
    project_dir = os.path.join(output_dir, "projects")
    ensure_dirs(project_dir)
    config_path = config.save(os.path.join(project_dir, f"{company_name}_config.json"))

    # 保存 Q&A 日志
    log_path = save_init_log(
        company_name, metadata, stats,
        questions if not non_interactive else [],
        config.to_dict(),
        output_dir,
    )

    # ---- 输出结果 ----
    print(f"\n[4/4] 已保存:")
    print(f"  - 配置文件: {config_path}")
    print(f"  - Q&A 日志: {log_path}")
    print()

    bm = config.business_model
    if bm:
        print(f"  业务类型: {bm.get('type', '?')}")
        print(f"  收入模式: {bm.get('revenue_model', '?')}")
        print(f"  可扩展性: {bm.get('scalability', '?')}")
        desc = bm.get('description', '')
        if desc:
            print(f"  描述: {desc}")

    print(f"\n{'='*60}")
    print(f"Init 完成！下次运行:")
    print(f"  b2f run --company \"{company_name}\" --sales ...")
    print(f"如需调整参数，可直接编辑:")
    print(f"  {config_path}")
    print(f"{'='*60}")

    return config


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------

def _format_metadata(metadata: Dict[str, Any]) -> str:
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


def _infer_missing_columns(
    normalized: Dict[str, Dict[str, str]],
    metadata: Dict[str, Any],
) -> None:
    """推断缺失的关键列（如 date/amount）。

    如果某个类型的映射缺少 date 或 amount，尝试从源列中自动匹配。
    """
    date_patterns = ["日期", "date", "period", "期间", "月份", "month"]
    amount_patterns = ["金额", "amount", "收入", "revenue", "sales", "销售额"]

    for dtype, info in metadata.items():
        if "error" in info:
            continue
        mapping = normalized.get(dtype, {})
        src_cols = info.get("columns", [])

        # 缺少 date → 从源列中找
        if "date" not in mapping:
            for col in src_cols:
                if any(p in col.lower() for p in date_patterns):
                    mapping["date"] = col
                    break

        # 缺少 amount → 从源列中找
        if "amount" not in mapping:
            for col in src_cols:
                if any(p in col.lower() for p in amount_patterns):
                    # 优先选第一个不重复的
                    if col != mapping.get("date"):
                        mapping["amount"] = col
                        break

        # 缺少 customer → 从源列中找
        if "customer" not in mapping and dtype in ("sales", "customer"):
            for col in src_cols:
                if "客户" in col or "customer" in col.lower():
                    mapping["customer"] = col
                    break

        # 缺少 product → 从源列中找
        if "product" not in mapping and dtype in ("sales", "product"):
            for col in src_cols:
                if "产品" in col or "product" in col.lower() or "项目" in col or "产品线" in col:
                    mapping["product"] = col
                    break

        # 缺少 category → 从源列中找
        if "category" not in mapping and dtype in ("expense", "budget"):
            for col in src_cols:
                if "类别" in col or "项目" in col or "科目" in col or "category" in col.lower():
                    mapping["category"] = col
                    break

        # 缺少 headcount → 从源列中找
        if "headcount" not in mapping and dtype == "headcount":
            for col in src_cols:
                if "人数" in col or "headcount" in col.lower() or "人员" in col or "员工" in col:
                    mapping["headcount"] = col
                    break

        if mapping:
            normalized[dtype] = mapping


def _validate_mappings(
    mappings: Dict[str, Dict[str, str]],
    metadata: Dict[str, Any],
    file_map: Dict[str, str],
) -> None:
    """校验列映射：尝试加载数据、应用映射、检查关键列。"""
    has_issues = False

    for dtype, mapping in mappings.items():
        if not mapping:
            continue
        fpath = file_map.get(dtype)
        if not fpath or not os.path.exists(fpath):
            continue

        try:
            import pandas as pd
            # 读一行数据测试
            ext = os.path.splitext(fpath)[1].lower()
            if ext in (".xlsx", ".xls"):
                df = pd.read_excel(fpath, nrows=1)
            else:
                df = pd.read_csv(fpath, nrows=1, encoding="utf-8-sig")

            # 重命名
            rename = {v: k for k, v in mapping.items() if v and v in df.columns}
            if rename:
                df.rename(columns=rename, inplace=True)

            # 检查必需列
            if "date" in mapping and "date" in df.columns:
                try:
                    pd.to_datetime(df["date"])
                except Exception:
                    print(f"  [注意] [{dtype}] date 列无法解析为日期: {df['date'].values}")
                    has_issues = True
            elif "date" not in mapping:
                print(f"  [注意] [{dtype}] 缺少 date 列映射")
                has_issues = True

            if "amount" not in mapping and dtype != "headcount":
                print(f"  [注意] [{dtype}] 缺少 amount 列映射")
                has_issues = True

        except Exception as e:
            print(f"  [注意] [{dtype}] 校验失败: {e}")
            has_issues = True

    if not has_issues:
        print("  [OK] 列映射校验通过")


def _normalize_column_mappings(
    raw: Any,
    metadata: Dict[str, Any],
) -> Dict[str, Dict[str, str]]:
    """将 LLM 输出的列映射统一为标准格式。

    LLM 可能输出三种格式:
      A) 按文件分组: {"sales": {"交易日期": "date", ...}}
      B) 扁平字典:    {"交易日期": "date", "金额": "amount", ...}

    统一输出: {"sales": {"date": "交易日期", "amount": "金额"}}

    同时将 LLM 自创的标准列名（如 transaction_date）映射到
    pipeline 期望的标准列名（如 date）。
    """
    # LLM 常用列名 → 标准列名映射表
    LLM_TO_STANDARD = {
        # date 列的各种命名
        "transaction_date": "date", "trading_date": "date", "posting_date": "date",
        "date": "date", "会计期间": "date", "period": "date", "month": "date",
        "预算期间": "date", "统计月份": "date", "fiscal_period": "date",
        "voucher_date": "date", "accounting_period": "date", "凭证日期": "date",
        "交易日期": "date", "有效日期": "date",
        # customer 列
        "customer_name": "customer", "customer": "customer",
        "客户": "customer", "客户名称": "customer",
        # product 列
        "product_name": "product", "product": "product",
        "产品": "product", "产品名称": "product",
        # amount 列
        "amount": "amount", "revenue": "amount", "sales_amount": "amount",
        "含税金额": "amount", "销售额": "amount", "销售收入": "amount",
        "金额": "amount", "成本金额": "amount",
        "cost_amount": "amount", "budget_amount": "amount",
        "预算金额": "amount", "收入": "amount", "sales": "amount",
        "tax_inclusive_amount": "amount", "total_amount": "amount",
        "amount_with_tax": "amount", "sales_revenue": "amount",
        "净销售额": "amount", "net_sales": "amount",
        # category 列
        "category": "category", "account_item": "category", "expense_item": "category",
        "费用项目": "category", "预算科目": "category", "成本类型": "category",
        "cost_category": "category", "budget_item": "category", "account": "category",
        # headcount 列
        "headcount": "headcount", "在职人数": "headcount", "人数": "headcount",
        "employee_count": "headcount", "fte": "headcount",
        # budget 特有列
        "budget_period": "date", "budget_item": "category", "budget_amount": "amount",
    }

    normalized: Dict[str, Dict[str, str]] = {}

    if not isinstance(raw, dict):
        return normalized

    # 判断是分组还是扁平
    is_grouped = any(isinstance(v, dict) for v in raw.values())

    def _to_std(name: str) -> str:
        return LLM_TO_STANDARD.get(name, name)

    if is_grouped:
        # 格式 A: 已分组，但需要反转方向 + 标准化
        for dtype, mapping in raw.items():
            if isinstance(mapping, dict):
                for src, std in mapping.items():
                    if not isinstance(src, str) or not isinstance(std, str):
                        continue
                    correct_std = _to_std(std)
                    if dtype not in normalized:
                        normalized[dtype] = {}
                    normalized[dtype][correct_std] = src
    else:
        # 格式 B: 扁平字典 {源: 标准}
        source_to_dtype: Dict[str, str] = {}
        for dtype, info in metadata.items():
            if "error" not in info:
                for col in info.get("columns", []):
                    source_to_dtype[col] = dtype

        for src, std in raw.items():
            if not isinstance(src, str) or not isinstance(std, str):
                continue
            dtype = source_to_dtype.get(src, "sales")
            correct_std = _to_std(std)
            if dtype not in normalized:
                normalized[dtype] = {}
            normalized[dtype][correct_std] = src

    # 统一将 LLM 可能输出的各种列名翻译为标准列名
    for dtype in list(normalized.keys()):
        mapping = normalized[dtype]
        translated = {}
        for std, src in mapping.items():
            correct_std = _to_std(std)
            translated[correct_std] = src
        normalized[dtype] = translated

    # 只保留标准列名，拒绝 LLM 自创且无法翻译的列名
    VALID_STANDARD_COLUMNS = {"date", "amount", "category", "customer", "product", "headcount"}
    for dtype in list(normalized.keys()):
        mapping = normalized[dtype]
        filtered = {k: v for k, v in mapping.items() if k in VALID_STANDARD_COLUMNS}
        if filtered:
            normalized[dtype] = filtered
        else:
            del normalized[dtype]

    # 补全缺失的关键列
    _infer_missing_columns(normalized, metadata)

    return normalized
