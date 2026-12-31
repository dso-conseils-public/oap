import pytest
from urllib.parse import parse_qs, urlsplit

from instance.core import inventory_collector
from instance.core.integration_imports import ImportDefinition
from instance.core.inventory_collector import InventoryHTTPError, collect_import


def definition(**changes):
    values = {
        "name": "Deployments", "method": "GET", "path": "/deployments?expand=resources",
        "schedule": "*/5 * * * *", "items_path": "content", "id_field": "id",
        "object_type": "deployment", "pagination": "page_size",
        "variants": [
            {"name": "active", "query": {}, "deleted": False},
            {"name": "deleted", "query": {"deleted": "true"}, "deleted": True},
        ],
        "post_process": ["mark"],
    }
    return ImportDefinition.model_validate({**values, **changes})


def test_streams_each_page_to_storage_as_soon_as_it_is_read():
    paths = []
    stored = []
    events = []

    def fetch(path):
        paths.append(path)
        if "deleted=true" in path:
            return {"content": [{"id": "removed"}], "totalPages": 1, "totalElements": 1}
        page = "one" if "page=0" in path else "two"
        return {"content": [{"id": page}], "totalPages": 2, "totalElements": 2}

    def store(kind, items, deleted):
        stored.append((kind, items, deleted))
        events.append("stored")
        return len(items)

    result = collect_import(
        definition(), fetch=fetch, store=store,
        post_processors={"mark": lambda: events.append("marked") or 2},
    )
    assert len(paths) == 3 and all("expand=resources" in path for path in paths)
    assert [entry[2] for entry in stored] == [False, False, True]
    assert [identity for _, items, _ in stored for identity, _ in items] == ["one", "two", "removed"]
    assert result == {"stored": 3, "mark": 2}
    assert events == ["stored", "stored", "stored", "marked"]


def test_parent_collection_reports_bounded_progress_without_parent_ids(monkeypatch):
    messages = []
    monkeypatch.setattr(inventory_collector.logger, "info", lambda message, *args: messages.append(message % args))
    config = definition(
        name="Requests", path="/parents/{parent_id}/requests", object_type="request",
        pagination="none", variants=[], post_process=[],
        parent={"path": "/parents", "items_path": "content", "id_field": "id", "field": "parentId"},
    )

    def fetch(path):
        if path == "/parents":
            return {"content": [{"id": f"private-{index}"} for index in range(501)]}
        return {"content": []}

    collect_import(config, fetch=fetch, store=lambda *args: 0, post_processors={})
    assert messages == [
        "Collection Requests: parent 1", "Collection Requests: parent 250",
        "Collection Requests: parent 500",
    ]


def test_duplicate_results_on_one_page_are_deduplicated_before_storage():
    stored = []
    config = definition()

    def duplicate(path):
        if "deleted=true" in path:
            return {"content": [], "totalPages": 1, "totalElements": 0}
        return {"content": [{"id": "same"}, {"id": "same"}], "totalPages": 1, "totalElements": 1}

    result = collect_import(
        config, fetch=duplicate, store=lambda *args: stored.append(args) or len(args[1]),
        post_processors={"mark": lambda: 0},
    )
    assert result["stored"] == 1
    assert [entry[0] for entry in stored[0][1]] == ["same"]


def test_changed_or_missing_total_never_aborts_and_partial_pages_are_stored():
    stored = []
    config = definition()

    def truncated(path):
        if "deleted=true" in path:
            return {"content": [], "totalPages": 1, "totalElements": 0}
        # total announces 2 but only one object ever comes back: read stops, no abort.
        return {"content": [{"id": "one"}], "totalPages": 1, "totalElements": 2}

    result = collect_import(
        config, fetch=truncated, store=lambda *args: stored.append(args) or len(args[1]),
        post_processors={"mark": lambda: 0},
    )
    assert result["stored"] == 2  # page 0 stored "one"; page 1 only repeated it (last write wins downstream)
    assert {identity for entry in stored for identity, _ in entry[1]} == {"one"}

    def growing(path):
        if "deleted=true" in path:
            return {"content": [], "totalPages": 1, "totalElements": 0}
        # the announced total changes on every page, as a live source can do
        page = int(parse_qs(urlsplit(path).query)["page"][0])
        if page == 0:
            return {"content": [{"id": "one"}], "totalPages": 3, "totalElements": 2}
        if page == 1:
            return {"content": [{"id": "two"}], "totalPages": 3, "totalElements": 3}
        return {"content": [], "totalPages": 3, "totalElements": 3}

    stored.clear()
    result = collect_import(
        config, fetch=growing, store=lambda *args: stored.append(args) or len(args[1]),
        post_processors={"mark": lambda: 0},
    )
    assert result["stored"] == 2
    assert {identity for entry in stored for identity, _ in entry[1]} == {"one", "two"}


def test_unregistered_processor_and_non_get_are_rejected_before_fetch():
    def fail(_):
        pytest.fail("No network call should have been made")

    with pytest.raises(ValueError, match="Unknown post-processors"):
        collect_import(definition(), fetch=fail, store=lambda *args: 0, post_processors={})
    with pytest.raises(ValueError, match="Only GET"):
        collect_import(definition(method="POST"), fetch=fail, store=lambda *args: 0, post_processors={})


def test_registered_preprocessor_runs_before_identity_extraction():
    stored = []
    config = definition(
        pagination="none", variants=[], pre_process=["identity"], post_process=[]
    )
    result = collect_import(
        config, fetch=lambda path: {"content": [{"source_id": "one"}]},
        store=lambda kind, objects, deleted: stored.extend(objects) or len(objects),
        pre_processors={"identity": lambda item: {**item, "id": item["source_id"]}},
        post_processors={},
    )
    assert result == {"stored": 1}
    assert stored[0][0] == "one"


@pytest.mark.parametrize("pagination,offset,total,items_path", [
    ("top_skip", "$skip", "totalElements", "content"),
    ("start_index", "startIndex", "total", "link"),
])
def test_offset_pagination_reads_all_items_even_when_server_caps_pages(pagination, offset, total, items_path):
    calls = []
    stored = []

    def fetch(path):
        query = parse_qs(urlsplit(path).query)
        calls.append(query)
        start = int(query[offset][0])
        return {total: 3, items_path: [{"id": str(i)} for i in range(start, min(start + 2, 3))]}

    collect_import(
        definition(pagination=pagination, items_path=items_path, variants=[], post_process=[]),
        fetch=fetch, store=lambda kind, items, deleted: stored.extend(items) or len(items),
        post_processors={},
    )
    assert [query[offset] for query in calls] == [["0"], ["2"]]
    assert [identity for identity, _ in stored] == ["0", "1", "2"]


@pytest.mark.parametrize("pagination,count_key,total_key,items_path", [
    ("top_skip", "$count", "totalElements", "content"),
    ("start_index", "queryCount", "total", "link"),
])
@pytest.mark.parametrize("include_count", [True, False])
def test_optional_count_parameter_is_forwarded_and_repeated_pages_do_not_block_storage(
    pagination, count_key, total_key, items_path, include_count,
):
    calls = []
    stored = []

    def fetch(path):
        query = parse_qs(urlsplit(path).query)
        calls.append(query)
        return {total_key: 2, items_path: [{"id": "one"}]}

    result = collect_import(
        definition(pagination=pagination, count_parameter=include_count, items_path=items_path,
                   variants=[], post_process=[]),
        fetch=fetch, store=lambda *args: stored.append(args) or len(args[1]), post_processors={},
    )
    assert len(calls) == 2 and all((count_key in query) == include_count for query in calls)
    assert result["stored"] == 2  # page 0 stored "one"; page 1 only repeated it
    assert {identity for entry in stored for identity, _ in entry[1]} == {"one"}


@pytest.mark.parametrize("total", [None, -1, True])
def test_unpaginated_source_requires_a_valid_total_when_configured(total):
    stored = []
    payload = {"link": [{"id": "one"}]}
    if total is not None:
        payload["total"] = total
    with pytest.raises(ValueError):
        collect_import(
            definition(pagination="none", require_total=True, items_path="link", variants=[], post_process=[]),
            fetch=lambda path: payload, store=lambda *args: stored.append(args) or 0, post_processors={},
        )
    assert stored == []


def test_unpaginated_source_with_mismatched_total_still_stores_what_was_read():
    stored = []
    collect_import(
        definition(pagination="none", require_total=True, items_path="link", variants=[], post_process=[]),
        fetch=lambda path: {"total": 2, "link": [{"id": "one"}]},
        store=lambda kind, items, deleted: stored.extend(items) or len(items), post_processors={},
    )
    assert [identity for identity, _ in stored] == ["one"]


def test_unpaginated_source_with_matching_total_is_stored():
    stored = []
    collect_import(
        definition(pagination="none", require_total=True, items_path="link", variants=[], post_process=[]),
        fetch=lambda path: {"total": 1, "link": [{"id": "one"}]},
        store=lambda kind, items, deleted: stored.extend(items) or len(items), post_processors={},
    )
    assert [identity for identity, _ in stored] == ["one"]


@pytest.mark.parametrize("changed", ["order", "total"])
def test_unstable_first_page_recheck_is_informational_and_does_not_block_storage(changed):
    stored = []
    calls = []

    def fetch(path):
        calls.append(path)
        if len(calls) == 1:
            return {"content": [{"id": "a"}, {"id": "b"}], "totalPages": 2, "totalElements": 3}
        if len(calls) == 2:
            return {"content": [{"id": "c"}], "totalPages": 2, "totalElements": 3}
        return {
            "content": [{"id": "b"}, {"id": "a"}] if changed == "order" else [{"id": "a"}, {"id": "b"}],
            "totalPages": 2, "totalElements": 4 if changed == "total" else 3,
        }

    result = collect_import(
        definition(verify_first_page=True, variants=[], post_process=[]),
        fetch=fetch, store=lambda *args: stored.append(args) or len(args[1]), post_processors={},
    )
    assert len(calls) == 3 and calls[0] == calls[2]
    assert result["stored"] == 3
    assert {identity for entry in stored for identity, _ in entry[1]} == {"a", "b", "c"}


def test_stable_first_page_recheck_allows_storage():
    stored = []
    calls = []

    def fetch(path):
        calls.append(path)
        items = [{"id": "b"}] if "page=1" in path else [{"id": "a"}]
        return {"content": items, "totalPages": 2, "totalElements": 2}

    collect_import(
        definition(verify_first_page=True, variants=[], post_process=[]),
        fetch=fetch, store=lambda kind, items, deleted: stored.extend(items) or len(items), post_processors={},
    )
    assert calls[0] == calls[2] and len(stored) == 2


@pytest.mark.parametrize("payload,expected", [
    ({"content": [{"id": "one"}]}, ["one"]),          # no total at all: short page ends the read
    ({"content": [], "totalElements": 1}, []),          # empty first page: empty collection
    ({"content": [{"id": "one"}], "totalElements": 0}, ["one"]),  # inconsistent total: what was read is kept
])
def test_offset_pages_without_usable_totals_still_store_what_was_read(payload, expected):
    stored = []
    result = collect_import(
        definition(pagination="top_skip", variants=[], post_process=[]),
        fetch=lambda path: payload, store=lambda *args: stored.append(args) or len(args[1]), post_processors={},
    )
    assert result["stored"] == len(expected)
    assert [identity for entry in stored for identity, _ in entry[1]] == expected


def test_invalid_offset_total_type_is_still_rejected():
    stored = []
    with pytest.raises(ValueError, match="Invalid object count"):
        collect_import(
            definition(pagination="top_skip", variants=[], post_process=[]),
            fetch=lambda path: {"content": [], "totalElements": True},
            store=lambda *args: stored.append(args) or 0, post_processors={},
        )
    assert stored == []


def test_detail_is_merged_without_losing_list_fields_and_identity_is_encoded():
    stored = []
    paths = []

    def fetch(path):
        paths.append(path)
        if path.startswith("/details/"):
            return {"id": "one/two?x=1", "input": [{"name": "service"}], "version": "2"}
        return {"content": [{"id": "one/two?x=1", "name": "Workflow", "version": "1"}]}

    collect_import(
        definition(pagination="none", variants=[], post_process=[], detail={"path": "/details/{id}/content"}),
        fetch=fetch, store=lambda kind, items, deleted: stored.extend(items) or len(items),
        post_processors={},
    )
    assert paths[-1] == "/details/one%2Ftwo%3Fx%3D1/content"
    assert stored[0][1]["name"] == "Workflow"
    assert stored[0][1]["version"] == "2"
    assert stored[0][1]["input"] == [{"name": "service"}]


@pytest.mark.parametrize("detail", [[], {"name": "no identity"}, {"id": "other"}])
def test_invalid_detail_cannot_replace_inventory(detail):
    stored = []
    with pytest.raises(ValueError):
        collect_import(
            definition(pagination="none", variants=[], post_process=[], detail={"path": "/detail/{id}"}),
            fetch=lambda path: detail if path.startswith("/detail/") else {"content": [{"id": "one"}]},
            store=lambda *args: stored.append(args), post_processors={},
        )
    assert stored == []


@pytest.mark.parametrize("failure", [False, True])
def test_parent_import_streams_children_per_parent_and_keeps_partial_pages_on_failure(failure):
    stored = []
    calls = []
    config = definition(
        path="/deployments/{parent_id}/requests", variants=[], post_process=[],
        parent={
            "path": "/parents", "items_path": "content", "id_field": "id",
            "pagination": "page_size", "field": "deploymentId",
            "variants": [{"name": "active"}, {"name": "deleted", "query": {"deleted": "true"}, "deleted": True}],
        },
    )

    def fetch(path):
        calls.append(path)
        if path.startswith("/parents"):
            items = [{"id": "deleted" if "deleted=true" in path else "active"}]
        else:
            if "/deleted/" in path and failure:
                raise RuntimeError("HTTP 503")
            parent_id = path.split("/")[2]
            items = [{"id": "request-" + parent_id, "deploymentId": parent_id, "deleted": False}]
        return {"content": items, "totalPages": 1, "totalElements": 1}

    def store(kind, items, deleted):
        assert deleted is None
        stored.extend(items)
        return len(items)

    if failure:
        with pytest.raises(RuntimeError, match="503"):
            collect_import(config, fetch=fetch, store=store, post_processors={})
        # the active parent's page was already streamed before the failure: partial beats nothing
        assert [(identity, item["deploymentId"]) for identity, item in stored] == [("request-active", "active")]
    else:
        assert collect_import(config, fetch=fetch, store=store, post_processors={}) == {"stored": 2}
        assert {item["deploymentId"] for _, item in stored} == {"active", "deleted"}
    assert len(calls) == 4


def test_missing_deleted_parent_requests_are_not_treated_as_complete():
    stored = []
    config = definition(
        path="/deployments/{parent_id}/requests", variants=[], post_process=[],
        parent={
            "path": "/parents", "items_path": "content", "id_field": "id",
            "pagination": "page_size", "field": "deploymentId",
            "variants": [{"name": "active"}, {"name": "deleted", "query": {"deleted": "true"}}],
        },
    )

    def fetch(path):
        if path.startswith("/parents"):
            identity = "deleted" if "deleted=true" in path else "active"
            return {"content": [{"id": identity}], "totalPages": 1, "totalElements": 1}
        if "/deleted/" in path:
            raise RuntimeError("HTTP 404")
        return {"content": [{"id": "request", "deploymentId": "active"}],
                "totalPages": 1, "totalElements": 1}

    with pytest.raises(RuntimeError, match="404"):
        collect_import(config, fetch=fetch, store=lambda *args: stored.append(args) or len(args[1]), post_processors={})
    # the active parent's request was streamed before the deleted parent's 404
    assert [(identity, item["deploymentId"]) for identity, item in stored[0][1]] == [("request", "active")]


@pytest.mark.parametrize("later_page", [False, True])
def test_missing_active_parent_is_skipped_not_fatal_but_later_page_error_still_raises(later_page):
    config = definition(
        path="/deployments/{parent_id}/requests", variants=[], post_process=[],
        parent={"path": "/parents", "items_path": "content", "field": "deploymentId"},
    )
    stored = []

    def fetch(path):
        if path.startswith("/parents"):
            return {"content": [{"id": "active", "deleted": False}]}
        if later_page and "page=0" in path:
            return {"content": [{"id": "request", "deploymentId": "active"}],
                    "totalPages": 2, "totalElements": 2}
        raise InventoryHTTPError(404)

    if later_page:
        # a 404 on a later page is a mid-pagination error, it still aborts
        with pytest.raises(InventoryHTTPError, match="404"):
            collect_import(
                config, fetch=fetch, store=lambda *args: stored.append(args) or len(args[1]), post_processors={},
                skip_missing_parent=lambda variant, parent: parent.get("deleted") is True,
            )
        assert [(identity, item["deploymentId"]) for identity, item in stored[0][1]] == [("request", "active")]
    else:
        # a 404 on the first child page (parent gone) is skipped and counted, the import ends
        counts = collect_import(
            config, fetch=fetch, store=lambda *args: stored.append(args) or len(args[1]), post_processors={},
            skip_missing_parent=lambda variant, parent: parent.get("deleted") is True,
        )
        assert counts == {"stored": 0, "unavailable_parents": 1}
        assert stored == []


def test_wrong_child_parent_is_rejected():
    config = definition(
        path="/parents/{parent_id}/children", pagination="none", variants=[], post_process=[],
        parent={"path": "/parents", "items_path": "content", "field": "parentId"},
    )
    with pytest.raises(ValueError, match="does not belong"):
        collect_import(
            config,
            fetch=lambda path: {"content": [{"id": "one", "parentId": "other"}]},
            store=lambda *args: pytest.fail("No incomplete import should be stored"),
            post_processors={},
        )


@pytest.mark.parametrize("skip", [False, True])
def test_missing_child_documents_are_counted_only_when_allowed(skip):
    config = definition(
        path="/forms/{parent.formId}", pagination="none", items_path="", variants=[], post_process=[],
        parent={
            "path": "/items", "items_path": "content", "link_field": "itemId",
            "child_document": True, "skip_missing_child": skip,
        },
    )
    stored = []

    def fetch(path):
        if path == "/items":
            return {"content": [{"id": "listed", "formId": "f1"}, {"id": "gone", "formId": "f2"}, {"id": "none"}]}
        if path == "/forms/f1":
            return {"id": "f1"}
        raise InventoryHTTPError(404)

    def store(kind, items, deleted):
        stored.extend(items)
        return len(items)

    if skip:
        assert collect_import(config, fetch=fetch, store=store, post_processors={}) == {
            "stored": 1, "missing_children": 2,
        }
        assert stored == [("f1", {"id": "f1", "itemId": "listed"})]
    else:
        # missing child documents / parents without the required value are counted, not fatal
        assert collect_import(config, fetch=fetch, store=store, post_processors={}) == {
            "stored": 1, "unavailable_parents": 2,
        }
        assert stored == [("f1", {"id": "f1", "itemId": "listed"})]
        # the first parent's document was streamed before the missing one failed
        assert stored == [("f1", {"id": "f1", "itemId": "listed"})]


def test_linked_child_cannot_reference_another_parent():
    config = definition(
        path="/forms/{parent_id}", pagination="none", items_path="", variants=[], post_process=[],
        parent={"path": "/items", "items_path": "content", "link_field": "itemId", "child_document": True},
    )
    with pytest.raises(ValueError, match="another parent"):
        collect_import(
            config,
            fetch=lambda path: {"content": [{"id": "a"}]} if path == "/items" else {"id": "f", "itemId": "b"},
            store=lambda *args: pytest.fail("No incomplete import should be stored"),
            post_processors={},
        )
