"""项目配置管理 — 保存/加载公司级配置。

每个公司一个 ``ProjectConfig``，序列化为 JSON 文件，包含：
  - column_mappings  列名映射（源列名 → 标准列名）
  - business_model   LLM 推断的商业模式描述
  - financial_params 财务参数建议
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

import pandas as pd

from .config import Config, OUTPUT_DIR

CONFIG_DIR = os.path.join(OUTPUT_DIR, "projects")


@dataclass
class ProjectConfig:
    """公司级项目配置。"""

    company_name: str = ""
    industry: str = "default"
    version: str = "1.0"

    # 列映射: {数据类型: {标准列名: 源文件列名}}
    #   例: {"sales": {"date": "交易日期", "amount": "金额", "customer": "客户名称"}}
    column_mappings: Dict[str, Dict[str, str]] = field(default_factory=dict)

    # LLM 推断的商业模式
    business_model: Dict[str, Any] = field(default_factory=dict)

    # 财务参数
    financial_params: Dict[str, Any] = field(default_factory=dict)

    # 敏感性分析变量列表
    sensitivity_vars: List[str] = field(default_factory=list)

    # 核心假设（自底向上预测的驱动因素）
    assumptions: List[Dict[str, Any]] = field(default_factory=list)

    # 数据注意事项（LLM 或用户填写）
    data_notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ProjectConfig":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})

    def save(self, path: Optional[str] = None) -> str:
        """保存到 JSON 文件。"""
        if path is None:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            path = os.path.join(CONFIG_DIR, f"{self.company_name}_config.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        return path

    @classmethod
    def load(cls, company_name: str, config_dir: Optional[str] = None) -> Optional["ProjectConfig"]:
        """按公司名加载配置。"""
        config_dir = config_dir or CONFIG_DIR
        path = os.path.join(config_dir, f"{company_name}_config.json")
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    @classmethod
    def create_template(cls, company_name: str, industry: str = "default") -> "ProjectConfig":
        """创建空白配置模板（供手动填写）。"""
        return cls(
            company_name=company_name,
            industry=industry,
            column_mappings={
                "sales": {"date": "", "amount": ""},
                "cost": {"date": "", "amount": ""},
                "expense": {"date": "", "category": "", "amount": ""},
                "headcount": {"date": "", "headcount": ""},
                "budget": {"date": "", "category": "", "amount": ""},
                "customer": {"date": "", "customer": "", "amount": ""},
                "product": {"date": "", "product": "", "amount": ""},
            },
            business_model={
                "type": "",
                "revenue_model": "",
                "scalability": "",
                "description": "",
            },
            assumptions=[],
            financial_params={
                "gross_margin": None,
                "expense_ratios": {
                    "sales_marketing": None,
                    "rd": None,
                    "general_admin": None,
                },
                "tax_rate": 0.25,
            },
            data_notes=[],
        )

    def apply_to_config(self, base_config: Config) -> Config:
        """将项目配置的参数合并到 Config 对象。"""
        if self.industry:
            base_config.industry = self.industry
        if self.financial_params:
            fp = self.financial_params
            if fp.get("sensitivity_vars"):
                base_config.sensitivity_vars = fp["sensitivity_vars"]
        return base_config


# ---- 便捷函数 ----

def find_config(company_name: str) -> Optional[ProjectConfig]:
    """查找项目配置（按公司名）。"""
    return ProjectConfig.load(company_name)


def apply_column_mappings_to_bundle(bundle, mappings: Dict[str, Dict[str, str]]) -> None:
    """将列映射应用到 RawDataBundle。

    映射格式: {数据类型: {标准列名: 源列名}}
    例如 mappings["sales"] = {"date": "交易日期", "amount": "金额"}
    表示把 sales 表中的 "交易日期" 列重命名为 "date"，"金额" 列重命名为 "amount"。

    重命名后自动将 "date" 列转为 datetime。
    """
    if not mappings:
        return

    from .loaders.rawdata_loader import VALID_TYPES

    for dtype in VALID_TYPES:
        mapping = mappings.get(dtype)
        if not mapping:
            continue
        df = getattr(bundle, dtype, None)
        if df is None or df.empty:
            continue

        # 反向映射: {源列名: 标准列名}
        rename = {v: k for k, v in mapping.items() if v and v in df.columns}
        if rename:
            df.rename(columns=rename, inplace=True)
            # 重命名后自动转日期
            if "date" in df.columns and not pd.api.types.is_datetime64_any_dtype(df["date"]):
                df["date"] = pd.to_datetime(df["date"], errors="coerce")
            setattr(bundle, dtype, df)
