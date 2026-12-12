"""Locked, bounded project-state access for datasets declaring security units."""
import json
import re
from datetime import UTC, datetime

from sqlalchemy import text

from empire.contracts.security import index_code, unit_identity
from empire.core.time import mysql_time

FIELDS = ('contract_version', 'progress', 'manifest')


def unit_path(unit, section='units'):
    if section not in ('units', 'observed'):
        raise ValueError('单元状态字段未登记')
    if isinstance(unit, str) and re.fullmatch(r'[0-9A-Z]{6}', unit):
        index_code(unit)
    elif isinstance(unit, str) and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}\|(SH|SZ|BJ)', unit):
        from datetime import date
        date.fromisoformat(unit[:10])
    elif isinstance(unit, str) and re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)', unit):
        market = unit[-2:]
        unit_identity(market + ':' + unit[:6])
    else:
        unit_identity(unit)
    return '$.' + section + '.' + json.dumps(unit)


def decode(value):
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def read_unit(connection, namespace, project_id, source, unit, section='units'):
    units = [] if unit == 'manifest' else [unit]
    return read_units(connection, namespace, project_id, source, units, section)


def read_units(connection, namespace, project_id, source, units, section):
    paths = {field: '$.' + field for field in FIELDS}
    aliases = {unit: ('unit' if i == 0 else f'unit{i}') for i, unit in enumerate(units)}
    for unit, alias in aliases.items():
        paths[alias] = unit_path(unit, section)
    params = dict(namespace=namespace, project_id=project_id, **paths)
    projection = ','.join(f'JSON_EXTRACT(payload,:{field}) AS `{field}`' for field in paths)
    row = connection.execute(text('SELECT source,' + projection +
        ' FROM collection_state WHERE namespace=:namespace AND project_id=:project_id FOR UPDATE'),
        params).mappings().first()
    if row is None:
        return {}, False
    if row['source'] != source:
        raise ValueError('采集项目的来源与已归档状态不一致')
    previous = {field: decode(row[field]) for field in FIELDS if row[field] is not None}
    values = {unit: decode(row[alias]) for unit, alias in aliases.items() if row[alias] is not None}
    if values:
        previous[section] = values
    return previous, True


def save_unit(connection, namespace, project_id, source, dataset, unit, payload, previous, exists, section='units'):
    permitted = set() if unit == 'manifest' else {unit}
    return save_units(connection, namespace, project_id, source, dataset, permitted, payload, previous, exists, section)


def save_units(connection, namespace, project_id, source, dataset, permitted, payload, previous, exists, section):
    if payload == previous:
        return
    allowed = set(FIELDS) | {section}
    if set(payload) - allowed or set(previous) - allowed:
        raise ValueError('单元状态包含未声明的项目字段')
    units = payload.get(section, {})
    if set(units) - permitted:
        raise ValueError('单元状态不得更新其他证券')
    params = dict(namespace=namespace, project_id=project_id, source=source, dataset=dataset,
                  updated_at=mysql_time(datetime.now(UTC)))
    if not exists:
        connection.execute(text('INSERT INTO collection_state '
            '(namespace,project_id,source,dataset,payload,updated_at) '
            'VALUES(:namespace,:project_id,:source,:dataset,:payload,:updated_at)'),
            {**params, 'payload': json.dumps(payload, ensure_ascii=False, sort_keys=True)})
        return
    changes = [( '$.' + field, payload[field]) for field in FIELDS
               if field in payload and payload[field] != previous.get(field)]
    old_units = previous.get(section, {})
    changed_units = {unit: value for unit, value in units.items() if value != old_units.get(unit)}
    if changed_units:
        # JSON_SET does not create a missing intermediate object.
        if not old_units:
            root = connection.execute(text('SELECT JSON_TYPE(JSON_EXTRACT(payload,:root)) '
                'FROM collection_state WHERE namespace=:namespace AND project_id=:project_id'),
                {**params, 'root': '$.' + section}).scalar_one()
            if root is None:
                changes.append(('$.' + section, {}))
            elif root != 'OBJECT':
                raise ValueError(f'项目 {section} 状态不是对象')
        changes.extend((unit_path(unit, section), value) for unit, value in changed_units.items())
    if not changes:
        return
    args = []
    for index, (path, value) in enumerate(changes):
        params[f'p{index}'], params[f'v{index}'] = path, json.dumps(value, ensure_ascii=False, sort_keys=True)
        args += [f':p{index}', f'CAST(:v{index} AS JSON)']
    connection.execute(text('UPDATE collection_state SET payload=JSON_SET(payload,' + ','.join(args) +
        '),dataset=:dataset,updated_at=:updated_at WHERE namespace=:namespace AND project_id=:project_id '
        'AND source=:source'), params)


class UnitStateBatch:
    """Transaction-local projection, valid only for audited unit-local writers."""
    def __init__(self, units, section):
        self.units = tuple(dict.fromkeys(units))
        self.section = section
        self.initial = None

    def read(self, connection, namespace, project, source, unit):
        if self.initial is None:
            self.initial, self.exists = read_units(connection, namespace, project, source, self.units, self.section)
            self.fields = {k: v for k, v in self.initial.items() if k != self.section}
            self.values = dict(self.initial.get(self.section, {}))
        result = dict(self.fields)
        if unit in self.values:
            result[self.section] = {unit: self.values[unit]}
        return result

    def stage(self, unit, payload):
        values = payload.get(self.section, {})
        if set(payload) - set(FIELDS) - {self.section} or set(values) - {unit}:
            raise ValueError('局部状态合写不得修改未声明的字段或其他证券')
        self.fields.update((k, payload[k]) for k in FIELDS if k in payload)
        self.values.update(values)

    def flush(self, connection, namespace, project, source, dataset):
        payload = dict(self.fields)
        if self.values:
            payload[self.section] = self.values
        save_units(connection, namespace, project, source, dataset, set(self.units),
                   payload, self.initial, self.exists, self.section)
