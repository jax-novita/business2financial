"""数据加载模块 — 从各业务系统导出的 rawdata 文件（CSV / Excel）加载数据。

支持的 rawdata 类型：
  - sales         销售明细（订单级或月汇总）
  - cost          成本明细
  - expense       费用明细
  - headcount     人员明细
  - budget        年度预算
  - customer      客户/渠道汇总
  - product       产品/服务线汇总

加载后会做基本清洗：去空白列名、日期解析、数值列强制转换。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, Optional

import pandas as pd

VALID_TYPES = {
    "sales", "cost", "expense", "headcount",
    "budget", "customer", "product",
    "bs", "cf",
}

# 各 rawdata 类型的期望列（缺失时仅 warn，不阻断）
EXPECTED_COLUMNS = {
    "sales":     ["date", "amount"],
    "cost":      ["date", "amount"],
    "expense":   ["date", "category", "amount"],
    "headcount": ["date", "headcount"],
    "budget":    ["date", "category", "amount"],
    "customer":  ["date", "customer", "amount"],
    "product":   ["date", "product", "amount"],
}

def _read_file(path: str) -> pd.DataFrame:
    """根据扩展名自动选择读取方式。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(path)
    elif ext == ".csv":
        # 尝试常见编码
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb2312"):
            try:
                return pd.read_csv(path, encoding=enc)
            except (UnicodeDecodeError, pd.errors.ParserError):
                continue
        return pd.read_csv(path)
    else:
        raise ValueError(f"不支持的文件格式: {ext}")

def _clean(df: pd.DataFrame) -> pd.DataFrame:
    """基本清洗：去空白列名、删除全空行。"""
    df.columns = [str(c).strip() for c in df.columns]
    df = df.dropna(how="all")
    return df

def _coerce_dates(df: pd.DataFrame, col: str = "date") -> pd.DataFrame:
    """将 date 列解析为 datetime。"""
    if col in df.columns:
        df[col] = pd.to_datetime(df[col], errors="coerce")
    return df

def load_rawdata(
    file_path: str,
    data_type: str,
    date_col: str = "date",
) -> pd.DataFrame:
    """加载单份 rawdata 文件。

    Parameters
    ----------
    file_path : str
        文件路径（CSV 或 Excel）。
    data_type : str
        数据类型，见 ``VALID_TYPES``。
    date_col : str
        日期列名，默认 ``date``。
    """
    data_type = data_type.lower().strip()
    if data_type not in VALID_TYPES:
        raise ValueError(f"不支持的 data_type='{data_type}'，可选: {VALID_TYPES}")

    df = _read_file(file_path)
    df = _clean(df)
    df = _coerce_dates(df, date_col)
    return df

@dataclass
class RawDataBundle:
    """一次运行中加载的全部 rawdata 容器。"""
    sales: Optional[pd.DataFrame] = None
    cost: Optional[pd.DataFrame] = None
    expense: Optional[pd.DataFrame] = None
    headcount: Optional[pd.DataFrame] = None
    budget: Optional[pd.DataFrame] = None
    customer: Optional[pd.DataFrame] = None
    product: Optional[pd.DataFrame] = None
    bs: Optional[pd.DataFrame] = None       # 资产负债表
    cf: Optional[pd.DataFrame] = None       # 现金流量表
    source_files: Dict[str, str] = field(default_factory=dict)

    def summary(self) -> str:
        lines = []
        for name in VALID_TYPES:
            df = getattr(self, name, None)
            if df is not None:
                lines.append(f"  {name:12s}  {len(df):>6d} rows  cols={list(df.columns)}")
        return "\n".join(lines)

def load_bundle(
    file_map: Dict[str, str],
) -> RawDataBundle:
    """批量加载 rawdata。

    Parameters
    ----------
    file_map : dict
        ``{data_type: file_path}`` 映射。
    """
    bundle = RawDataBundle()
    for dtype, fpath in file_map.items():
        df = load_rawdata(fpath, dtype)
        setattr(bundle, dtype, df)
        bundle.source_files[dtype] = fpath
    return bundle
