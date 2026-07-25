"""配置模块 — 全局常量与默认参数。"""

from dataclasses import dataclass, field
from typing import Dict, List
import os

# ---------------------------------------------------------------------------
# 路径常量
# ---------------------------------------------------------------------------
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(PROJECT_ROOT, "data")
OUTPUT_DIR = os.path.join(PROJECT_ROOT, "output")
EXAMPLES_DIR = os.path.join(PROJECT_ROOT, "examples")

# ---------------------------------------------------------------------------
# 默认行业毛利率基准（百分比）
# ---------------------------------------------------------------------------
INDUSTRY_GROSS_MARGIN = {
    "software": 80,
    "saas": 75,
    "ecommerce": 35,
    "manufacturing": 30,
    "retail": 28,
    "service": 55,
    "logistics": 20,
    "default": 40,
}

# ---------------------------------------------------------------------------
# 默认费用率基准（占收入百分比）
# ---------------------------------------------------------------------------
DEFAULT_EXPENSE_RATIOS = {
    "sales_marketing": 0.18,
    "rd": 0.12,
    "general_admin": 0.08,
}

# 分行业费用率（覆盖默认值）
INDUSTRY_EXPENSE_RATIOS = {
    "manufacturing": {
        "sales_marketing": 0.05,
        "rd": 0.03,
        "general_admin": 0.05,
    },
    "retail": {
        "sales_marketing": 0.08,
        "rd": 0.02,
        "general_admin": 0.04,
    },
    "logistics": {
        "sales_marketing": 0.04,
        "rd": 0.02,
        "general_admin": 0.06,
    },
    "service": {
        "sales_marketing": 0.10,
        "rd": 0.05,
        "general_admin": 0.08,
    },
    "ecommerce": {
        "sales_marketing": 0.15,
        "rd": 0.05,
        "general_admin": 0.05,
    },
    "software": {
        "sales_marketing": 0.20,
        "rd": 0.15,
        "general_admin": 0.08,
    },
    "saas": {
        "sales_marketing": 0.18,
        "rd": 0.12,
        "general_admin": 0.08,
    },
}

# ---------------------------------------------------------------------------
# 敏感性分析默认变量与波动范围
# ---------------------------------------------------------------------------
DEFAULT_SENSITIVITY_VARS = ["revenue_growth", "gross_margin", "operating_expense_ratio"]
DEFAULT_SENSITIVITY_RANGE = [-0.10, -0.05, 0.0, 0.05, 0.10]

@dataclass
class Config:
    """运行配置。"""
    company_name: str = "Sample Co."
    industry: str = "default"
    currency: str = "CNY"
    output_dir: str = OUTPUT_DIR
    # 敏感性
    sensitivity_vars: List[str] = field(default_factory=lambda: list(DEFAULT_SENSITIVITY_VARS))
    sensitivity_range: List[float] = field(default_factory=lambda: list(DEFAULT_SENSITIVITY_RANGE))
    # 预算回测
    rolling_window_months: int = 3

    @property
    def industry_gross_margin(self) -> float:
        return INDUSTRY_GROSS_MARGIN.get(self.industry, INDUSTRY_GROSS_MARGIN["default"])

    @property
    def expense_ratios(self) -> Dict[str, float]:
        """获取行业相关的费用率。"""
        industry_ratios = INDUSTRY_EXPENSE_RATIOS.get(self.industry, {})
        merged = dict(DEFAULT_EXPENSE_RATIOS)
        merged.update(industry_ratios)
        return merged

def ensure_dirs(*dirs: str) -> None:
    """确保目录存在。"""
    for d in dirs:
        os.makedirs(d, exist_ok=True)
