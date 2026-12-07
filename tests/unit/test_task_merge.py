"""Слияние тасок (решение 07.12.2026) на отдельной тестовой PostgreSQL.

Таски сливаются в одну из них или в новую: кадры с файлами, ролики, вопросы, прогоны агента,
история и исполнители переезжают, слитые удаляются. Принятые кадры по выбору — в датасет оставшейся.
"""
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

url = os.environ.get("TEST_TASK_MERGE_DATABASE_URL")
if not url:
    pytest.skip("Нужна отдельная TEST_TASK_MERGE_DATABASE_URL", allow_module_level=True)
assert os.environ.get("DATABASE_URL") == url

from flask import Flask  # noqa: E402

from common import config  # noqa: E402
from common.auth import hash_token  # noqa: E402
from common.db import Base, SessionLocal, engine  # noqa: E402
from common.models import (  # noqa: E402
    AgentRun, AuthSession, Dataset, Image, Project, ProjectMember, Task, TaskEvent, TaskQuestion, TaskVideo, User,
)
from datasets_svc.task_routes import bp  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def schema():
    Base.metadata.create_all(engine)


@pytest.fixture
def scene():
    db = SessionLocal()
    project = Project(name="Слияние-тест", code=uuid.uuid4().hex[:20])
    db.add(project); db.flush()
    app = Flask(__name__)
    app.register_blueprint(bp)
    clients, users = {}, {}
    for role in ("admin", "editor"):
        token = uuid.uuid4().hex
        user = User(email=f"{token}@example.test", login=token, password_hash="test", display_name=role)
        db.add(user); db.flush()
        db.add_all([ProjectMember(project_id=project.id, user_id=user.id, role=role),
                    AuthSession(user_id=user.id, token_hash=hash_token(token),
                                expires_at=datetime.now(timezone.utc) + timedelta(days=1))])
        client = app.test_client()
        client.set_cookie("session", token)
        clients[role], users[role] = client, user
    old, other = Dataset(project_id=project.id, name="Старый", identifier="old"), \
        Dataset(project_id=project.id, name="Общий", identifier="common")
    db.add_all([old, other]); db.flush()
    a = Task(project_id=project.id, name="А", status="done", target_dataset_id=other.id)
    b = Task(project_id=project.id, name="Б", status="in_progress", target_dataset_id=old.id)
    c = Task(project_id=project.id, name="В", status="queued", target_dataset_name="В")
    a.assignees, b.assignees = [users["admin"]], [users["editor"]]
    db.add_all([a, b, c]); db.flush()
    video = TaskVideo(task_id=b.id, file_name="b.mp4", file_path="unused", mode="cut")
    db.add(video); db.flush()
    frames = {
        "a-accepted": Image(project_id=project.id, task_id=a.id, dataset_id=other.id, task_status="annotated",
                            file_name="a.jpg", file_path="unused"),
        "b-accepted": Image(project_id=project.id, task_id=b.id, dataset_id=old.id, task_status="annotated",
                            file_name="b1.jpg", file_path="unused", source_video_id=video.id),
        "b-new": Image(project_id=project.id, task_id=b.id, task_status="new", file_name="b2.jpg", file_path="unused"),
        "b-deleted": Image(project_id=project.id, task_id=b.id, task_status="deleted", dataset_before_delete=old.id,
                           file_name="b3.jpg", file_path="unused"),
    }
    db.add_all(frames.values()); db.flush()
    db.add_all([
        TaskQuestion(task_id=b.id, image_id=frames["b-new"].id, place="b2.jpg"),
        AgentRun(project_id=project.id, task_id=b.id, params={}, status="done"),
        TaskEvent(task_id=b.id, kind="images_added", payload={"added": 2}),
        TaskEvent(task_id=b.id, kind="status", payload={"status": "in_progress"}),
    ])
    db.commit()
    yield db, clients, project, (a, b, c), video, frames, (old, other)
    db.rollback()
    db.delete(project); db.commit()
    for user in users.values():
        db.delete(user)
    db.commit(); db.close()


def merge(client, project, **body):
    return client.post(f"/api/projects/{project.code}/tasks/merge", json=body)


def test_сливать_может_только_админ_и_не_закрытые(scene):
    db, clients, project, (a, b, c), *_ = scene
    ids = [str(a.id), str(b.id)]
    assert merge(clients["editor"], project, task_ids=ids, preview=True).status_code == 403
    assert merge(clients["admin"], project, task_ids=ids[:1], preview=True).status_code == 400
    c.status = "closed"; db.commit()
    res = merge(clients["admin"], project, task_ids=[str(a.id), str(c.id)], preview=True)
    assert res.status_code == 409 and res.json["code"] == "task_closed" and "«В»" in res.json["error"]


def test_предпросмотр_считает_кадры_ролики_и_принятое(scene):
    _db, clients, project, (a, b, _c), _video, _frames, (old, other) = scene
    res = merge(clients["admin"], project, task_ids=[str(a.id), str(b.id)], preview=True)
    assert res.status_code == 200, res.get_data(as_text=True)
    by_id = {t["id"]: t for t in res.json["tasks"]}
    assert by_id[str(b.id)] == {"id": str(b.id), "name": "Б", "status": "in_progress",
                                "frames": 2, "accepted": 1, "videos": 1}
    assert by_id[str(a.id)]["frames"] == 1 and by_id[str(a.id)]["videos"] == 0
    assert {(r["name"], r["n"]) for r in res.json["accepted"]} == {("Старый", 1), ("Общий", 1)}


def test_агент_по_таске_не_даёт_слить_и_ничего_не_меняет(scene):
    db, clients, project, (a, b, _c), *_ = scene
    db.add(AgentRun(project_id=project.id, task_id=b.id, params={}, status="running")); db.commit()
    res = merge(clients["admin"], project, task_ids=[str(a.id), str(b.id)], into=str(a.id), move_accepted=True)
    assert res.status_code == 409 and res.json["code"] == "agent_running"
    db.expire_all()
    assert db.get(Task, b.id) is not None


def test_слияние_в_таску_переносит_всё_и_принятые_в_её_датасет(scene):
    db, clients, project, (a, b, _c), video, frames, (old, other) = scene
    b_id = b.id
    with (TemporaryDirectory() as tmp, patch.object(config, "DATA_DIR", tmp),
          patch.object(config, "PROJECTS_DIR", str(Path(tmp) / "projects"))):
        source = Path(config.image_base_dir(project.id, b.id))
        for key in ("b-accepted", "b-new"):
            row = frames[key]
            full = source / "images" / f"{row.id}.jpg"
            thumb = source / "thumbs" / full.name
            full.parent.mkdir(parents=True, exist_ok=True); thumb.parent.mkdir(parents=True, exist_ok=True)
            full.write_bytes(b"frame"); thumb.write_bytes(b"thumb")
            row.file_path = str(full.relative_to(tmp))
        db.commit()
        # У «b-deleted» файла нет: переезжает записью, слияние не падает
        res = merge(clients["admin"], project, task_ids=[str(a.id), str(b.id)], into=str(a.id), move_accepted=True)
        assert res.status_code == 200, res.get_data(as_text=True)
        assert res.json == {"task_id": str(a.id), "frames": 3, "videos": 1, "moved": 1, "missing": 1}
        db.expire_all()
        target = Path(config.image_base_dir(project.id, a.id))
        for key in ("b-accepted", "b-new"):
            row = frames[key]
            assert row.task_id == a.id
            assert (Path(tmp) / row.file_path).read_bytes() == b"frame"
            assert (target / "thumbs" / f"{row.id}.jpg").read_bytes() == b"thumb"
            assert not (source / "images" / f"{row.id}.jpg").exists()
    assert db.get(Task, b_id) is None
    assert frames["b-deleted"].task_id == a.id and frames["b-deleted"].file_path == "unused"
    # Принятые — в датасет оставшейся, забракованное вернётся туда же
    assert {frames[k].dataset_id for k in ("a-accepted", "b-accepted")} == {other.id}
    assert frames["b-deleted"].dataset_before_delete == other.id
    assert a.target_dataset_id == other.id and a.status == "done"
    assert video.task_id == a.id
    assert db.query(TaskQuestion).filter_by(task_id=a.id).count() == 1
    assert db.query(AgentRun).filter_by(task_id=a.id).count() == 1
    kinds = [e.kind for e in db.query(TaskEvent).filter_by(task_id=a.id)]
    # История кадров переехала, смены состояния слитой — нет
    assert "images_added" in kinds and "status" not in kinds and "tasks_merged" in kinds
    assert {u.display_name for u in a.assignees} == {"admin", "editor"}


def test_слияние_в_новую_таску_оставляет_принятые_на_месте(scene):
    db, clients, project, (a, b, c), video, frames, (old, other) = scene
    ids = [str(a.id), str(b.id), str(c.id)]
    old_ids = [a.id, b.id, c.id]
    assert merge(clients["admin"], project, task_ids=ids, into=None, name="  ").status_code == 400
    res = merge(clients["admin"], project, task_ids=ids, into=None, name="Сводная",
                target_dataset_name="Сводный датасет", move_accepted=False)
    assert res.status_code == 200, res.get_data(as_text=True)
    db.expire_all()
    new = db.get(Task, uuid.UUID(res.json["task_id"]))
    assert new.name == "Сводная" and new.status == "in_progress"
    assert new.target_dataset_id is None and new.target_dataset_name == "Сводный датасет"
    assert all(db.get(Task, tid) is None for tid in old_ids)
    assert frames["a-accepted"].dataset_id == other.id and frames["b-accepted"].dataset_id == old.id
    assert all(f.task_id == new.id for f in frames.values())
    # Новый датасет без переноса не создаётся — его заведёт первое «Готово»
    assert db.query(Dataset).filter_by(project_id=project.id).count() == 2
    created = db.query(TaskEvent).filter_by(task_id=new.id, kind="created").one()
    assert sorted(created.payload["assignees"]) == ["admin", "editor"]
