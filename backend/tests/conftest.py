import os
from uuid import uuid4

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
os.environ.setdefault("SUPABASE_DB_URL", "postgresql://test:test@localhost:5432/test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("OPENROUTER_API_KEY", "test-openrouter-key")
os.environ.setdefault("FAL_KEY", "test-fal-key")
# Both features ship on by default (2026-11-21). Tests run baseline unless they opt in with monkeypatch.
os.environ.setdefault("ENABLE_TEACHER_MODERATION_REVIEW", "false")
os.environ.setdefault("ENABLE_MAGIC_PENCIL", "false")

# Imported after the defaults above: Settings reads the environment at import.
from app.config import settings  # noqa: E402


@pytest.fixture
def held_database(monkeypatch):
    url = os.environ.get("TEST_MODERATION_DB_URL")
    if not url:
        pytest.skip("requires disposable migrated TEST_MODERATION_DB_URL")
    monkeypatch.setattr(settings, "supabase_db_url", url)
    teacher, child, classroom, job = [uuid4() for _ in range(4)]
    with psycopg.connect(url, autocommit=True, row_factory=dict_row) as conn:
        for uid, metadata in [
            (teacher, {"role": "teacher", "display_name": "Synthetic teacher"}),
        ]:
            conn.execute("insert into auth.users(id, raw_app_meta_data) values (%s,%s)", (uid, Jsonb(metadata)))
        conn.execute("insert into classrooms(id,code,name,owner_id) values (%s,%s,'Synthetic',%s)",
                     (classroom, str(classroom), teacher))
        conn.execute("insert into auth.users(id,raw_app_meta_data) values (%s,%s)", (child, Jsonb({
            "role": "student", "classroom_id": str(classroom), "nickname": "synthetic",
            "display_nickname": "Synthetic child",
        })))
        yield conn, str(child), str(classroom), str(job), str(teacher)
        from langgraph.checkpoint.postgres import PostgresSaver
        saver = PostgresSaver(conn)
        for row in conn.execute("select id from jobs where classroom_id=%s", (classroom,)).fetchall():
            saver.delete_thread(str(row["id"]))
        conn.execute("delete from jobs where classroom_id=%s", (classroom,))
        conn.execute("delete from profiles where id = %s", (teacher,))
