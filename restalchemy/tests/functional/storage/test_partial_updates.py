import datetime
from unittest import mock

import pytest

from restalchemy.common import contexts
from restalchemy.dm import filters
from restalchemy.dm import models
from restalchemy.dm import properties
from restalchemy.dm import relationships
from restalchemy.dm import types
from restalchemy.storage import exceptions
from restalchemy.storage.sql import orm
from restalchemy.storage.sql import utils
from restalchemy.tests.functional import base


class CassiTarget(models.ModelWithUUID, orm.SQLStorableWithJSONFieldsMixin):
    __tablename__ = "cassi_partial_targets"
    __jsonfields__ = ("details",)

    details = properties.property(types.Dict(), default=dict, mutable=True)


class CassiDocument(models.ModelWithUUID, orm.SQLStorableMixin):
    __tablename__ = "cassi_partial_documents"

    title = properties.property(types.String(), required=True)
    notes = properties.property(types.String(), required=True)
    label = properties.property(types.String(), default="original", cowrite=True)
    target = relationships.relationship(CassiTarget, prefetch=True, cowrite=True)


class CassiTimestampedDocument(models.ModelWithTimestamp, CassiDocument):
    pass


class PartialUpdatesTestCase(base.BaseDBEngineTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with cls.engine.session_manager() as session:
            session.execute("""
                CREATE TABLE cassi_partial_targets (
                    uuid CHAR(36) PRIMARY KEY,
                    details TEXT NOT NULL
                )
            """)
            session.execute("""
                CREATE TABLE cassi_partial_documents (
                    uuid CHAR(36) PRIMARY KEY,
                    title VARCHAR(255) NOT NULL,
                    notes VARCHAR(255) NOT NULL,
                    label VARCHAR(255),
                    target CHAR(36),
                    created_at TIMESTAMP(6),
                    updated_at TIMESTAMP(6)
                )
            """)

    @staticmethod
    def get_document(document):
        return type(document).objects.get_one(
            filters={"uuid": filters.EQ(document.uuid)}
        )

    def test_partial_update_preserves_another_writers_change(self):
        document = CassiDocument(title="original", notes="original")
        document.save()
        another = self.get_document(document)
        another.notes = "other writer"
        another.label = "another label"
        another.save()

        document.title = "new title"
        document.save()

        stored = self.get_document(document)
        assert stored.title == "new title"
        assert stored.notes == "other writer"
        assert stored.label == "another label"

    def test_partial_update_of_deleted_row_raises(self):
        document = CassiDocument(title="original", notes="original")
        document.save()
        self.get_document(document).delete()

        document.title = "new title"
        with pytest.raises(exceptions.RecordNotFound):
            document.save()

        assert document.properties["title"].is_dirty()

    def test_partial_update_accepts_an_already_stored_value(self):
        document = CassiDocument(title="original", notes="original")
        document.save()
        another = self.get_document(document)
        another.title = "new title"
        another.notes = "other writer"
        another.save()
        document.title = "new title"

        get_one = orm.ObjectCollection.get_one

        def get_one_with_followup_query(collection, *args, **kwargs):
            stored = get_one(collection, *args, **kwargs)
            # Loading a model can issue another query on the same cursor.
            kwargs["session"].execute("SELECT 1 AS value UNION ALL SELECT 2").fetchall()
            return stored

        with mock.patch.object(
            orm.ObjectCollection, "get_one", get_one_with_followup_query
        ):
            document.save()

        assert not document.is_dirty()
        assert self.get_document(document).notes == "other writer"

    def test_partial_update_writes_updated_at_and_clean_save_leaves_it(self):
        initial_time = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
        document = CassiTimestampedDocument(
            title="original",
            notes="original",
            created_at=initial_time,
            updated_at=initial_time,
        )
        document.save()

        document.title = "new title"
        document.save()

        stored = self.get_document(document)
        assert stored.title == "new title"
        assert stored.created_at == initial_time
        assert stored.updated_at == document.updated_at
        assert stored.updated_at > initial_time

        document.save()

        assert self.get_document(document).updated_at == stored.updated_at

    def test_force_update_writes_all_fields_from_a_clean_model(self):
        initial_time = datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc)
        document = CassiTimestampedDocument(
            title="original title",
            notes="original notes",
            created_at=initial_time,
            updated_at=initial_time,
        )
        document.save()
        target = CassiTarget()
        target.save()

        another = self.get_document(document)
        another.title = "new title"
        another.notes = "new notes"
        another.label = "new label"
        another.target = target
        another.save()

        assert not document.is_dirty()
        document.update(force=True)

        stored = self.get_document(document)
        assert stored.title == "original title"
        assert stored.notes == "original notes"
        assert stored.label == "original"
        assert stored.target is None
        assert stored.created_at == initial_time
        assert stored.updated_at == document.updated_at
        assert stored.updated_at > initial_time

    def test_changed_cowrite_property_rewrites_the_group_and_other_changes(self):
        target = CassiTarget()
        target.save()
        document = CassiDocument(title="original", notes="original", target=target)
        document.save()
        another = self.get_document(document)
        another.target = None
        another.notes = "other writer"
        another.save()

        document.title = "new title"
        document.label = "new label"
        document.save()

        stored = self.get_document(document)
        assert stored.title == "new title"
        assert stored.notes == "other writer"
        assert stored.label == "new label"
        assert stored.target == target

    def test_changed_cowrite_relationship_rewrites_the_group(self):
        target = CassiTarget()
        target.save()
        document = CassiDocument(title="original", notes="original", target=target)
        document.save()
        another = self.get_document(document)
        another.label = "other writer"
        another.save()

        document.target = None
        document.save()

        stored = self.get_document(document)
        assert stored.target is None
        assert stored.label == "original"

    def test_repeated_save_compares_with_the_last_saved_value(self):
        document = CassiDocument(title="original", notes="original")
        document.save()
        document.title = "new title"
        document.save()
        document.title = "original"
        document.save()

        assert self.get_document(document).title == "original"

    def test_repeated_save_compares_with_the_last_write_in_the_transaction(self):
        document = CassiDocument(title="original", notes="original")
        document.save()

        with contexts.Context().session_manager() as session:
            document.title = "new title"
            document.save(session=session)
            document.title = "original"
            document.save(session=session)

        assert self.get_document(document).title == "original"

    def test_repeated_save_tracks_in_place_changes(self):
        target = CassiTarget(details={"value": "original"})
        target.save()
        target_filters = {"uuid": filters.EQ(target.uuid)}
        restored = CassiTarget.objects.get_one(filters=target_filters)

        restored.details["value"] = "new value"
        restored.save()
        restored.details["value"] = "original"
        restored.save()

        assert CassiTarget.objects.get_one(filters=target_filters).details == {
            "value": "original"
        }

    def test_save_after_rollback_retries_the_insert(self):
        document = CassiDocument(title="original", notes="original")
        document.title = "new title"

        with pytest.raises(
            RuntimeError, match="abort transaction"
        ), contexts.Context().session_manager() as session:
            document.save(session=session)
            document.notes = "edited after insert"
            raise RuntimeError("abort transaction")

        assert document._saved is False
        assert document.title == "new title"
        assert document.notes == "edited after insert"
        assert document.properties["title"].is_dirty()
        assert document.properties["notes"].is_dirty()

        document.save()
        stored = self.get_document(document)
        assert stored.title == "new title"
        assert stored.notes == "edited after insert"

    def test_save_after_rollback_retries_the_update(self):
        document = CassiDocument(title="original", notes="original")
        document.save()
        document.title = "new title"

        with pytest.raises(
            RuntimeError, match="abort transaction"
        ), contexts.Context().session_manager() as session:
            document.save(session=session)
            raise RuntimeError("abort transaction")

        assert self.get_document(document).title == "original"
        document.save()
        assert self.get_document(document).title == "new title"

    def test_save_after_savepoint_rollback_retries_the_update(self):
        document = CassiDocument(title="original", notes="original")
        document.save()
        document.title = "new title"

        with contexts.Context().session_manager() as session:
            with pytest.raises(
                RuntimeError, match="abort savepoint"
            ), utils.savepoint():
                document.save(session=session)
                raise RuntimeError("abort savepoint")
            document.save(session=session)

        assert self.get_document(document).title == "new title"
