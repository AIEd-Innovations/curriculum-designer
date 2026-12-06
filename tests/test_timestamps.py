"""Times read back from MongoDB must say they are UTC.

Without a zone, a browser reads them as local time and the dashboard shows the wrong day.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

mongomock = pytest.importorskip("mongomock")
pymongo = pytest.importorskip("pymongo")

from models.files import LabFile
from services.agent_config import build_config_store
from services.storage import build_file_store, build_store


@pytest.fixture
def opened(monkeypatch):
    """Stands in for pymongo.MongoClient, honouring tz_aware as the real client does."""
    clients = []

    def connect(uri, **kwargs):
        clients.append(kwargs)
        return mongomock.MongoClient(tz_aware=kwargs.get("tz_aware", False))

    monkeypatch.setattr(pymongo, "MongoClient", connect)
    return clients


def test_an_uploaded_file_keeps_its_zone(opened):
    files = build_file_store("mongo", "mongodb://test", "aied_test")
    files.add(LabFile(file_id="f1", lab_id="lab4", course_id="c1", filename="a.pdf", size_bytes=1,
                      storage_key="k", uploaded_at=datetime.now(timezone.utc)))
    assert files.get("f1").uploaded_at.utcoffset() == timedelta(0)


def test_an_edited_config_keeps_its_zone(opened):
    configs = build_config_store("mongo", "mongodb://test", "aied_test")
    configs.put("curriculum", "c1", "text", "prof")
    assert configs.get("curriculum", "c1")["updated_at"].utcoffset() == timedelta(0)


def test_the_lab_store_asks_for_zoned_times(opened):
    build_store("mongo", "mongodb://test", "aied_test")
    assert opened[-1]["tz_aware"] is True


def test_the_user_and_course_store_asks_for_zoned_times(opened):
    pytest.importorskip("aied_db")
    from services.system import build_system_store

    build_system_store("mongo", "mongodb://test", "aied_test")
    assert opened[-1]["tz_aware"] is True
