from pathlib import Path

from sqlalchemy import select, text

from blockstead.db import Base, create_session_factory
from blockstead.models import BackupRecord, Profile, Schedule


def test_sqlite_pragmas_enabled(tmp_path: Path) -> None:
    factory = create_session_factory(tmp_path / "blockstead.db")
    Base.metadata.create_all(factory.kw["bind"])
    with factory() as db:
        journal_mode = db.execute(text("PRAGMA journal_mode")).scalar_one()
        foreign_keys = db.execute(text("PRAGMA foreign_keys")).scalar_one()
        busy_timeout = db.execute(text("PRAGMA busy_timeout")).scalar_one()
    assert str(journal_mode).lower() == "wal"
    assert int(foreign_keys) == 1
    assert int(busy_timeout) >= 5000


def test_deleting_profile_cascades_children(tmp_path: Path) -> None:
    factory = create_session_factory(tmp_path / "blockstead.db")
    Base.metadata.create_all(factory.kw["bind"])
    with factory() as db:
        profile = Profile(
            name="Cascade Test",
            server_directory=str(tmp_path / "srv"),
            distribution="vanilla",
            minecraft_version="1.21.4",
        )
        db.add(profile)
        db.flush()
        db.add(Schedule(profile_id=profile.id, start_time="10:00"))
        db.add(BackupRecord(profile_id=profile.id))
        db.commit()
        profile_id = profile.id

    with factory() as db:
        db.execute(text("DELETE FROM profiles WHERE id = :id"), {"id": profile_id})
        db.commit()

    with factory() as db:
        assert db.scalar(select(Schedule).where(Schedule.profile_id == profile_id)) is None
        assert db.scalar(select(BackupRecord).where(BackupRecord.profile_id == profile_id)) is None
