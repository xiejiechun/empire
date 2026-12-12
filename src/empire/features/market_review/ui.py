"""Headless page metadata; rendered widgets belong to the Electron frontend."""
from empire.contracts.plugin import PluginManifest
from empire.contracts.ui import PageContribution
from empire.plugins.ui.plugin import UiPlugin


class ReviewUi(UiPlugin):
    manifest = PluginManifest('ui.market_review', '市场复盘页面', provides=('ui.pages.market_review',))

    def create_pages(self):
        return (PageContribution('market_review', '市场复盘', '市场复盘', 62,
            '每日复盘整体行情、指数、个股样本成交额与含暗盘资金；其余分支逐项接入',
            top_level=True, category='市场复盘', source='远航 / 同花顺 / 东方财富 / 开盘啦',
            cache_policy='lru', database_tables=('trade_calendar', 'yuanhang_limit_pool',
                'yuanhang_limit_member', 'theme_daily', 'yuanhang_index_daily_price',
                'yuanhang_daily_price', 'graymarket_day', 'graymarket_daily',
                'industry', 'industry_member', 'collection_state')),
            PageContribution('stock_screen', '条件选股', '选股', 63,
                '按公式组合筛选归档个股，保存方案并核对后续表现',
                top_level=True, category='选股', source='同花顺远航',
                cache_policy='lru', database_tables=('yuanhang_daily_price', 'stock', 'trade_calendar')),
            PageContribution('factor_management', '因子管理', '选股', 64,
                '按观察问题查找股票、只读查看算法、比较历史表现与保存研究判断',
                top_level=True, category='选股', source='同花顺远航',
                cache_policy='lru', database_tables=('yuanhang_daily_price', 'stock', 'trade_calendar')))
