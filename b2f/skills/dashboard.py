"""HTML Dashboard 技能 — 生成独立可打开的 HTML 仪表盘。

读取所有可用的分析结果，用 Chart.js 生成可视化页面。
不依赖任何 Python Web 框架，输出单个 .html 文件。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from ..config import Config, OUTPUT_DIR
from ..loaders.rawdata_loader import RawDataBundle
from ..models.business_model import BusinessModel
from ..models.financial_model import FinancialModel
from ..models.sensitivity import SensitivityResult
from ..models.rolling_forecast import RollingForecastResult
import pandas as pd


def generate_html(
    company_name: str,
    bm: BusinessModel,
    fm: Optional[FinancialModel] = None,
    sr: Optional[SensitivityResult] = None,
    rf: Optional[RollingForecastResult] = None,
    extra: Optional[Dict[str, Any]] = None,
    output_dir: Optional[str] = None,
) -> str:
    """生成完整 Dashboard HTML 文件。"""
    output_dir = output_dir or OUTPUT_DIR
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"{company_name}_dashboard.html")

    # ---- 收集数据 ----
    rev_data = []
    if bm.revenue_monthly:
        sorted_months = sorted(bm.revenue_monthly.keys())
        rev_data = [{"m": m, "v": bm.revenue_monthly[m]} for m in sorted_months]

    gm_data = []
    if bm.cogs_monthly and bm.revenue_monthly:
        for m in sorted(bm.revenue_monthly.keys()):
            rev = bm.revenue_monthly.get(m, 0)
            cogs = bm.cogs_monthly.get(m, 0)
            gm = round((rev - cogs) / rev * 100, 1) if rev > 0 else 0
            gm_data.append({"m": m, "v": gm})

    exp_data = []
    if bm.expense_breakdown:
        exp_data = [{"k": k, "v": round(v, 2)} for k, v in sorted(bm.expense_breakdown.items(), key=lambda x: -x[1])]

    prod_data = []
    if bm.revenue_by_product:
        prod_data = [{"k": k, "v": round(v, 2)} for k, v in sorted(bm.revenue_by_product.items(), key=lambda x: -x[1])]

    # 核心指标
    kpi = {
        "月均收入": f"{sum(bm.revenue_monthly.values())/max(len(bm.revenue_monthly),1):,.0f}" if bm.revenue_monthly else "N/A",
        "毛利率": f"{bm.gross_margin:.1%}",
        "营业利润率": f"{bm.operating_margin:.1%}",
        "月增长率": f"{bm.revenue_growth_rate:.2%}",
        "客户数": str(len(bm.revenue_by_customer)) if bm.revenue_by_customer else "N/A",
        "人数": str(bm.avg_headcount),
        "商业模式": f"{bm.business_type}/{bm.revenue_model}",
    }

    if fm:
        kpi["预测总收入"] = f"{fm.metrics.get('预测期总收入', 0):,.0f}"
        kpi["预测净利润"] = f"{fm.metrics.get('预测期净利润', 0):,.0f}"

    # 洞察
    insights = bm.insights[:8] if bm.insights else []

    # ---- 生成 HTML ----
    data_json = json.dumps({
        "rev": rev_data, "gm": gm_data, "exp": exp_data, "prod": prod_data,
        "kpi": kpi, "insights": insights,
    }, ensure_ascii=False)

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{company_name} - 财务仪表盘</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4"></script>
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
          background: #f0f2f5; color: #333; padding: 24px; }}
  .header {{ margin-bottom: 24px; }}
  .header h1 {{ font-size: 24px; color: #1a1a2e; }}
  .header .sub {{ color: #666; font-size: 14px; margin-top: 4px; }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
              gap: 12px; margin-bottom: 24px; }}
  .kpi-card {{ background: white; border-radius: 10px; padding: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  .kpi-card .label {{ font-size: 12px; color: #888; }}
  .kpi-card .value {{ font-size: 20px; font-weight: 600; color: #1a1a2e; margin-top: 4px; }}
  .chart-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 24px; }}
  .chart-card {{ background: white; border-radius: 10px; padding: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  .chart-card.full {{ grid-column: 1 / -1; }}
  .chart-card h3 {{ font-size: 14px; color: #555; margin-bottom: 12px; }}
  .chart-card canvas {{ max-height: 280px; }}
  .insights {{ background: white; border-radius: 10px; padding: 16px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
  .insights h3 {{ font-size: 14px; color: #555; margin-bottom: 12px; }}
  .insights ul {{ list-style: none; }}
  .insights li {{ padding: 6px 0; font-size: 13px; color: #444; border-bottom: 1px solid #f0f0f0; }}
  .insights li:last-child {{ border: none; }}
  .insights li.warn {{ color: #d4380d; }}
  table {{ width: 100%%; border-collapse: collapse; font-size: 13px; }}
  th, td {{ padding: 8px 12px; text-align: left; border-bottom: 1px solid #f0f0f0; }}
  th {{ color: #888; font-weight: 500; }}
  @media (max-width: 768px) {{ .chart-grid {{ grid-template-columns: 1fr; }} }}
</style>
</head>
<body>
<div class="header">
  <h1>{company_name}</h1>
  <div class="sub">财务仪表盘 · 自动生成于 {pd.Timestamp.now().strftime("%Y-%m-%d %H:%M")}</div>
</div>

<div class="kpi-grid" id="kpiGrid"></div>

<div class="chart-grid">
  <div class="chart-card full"><h3>月度收入趋势</h3><canvas id="chartRev"></canvas></div>
  <div class="chart-card"><h3>毛利率趋势</h3><canvas id="chartGM"></canvas></div>
  <div class="chart-card"><h3>收入结构</h3><canvas id="chartProd"></canvas></div>
  <div class="chart-card full"><h3>费用拆分</h3><canvas id="chartExp"></canvas></div>
</div>

<div class="insights">
  <h3>分析洞察</h3>
  <ul id="insightsList"></ul>
</div>

<script>
const DATA = {data_json};

// KPI 卡片
const kpiGrid = document.getElementById('kpiGrid');
Object.entries(DATA.kpi).forEach(([k, v]) => {{
  const card = document.createElement('div');
  card.className = 'kpi-card';
  card.innerHTML = `<div class="label">${{k}}</div><div class="value">${{v}}</div>`;
  kpiGrid.appendChild(card);
}});

// 图表通用配置
const chartOpts = {{ responsive: true, maintainAspectRatio: false,
  plugins: {{ legend: {{ position: 'bottom', labels: {{ boxWidth: 12, padding: 12 }} }} }} }};

// 收入趋势
if (DATA.rev.length) {{
  new Chart(document.getElementById('chartRev'), {{
    type: 'line',
    data: {{ labels: DATA.rev.map(d => d.m.replace('-', '/')),
            datasets: [{{ label: '收入', data: DATA.rev.map(d => d.v),
                         borderColor: '#1890ff', backgroundColor: 'rgba(24,144,255,0.1)',
                         fill: true, tension: 0.3 }}] }},
    options: {{ ...chartOpts, scales: {{ y: {{ beginAtZero: false, ticks: {{ callback: v => (v/10000).toFixed(0)+'w' }} }} }} }}
  }});
}}

// 毛利率趋势
if (DATA.gm.length) {{
  new Chart(document.getElementById('chartGM'), {{
    type: 'line',
    data: {{ labels: DATA.gm.map(d => d.m.replace('-', '/')),
            datasets: [{{ label: '毛利率', data: DATA.gm.map(d => d.v),
                         borderColor: '#52c41a', backgroundColor: 'rgba(82,196,26,0.1)',
                         fill: true, tension: 0.3 }}] }},
    options: {{ ...chartOpts, scales: {{ y: {{ beginAtZero: true, max: 100, ticks: {{ callback: v => v+'%%' }} }} }} }}
  }});
}}

// 收入结构
if (DATA.prod.length) {{
  const colors = ['#1890ff','#52c41a','#faad14','#f5222d','#722ed1','#13c2c2','#eb2f96'];
  new Chart(document.getElementById('chartProd'), {{
    type: 'pie',
    data: {{ labels: DATA.prod.map(d => d.k),
            datasets: [{{ data: DATA.prod.map(d => d.v),
                         backgroundColor: colors.slice(0, DATA.prod.length) }}] }},
    options: chartOpts
  }});
}}

// 费用拆分
if (DATA.exp.length) {{
  new Chart(document.getElementById('chartExp'), {{
    type: 'bar',
    data: {{ labels: DATA.exp.map(d => d.k),
            datasets: [{{ label: '金额', data: DATA.exp.map(d => d.v),
                         backgroundColor: '#1890ff' }}] }},
    options: {{ ...chartOpts, scales: {{ y: {{ beginAtZero: true, ticks: {{ callback: v => (v/10000).toFixed(0)+'w' }} }} }} }}
  }});
}}

// 洞察
const insightsList = document.getElementById('insightsList');
DATA.insights.forEach(t => {{
  const li = document.createElement('li');
  li.textContent = t;
  if (t.includes('注意')) li.className = 'warn';
  insightsList.appendChild(li);
}});
</script>
</body>
</html>"""

    with open(path, "w", encoding="utf-8") as f:
        f.write(html)

    return path
