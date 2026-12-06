"""科技热点模块：四家热搜里的科技条目 + 国产厂商动态 + AI 动态。

GitHub 日 / 周 / 月涨星榜已经拆到 modules/github，但数据仍由这里的
refresh() 一次抓全，两边共用 data/tech/cache.json。
"""
from .module import MODULE

__all__ = ["MODULE"]
