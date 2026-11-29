"""Запуск обучения: режим аугментаций на лету, на отдельной тестовой PostgreSQL.

Решение 29.11.2026: на лету — одно из трёх (YOLO, онлайн-граф, ничего), и на
наборе с графом тоже; онлайн — только граф с одним «Источником».
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

url = os.environ.get("TEST_TRAIN_ROUTE_DATABASE_URL")
if not url:
    pytest.skip("Нужна отдельная TEST_TRAIN_ROUTE_DATABASE_URL", allow_module_level=True)
assert os.environ.get("DATABASE_URL") == url

from flask import Flask  # noqa: E402

from common.auth import hash_token  # noqa: E402
from common.db import Base, SessionLocal, engine  # noqa: E402
from common.models import (  # noqa: E402
    AugGraph, AugGraphVersion, AuthSession, Project, ProjectMember, TrainSet,
    TrainSetFeed, User,
)
from training_svc.routes import bp  # noqa: E402


def doc(*ops, sources=1):
    nodes = [{"id": f"src{k}", "type": "source"} for k in range(sources)]
    nodes += [{"id": "f", "type": "flow", "params": {"ops": [
        {"op": op, "args": {}, "chance": 1.0} for op in ops]}},
        {"id": "out", "type": "output"}]
    edges = [{"from": f"src{k}", "out": "out", "to": "f", "in": "in"} for k in range(sources)]
    edges.append({"from": "f", "out": "out", "to": "out", "in": "in"})
    return {"nodes": nodes, "edges": edges}


@pytest.fixture(scope="module")
def scene():
    Base.metadata.create_all(engine)
    db = SessionLocal()
    token = uuid.uuid4().hex
    user = User(email=f"{token}@example.test", login=token, password_hash="test", display_name="Тест")
    project = Project(name="Искра-тест", code=token[:20])
    db.add_all([user, project]); db.flush()
    db.add_all([ProjectMember(project_id=project.id, user_id=user.id, role="admin"),
                AuthSession(user_id=user.id, token_hash=hash_token(token),
                            expires_at=datetime.now(timezone.utc) + timedelta(days=1))])

    versions = {}
    for name, graph_doc in (("good", doc("YoloMosaic", "YoloAffine")),
                            ("two", doc("YoloHSV", sources=2)),
                            ("paste", doc("YoloCopyPaste"))):
        graph = AugGraph(owner_id=user.id, kind="aug", name=f"{name}-{token[:6]}")
        db.add(graph); db.flush()
        version = AugGraphVersion(graph_id=graph.id, version=1, doc=graph_doc, digest=name)
        db.add(version); db.flush()
        versions[name] = version

    def train_set(name, kind, graph=None):
        row = TrainSet(project_id=project.id, name=name, kind=kind, status="ready",
                       spec={}, split_mode="balanced", val_ratio=0.2, seed=1, dir_path="x")
        db.add(row); db.flush()
        db.add(TrainSetFeed(set_id=row.id, part="train", position=0, feed="train",
                            graph_version_id=graph.id if graph else None,
                            source_node="src0" if graph else ""))
        return row

    sets = {
        "plain": train_set("plain", "polygon"),
        "copies": train_set("copies", "polygon", versions["good"]),
        "boxes": train_set("boxes", "bbox"),
    }
    db.commit()
    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()
    client.set_cookie("session", token)
    yield client, project, sets, versions
    db.close()


def start(client, project, tset, params, model="yolo26n-seg"):
    return client.post(f"/api/projects/{project.code}/runs",
                       json={"set_id": str(tset.id), "model": model, "params": params})


def test_онлайн_граф_с_одним_источником_запускается(scene):
    client, project, sets, versions = scene
    got = start(client, project, sets["plain"],
                {"augment_mode": "online", "aug_graph": str(versions["good"].id),
                 "mosaic": 1.0, "fliplr": 0.5, "epochs": 2})
    assert got.status_code == 202, got.text
    params = client.get(f"/api/projects/{project.code}/runs/{got.json['id']}").json
    assert params["params"]["augment_mode"] == "online"
    assert params["params"]["aug_graph"] == str(versions["good"].id)
    assert params["params"]["graph_close_mosaic"] == 10
    assert "mosaic" not in params["params"] and "fliplr" not in params["params"]
    assert params["aug_graph"]["version"] == 1 and params["aug_graph"]["name"].startswith("good-")


def test_граф_с_двумя_источниками_онлайн_нельзя(scene):
    client, project, sets, versions = scene
    got = start(client, project, sets["plain"],
                {"augment_mode": "online", "aug_graph": str(versions["two"].id)})
    assert got.status_code == 400 and "одним «Источником»" in got.json["error"]


def test_неизвестный_граф_онлайн(scene):
    client, project, sets, _ = scene
    got = start(client, project, sets["plain"],
                {"augment_mode": "online", "aug_graph": str(uuid.uuid4())})
    assert got.status_code == 404


def test_copy_paste_на_наборе_рамок_онлайн_нельзя(scene):
    client, project, sets, versions = scene
    got = start(client, project, sets["boxes"],
                {"augment_mode": "online", "aug_graph": str(versions["paste"].id)}, model="yolo26n")
    assert got.status_code == 400 and "контуру" in got.json["error"]


@pytest.mark.parametrize("sent, want", [("yolo", "yolo"), ("graph", "off"), (None, "yolo"),
                                        ("off", "off")])
def test_на_наборе_с_копиями_графа_выбирается_режим(scene, sent, want):
    client, project, sets, versions = scene
    params = {"mosaic": 0.7}
    if sent:
        params["augment_mode"] = sent
    got = start(client, project, sets["copies"], params)
    assert got.status_code == 202, got.text
    stored = client.get(f"/api/projects/{project.code}/runs/{got.json['id']}").json["params"]
    assert stored["augment_mode"] == want
    assert "aug_graph" not in stored
    if want == "yolo":
        assert stored["mosaic"] == 0.7
