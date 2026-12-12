"""One SQL-confirmed state per project; called only on an archive cache miss."""
import json
from datetime import UTC, datetime

from sqlalchemy import text

from empire.core.time import mysql_time
from empire.plugins.infra.collection_state_unit import UnitStateBatch, read_unit, save_unit


def read_state(connection, namespace, project_id, source, *, lock=False):
    row = connection.execute(text("""
        SELECT source,payload FROM collection_state
        WHERE namespace=:namespace AND project_id=:project_id
    """ + (" FOR UPDATE" if lock else "")),
        {"namespace": namespace, "project_id": project_id}).mappings().first()
    if not row:
        return {}
    if row["source"] != source:
        raise ValueError("采集项目的来源与已归档状态不一致")
    return json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]


def save_state(connection, namespace, project_id, source, dataset, payload, previous):
    if payload == previous:
        return
    connection.execute(text("""
        INSERT INTO collection_state(namespace,project_id,source,dataset,payload,updated_at)
        VALUES(:namespace,:project_id,:source,:dataset,:payload,:updated_at)
        ON DUPLICATE KEY UPDATE dataset=VALUES(dataset),payload=VALUES(payload),updated_at=VALUES(updated_at)
    """), {"namespace": namespace, "project_id": project_id, "source": source, "dataset": dataset,
            "payload": json.dumps(payload, ensure_ascii=False, sort_keys=True),
            "updated_at": mysql_time(datetime.now(UTC))})


def confirmed_page(envelope, data, previous):
    value = {"batch_id": envelope.batch_id, "page": data["page"], "status": "complete",
             "row_count": data["row_count"], "error_text": "",
             "observed_at": envelope.observed_at.isoformat(timespec="microseconds")}
    old = previous.get("progress", {})
    if old.get("observed_at", "") > value["observed_at"]:
        return old
    if old.get("batch_id") == value["batch_id"] and old.get("page", 0) > value["page"]:
        return old
    return value


class CollectionState:
    def __init__(self, mysql, namespace, archive=None):
        self.archive = archive
        self.mysql, self.namespace = mysql, namespace

    def read(self, source, project_id):
        with self.mysql.engine.connect() as connection:
            return read_state(connection, self.namespace, project_id, source)

    def read_aggregate(self, catalog, envelope, project_id):
        with self.mysql.engine.connect() as connection:
            current = catalog.aggregate_current(connection, envelope, self.namespace)
            return (current if current is not None else
                    read_state(connection, self.namespace, project_id, envelope.source))

    def read_progress(self, source, project_id):
        with self.mysql.engine.connect() as connection:
            row = connection.execute(text('SELECT source,JSON_EXTRACT(payload,\'$.progress\') AS progress '
                'FROM collection_state WHERE namespace=:namespace AND project_id=:project_id'),
                {'namespace': self.namespace, 'project_id': project_id}).mappings().first()
            if row is None:
                return {}
            if row['source'] != source:
                raise ValueError('采集项目的来源与已归档状态不一致')
            value = row['progress']
            value = json.loads(value) if isinstance(value, str) else value
            return value if isinstance(value, dict) else {}

    async def page_status(self, redis, source, job_key, project_id, batch_id, page):
        raw = await redis.client.get(f"{redis.prefix}:archive:progress:{job_key}")
        try:
            value = json.loads(raw) if raw else None
        except (ValueError, TypeError):
            value = None
        if not isinstance(value, dict):
            value = await self.mysql.control(self.read_progress, source, project_id)
        if value.get("batch_id") == batch_id and (
                value.get("status") == "invalid" or value.get("page", 0) >= page):
            if value.get("status") == "complete" and await self.pending_batch(
                    redis, source, job_key, batch_id):
                return None
            return value
        return None

    async def pending_batch(self, redis, source, job_key, batch_id):
        """A last-page marker is not proof that earlier messages were removed.

        Scan the existing Stream in bounded windows only after the final marker
        is available; no second queue/index or per-page SQL queries are needed.
        Publishers have finished this batch before requesting completion.
        """
        if self.archive is not None:
            indexed = await self.archive.indexed_pending(source, job_key, batch_id)
            if indexed is not None:
                return indexed
        # No publisher can append to this batch now. Unrelated traffic must not
        # keep a recovery scan chasing a moving tail.
        tail = await redis.client.xrevrange(redis.stream, count=1)
        if not tail:
            return False
        start = "-"
        while True:
            records = await redis.client.xrange(redis.stream, min=start, max=tail[0][0], count=32)
            if not records:
                return False
            for _, fields in records:
                try:
                    envelope = json.loads(fields["envelope"])
                    if not isinstance(envelope, dict):
                        return True
                    if (envelope.get("source"), envelope.get("job_key"), envelope.get("batch_id")) == (
                            source, job_key, batch_id):
                        return True
                except (KeyError, ValueError, TypeError):
                    # Unreadable ownership cannot prove this batch is drained.
                    return True
            start = "(" + records[-1][0]

    def batch(self, catalog, records):
        first = records[0]['envelope']
        if not catalog.mapping(first).batch_state_units:
            return None
        scopes = []
        for record in records:
            env = record['envelope']
            if (env.dataset, env.job_key, env.source, env.batch_id) != (
                    first.dataset, first.job_key, first.source, first.batch_id):
                raise ValueError('局部状态合写跨项目或批次')
            scope = catalog.state_unit(env, record['normalized'])
            if scope is None or scope[0] == 'manifest':
                return None
            scopes.append(scope)
        section = scopes[0][1]
        if any(other != section for _, other in scopes):
            return None
        return UnitStateBatch([unit for unit, _ in scopes], section)

    def writer(self, catalog, full_data, dataset, batch=None, last=False):
        def archive(connection, envelope, data):
            project = catalog.project_id(envelope)
            scope = catalog.state_unit(envelope, data)
            if batch is not None:
                unit, section = scope
                previous = batch.read(connection, self.namespace, project, envelope.source, unit)
            elif scope is not None:
                unit, section = scope
                previous, exists = read_unit(connection, self.namespace, project, envelope.source, unit, section)
            else:
                previous = read_state(connection, self.namespace, project, envelope.source, lock=True)
            outcome = catalog.write(connection, envelope, {**data, "archive_state": previous,
                                                          'archive_namespace': self.namespace})
            # Rejected versions cannot advance either persisted progress or publication.
            if outcome["confirmed"] or not data.get("rows"):
                payload = catalog.archive_state(envelope, full_data, outcome, previous)
                if batch is not None:
                    batch.stage(unit, payload)
                elif scope is not None:
                    save_unit(connection, self.namespace, project, envelope.source, dataset,
                              unit, payload, previous, exists, section)
                else:
                    save_state(connection, self.namespace, project, envelope.source,
                               dataset, payload, previous)
            if batch is not None and last:
                batch.flush(connection, self.namespace, project, envelope.source, dataset)
            return outcome
        return archive
