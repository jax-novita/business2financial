"""Q&A 会话日志 — 记录每次 init 的交互全过程。

生成 ``{company}_init_log.json``，包含：
  - 数据快照（列名、行数、统计）
  - 逐题问答记录（问题、选项、LLM预判、用户选择）
  - 最终生成的配置
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..config import ensure_dirs
from .questionnaire import Question


def save_init_log(
    company_name: str,
    metadata: Dict[str, Any],
    stats: Dict[str, Any],
    questions: List[Question],
    final_config: Dict[str, Any],
    output_dir: str,
) -> str:
    """保存初始化会话日志。"""
    log_dir = os.path.join(output_dir, "projects")
    ensure_dirs(log_dir)
    path = os.path.join(log_dir, f"{company_name}_init_log.json")

    log = {
        "company": company_name,
        "timestamp": datetime.now().isoformat(),
        "data_snapshot": {
            dtype: {
                "file": info.get("file"),
                "rows": info.get("rows"),
                "columns": info.get("columns"),
            }
            for dtype, info in metadata.items()
            if "error" not in info
        },
        "data_stats": stats,
        "qa_session": [q.to_dict() for q in questions if q.user_answer],
        "final_config": final_config,
    }

    with open(path, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)

    return path
