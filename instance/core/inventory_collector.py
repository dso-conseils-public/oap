import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from instance.core.integration_imports import ImportDefinition, ImportDetail, ImportSource, ImportVariant
from instance.core.collection_observer import current_observer


logger = logging.getLogger("api")


class InventoryHTTPError(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"Inventory request failed with HTTP {status_code}")


class FirstPageNotFound(InventoryHTTPError):
    pass


def _value(document: object, path: str) -> object:
    current = document
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise ValueError(f"Missing field: {path}")
        current = current[part]
    return current


def _identity(document: dict, field: str) -> str:
    identity = _value(document, field)
    if not isinstance(identity, str) or not identity.strip():
        raise ValueError("Each inventory object must have a non-empty string identity")
    return identity


def _path(template: str, placeholder: str, identity: str) -> str:
    if identity in {".", ".."}:
        raise ValueError("An object identity cannot be a relative path segment")
    return template.replace(placeholder, quote(identity, safe=""))


def _child_path(template: str, parent_id: str, parent: Mapping[str, object]) -> str | None:
    """Fill the parent placeholders; ``None`` when the parent lacks a referenced value."""
    path = template
    for name in sorted(set(re.findall(r"\{parent\.([^{}]+)\}", template))):
        try:
            value = _value(parent, name)
        except ValueError:
            return None
        if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
            return None
        path = _path(path, "{parent." + name + "}", str(value))
    return _path(path, "{parent_id}", parent_id)


def _matches(document: Mapping[str, object], where: Mapping[str, str]) -> bool:
    for field, expected in where.items():
        try:
            if _value(document, field) != expected:
                return False
        except ValueError:
            return False
    return True


def _with_detail(
    detail: ImportDetail, identity: str, item: Mapping[str, object], fetch: Callable[..., object],
) -> dict:
    observer = current_observer()
    if observer:
        observer.add("detail_requests")
    path = _path(detail.path, "{id}", identity)
    document = fetch(path, accept=detail.accept) if detail.accept else fetch(path)
    if not isinstance(document, dict):
        raise ValueError("An object detail must be a document")
    if _identity(document, detail.id_field) != identity:
        raise ValueError("The detail identity does not match the listed object")
    return {**item, **document}


def _pre_process(
    item: object, names: list[str], pre_processors: Mapping[str, Callable[[dict], dict | None]],
) -> dict | None:
    """Apply the pre-processors; ``None`` means the listed entry is not an inventory object."""
    if not isinstance(item, dict):
        raise ValueError("Each inventory object must be a document")
    for name in names:
        item = pre_processors[name](item)
        if item is None:
            return None
        if not isinstance(item, dict):
            raise ValueError(f"Pre-processor {name} did not return a document")
    return item


PAGE_SIZE = 200


def _collect_source(
    definition: ImportSource,
    fetch: Callable[[str], object],
    pre_processors: Mapping[str, Callable[[dict], dict | None]],
    single: bool = False,
    on_page: Callable[[ImportVariant, list[tuple[str, dict]]], None] | None = None,
) -> list[tuple[ImportVariant, list[tuple[str, dict]]]]:
    """Read a source collection page by page.

    When ``on_page`` is given, each page is handed over as soon as it is read and
    only object identities are kept in memory; otherwise documents are
    accumulated and returned. Reading stops on an empty page, on a short page
    once nothing more is announced, or when an ordered update reaches its
    cutoff. Announced totals are informational only: when they change during the
    read they are counted (``total_changed`` / ``total_pages_changed``), never
    aborting the collection.
    """
    parsed = urlsplit(definition.path)
    base_query = parse_qsl(parsed.query, keep_blank_values=True)
    variants = definition.variants or [ImportVariant(name="default")]
    documents_by_variant: list[tuple[ImportVariant, list[tuple[str, dict]]]] = []
    every_identity: set[str] = set()
    for variant in variants:
        query = [*base_query, *variant.query.items()]
        if {key for key, _ in base_query} & variant.query.keys():
            raise ValueError("A query parameter is defined both in the path and the variant")
        pagination_keys = {
            "none": set(), "page_size": {"page", "size"},
            "top_skip": {"$top", "$skip", "$count"},
            "start_index": {"startIndex", "maxResult", "queryCount"},
        }[definition.pagination]
        if any(key in pagination_keys for key, _ in query):
            raise ValueError("Pagination parameters cannot be supplied in the query")
        page = 0
        objects: list[tuple[str, dict]] = []
        variant_seen: set[str] = set()
        collected = 0
        first_total: int | None = None
        first_pages: int | None = None
        first_path = ""
        first_ids: list[str] = []
        while True:
            params = list(query)
            if definition.pagination == "page_size":
                params.extend((("page", str(page)), ("size", str(PAGE_SIZE))))
            elif definition.pagination == "top_skip":
                params.extend((("$top", str(PAGE_SIZE)), ("$skip", str(collected))))
                if definition.count_parameter:
                    params.append(("$count", "true"))
            elif definition.pagination == "start_index":
                params.extend((("maxResult", str(PAGE_SIZE)), ("startIndex", str(collected))))
                if definition.count_parameter:
                    params.append(("queryCount", "true"))
            suffix = urlencode(params)
            path = parsed.path + (f"?{suffix}" if suffix else "")
            try:
                payload = fetch(path)
            except InventoryHTTPError as error:
                if error.status_code == 404 and page == 0:
                    raise FirstPageNotFound(404) from error
                raise
            observer = current_observer()
            if observer:
                observer.add("list_pages")
            if single:
                items = [payload]
            else:
                items = _value(payload, definition.items_path) if definition.items_path else payload
            if not isinstance(items, list):
                raise ValueError("The configured collection must be a list")
            page_objects: list[tuple[str, dict]] = []
            positions: dict[str, int] = {}
            added = 0
            for item in items:
                item = _pre_process(item, definition.pre_process, pre_processors)
                if item is None:
                    continue
                identity = _identity(item, definition.id_field)
                include = True
                if observer:
                    include = observer.document(item)
                if identity in positions:
                    if observer:
                        observer.add("duplicate_items")
                    if include:
                        page_objects[positions[identity]] = (identity, item)
                elif identity in variant_seen:
                    # The list shifted while reading: resend it, the downstream identity upsert keeps the last one.
                    if observer:
                        observer.add("duplicate_items")
                    if include:
                        page_objects.append((identity, item))
                else:
                    if identity in every_identity:
                        raise ValueError("Duplicate object identity across import variants")
                    variant_seen.add(identity)
                    every_identity.add(identity)
                    if include:
                        positions[identity] = len(page_objects)
                        page_objects.append((identity, item))
                        added += 1
            collected += added
            if page == 0:
                first_path = path
                first_ids = [identity for identity, _ in page_objects]
            if definition.pagination == "none":
                if definition.require_total:
                    total = payload.get("total") if isinstance(payload, dict) else None
                    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                        raise ValueError("An unpaginated response must provide a valid total object count")
                    if collected != total and observer:
                        observer.add("total_mismatch")
                if on_page:
                    if page_objects:
                        on_page(variant, page_objects)
                else:
                    objects.extend(page_objects)
                break
            if not isinstance(payload, dict):
                raise ValueError("A paginated response must be an object")
            total_pages = None
            if definition.pagination == "page_size":
                total_pages = payload.get("totalPages")
                if not isinstance(total_pages, int) or isinstance(total_pages, bool) or not 0 <= total_pages <= 10000:
                    raise ValueError("Invalid page count")
                if first_pages is None:
                    first_pages = total_pages
                elif total_pages != first_pages and observer:
                    observer.add("total_pages_changed")
            total = payload.get("total" if definition.pagination == "start_index" else "totalElements")
            if total is not None:
                if not isinstance(total, int) or isinstance(total, bool) or total < 0:
                    raise ValueError("Invalid object count")
                if first_total is None:
                    first_total = total
                elif total != first_total and observer:
                    observer.add("total_changed")
            if total_pages == 0 and items:
                raise ValueError("A zero-page response contains objects")
            if on_page:
                if page_objects:
                    on_page(variant, page_objects)
            else:
                objects.extend(page_objects)
            if observer and observer.ordered_cutoff_reached:
                break
            if single or not items:
                break
            page += 1
            short_page = len(items) < PAGE_SIZE
            more_by_total = total is not None and collected < total
            more_by_pages = total_pages is not None and page < total_pages
            if short_page and (not (more_by_total or more_by_pages) or added == 0):
                # A short page ends the list unless an announced count claims more;
                # a short page that added nothing new never proves more content.
                break
            if total is not None and collected >= total and not more_by_pages:
                break
            if page >= 10000:
                raise ValueError("Pagination exceeded the safety limit")
        observer = current_observer()
        if (observer and first_total is not None and collected != first_total
                and not (observer.ordered_cutoff_reached or observer.ordered_excluded)):
            observer.add("total_mismatch")
        if definition.verify_first_page and definition.pagination != "none":
            payload = fetch(first_path)
            observer = current_observer()
            if observer:
                observer.add("list_pages")
            items = _value(payload, definition.items_path) if definition.items_path else payload
            if not isinstance(payload, dict) or not isinstance(items, list):
                raise ValueError("Invalid first-page recheck")
            current_ids = []
            for item in items:
                item = _pre_process(item, definition.pre_process, pre_processors)
                if item is None:
                    continue
                identity = _identity(item, definition.id_field)
                ordered = observer.ordered_condition if observer else None
                if ordered:
                    field, lower, upper = ordered
                    value = item.get(field)
                    if not isinstance(value, str):
                        raise ValueError("An ordered document has no source timestamp")
                    date = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if date.tzinfo is None:
                        raise ValueError("An ordered document timestamp must include a timezone")
                    if lower <= date.astimezone(timezone.utc) <= upper:
                        current_ids.append(identity)
                else:
                    current_ids.append(identity)
            total_key = "total" if definition.pagination == "start_index" else "totalElements"
            if observer and (
                current_ids != first_ids
                or (first_total is not None and payload.get(total_key) != first_total)
                or (first_pages is not None and payload.get("totalPages") != first_pages)
            ):
                observer.add("first_page_changed")
        documents_by_variant.append((variant, objects))
    return documents_by_variant


def collect_import(
    definition: ImportDefinition,
    *,
    fetch: Callable[..., object],
    store: Callable[[str, list[tuple[str, Mapping[str, object]]], bool | None], int],
    post_processors: Mapping[str, Callable[[], int]],
    pre_processors: Mapping[str, Callable[[dict], dict | None]] | None = None,
    skip_missing_parent: Callable[[ImportVariant, dict], bool] | None = None,
    missing_parent_documents: Callable[[str], list[Mapping[str, object]]] | None = None,
) -> dict[str, int]:
    """Read an import page by page and hand each page to ``store`` as soon as it is read.

    Only object identities are kept in memory: documents flow from the source to
    ``store`` page by page, so a partially read import still reaches storage and
    repeats caused by a shifting list are resolved downstream by identity
    (last write wins).
    ``fetch(path)`` reads a source path; it also receives ``accept`` for a detail
    that declares its media type.
    A parent accepted by ``skip_missing_parent`` is complete: its children are the
    documents returned by ``missing_parent_documents``, since the source no longer
    lists them.
    """
    if definition.update is not None:
        raise ValueError("An update policy requires the durable collection runtime")
    if definition.method != "GET":
        raise ValueError("Only GET inventory imports can be executed")
    if not definition.object_type or not definition.id_field:
        raise ValueError("Inventory imports require an object type and identity field")
    missing_processors = set(definition.post_process) - set(post_processors)
    if missing_processors:
        raise ValueError(f"Unknown post-processors: {', '.join(sorted(missing_processors))}")
    pre_processors = pre_processors or {}
    processor_names = set(definition.pre_process)
    if definition.parent:
        processor_names.update(definition.parent.pre_process)
    missing_processors = processor_names - set(pre_processors)
    if missing_processors:
        raise ValueError(f"Unknown pre-processors: {', '.join(sorted(missing_processors))}")

    observer = current_observer()
    counts: dict[str, int] = {}
    stored = 0
    seen: set[str] = set()
    missing_children = 0
    unavailable_deleted_parents = 0
    unavailable_parents = 0
    recovered_documents = 0

    def handle_page(variant, objects, parent_id, recovered) -> int:
        nonlocal stored
        complete: list[tuple[str, Mapping[str, object]]] = []
        for identity, item in objects:
            if identity in seen:
                if observer:
                    observer.add("duplicate_items")
            else:
                seen.add(identity)
            belongs = definition.parent and definition.parent.field
            if belongs and _value(item, definition.parent.field) != parent_id:
                raise ValueError("The imported object does not belong to its parent")
            if definition.detail and not recovered:
                item = _with_detail(definition.detail, identity, item, fetch)
                if belongs and _value(item, definition.parent.field) != parent_id:
                    raise ValueError("The object detail does not belong to its parent")
            if parent_id is not None and definition.parent.link_field:
                link = definition.parent.link_field
                if item.get(link) not in (None, parent_id):
                    raise ValueError("The child document already references another parent")
                item = {**item, link: parent_id}
            complete.append((identity, item))
            if observer:
                observer.identities.add((definition.object_type, identity))
                if item.get("deleted") is True:
                    observer.deleted_identities.add((definition.object_type, identity))
        if complete:
            stored += store(definition.object_type, complete, variant.deleted)
        return len(complete)

    parent_counter = {"index": 0}

    def process_parent(parent_id, parent_variant, parent_document) -> None:
        nonlocal missing_children, unavailable_deleted_parents, unavailable_parents, recovered_documents
        parent_counter["index"] += 1
        index = parent_counter["index"]
        if index == 1 or index % 250 == 0:
            logger.info("Collection %s: parent %s", definition.name, index)
        source = definition
        child_path = None
        child_document = bool(definition.parent and definition.parent.child_document)
        parent_unavailable = False
        if parent_id is not None:
            child_path = _child_path(definition.path, parent_id, parent_document or {})
            if child_path is None and not definition.parent.skip_missing_child:
                # A parent missing a value needed for the child path is skipped:
                # it must not abort the whole import.
                unavailable_parents += 1
                parent_unavailable = True
                if observer:
                    observer.add("unavailable_parents")
                return
            source = definition.model_copy(update={"path": child_path or definition.path})
        collected = {"count": 0}

        def on_child_page(variant, objects):
            collected["count"] += handle_page(variant, objects, parent_id, False)

        try:
            _collect_source(source, fetch, pre_processors, single=child_document, on_page=on_child_page)
        except FirstPageNotFound:
            if parent_id is not None and definition.parent.skip_missing_child:
                pass
            elif (skip_missing_parent is None or parent_id is None or parent_variant is None
                    or parent_document is None or not skip_missing_parent(parent_variant, parent_document)):
                # A parent that vanished at the source (404 on its children) is
                # skipped and counted: it must not abort the whole import.
                unavailable_parents += 1
                parent_unavailable = True
                if observer:
                    observer.add("unavailable_parents")
            else:
                unavailable_deleted_parents += 1
                items = [dict(item) for item in missing_parent_documents(parent_id)] if missing_parent_documents else []
                variants = definition.variants or [ImportVariant(name="default")]
                if items and len(variants) != 1:
                    raise ValueError("Recovered child documents require a single child variant")
                recovered_documents += len(items)
                if items:
                    collected["count"] += handle_page(
                        variants[0],
                        [(_identity(item, definition.id_field), item) for item in items],
                        parent_id, True,
                    )
        if child_document and not collected["count"] and not parent_unavailable:
            missing_children += 1
        if observer and parent_id is not None:
            observer.completed_parents.add(parent_id)

    if definition.parent:
        if observer and observer.parent_records is not None:
            variants = definition.parent.variants or [ImportVariant(name="default")]
            for identity, is_deleted in observer.parent_records:
                variant = next(
                    (item for item in variants
                     if item.deleted is is_deleted
                     or (item.deleted is None and (item.query.get("deleted") == "true") is is_deleted)),
                    None,
                )
                if variant is None:
                    raise ValueError("No parent query variant matches the pending parent")
                process_parent(identity, variant, {"id": identity, "deleted": is_deleted})
        else:
            def on_parent_page(variant, objects):
                for identity, item in objects:
                    if not _matches(item, definition.parent.where):
                        continue
                    if definition.parent.detail:
                        item = _with_detail(definition.parent.detail, identity, item, fetch)
                    process_parent(identity, variant, item)

            _collect_source(definition.parent, fetch, pre_processors, on_page=on_parent_page)
    else:
        _collect_source(
            definition, fetch, pre_processors,
            on_page=lambda variant, objects: handle_page(variant, objects, None, False),
        )

    counts["stored"] = stored
    if missing_children:
        counts["missing_children"] = missing_children
    if unavailable_deleted_parents:
        counts["unavailable_deleted_parents"] = unavailable_deleted_parents
        counts["recovered_from_deleted_parents"] = recovered_documents
    if unavailable_parents:
        counts["unavailable_parents"] = unavailable_parents
    for name in definition.post_process:
        if observer and observer.stage_objects:
            observer.deferred_post_processors.append((name, post_processors[name]))
        else:
            counts[name] = post_processors[name]()
    return counts
