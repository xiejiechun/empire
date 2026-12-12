from empire.contracts.plugin import PluginManifest
from empire.contracts.ui import PageContribution
from empire.plugins.ui.plugin import UiPlugin


class ObservationUi(UiPlugin):
    manifest = PluginManifest('ui.observation_calendar', '多指标观察日历页面',
                              provides=('ui.pages.observation_calendar',))

    def create_pages(self):
        return (PageContribution('observation_calendar', '多指标观察日历', '研究分析', 63,
            '按月对照指数行情、融资融券与汇率日线，保留真实日期和缺值', top_level=True,
            category='研究分析', source='同花顺 / 巨潮资讯', cache_policy='lru',
            database_tables=('trade_calendar', 'yuanhang_index', 'yuanhang_index_daily_price', 'market_margin_daily', 'yuanhang_daily_price', 'fx_daily_price')),
            PageContribution('theme_observation', '题材观察', '研究分析', 68,
                '按专题对照事件、题材分类、个股关联与收盘行情', top_level=True,
                category='研究分析', source='开盘啦 / 新浪 / 同花顺 / 参考图谱', cache_policy='lru',
                database_tables=('theme_daily', 'theme_detail', 'theme_category', 'theme_stock', 'theme_stock_reason',
                                 'stock', 'finance_news', 'yuanhang_daily_price', 'yuanhang_limit_member', 'trade_calendar')),
            PageContribution('viewpoint', '里昂马年指南对照', '研究分析', 67,
                '按里昂指南窗口对照恒生指数、A 股指数和行业表现', top_level=True,
                category='研究分析', source='中信里昂 / 同花顺 / 巨潮资讯', cache_policy='lru',
                database_tables=('trade_calendar', 'yuanhang_index_daily_price', 'world_index_daily_price', 'world_index_price_year')),
            PageContribution('cycle_comparison', '产业行情对照', '研究分析', 66,
                '创业板指三轮调整的阶段高点、反弹和政策节点', top_level=True,
                category='研究分析', source='同花顺 / 巨潮资讯 / 复盘资料', cache_policy='lru',
                database_tables=('trade_calendar', 'yuanhang_index_daily_price', 'yuanhang_index')),
            PageContribution('index_events', '指数事件图', '研究分析', 65,
                '对照指数日K、布林带和规则推算的衍生品到期日', top_level=True,
                category='研究分析', source='同花顺 / 巨潮资讯', cache_policy='lru',
                database_tables=('trade_calendar', 'yuanhang_index_daily_price', 'yuanhang_index')))
