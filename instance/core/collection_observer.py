"""Per-execution inventory measurements; no payloads or credentials are recorded."""

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import perf_counter

from requests import Response

from instance.core.integration_imports import UpdatePolicy


class CollectionBudgetExceeded(RuntimeError):
    pass


@dataclass
class CollectionObserver:
    policy: UpdatePolicy | None = None
    run_id: str | None = None
    stage_objects: Callable[[str, list[tuple[str, Mapping[str, object]]], bool | None], int] | None = None
    counts: dict[str, int] = field(default_factory=dict)
    identities: set[tuple[str, str]] = field(default_factory=set)
    # Only the deletion flag is needed after collection (parent work enqueue); documents stay on disk.
    deleted_identities: set[tuple[str, str]] = field(default_factory=set)
    completed_parents: set[str] = field(default_factory=set)
    parent_records: list[tuple[str, bool]] | None = None
    deferred_post_processors: list[tuple[str, Callable[[], int]]] = field(default_factory=list)
    ordered_excluded: bool = False
    condition: tuple[str, datetime, datetime] | None = None
    ordered_condition: tuple[str, datetime, datetime] | None = None
    ordered_cutoff_reached: bool = False
    _last_ordered_date: datetime | None = None
    started: float = field(default_factory=perf_counter)

    def add(self, name: str, amount: int = 1) -> None:
        self.counts[name] = self.counts.get(name, 0) + amount

    def check_time(self) -> None:
        if self.policy and perf_counter() - self.started >= self.policy.max_run_seconds:
            raise CollectionBudgetExceeded("Collection duration budget exhausted")

    def before_request(self) -> float:
        self.check_time()
        if self.policy and self.counts.get("inventory_http_requests", 0) >= self.policy.max_requests:
            raise CollectionBudgetExceeded("Inventory HTTP request budget exhausted")
        self.add("inventory_http_requests")
        if self.policy:
            return min(30.0, self.policy.max_run_seconds - (perf_counter() - self.started))
        return 30.0

    def document(self, item: Mapping[str, object]) -> bool:
        self.add("list_items")
        if self.policy and self.counts["list_items"] > self.policy.max_objects:
            raise CollectionBudgetExceeded("Collection object budget exhausted")
        if self.condition:
            name, lower, upper = self.condition
            value = item.get(name)
            if not isinstance(value, str):
                raise ValueError("A time-filtered document has no source timestamp")
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if date.tzinfo is None or not lower <= date.astimezone(timezone.utc) <= upper:
                raise ValueError("The source returned a document outside the requested time window")
        if self.ordered_condition:
            name, lower, upper = self.ordered_condition
            value = item.get(name)
            if not isinstance(value, str):
                raise ValueError("An ordered document has no source timestamp")
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if date.tzinfo is None:
                raise ValueError("An ordered document timestamp must include a timezone")
            date = date.astimezone(timezone.utc)
            if self._last_ordered_date is not None and date > self._last_ordered_date:
                raise ValueError("The source did not return documents in descending date order")
            self._last_ordered_date = date
            if date < lower:
                self.ordered_cutoff_reached = True
                return False
            if date > upper:
                self.ordered_excluded = True
                return False
            return date <= upper
        return True


_observer: ContextVar[CollectionObserver | None] = ContextVar("collection_observer", default=None)


@contextmanager
def observe_collection(observer: CollectionObserver) -> Iterator[None]:
    token = _observer.set(observer)
    try:
        yield
    finally:
        _observer.reset(token)


def current_observer() -> CollectionObserver | None:
    return _observer.get()


def observe_request(invoke: Callable[[float], Response]) -> Response:
    observer = _observer.get()
    if observer is None:
        return invoke(30.0)
    timeout = observer.before_request()
    started = perf_counter()
    try:
        response = invoke(timeout)
    except Exception:
        observer.add("inventory_http_errors")
        raise
    else:
        observer.add("inventory_response_bytes", len(response.content))
        if response.status_code >= 300:
            observer.add("inventory_http_errors")
        observer.check_time()
        return response
    finally:
        observer.add("inventory_http_duration_ms", round((perf_counter() - started) * 1000))
