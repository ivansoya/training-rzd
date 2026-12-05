"""Скрытие карточки с доски тасок (решение 04.12.2026) на отдельной тестовой PostgreSQL.

Скрытая руками таска лежит в «Скрытых» своей колонки для всех, пока не сменит состояние.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

url = os.environ.get("TEST_TASK_HIDE_DATABASE_URL")
if not url:
    pytest.skip("Нужна отдельная TEST_TASK_HIDE_DATABASE_URL", allow_module_level=True)
assert os.environ.get("DATABASE_URL") == url

from flask import Flask  # noqa: E402

from common.auth import hash_token  # noqa: E402
from common.db import Base, SessionLocal, engine  # noqa: E402
from common.models import AuthSession, Project, ProjectMember, Task, TaskEvent, User  # noqa: E402
from datasets_svc.task_routes import bp  # noqa: E402


@pytest.fixture(scope="module")
def scene():
    Base.metadata.create_all(engine)
    db = SessionLocal()
    project = Project(name="Скрытие-тест", code=uuid.uuid4().hex[:20])
    db.add(project); db.flush()
    app = Flask(__name__)
    app.register_blueprint(bp)
    clients = {}
    for role in ("admin", "viewer"):
        token = uuid.uuid4().hex
        user = User(email=f"{token}@example.test", login=token, password_hash="test", display_name=role)
        db.add(user); db.flush()
        db.add_all([ProjectMember(project_id=project.id, user_id=user.id, role=role),
                    AuthSession(user_id=user.id, token_hash=hash_token(token),
                                expires_at=datetime.now(timezone.utc) + timedelta(days=1))])
        client = app.test_client()
        client.set_cookie("session", token)
        clients[role] = client
    task = Task(project_id=project.id, name="Таска", target_dataset_name="Таска")
    db.add(task); db.commit()
    yield db, clients, project, task
    db.close()


def card(client, project, task):
    res = client.get(f"/api/projects/{project.code}/tasks")
    assert res.status_code == 200, res.get_data(as_text=True)
    return next(t for t in res.json["tasks"] if t["id"] == str(task.id))


def test_зритель_скрыть_не_может(scene):
    db, clients, project, task = scene
    assert clients["viewer"].post(f"/api/tasks/{task.id}/hide").status_code == 403
    assert card(clients["viewer"], project, task)["hidden"] is None


def test_скрытая_до_смены_состояния_и_не_поднимается_в_колонке(scene):
    db, clients, project, task = scene
    admin = clients["admin"]
    before = card(admin, project, task)
    assert before["hidden"] is None

    res = admin.post(f"/api/tasks/{task.id}/hide")
    assert res.status_code == 200, res.get_data(as_text=True)
    hidden = card(admin, project, task)
    # Видно всем, не только скрывшему
    assert hidden["hidden"] and card(clients["viewer"], project, task)["hidden"] == hidden["hidden"]
    assert hidden["hidden"] > hidden["status_at"]
    # Скрытие — не работа над таской: место в колонке прежнее
    assert hidden["last_at"] == before["last_at"]
    # В истории осталось событием
    assert db.query(TaskEvent).filter_by(task_id=task.id, kind="hidden").count() == 1

    res = admin.post(f"/api/tasks/{task.id}/status", json={"status": "in_progress"})
    assert res.status_code == 200, res.get_data(as_text=True)
    assert card(admin, project, task)["hidden"] is None
