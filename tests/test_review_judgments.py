"""Evidence-backed closing rules: zero, uncertainty, scope and exact majority."""
from copy import deepcopy
from decimal import Decimal

import pytest

from empire.features.market_review.judgments import build_judgments


def facts():
    return dict(status='closed', fund_count=100, advance=20, decline=70, flat=10,
        limit_up=36, limit_down=77, main_flow_yuan=Decimal('-43050384140'),
        ladder=dict(height=3, chain=6, unverified=[], groups=[dict(height=3, stocks=[{}]), dict(height=2, stocks=[{}]*5)]),
        promotion=dict(previous_height=4, first=dict(total=22, promoted=5),
            second=dict(total=8, promoted=1), broken=[{}]*10),
        capital=dict(sectors=dict(inflow=[dict(name='行业A', amount_yuan=Decimal('6289279463'), covered_count=186, member_count=190)], outflow=[])))


def test_verified_downward_structure_relay_and_partial_industry_with_no_mutation():
    data = facts()
    before = deepcopy(data)
    value = build_judgments(data)
    assert data == before and build_judgments(data) == value
    assert value['version'] == '收盘规则 v1'
    structure, relay, capital = value['items']
    assert structure['title'] == '资金榜样本：下跌多于上涨'
    assert '样本100只' in structure['evidence'][0] and '70.00%' in structure['evidence'][0]
    assert relay['title'] == '连板高度回落，昨日连板多数未续板'
    assert '3板' in relay['evidence'][0] and '5/22（22.73%）' in relay['evidence'][1]
    assert '11只' in relay['evidence'][2] and '90.91%' in relay['evidence'][2]
    assert capital['title'] == '含暗盘主力资金净流出'
    assert '-430.50亿' in capital['evidence'][0]
    assert '186/190只（部分覆盖）' in capital['evidence'][1]
    assert '当前成分股回看' in capital['evidence'][1]
    assert '不等于确认题材主线' in value['limits'][1]


@pytest.mark.parametrize('status', ['pending', 'rest', 'future', 'unknown'])
def test_unclosed_day_never_generates_conclusions_even_with_stale_facts(status):
    data = facts()
    data['status'] = status
    result = build_judgments(data)
    assert result['items'] == [] and result['issue']


@pytest.mark.parametrize('up,down,title', [(70, 20, '上涨多于下跌'), (45, 45, '涨跌家数持平')])
def test_market_direction_only_compares_same_verified_sample(up, down, title):
    data = facts()
    data.update(advance=up, decline=down)
    assert title in build_judgments(data)['items'][0]['title']
    data['fund_count'] = 99
    item = build_judgments(data)['items'][0]
    assert '广度待核实' in item['title'] and '完整资金榜样本涨跌家数' in item['missing']


def test_real_zero_empty_cohorts_and_missing_dependencies_are_distinct():
    data = facts()
    data.update(advance=0, decline=0, flat=100, limit_up=0, limit_down=0, main_flow_yuan=0)
    data['ladder'].update(height=0, chain=0, groups=[])
    data['promotion'] = dict(previous_height=0, first=dict(total=0, promoted=0), second=dict(total=0, promoted=0), broken=[])
    value = build_judgments(data)
    assert '持平' in value['items'][0]['title']
    assert '当日无涨停证券' in value['items'][1]['title']
    assert '无适用样本' in value['items'][1]['evidence'][1]
    assert '比例不适用' in value['items'][1]['evidence'][2]
    assert '净流量为零' in value['items'][2]['title']
    data.update(main_flow_yuan=None, advance=None)
    data['ladder'] = dict(height=None, groups=None)
    data['promotion'] = dict(first=None, second=None, previous_height=None)
    value = build_judgments(data)
    assert '多数未续板' not in value['items'][1]['title']
    assert value['items'][1]['missing'] and value['items'][2]['missing']
    assert '数据待核实' == value['items'][2]['title']
    assert '行业A' in value['items'][2]['evidence'][0]


@pytest.mark.parametrize('broken,continued,majority', [(1, 1, False), (2, 1, True), (0, 2, False)])
def test_majority_is_strictly_more_than_half(broken, continued, majority):
    data = facts()
    data['promotion']['broken'] = [{}]*broken
    data['ladder']['groups'] = [dict(height=3, stocks=[{}]*continued)]
    assert ('多数未续板' in build_judgments(data)['items'][1]['title']) is majority


@pytest.mark.parametrize('flow,title', [(Decimal('0.01'), '净流入'), (Decimal('-0.01'), '净流出')])
def test_direction_uses_unrounded_amount_and_does_not_read_next_day(flow, title):
    data = facts()
    data['main_flow_yuan'] = flow
    baseline = build_judgments(data)
    assert title in baseline['items'][2]['title']
    assert any(f'{flow:f}元' in line for line in baseline['items'][2]['evidence'])
    data.update(next_date='2099-12-31', amount_yuan=10**20, amount_change_yuan=-10**20)
    assert build_judgments(data) == baseline
