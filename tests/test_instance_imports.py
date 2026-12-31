import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, select, text, update
from sqlalchemy.orm import Session

from instance.core import instance_imports
from instance.core.instance_imports import (
    ImportConflict, ImportNotFound, ImportRefused, active_imports, add_import, copy_existing_instances,
    copying_manifest_imports, list_instance_imports, manifest_rows, remove_import, replace_import, set_import_state,
)
from instance.core.integration_catalog import ManifestImport, load_integration_models
from instance.core.integration_imports import ImportDefinition
from instance.src.db.models import InstanceImportDB, IntegrationDB

COVERAGE = {"resource": "deployment", "request": "deployment"}


@pytest.fixture(params=["sqlite", "postgresql"])
def engine(request):
    admin = None
    schema = "test_instance_imports_" + uuid4().hex
    if request.param == "postgresql":
        url = os.environ.get("OAP_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("OAP_TEST_POSTGRES_URL absent")
        admin = create_engine(url)
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    else:
        engine = create_engine("sqlite://")

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    try:
        for model in (IntegrationDB, InstanceImportDB):
            model.__table__.create(engine)
        yield engine
    finally:
        engine.dispose()
        if admin is not None:
            with admin.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            admin.dispose()


def instance(integration_type, identifier):
    return IntegrationDB(integration_type=integration_type, id=identifier, name=identifier, server="http://source")


def edited(definition, **changes):
    return ImportDefinition.model_validate({**definition.model_dump(mode="json"), **changes})


def test_manifest_copy_belongs_to_the_transaction_that_creates_the_instance(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")
    with Session(engine) as session:
        with copying_manifest_imports(session, model):
            session.add(instance("vra", "cancelled"))
            session.flush()
            assert session.query(InstanceImportDB).count() == len(manifest_rows("vra", "cancelled", model))
            session.rollback()
            session.add_all([instance("vcfa", "other-integration"), instance("vra", "created")])
            session.commit()
        session.add(instance("vra", "outside-creation"))
        session.commit()
        assert {row.instance_id for row in session.query(InstanceImportDB)} == {"created"}


def test_instances_without_imports_receive_the_manifest_once(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")

    def lists(session):
        rows = session.query(InstanceImportDB).order_by(InstanceImportDB.instance_id, InstanceImportDB.position)
        result = {}
        for row in rows:
            result.setdefault(row.instance_id, []).append((row.manifest_ref, row.definition["path"]))
        return result

    with Session(engine) as session:
        session.add_all([instance("vra", "with-imports"), instance("vra", "old"), instance("vcfa", "other")])
        session.flush()
        session.execute(InstanceImportDB.__table__.insert(), manifest_rows("vra", "with-imports", model)[:1])
        copy_existing_instances(session, [model])
        session.commit()
        copied = [item for item in model.default_imports if item.state != "excluded"]
        from_manifest = [(item.name, item.path) for item in copied]
        assert lists(session) == {"with-imports": from_manifest[:1], "old": from_manifest}

        session.add(instance("vra", "older"))
        session.commit()
        copy_existing_instances(session, [model])
        copy_existing_instances(session, [model])
        session.commit()
        assert lists(session) == {"with-imports": from_manifest[:1], "old": from_manifest, "older": from_manifest}
        assert [row.state for row in session.query(InstanceImportDB).filter_by(instance_id="old").order_by(
            InstanceImportDB.position)] == [item.state for item in copied]


def test_manifest_copy_keeps_the_declared_state_and_skips_excluded_imports():
    model = next(item for item in load_integration_models() if item.id == "vra")
    first, second, third = (
        ManifestImport.model_validate({**item.model_dump(mode="json"), "state": state})
        for item, state in zip(model.default_imports, ("excluded", "suspended", "active"))
    )
    rows = manifest_rows("vra", "one", model.model_copy(update={"default_imports": [first, second, third]}))
    assert [(row["position"], row["manifest_ref"], row["state"]) for row in rows] == [
        (0, second.name, "suspended"), (1, third.name, "active"),
    ]
    assert all("state" not in row["definition"] for row in rows)


def test_import_state_follows_its_revision_and_stays_inside_its_instance(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")
    with Session(engine) as session:
        session.add_all([instance("vra", "one"), instance("vra", "two")])
        session.flush()
        session.execute(
            InstanceImportDB.__table__.insert(),
            manifest_rows("vra", "one", model)[:2] + manifest_rows("vra", "two", model)[:1],
        )
        session.commit()
        first, second = list_instance_imports(session, "vra", "one")
        assert (first.state, first.revision, first.manifest_ref) == ("active", 1, model.default_imports[0].name)

        suspended = set_import_state(session, "vra", "one", first.id, "suspended", 1)
        session.commit()
        assert (suspended.state, suspended.revision) == ("suspended", 2)
        assert [(item.id, item.state) for item in list_instance_imports(session, "vra", "one")] == [
            (first.id, "suspended"), (second.id, "active"),
        ]
        assert [item.name for item in active_imports(session, "vra", "one")] == [second.definition.name]

        unchanged = set_import_state(session, "vra", "one", first.id, "suspended", 2)
        assert (unchanged.state, unchanged.revision) == ("suspended", 2)
        with pytest.raises(ImportConflict):
            set_import_state(session, "vra", "one", first.id, "active", 1)
        with pytest.raises(ImportNotFound):
            set_import_state(session, "vra", "two", first.id, "active", 2)
        with pytest.raises(ImportNotFound):
            set_import_state(session, "vra", "one", 0, "active", 1)

        resumed = set_import_state(session, "vra", "one", first.id, "active", 2)
        session.commit()
        assert (resumed.state, resumed.revision) == ("active", 3)


def test_import_state_change_is_refused_when_the_row_changed_after_it_was_read(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")
    with Session(engine) as session:
        session.add(instance("vra", "one"))
        session.flush()
        session.execute(InstanceImportDB.__table__.insert(), manifest_rows("vra", "one", model)[:1])
        session.commit()
        row = session.scalars(select(InstanceImportDB)).one()
        # La ligne reste chargée avec sa révision 1 pendant qu'une autre transaction la fait passer à 5.
        session.execute(
            update(InstanceImportDB).where(InstanceImportDB.id == row.id).values(revision=5)
            .execution_options(synchronize_session=False)
        )
        with pytest.raises(ImportConflict):
            set_import_state(session, "vra", "one", row.id, "suspended", 1)
        session.rollback()
        assert session.query(InstanceImportDB.state, InstanceImportDB.revision).one() == ("active", 1)


def test_import_definition_is_replaced_by_revision_under_the_rules_of_the_whole_list(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")
    deployments, resources, _, projects, tags = model.default_imports[:5]
    with Session(engine) as session:
        session.add_all([instance("vra", "one"), instance("vra", "two")])
        session.flush()
        session.execute(
            InstanceImportDB.__table__.insert(),
            manifest_rows("vra", "one", model) + manifest_rows("vra", "two", model)[:1],
        )
        session.commit()
        ids = {item.manifest_ref: item.id for item in list_instance_imports(session, "vra", "one")}

        later = edited(projects, schedule="5 4 * * *")
        replaced = replace_import(session, model, COVERAGE, "one", ids[projects.name], 1, later)
        session.commit()
        assert (replaced.revision, replaced.definition.schedule) == (2, "5 4 * * *")
        assert {item.revision for item in list_instance_imports(session, "vra", "one")
                if item.manifest_ref != projects.name} == {1}
        assert replace_import(session, model, COVERAGE, "one", ids[projects.name], 2, later).revision == 2
        with pytest.raises(ImportConflict):
            replace_import(session, model, COVERAGE, "one", ids[projects.name], 1, later)
        with pytest.raises(ImportNotFound):
            replace_import(session, model, COVERAGE, "two", ids[projects.name], 2, later)

        for refused, message in (
            (edited(tags, path=projects.path), "qu'une seule fois"),
            (edited(tags, object_type="unknown_type"), "non déclarés"),
        ):
            with pytest.raises(ImportRefused, match=message):
                replace_import(session, model, COVERAGE, "one", ids[tags.name], 1, refused)
            session.rollback()
        assert session.get(InstanceImportDB, ids[tags.name]).revision == 1

        # Un import parent ou enfant du manifeste garde son contrat de collecte ; son nom, sa fréquence
        # et les budgets de sa mise à jour restent modifiables.
        for linked in (deployments, resources):
            for changes in ({"path": linked.path + "&x=1"}, {"items_path": "other"}, {"id_field": "other"}):
                with pytest.raises(ImportRefused, match="contrat de collecte"):
                    replace_import(session, model, COVERAGE, "one", ids[linked.name], 1, edited(linked, **changes))
                session.rollback()
            budget = {**linked.update.model_dump(mode="json"), "max_requests": 500}
            changed = replace_import(
                session, model, COVERAGE, "one", ids[linked.name], 1,
                edited(linked, name=f"{linked.name} (test)", schedule="0 3 * * *", update=budget),
            )
            session.commit()
            assert (changed.revision, changed.definition.update.max_requests) == (2, 500)

        # Sans lien déclaré par le package, le chemin se change ; une ligne écartée du manifeste peut
        # garder son contrat ou revenir à celui du manifeste.
        parent_id = session.scalars(select(InstanceImportDB.id).where(InstanceImportDB.instance_id == "two")).one()
        moved = edited(deployments, path=deployments.path + "&x=1")
        for coverage, revision, definition in (
            ({}, 1, moved), (COVERAGE, 2, edited(moved, schedule="0 3 * * *")),
        ):
            assert replace_import(session, model, coverage, "two", parent_id, revision, definition).revision == revision + 1
            session.commit()
        with pytest.raises(ImportRefused, match="contrat de collecte"):
            replace_import(session, model, COVERAGE, "two", parent_id, 3, edited(deployments, path=moved.path + "&y=2"))
        session.rollback()
        restored = replace_import(session, model, COVERAGE, "two", parent_id, 3, deployments)
        assert (restored.revision, restored.definition.path) == (4, deployments.path)


def test_import_replacement_is_refused_when_the_row_changes_between_reading_and_writing(engine, monkeypatch):
    model = next(item for item in load_integration_models() if item.id == "vra")
    projects = model.default_imports[3]
    with Session(engine) as session:
        session.add(instance("vra", "one"))
        session.flush()
        session.execute(InstanceImportDB.__table__.insert(), manifest_rows("vra", "one", model)[3:4])
        session.commit()
        row_id = session.scalars(select(InstanceImportDB.id)).one()
        read = instance_imports._list_rows

        def read_then_change(*args):
            rows = read(*args)
            # Une autre transaction change l'état de la ligne après la lecture de la liste.
            session.execute(
                update(InstanceImportDB).where(InstanceImportDB.id == row_id).values(revision=5)
                .execution_options(synchronize_session=False)
            )
            return rows

        monkeypatch.setattr(instance_imports, "_list_rows", read_then_change)
        with pytest.raises(ImportConflict):
            replace_import(session, model, COVERAGE, "one", row_id, 1, edited(projects, schedule="5 4 * * *"))
        session.rollback()
        assert session.query(InstanceImportDB.revision).one() == (1,)


def test_import_removal_is_refused_when_the_row_changes_between_reading_and_deleting(engine, monkeypatch):
    model = next(item for item in load_integration_models() if item.id == "vra")
    custom = edited(model.default_imports[3], name="Personnalisé", path="/custom/api/items")
    with Session(engine) as session:
        session.add(instance("vra", "one"))
        session.flush()
        added = InstanceImportDB(
            integration_type="vra", instance_id="one", position=0, manifest_ref=None, state="active",
            revision=1, definition=custom.model_dump(mode="json"),
        )
        session.add(added)
        session.commit()
        row_id = added.id
        read = instance_imports._list_rows

        def read_then_change(*args):
            rows = read(*args)
            # Une autre transaction modifie la ligne après la lecture de la liste.
            session.execute(
                update(InstanceImportDB).where(InstanceImportDB.id == row_id).values(revision=5)
                .execution_options(synchronize_session=False)
            )
            return rows

        monkeypatch.setattr(instance_imports, "_list_rows", read_then_change)
        with pytest.raises(ImportConflict):
            remove_import(session, "vra", "one", row_id, 1)
        session.rollback()
        assert session.query(InstanceImportDB.revision).one() == (1,)


def test_import_is_added_at_the_end_and_only_an_added_import_is_removed(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")
    projects = model.default_imports[3]
    with Session(engine) as session:
        session.add_all([instance("vra", "one"), instance("vra", "two"), instance("vra", "empty")])
        session.flush()
        session.execute(
            InstanceImportDB.__table__.insert(),
            manifest_rows("vra", "one", model)[:5] + manifest_rows("vra", "two", model)[:1],
        )
        session.commit()
        manifest_ids = [item.id for item in list_instance_imports(session, "vra", "one")]
        custom = edited(projects, name="Personnalisé", path="/custom/api/items")

        added = add_import(session, model, "one", custom)
        session.commit()
        assert (added.manifest_ref, added.state, added.revision, added.position) == (None, "active", 1, 5)
        assert [item.id for item in list_instance_imports(session, "vra", "one")] == [*manifest_ids, added.id]
        assert len(list_instance_imports(session, "vra", "two")) == 1
        with pytest.raises(ImportRefused, match="qu'une seule fois"):
            add_import(session, model, "one", custom)
        session.rollback()
        with pytest.raises(ImportRefused, match="non déclarés"):
            add_import(session, model, "one", edited(custom, path="/custom/api/other", object_type="unknown_type"))
        session.rollback()

        with pytest.raises(ImportRefused, match="vient du manifeste"):
            remove_import(session, "vra", "one", manifest_ids[3], 1)
        session.rollback()
        with pytest.raises(ImportConflict):
            remove_import(session, "vra", "one", added.id, 2)
        session.rollback()
        with pytest.raises(ImportNotFound):
            remove_import(session, "vra", "two", added.id, 1)
        session.rollback()
        remove_import(session, "vra", "one", added.id, 1)
        session.commit()
        assert [item.id for item in list_instance_imports(session, "vra", "one")] == manifest_ids
        assert add_import(session, model, "one", custom).position == 5
        assert add_import(session, model, "empty", custom).position == 0


def test_an_instance_cannot_hold_more_than_200_imports(engine):
    model = next(item for item in load_integration_models() if item.id == "vra")
    projects = model.default_imports[3]
    with Session(engine) as session:
        session.add(instance("vra", "full"))
        session.flush()
        session.execute(InstanceImportDB.__table__.insert(), [
            {
                "integration_type": "vra", "instance_id": "full", "position": number, "manifest_ref": None,
                "state": "active", "revision": 1,
                "definition": edited(projects, name=f"n{number}", path=f"/custom/api/n{number}").model_dump(mode="json"),
            }
            for number in range(200)
        ])
        session.commit()
        with pytest.raises(ImportRefused, match="plus de 200 imports"):
            add_import(session, model, "full", edited(projects, name="one more", path="/custom/api/more"))
