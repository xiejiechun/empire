import copy
import hashlib
import json
from pathlib import Path

import pytest

from scripts.schema_evidence_scope import objects, verify
from scripts.source_text import matches_measurement

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('name,first_crlf', [('ordinary.py', 1), ('collection_state_unit.py', 106),
                                             ('measure_trading_rules.py', 120)])
def test_capacity_binding_reconstructs_only_measured_line_endings(tmp_path, name, first_crlf):
    path = tmp_path / name
    source = b'line\n' * 120
    measured = b'line\n' * (first_crlf - 1) + b'line\r\n' * (121 - first_crlf)
    checksum = hashlib.sha256(measured).hexdigest()
    path.write_bytes(source)
    assert matches_measurement(path, checksum)
    path.write_bytes(source.replace(b'\n', b'\r\n'))
    assert matches_measurement(path, checksum)
    path.write_bytes(source[:-1] + b' \n')
    assert not matches_measurement(path, checksum)
    path.write_bytes(source[:-1])
    assert not matches_measurement(path, checksum)


@pytest.fixture
def evidence(tmp_path):
    (tmp_path / 'sql').mkdir()
    for name in ('schema.sql', 'schema-contract.json', 'business-schema.json'):
        (tmp_path / 'sql' / name).write_bytes((ROOT / 'sql' / name).read_bytes())
    shape = json.loads((tmp_path / 'sql/schema-contract.json').read_text('utf-8'))
    owner = json.loads((tmp_path / 'sql/business-schema.json').read_text('utf-8'))
    frozen = objects((tmp_path / 'sql/schema.sql').read_text('utf-8'), shape, owner, ['theme_daily'])
    return tmp_path, {'schema_objects': frozen}


def test_unchanged_owned_objects_ignore_unrelated_additive_ddl(evidence):
    root, value = evidence
    verify(root, value, ['theme_daily'])
    path = root / 'sql/schema.sql'
    path.write_text(path.read_text('utf-8') + '\nCREATE TABLE IF NOT EXISTS unrelated (id INT);', encoding='utf-8')
    verify(root, value, ['theme_daily'])
    with pytest.raises(ValueError, match='cover'):
        verify(root, value, ['theme_stock'])


@pytest.mark.parametrize('kind', ['ddl', 'shape', 'owner', 'dataset', 'required', 'exemption'])
def test_changed_business_fact_invalidates_measurement(evidence, kind):
    root, value = evidence
    if kind == 'ddl':
        path = root / 'sql/schema.sql'
        path.write_text(path.read_text('utf-8').replace('change_rate DOUBLE NOT NULL', 'change_rate FLOAT NOT NULL'), encoding='utf-8')
    else:
        path = root / ('sql/schema-contract.json' if kind == 'shape' else 'sql/business-schema.json')
        data = json.loads(path.read_text('utf-8'))
        if kind == 'shape':
            data['tables']['theme_daily']['columns']['change_rate']['nullable'] = True
        elif kind == 'owner':
            data['fixed_sources']['theme_daily'] = 'other'
        elif kind == 'dataset':
            data['dataset_table_groups']['kaipanla.themes.day'].append('theme_detail')
        elif kind == 'required':
            data['required_columns']['theme_daily'].remove('change_rate')
        else:
            data['primary_key_exemptions'].append('theme_daily')
        path.write_text(json.dumps(data), encoding='utf-8')
    frozen = copy.deepcopy(value)
    with pytest.raises(ValueError, match='remeasurement'):
        verify(root, value, ['theme_daily'])
    assert value == frozen

def test_old_ownership_binding_requires_exact_prior_content():
    import hashlib

    from scripts.schema_evidence_scope import preserves_ownership

    path = 'sql/business-schema.json'
    previous = dict(tables=['prices'], fixed_sources={'prices':'demo'}, primary_keys={'prices':['id']},
        required_columns={'prices':['id']},source_overrides={},primary_key_exemptions=[],
        dataset_tables={'demo.prices':'prices'}, dataset_table_groups={'demo.prices':['prices']})
    digest = hashlib.sha256((json.dumps(previous,ensure_ascii=False,indent=2)+'\n').encode()).hexdigest()
    new = copy.deepcopy(previous)
    new['tables'].append('calendar')
    new['primary_keys']['calendar']=['week']
    new['dataset_tables']['demo.calendar']='calendar'
    new['dataset_table_groups']['demo.calendar']=['calendar']
    assert preserves_ownership(path,digest,new,['prices'])
    assert not preserves_ownership(path,digest,new,['calendar'])
    new['fixed_sources']['prices']='changed'
    assert not preserves_ownership(path,digest,new,['prices'])
