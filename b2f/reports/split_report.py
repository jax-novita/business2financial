"""分离报表生成模块 — 每个模块输出独立 Excel 文件。"""

from __future__ import annotations

import os
from typing import Dict, Optional

from openpyxl import Workbook

from ..config import Config, ensure_dirs
from ..models.business_model import BusinessModel
from ..models.financial_model import FinancialModel
from ..models.sensitivity import SensitivityResult
from ..models.rolling_forecast import RollingForecastResult
from .excel_report import ExcelReportGenerator

class SplitReportGenerator(ExcelReportGenerator):
    """分离模式报表生成器 — 每个分析模块输出独立 Excel 文件。"""

    def generate_split(
        self,
        bm: BusinessModel,
        fm: Optional[FinancialModel] = None,
        sr: Optional[SensitivityResult] = None,
        rf: Optional[RollingForecastResult] = None,
        output_dir: Optional[str] = None,
    ) -> Dict[str, str]:
        """各模块输出独立 Excel，返回 {模块名: 文件路径}。"""
        output_dir = output_dir or self.config.output_dir
        ensure_dirs(output_dir)
        paths: Dict[str, str] = {}
        paths["business_model"] = self.generate_business_model(bm, output_dir)
        if fm:
            paths["financial_model"] = self.generate_financial_model(fm, output_dir)
        if sr:
            paths["sensitivity"] = self.generate_sensitivity(sr, output_dir, bm.company_name)
        if rf:
            paths["rolling_forecast"] = self.generate_rolling_forecast(rf, output_dir)
        return paths

    def generate_business_model(
        self, bm: BusinessModel, output_dir: Optional[str] = None
    ) -> str:
        output_dir = output_dir or self.config.output_dir
        ensure_dirs(output_dir)
        path = os.path.join(output_dir, f"{bm.company_name}_1_商业模式.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "商业模式"
        self._sheet_business_model(ws, bm)
        wb.save(path)
        return path

    def generate_financial_model(
        self, fm: FinancialModel, output_dir: Optional[str] = None
    ) -> str:
        output_dir = output_dir or self.config.output_dir
        ensure_dirs(output_dir)
        path = os.path.join(output_dir, f"{fm.company_name}_2_财务模型.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "财务模型"
        self._sheet_financial_model(ws, fm)
        wb.save(path)
        return path

    def generate_sensitivity(
        self, sr: SensitivityResult, output_dir: Optional[str] = None, company_name: str = ""
    ) -> str:
        output_dir = output_dir or self.config.output_dir
        ensure_dirs(output_dir)
        name = company_name or "公司"
        path = os.path.join(output_dir, f"{name}_3_敏感性分析.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "敏感性分析"
        self._sheet_sensitivity(ws, sr)
        wb.save(path)
        return path

    def generate_rolling_forecast(
        self, rf: RollingForecastResult, output_dir: Optional[str] = None
    ) -> str:
        output_dir = output_dir or self.config.output_dir
        ensure_dirs(output_dir)
        path = os.path.join(output_dir, f"{rf.company_name}_4_滚动回测.xlsx")
        wb = Workbook()
        ws = wb.active
        ws.title = "滚动回测"
        self._sheet_rolling_forecast(ws, rf)
        wb.save(path)
        return path
