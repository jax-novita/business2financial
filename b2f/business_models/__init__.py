"""Business Model Library — 商业模式模板库。

包含 25 个预定义的商业模式模板（YAML），覆盖制造、零售、SaaS、
服务、平台、金融、混合等常见业态。

核心入口: BusinessModelRegistry
用法:
    from b2f.business_models.registry import BusinessModelRegistry

    reg = BusinessModelRegistry()
    reg.load_all()  # 加载 25 个模板
    reg.search(industry="software")
    reg.get("saas_b2b_subscription")
"""

from .registry import BusinessModelRegistry

__all__ = ["BusinessModelRegistry"]
