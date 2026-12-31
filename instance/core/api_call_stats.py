"""Hourly counters of outgoing integration API calls (vRA, vRO, LCM...).

Only the method, host, path template, status class, duration and response size are kept:
never the query string, an identifier, a payload or a credential.
"""

import atexit
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

from sqlalchemy import Engine, create_engine, func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from instance.src.db.models import ApiCallStatDB, IntegrationDB
from instance.src.tools.logger import get_api_logger

logger = get_api_logger()

ORIGIN_COLLECTION = "collecte"
ORIGIN_OTHER = "hors collecte"
NETWORK_ERROR = "erreur"
SUCCESS_CLASSES = frozenset({"2xx", "3xx"})
MAX_PENDING_KEYS = 10_000

_API_VERSION = re.compile(r"v[0-9]+(\.[0-9]+)*", re.IGNORECASE)


@dataclass(frozen=True)
class ApiCallContext:
    origin: str = ORIGIN_OTHER
    instance_id: str = ""
    import_key: str = ""


_context: ContextVar[ApiCallContext] = ContextVar("api_call_context", default=ApiCallContext())


@contextmanager
def api_call_context(origin: str, *, instance_id: str = "", import_key: str = "") -> Iterator[None]:
    token = _context.set(ApiCallContext(origin, instance_id, import_key))
    try:
        yield
    finally:
        _context.reset(token)


def _is_identifier(segment: str) -> bool:
    # Endpoint names never contain digits (except API versions) nor dotted names: those segments
    # are object ids or names (uuid, "dep-acme-010007", "sub_1700000000000", "com.vmware.library").
    if "%" in segment or "@" in segment or segment.count(".") >= 2:
        return True
    return any(char.isdigit() for char in segment) and not _API_VERSION.fullmatch(segment)


def endpoint_template(path: str) -> str:
    """Replace the identifiers of a path so that one endpoint keeps a bounded number of rows."""
    segments = [segment for segment in path.split("/") if segment]
    return "/" + "/".join("{id}" if _is_identifier(segment) else segment for segment in segments)


def service_of(endpoint: str) -> str:
    return endpoint.strip("/").split("/", 1)[0] or "/"


def host_of(url: str) -> str:
    parts = urlsplit(url if "://" in url else f"//{url}")
    host = (parts.hostname or "inconnu").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port else host


def status_class(status: int | None) -> str:
    return NETWORK_ERROR if status is None else f"{status // 100}xx"


def _integration_labels(session: Session) -> dict[str, str]:
    """Instance id -> ``type/name`` label: the identity of a collection is the
    instance, the URL is only a transport detail."""
    return {
        row_id: f"{kind}/{name}"
        for row_id, kind, name in session.execute(
            select(IntegrationDB.id, IntegrationDB.integration_type, IntegrationDB.name)
        )
    }


def _host_labels(session: Session) -> dict[str, str]:
    """``host:port`` of an instance server -> ``type/name`` label, so that calls
    recorded without instance context (e.g. a connection test) are still
    attributed to the instance name, never shown as a bare URL."""
    labels = _integration_labels(session)
    hosts: dict[str, str] = {}
    for row_id, server in session.execute(select(IntegrationDB.id, IntegrationDB.server)):
        hosts.setdefault(host_of(server), labels.get(row_id, ""))
    return {host: label for host, label in hosts.items() if label}


_Key = tuple[datetime, str, str, str, str, str, str, str]


class ApiCallRecorder:
    """Thread-safe in-process buffer, written to the database by ``flush_api_calls``."""

    def __init__(self, flush_seconds: float = 30.0) -> None:
        self._lock = Lock()
        self._pending: dict[_Key, list[int]] = {}
        self.flush_seconds = flush_seconds
        self._last_flush = monotonic()

    def record(
        self, method: str, uri: str, status: int | None, duration_ms: int, response_bytes: int,
        *, when: datetime | None = None,
    ) -> bool:
        """Add one call and tell whether the buffer is due for a flush."""
        parts = urlsplit(uri)
        endpoint = endpoint_template(parts.path)
        context = _context.get()
        hour = (when or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
            minute=0, second=0, microsecond=0,
        )
        key = (
            hour, host_of(uri), context.origin, context.instance_id, context.import_key,
            method.upper(), endpoint, status_class(status),
        )
        with self._lock:
            totals = self._pending.setdefault(key, [0, 0, 0])
            totals[0] += 1
            totals[1] += max(0, duration_ms)
            totals[2] += max(0, response_bytes)
            return monotonic() - self._last_flush >= self.flush_seconds

    def take(self) -> dict[_Key, list[int]]:
        with self._lock:
            pending, self._pending = self._pending, {}
            self._last_flush = monotonic()
            return pending

    def restore(self, pending: Mapping[_Key, list[int]]) -> None:
        with self._lock:
            for key, (calls, duration, size) in pending.items():
                if key not in self._pending and len(self._pending) >= MAX_PENDING_KEYS:
                    logger.warning("API call statistics buffer is full; dropping unsaved counters")
                    return
                totals = self._pending.setdefault(key, [0, 0, 0])
                totals[0] += calls
                totals[1] += duration
                totals[2] += size


recorder = ApiCallRecorder()
_engine: Engine | None = None


def _default_engine() -> Engine:
    global _engine
    if _engine is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise RuntimeError("DATABASE_URL is required to save API call statistics")
        _engine = create_engine(url, pool_pre_ping=True, pool_recycle=1800)
    return _engine


def flush_api_calls(engine: Engine | None = None) -> int:
    """Write the buffered counters; on failure they are kept for the next attempt. Never raises."""
    pending = recorder.take()
    if not pending:
        return 0
    try:
        target = engine or _default_engine()
        dialect = target.dialect.name
        insert = postgresql_insert if dialect == "postgresql" else sqlite_insert if dialect == "sqlite" else None
        if insert is None:
            raise RuntimeError(f"Unsupported API call statistics dialect: {dialect}")
        rows = [
            {
                "hour": hour, "host": host, "origin": origin, "instance_id": instance_id,
                "import_key": key, "method": method, "endpoint": endpoint, "status_class": status,
                "service": service_of(endpoint), "calls": calls, "duration_ms": duration, "response_bytes": size,
            }
            for (hour, host, origin, instance_id, key, method, endpoint, status), (calls, duration, size)
            in pending.items()
        ]
        with Session(target) as session:
            for offset in range(0, len(rows), 500):
                statement = insert(ApiCallStatDB).values(rows[offset:offset + 500])
                session.execute(statement.on_conflict_do_update(
                    index_elements=[
                        ApiCallStatDB.hour, ApiCallStatDB.host, ApiCallStatDB.origin, ApiCallStatDB.instance_id,
                        ApiCallStatDB.import_key, ApiCallStatDB.method, ApiCallStatDB.endpoint,
                        ApiCallStatDB.status_class,
                    ],
                    set_={
                        "calls": ApiCallStatDB.calls + statement.excluded.calls,
                        "duration_ms": ApiCallStatDB.duration_ms + statement.excluded.duration_ms,
                        "response_bytes": ApiCallStatDB.response_bytes + statement.excluded.response_bytes,
                    },
                ))
            session.commit()
        return sum(calls for calls, _, _ in pending.values())
    except Exception:
        recorder.restore(pending)
        logger.exception("Could not save API call statistics")
        return 0


def record_api_call(
    method: str, uri: str, status: int | None, duration_ms: int, response_bytes: int,
) -> None:
    """Count one outgoing call; statistics must never break the call itself."""
    try:
        if recorder.record(method, uri, status, duration_ms, response_bytes):
            flush_api_calls()
    except Exception:
        logger.exception("Could not count an outgoing API call")


atexit.register(flush_api_calls)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _totals(calls: int, errors: int, duration: int, size: int) -> dict[str, int]:
    return {"calls": calls, "errors": errors, "duration_ms": duration, "response_bytes": size}


def api_call_report(session: Session, *, since: datetime, host: str | None = None, integration: str | None = None) -> dict:
    """Totals per endpoint, per collection import and per time bucket since ``since`` (UTC hour).

    Endpoints are grouped by instance (``type/name``), not by URL host.
    """
    since = _utc(since).replace(minute=0, second=0, microsecond=0)
    conditions = [ApiCallStatDB.hour >= since]
    if host:
        conditions.append(ApiCallStatDB.host == host)
    labels = _integration_labels(session)
    host_labels = _host_labels(session)
    if integration:
        matching = [iid for iid, label in labels.items() if label == integration]
        hosts = [host for host, label in host_labels.items() if label == integration]
        conditions.append(or_(
            ApiCallStatDB.instance_id.in_(matching),
            ApiCallStatDB.host.in_([*hosts, integration]),
        ))
    sums = (
        func.sum(ApiCallStatDB.calls), func.sum(ApiCallStatDB.duration_ms), func.sum(ApiCallStatDB.response_bytes),
    )

    endpoints: dict[tuple[str, str, str, str, str], dict] = {}
    for row_host, iid, service, method, endpoint, origin, status, calls, duration, size in session.execute(
        select(
            ApiCallStatDB.host, ApiCallStatDB.instance_id, ApiCallStatDB.service, ApiCallStatDB.method,
            ApiCallStatDB.endpoint, ApiCallStatDB.origin, ApiCallStatDB.status_class, *sums,
        ).where(*conditions).group_by(
            ApiCallStatDB.host, ApiCallStatDB.instance_id, ApiCallStatDB.service, ApiCallStatDB.method,
            ApiCallStatDB.endpoint, ApiCallStatDB.origin, ApiCallStatDB.status_class,
        )
    ):
        # Re-templating merges the rows stored before an improvement of ``endpoint_template``.
        endpoint = endpoint_template(endpoint)
        label = labels.get(iid) or host_labels.get(row_host) or row_host
        item = endpoints.setdefault((label, service, method, endpoint, origin), {
            "host": row_host, "integration": label, "service": service, "method": method,
            "endpoint": endpoint, "origin": origin,
            **_totals(0, 0, 0, 0), "statuses": {},
        })
        item["calls"] += int(calls)
        item["duration_ms"] += int(duration)
        item["response_bytes"] += int(size)
        item["statuses"][status] = item["statuses"].get(status, 0) + int(calls)
        if status not in SUCCESS_CLASSES:
            item["errors"] += int(calls)

    imports: dict[tuple[str, str], dict] = {}
    for instance_id, key, status, calls, duration, size in session.execute(
        select(ApiCallStatDB.instance_id, ApiCallStatDB.import_key, ApiCallStatDB.status_class, *sums)
        .where(*conditions, ApiCallStatDB.origin == ORIGIN_COLLECTION)
        .group_by(ApiCallStatDB.instance_id, ApiCallStatDB.import_key, ApiCallStatDB.status_class)
    ):
        item = imports.setdefault((instance_id, key), {
            "instance_id": instance_id, "integration": labels.get(instance_id, ""),
            "import_key": key, **_totals(0, 0, 0, 0),
        })
        item["calls"] += int(calls)
        item["duration_ms"] += int(duration)
        item["response_bytes"] += int(size)
        if status not in SUCCESS_CLASSES:
            item["errors"] += int(calls)

    daily = datetime.now(timezone.utc) - since >= timedelta(hours=48)
    timeline: dict[datetime, dict] = {}
    for hour, status, calls in session.execute(
        select(ApiCallStatDB.hour, ApiCallStatDB.status_class, func.sum(ApiCallStatDB.calls))
        .where(*conditions).group_by(ApiCallStatDB.hour, ApiCallStatDB.status_class)
    ):
        bucket = _utc(hour)
        if daily:
            bucket = bucket.replace(hour=0)
        item = timeline.setdefault(bucket, {"start": bucket, "calls": 0, "errors": 0})
        item["calls"] += int(calls)
        if status not in SUCCESS_CLASSES:
            item["errors"] += int(calls)

    rows = sorted(endpoints.values(), key=lambda item: (-item["calls"], item["endpoint"], item["method"]))
    known_labels = set(labels.values()) | set(host_labels.values())
    return {
        "since": since,
        "bucket": "day" if daily else "hour",
        "total": _totals(*(sum(item[name] for item in rows) for name in (
            "calls", "errors", "duration_ms", "response_bytes",
        ))),
        "hosts": sorted(session.scalars(
            select(ApiCallStatDB.host).where(ApiCallStatDB.hour >= since).distinct()
        ).all()),
        # Filtre « Source » : uniquement des noms d'instances (type/nom), jamais un host brut.
        "integrations": sorted(
            {item["integration"] for item in rows if item["integration"] in known_labels} |
            {item["integration"] for item in imports.values() if item["integration"] in known_labels}
        ),
        "endpoints": rows,
        "imports": sorted(imports.values(), key=lambda item: -item["calls"]),
        "timeline": [timeline[key] for key in sorted(timeline)],
    }


def import_call_totals(
    session: Session, *, instance_id: str, since: datetime,
) -> dict[str, int]:
    """Collection calls per import key for one instance since ``since``."""
    return {
        key: int(calls) for key, calls in session.execute(
            select(ApiCallStatDB.import_key, func.sum(ApiCallStatDB.calls)).where(
                ApiCallStatDB.origin == ORIGIN_COLLECTION,
                ApiCallStatDB.instance_id == instance_id,
                ApiCallStatDB.hour >= _utc(since).replace(minute=0, second=0, microsecond=0),
            ).group_by(ApiCallStatDB.import_key)
        )
    }


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def prometheus_metrics(session: Session) -> str:
    """Cumulative counters in the Prometheus text exposition format (version 0.0.4)."""
    labels_map = _integration_labels(session)
    columns = (
        ApiCallStatDB.host, ApiCallStatDB.instance_id, ApiCallStatDB.service, ApiCallStatDB.method,
        ApiCallStatDB.endpoint, ApiCallStatDB.origin, ApiCallStatDB.status_class,
    )
    merged: dict[tuple[str, ...], list[int]] = {}
    for host, iid, service, method, endpoint, origin, status, calls, duration, size in session.execute(
        select(*columns, func.sum(ApiCallStatDB.calls), func.sum(ApiCallStatDB.duration_ms),
               func.sum(ApiCallStatDB.response_bytes))
        .group_by(*columns)
    ):
        # Identity is the instance (type/name); host stays as a transport label.
        label = labels_map.get(iid) or host
        key = (label, host, service, method, endpoint_template(endpoint), origin, status)
        totals = merged.setdefault(tuple(str(value) for value in key), [0, 0, 0])
        for index, value in enumerate((calls, duration, size)):
            totals[index] += int(value)
    rows = sorted(merged.items())
    metrics = (
        ("oap_integration_api_requests_total", "Appels HTTP sortants vers les intégrations.",
         lambda totals: str(totals[0])),
        ("oap_integration_api_request_duration_seconds_total", "Durée cumulée de ces appels.",
         lambda totals: f"{totals[1] / 1000:.3f}"),
        ("oap_integration_api_response_bytes_total", "Volume cumulé des réponses reçues.",
         lambda totals: str(totals[2])),
    )
    lines: list[str] = []
    for name, description, value in metrics:
        lines += [f"# HELP {name} {description}", f"# TYPE {name} counter"]
        for labels, totals in rows:
            text = ",".join(
                f'{label}="{_label(labels[index])}"'
                for index, label in enumerate(
                    ("integration", "host", "service", "method", "endpoint", "origin", "status")
                )
            )
            lines.append(f"{name}{{{text}}} {value(totals)}")
    return "\n".join(lines) + "\n"
