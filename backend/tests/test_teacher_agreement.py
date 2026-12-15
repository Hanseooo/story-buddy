"""Teacher agreement gate and acceptance (ADR-088), with only Supabase mocked."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.main import app

V1_HASH = "6c36647392f3b0d0f8a540b809bf743ee3edb1142353a56c83365a428140cc66"
HEADERS = {"Authorization": "Bearer synthetic"}
ACCEPTANCE = {"version": 1, "text_sha256": V1_HASH}


@pytest.fixture
def boundary(monkeypatch):
    sb = MagicMock()
    sb.auth.get_user.return_value.user = SimpleNamespace(id="teacher-1")
    profile = {"id": "teacher-1", "role": "teacher"}
    query = MagicMock()
    query.select.return_value = query
    query.eq.return_value = query
    query.update.return_value = query
    query.execute.side_effect = lambda: SimpleNamespace(data=[profile.copy()])
    sb.table.return_value = query
    # Per function name: a value is returned, an exception is raised.
    results = {"teacher_agreement_accepted": False,
               "accept_teacher_agreement": {"status": 200, "accepted_at": "2026-12-11T12:00:00+00:00"}}

    def rpc(name, params):
        result = results[name]
        call = MagicMock()
        if isinstance(result, Exception):
            call.execute.side_effect = result
        else:
            call.execute.return_value.data = result
        return call

    sb.rpc.side_effect = rpc
    for module in ("app.auth", "app.teacher_agreement", "app.avatar", "app.db"):
        monkeypatch.setattr(f"{module}.get_supabase_client", lambda: sb, raising=False)
    yield TestClient(app), sb, profile, results


@pytest.mark.parametrize("lookup", [False, None, RuntimeError("down")])
@pytest.mark.parametrize("method, path, body", [
    ("POST", "/classrooms", {"name": "Class"}),
    ("GET", "/teacher/moderation-policy", None),
    ("PATCH", "/me/avatar", {"avatar_id": "peeps-01"}),
])
def test_teacher_without_acceptance_is_refused(boundary, lookup, method, path, body):
    client, sb, _, results = boundary
    results["teacher_agreement_accepted"] = lookup
    response = client.request(method, path, json=body, headers=HEADERS)
    assert response.status_code == 403
    assert response.json() == {"detail": "teacher_agreement_required"}
    sb.rpc.assert_called_once_with("teacher_agreement_accepted", {"p_user_id": "teacher-1"})


def test_accepted_teacher_is_let_through(boundary):
    client, _, _, results = boundary
    results["teacher_agreement_accepted"] = True
    assert client.patch("/me/avatar", json={"avatar_id": "peeps-01"}, headers=HEADERS).status_code == 200


def test_students_are_never_asked(boundary):
    client, sb, profile, _ = boundary
    profile.update(role="student", classroom_id="class-1", removed_at=None,
                   password_reset_version=1, password_completed_version=1)
    assert client.patch("/me/avatar", json={"avatar_id": "peeps-01"}, headers=HEADERS).status_code == 200
    sb.rpc.assert_not_called()


def test_unaccepted_teacher_can_accept(boundary):
    client, sb, _, _ = boundary
    response = client.post("/me/teacher-agreement", json=ACCEPTANCE, headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == {"version": 1, "accepted_at": "2026-12-11T12:00:00+00:00"}
    assert response.headers["Cache-Control"] == "no-store"
    sb.rpc.assert_called_once_with("accept_teacher_agreement", {
        "p_user_id": "teacher-1", "p_version": 1, "p_body_sha256": V1_HASH,
    })


@pytest.mark.parametrize("result, status, detail", [
    ({"status": 409, "detail": "teacher_agreement_outdated"}, 409, "teacher_agreement_outdated"),
    ({"status": 403, "detail": "teachers_only"}, 403, "teachers_only"),
    (RuntimeError("down"), 503, "teacher_agreement_unavailable"),
])
def test_acceptance_refusals(boundary, result, status, detail):
    client, _, _, results = boundary
    results["accept_teacher_agreement"] = result
    response = client.post("/me/teacher-agreement", json=ACCEPTANCE, headers=HEADERS)
    assert response.status_code == status
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize("body", [
    {"version": 1, "text_sha256": "A" * 64},
    {"version": 1, "text_sha256": "abc"},
    {"version": 0, "text_sha256": V1_HASH},
])
def test_malformed_acceptance_is_not_sent_to_the_database(boundary, body):
    client, sb, _, _ = boundary
    assert client.post("/me/teacher-agreement", json=body, headers=HEADERS).status_code == 422
    sb.rpc.assert_not_called()
