"""Real database checks for the teacher agreement gate and the reset date (ADR-088).

Needs a local Supabase with migrations through 0035. See test_onboarding_database.py.
"""
import psycopg
import pytest

from tests import test_onboarding_database
from tests.test_onboarding_database import auth_update, operation, student
from tests.test_rls_isolation import _as_user, _auth_user, _classroom, _job, _profile, _storage_obj

db = test_onboarding_database.db  # the shared fixture

V1_TEXT = (
    "Stories and books belong to the student who wrote the story. As a teacher I use them only to "
    "teach and review within my classroom. I will not post, send, print for distribution, publish, "
    "enter into a contest or use in research any student's story or book without written permission "
    "from the student's parent or guardian and the student's agreement. If it is shared with "
    "permission, I will credit the student as agreed and not change their words. I will not sign in "
    "to a student's account to obtain copies. I will delete copies I hold when the student or parent "
    "asks."
)
V1_HASH = "6c36647392f3b0d0f8a540b809bf743ee3edb1142353a56c83365a428140cc66"


def _gated_classroom(db):
    teacher = _auth_user(db, "agreement-teacher")
    _profile(db, teacher, "teacher", display_name="Teacher", agreement=False)
    classroom = _classroom(db, teacher, "AGREE1", "Agreement")
    child = _auth_user(db, "agreement-student")
    _profile(db, child, "student", classroom_id=classroom, nickname="agree", display_nickname="Agree")
    job = _job(db, child, classroom)
    _storage_obj(db, job)
    return teacher, classroom, child, job


def _accept(db, user, version=1, digest=V1_HASH):
    return db.execute(
        "select public.accept_teacher_agreement(%s, %s, %s)", (user, version, digest)
    ).fetchone()[0]


def _teacher_view(db, teacher, classroom, child, job):
    _as_user(db, teacher)
    view = (
        db.execute("select public.auth_role()").fetchone()[0],
        len(db.execute("select id from jobs where id = %s", (job,)).fetchall()),
        len(db.execute("select id from classrooms where id = %s", (classroom,)).fetchall()),
        len(db.execute("select id from profiles where id = %s", (child,)).fetchall()),
        len(db.execute("select name from storage.objects where name = %s",
                       (f"{job}/scene_1.png",)).fetchall()),
    )
    db.execute("reset role")
    return view


def _acceptances(db, teacher):
    return db.execute(
        "select teacher_id, version, body_sha256, accepted_at"
        " from teacher_agreement_acceptances where teacher_id = %s", (teacher,)
    ).fetchall()


def test_version_one_is_stored_with_its_hash(db):
    assert db.execute(
        "select version, body, body_sha256 from teacher_agreement_versions"
    ).fetchall() == [(1, V1_TEXT, V1_HASH)]


def test_unaccepted_teacher_sees_only_their_own_profile(db):
    teacher, classroom, child, job = _gated_classroom(db)
    assert _teacher_view(db, teacher, classroom, child, job) == (None, 0, 0, 0, 0)
    _as_user(db, teacher)
    assert db.execute("select role from profiles where id = %s", (teacher,)).fetchall() == [("teacher",)]
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
        db.execute("update jobs set approved_at = now() where id = %s", (job,))
    db.execute("reset role")
    assert db.execute("select approved_at from jobs where id = %s", (job,)).fetchone() == (None,)


def test_accepting_records_one_row_and_unblocks(db):
    teacher, classroom, child, job = _gated_classroom(db)
    first = _accept(db, teacher)
    assert first["status"] == 200 and first["accepted_at"]
    assert _accept(db, teacher) == first
    assert [row[:3] for row in _acceptances(db, teacher)] == [(teacher, 1, V1_HASH)]
    assert _teacher_view(db, teacher, classroom, child, job) == ("teacher", 1, 1, 1, 1)


@pytest.mark.parametrize("version, digest", [(2, V1_HASH), (1, "0" * 64)])
def test_wrong_version_or_hash_records_nothing(db, version, digest):
    teacher = _gated_classroom(db)[0]
    assert _accept(db, teacher, version, digest) == {
        "status": 409, "detail": "teacher_agreement_outdated"}
    assert _acceptances(db, teacher) == []


def test_new_version_gates_again_and_keeps_the_old_record(db):
    teacher, classroom, child, job = _gated_classroom(db)
    _accept(db, teacher)
    db.execute("insert into teacher_agreement_versions (version, body, body_sha256)"
               " values (2, 'second', %s)", ("a" * 64,))
    assert _teacher_view(db, teacher, classroom, child, job) == (None, 0, 0, 0, 0)
    assert [row[1] for row in _acceptances(db, teacher)] == [1]
    assert _accept(db, teacher)["status"] == 409


def test_browser_cannot_write_or_read_others(db):
    teacher = _gated_classroom(db)[0]
    other = _auth_user(db, "agreement-other")
    _profile(db, other, "teacher", display_name="Other")
    _accept(db, teacher)
    _as_user(db, teacher)
    assert db.execute("select teacher_id from teacher_agreement_acceptances"
                      " where teacher_id = %s", (other,)).fetchall() == []
    for statement, params in (
        ("insert into teacher_agreement_acceptances (teacher_id, version, body_sha256)"
         " values (%s, 1, %s)", (teacher, V1_HASH)),
        ("select public.accept_teacher_agreement(%s, 1, %s)", (teacher, V1_HASH)),
        ("select public.teacher_agreement_accepted(%s)", (other,)),
        ("update teacher_agreement_versions set body = 'x'", ()),
        ("delete from teacher_agreement_versions", ()),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute(statement, params)


def test_only_teachers_can_accept(db):
    child = _gated_classroom(db)[2]
    assert _accept(db, child) == {"status": 403, "detail": "teachers_only"}
    assert _acceptances(db, child) == []


def test_deleting_a_teacher_removes_their_acceptances(db):
    teacher = _auth_user(db, "agreement-leaving")
    _profile(db, teacher, "teacher", display_name="Leaving")
    assert len(_acceptances(db, teacher)) == 1
    db.execute("delete from profiles where id = %s", (teacher,))
    assert _acceptances(db, teacher) == []


def test_reset_date_follows_resets_and_restores_only(db):
    child, _ = student(db)

    def reset_at():
        return db.execute("select password_reset_at::date::text from profiles where id = %s",
                          (child,)).fetchone()[0]

    def commit(kind, replacement):
        auth_update(db, child, operation(db, child, kind), kind, replacement)

    def backdate():
        db.execute("update profiles set password_reset_at = '2026-01-01T12:00:00+00' where id = %s",
                   (child,))

    assert reset_at() is None
    commit("reset", "fixture-1")
    assert reset_at() is not None
    backdate()
    commit("change", "fixture-2")
    assert reset_at() == "2026-01-01"
    commit("reset", "fixture-3")
    assert reset_at() not in (None, "2026-01-01")
    backdate()
    db.execute("update profiles set removed_at = now() where id = %s", (child,))
    commit("restore", "fixture-4")
    assert reset_at() not in (None, "2026-01-01")
    commit("change", "fixture-5")
    teacher = db.execute("select owner_id from classrooms c join profiles p on p.classroom_id = c.id"
                         " where p.id = %s", (child,)).fetchone()[0]
    for user in (child, teacher):
        _as_user(db, user)
        assert db.execute("update profiles set password_reset_at = null where id = %s",
                          (child,)).rowcount == 0
        db.execute("reset role")
    assert reset_at() is not None


def test_students_and_researchers_keep_their_role(db):
    child, _ = student(db)
    auth_update(db, child, operation(db, child, "change"), "change", "fixture-1")
    researcher = _auth_user(db, "agreement-researcher")
    _profile(db, researcher, "researcher", display_name="Researcher")
    for user, role in ((child, "student"), (researcher, "researcher")):
        _as_user(db, user)
        assert db.execute("select public.auth_role()").fetchone()[0] == role
        db.execute("reset role")
