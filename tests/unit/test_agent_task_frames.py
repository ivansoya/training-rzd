"""Агент на таске, где часть кадров уже размечена: настоящий отбор и запись прогона на отдельной PostgreSQL.

Модель подменена: на каждый кадр она «находит» одну и ту же рамку. Проверяется, что прогон берёт только
новые кадры (и в блоке файлов, и в нарезанном ролике), не меняет размеченные, пустые, отложенные и
забракованные кадры и не трогает ручные рамки, а в ролике на разметку пропускает кадры с работой человека.
"""
import os
import uuid

import pytest

url = os.environ.get("TEST_AGENT_FRAMES_DATABASE_URL")
if not url:
    pytest.skip("Нужна отдельная TEST_AGENT_FRAMES_DATABASE_URL", allow_module_level=True)
assert os.environ.get("DATABASE_URL") == url

from sqlalchemy import select

from common.db import Base, SessionLocal, engine
from common.models import (AgentRun, Annotation, AugGraph, AugGraphVersion, Image, LabelClass, Project, Task,
                           TaskVideo, User, VideoAnnotation)
from training_svc import agent_runner

HUMAN = {"x": 300, "y": 300, "w": 100, "h": 80}
FOUND = [{"cls": "вагон", "conf": 0.9, "box": (10, 10, 50, 40)}]


class Model:
    """Вместо графа и карты: каждый кадр «находит» FOUND сразу."""

    def __init__(self):
        self.seen = []

    def frame(self, key, path, picture, name, segment, handle, trace=None):
        self.seen.append(name)
        handle(key, [dict(d) for d in FOUND])

    def flush(self):
        pass


@pytest.fixture
def scene():
    Base.metadata.create_all(engine)
    db = SessionLocal()
    key = uuid.uuid4().hex
    user = User(email=f"{key}@test.invalid", login=key, display_name="Тест", password_hash="test")
    project = Project(name="test-agent-frames", code=key[:20])
    db.add_all([user, project]); db.flush()
    task = Task(project_id=project.id, name="test-agent-frames", status="in_progress", created_by=user.id)
    graph = AugGraph(name=key, kind="agent", owner_id=user.id)
    cls = LabelClass(project_id=project.id, name="Вагон", class_index=0, color="#f0bd58")
    db.add_all([task, graph, cls]); db.flush()
    version = AugGraphVersion(graph_id=graph.id, version=1, digest=key, doc={"nodes": [], "edges": []})
    cut = TaskVideo(task_id=task.id, file_name="cut.mp4", file_path="unused", mode="cut")
    db.add_all([version, cut]); db.flush()
    images = {}
    for name, status, video in [("new", "new", None), ("new-human", "new", None), ("annotated", "annotated", None),
                                ("empty", "empty", None), ("skipped", "skipped", None), ("deleted", "deleted", None),
                                ("cut-new", "new", cut), ("cut-annotated", "annotated", cut)]:
        images[name] = Image(task_id=task.id, project_id=project.id, source_video_id=video and video.id,
                             file_name=name + ".jpg", file_path="unused", width=800, height=500, task_status=status)
    db.add_all(images.values()); db.flush()
    for name in ("new-human", "annotated", "cut-annotated"):
        db.add(Annotation(image_id=images[name].id, class_id=cls.id, ann_type="bbox", geometry=dict(HUMAN),
                          source="human", pending=False))
    db.commit()
    yield db, user, project, task, graph, version, cls, cut, images
    db.rollback()
    db.delete(project); db.commit()
    db.delete(graph); db.delete(user); db.commit()
    db.close()


def boxes(db, image):
    return sorted((a.source, a.pending, tuple(sorted(a.geometry.items())))
                  for a in db.execute(select(Annotation).where(Annotation.image_id == image.id)).scalars())


def test_прогон_по_кадрам_берёт_только_новые_и_не_трогает_ручные_рамки(scene):
    db, user, project, task, graph, version, cls, cut, images = scene
    run = AgentRun(project_id=project.id, task_id=task.id, graph_id=graph.id, version_id=version.id,
                   created_by=user.id, params={"mode": "frames", "sources": ["files", str(cut.id)]})
    db.add(run); db.commit()
    before = {name: (im.task_status, boxes(db, im)) for name, im in images.items()}

    ids = agent_runner.frames(db, run)
    assert sorted(name for _, name in ids) == ["cut-new.jpg", "new-human.jpg", "new.jpg"]
    model = Model()
    agent_runner._frames(db, run, ids, model, {"вагон": str(cls.id)}, lambda _stats: None)
    assert sorted(model.seen) == ["cut-new.jpg", "new-human.jpg", "new.jpg"]

    for name, im in images.items():
        db.refresh(im)
        status, was = before[name]
        if name in ("new", "cut-new"):
            assert boxes(db, im) == [("model", True, (("h", 40.0), ("w", 50.0), ("x", 10.0), ("y", 10.0)))], name
        elif name == "new-human":
            # Ручная рамка на месте и не изменилась, рядом — рамка агента на проверку
            assert ("human", False, tuple(sorted(HUMAN.items()))) in boxes(db, im)
            assert len(boxes(db, im)) == 2
        else:
            assert (im.task_status, boxes(db, im)) == (status, was), name


def test_повторный_прогон_не_задевает_кадр_размеченный_между_прогонами(scene):
    db, user, project, task, graph, version, cls, cut, images = scene
    run = AgentRun(project_id=project.id, task_id=task.id, graph_id=graph.id, version_id=version.id,
                   created_by=user.id, params={"mode": "frames", "sources": ["files"]})
    db.add(run); db.commit()
    ids = agent_runner.frames(db, run)
    # Человек успел разметить кадр после отбора, но до записи агента: прогон его пропускает
    images["new"].task_status = "annotated"
    db.add(Annotation(image_id=images["new"].id, class_id=cls.id, ann_type="bbox", geometry=dict(HUMAN),
                      source="human", pending=False))
    images["new"].annotations_rev = (images["new"].annotations_rev or 0) + 1
    db.commit()
    agent_runner._frames(db, run, ids, Model(), {"вагон": str(cls.id)}, lambda _stats: None)
    db.refresh(images["new"])
    assert images["new"].task_status == "annotated"
    assert boxes(db, images["new"]) == [("human", False, tuple(sorted(HUMAN.items())))]


def test_ролик_на_разметку_пропускает_кадры_с_работой_человека(scene):
    db, user, project, task, graph, version, cls, cut, images = scene
    video = TaskVideo(task_id=task.id, file_name="annotate.mp4", file_path="unused", mode="annotate",
                      frame_count=101, empty_frames=[50])
    db.add(video); db.flush()
    db.add(VideoAnnotation(video_id=video.id, track_id=None, frame_no=25, class_id=cls.id, ann_type="bbox",
                           geometry=dict(HUMAN), source="human", pending=False))
    db.add(VideoAnnotation(video_id=video.id, track_id=None, frame_no=75, class_id=cls.id, ann_type="bbox",
                           geometry=dict(HUMAN), source="model", pending=True))   # на проверке — не занят
    run = AgentRun(project_id=project.id, task_id=task.id, graph_id=graph.id, version_id=version.id,
                   created_by=user.id, params={"mode": "annotate", "step": 25, "videos": [str(video.id)]})
    db.add(run); db.commit()
    [(got, frames)] = agent_runner._video_plan(db, run, "annotate")
    assert got.id == video.id
    assert frames == [0, 75, 100]
