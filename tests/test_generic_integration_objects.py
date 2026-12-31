import pytest
from sqlalchemy import CheckConstraint, create_engine
from sqlalchemy.exc import IntegrityError

from instance.integration_packages.vra.models import VraObjectDB


def test_package_table_keeps_baseline_constraint_names():
    assert {
        constraint.name for constraint in VraObjectDB.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    } == {
        "ck_vra_objects_instance_nonempty",
        "ck_vra_objects_object_type_nonempty",
        "ck_vra_objects_object_id_nonempty",
    }
    assert [column.name for column in VraObjectDB.__table__.primary_key] == [
        "instance_id", "object_type", "object_id",
    ]


def test_source_identity_is_scoped_by_instance_and_object_type():
    engine = create_engine("sqlite://")
    table = VraObjectDB.__table__
    table.create(engine)

    with engine.begin() as connection:
        connection.execute(
            table.insert(),
            [
                {
                    "instance_id": instance_id,
                    "object_type": object_type,
                    "object_id": "same-source-id",
                    "data": {"id": "same-source-id"},
                }
                for instance_id, object_type in (
                    ("tenant-a", "deployment"),
                    ("tenant-b", "deployment"),
                    ("tenant-a", "resource"),
                )
            ],
        )
        assert len(connection.execute(table.select()).all()) == 3

        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(
                    table.insert(),
                    {
                        "instance_id": "tenant-a",
                        "object_type": "deployment",
                        "object_id": "same-source-id",
                        "data": {"id": "same-source-id"},
                    },
                )
    engine.dispose()


@pytest.mark.parametrize(
    "column", ["instance_id", "object_type", "object_id"]
)
def test_source_identity_parts_cannot_be_empty(column):
    engine = create_engine("sqlite://")
    table = VraObjectDB.__table__
    table.create(engine)
    values = {
        "instance_id": "tenant-a",
        "object_type": "deployment",
        "object_id": "source-id",
        "data": {"id": "source-id"},
    }
    values[column] = " "

    with engine.begin() as connection:
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(table.insert(), values)
    engine.dispose()
