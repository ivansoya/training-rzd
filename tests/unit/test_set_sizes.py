"""Размеры объектов набора для порога мелких объектов (``samples.object_sizes``, маршрут ``…/sizes``).

Окно запуска обучения считает по этой гистограмме «уйдёт столько-то» при
любом входе. Ловится здесь расхождение с загрузчиком обучения: другая сторона
объекта, другая длинная сторона кадра, контур, измеренный не охватом.
"""
import json
import math
from types import SimpleNamespace
import uuid

import pytest
from flask import Flask
from PIL import Image

from dataprep_svc import routes
from dataprep_svc.samples import SIZE_OCTAVES, SIZE_STEPS, object_sizes, sides_of, size_bin


def test_рамка_меряется_меньшей_стороной_в_долях_длинной():
    got = sides_of("0 0.5 0.5 0.1 0.2\n", 1920, 1080)
    # 192 × 216 px → меньшая 192, длинная сторона кадра 1920
    assert got == [(0, pytest.approx(0.1))]


def test_контур_меряется_охватом_точек():
    got = sides_of("3 0.1 0.1 0.3 0.1 0.3 0.4\n", 1920, 1080)
    # охват 384 × 324 px
    assert got == [(3, pytest.approx(324 / 1920))]


def test_битые_строки_пропускаются():
    assert sides_of("x 0.1 0.1 0.1 0.1\n1 0.1\n2 0.1 0.2 0.3 0.4 0.5\n", 100, 100) == []


def test_ступени_гистограммы():
    bins = SIZE_OCTAVES * SIZE_STEPS
    assert size_bin(0) == 0 and size_bin(1.0) == bins - 1 and size_bin(1e-9) == 0
    # 16 px при входе 640 — та же ступень, что считает окно
    assert size_bin(16 / 640) == math.floor((math.log2(16 / 640) + SIZE_OCTAVES) * SIZE_STEPS)
    shares = [0.001, 0.01, 0.02, 0.025, 0.1, 0.5]
    assert [size_bin(s) for s in shares] == sorted(size_bin(s) for s in shares)


def test_гистограмма_по_классам_и_размеры_кадров():
    rows = [{"file": "a"}, {"file": "b"}, {"file": "broken"}]
    data = {"a": (1920, 1080, "0 0.5 0.5 0.01 0.02\n1 0.5 0.5 0.2 0.2\n"),
            "b": (1920, 1080, "0 0.5 0.5 0.05 0.05\n"), "broken": None}
    got = object_sizes(rows, lambda row: data[row["file"]])
    assert got["frames"] == [{"w": 1920, "h": 1080, "frames": 2}]
    assert sum(got["classes"]["0"]) == 2 and sum(got["classes"]["1"]) == 1
    assert got["classes"]["0"][size_bin(19.2 / 1920)] == 1


def test_карточки_вида_разметки_считают_рамки_и_контуры():
    ann = lambda kind: SimpleNamespace(ann_type=kind)  # noqa: E731
    # Сегментация: в отборе только контуры, рамки посчитаны как «не того рода»
    seg = SimpleNamespace(ann_type="polygon", wrong_kind=3, anns={1: [ann("polygon"), ann("polygon")], 2: [ann("polygon")]})
    assert routes._kinds(seg) == {"bbox": 3, "polygon": 3}
    # Рамки: годится всё, контуры идут описанным прямоугольником
    det = SimpleNamespace(ann_type="bbox", wrong_kind=0, anns={1: [ann("polygon"), ann("bbox"), ann(None)]})
    assert routes._kinds(det) == {"bbox": 2, "polygon": 1}


@pytest.fixture
def client(tmp_path, monkeypatch):
    (tmp_path / "images" / "train").mkdir(parents=True)
    (tmp_path / "labels" / "train").mkdir(parents=True)
    Image.new("RGB", (2560, 1080)).save(tmp_path / "images" / "train" / "a.jpg")
    (tmp_path / "labels" / "train" / "a.txt").write_text("0 0.5 0.5 0.004 0.02\n1 0.3 0.3 0.1 0.2\n")
    manifest = tmp_path / "manifest.jsonl"
    manifest.write_text(json.dumps({"file": "images/train/a.jpg", "split": "train", "objects": 2, "classes": [0, 1]}) + "\n")
    project = SimpleNamespace(id=uuid.uuid4())
    tset = SimpleNamespace(id=uuid.uuid4(), project_id=project.id, status="ready")
    db = SimpleNamespace(get=lambda cls, key: tset, close=lambda: None)
    monkeypatch.setattr(routes, "_resolve", lambda code, needed="viewer": (db, project, SimpleNamespace(), None))
    monkeypatch.setattr(routes.config, "trainset_dir", lambda project_id, set_id: str(tmp_path))
    monkeypatch.setattr(routes.config, "trainset_manifest", lambda project_id, set_id: str(manifest))
    palette = [{"export_id": 0, "name": "Человек", "color": "#e5484d"}, {"export_id": 1, "name": "Автомобиль", "color": "#0090ff"},
               {"export_id": 2, "name": "Борщевик", "color": "#46a758"}]
    monkeypatch.setattr(routes, "_palette", lambda db, project, tset: (palette, []))
    app = Flask(__name__)
    app.register_blueprint(routes.bp)
    with app.test_client() as c:
        c.tset, c.root = tset, tmp_path
        yield c


def test_маршрут_отдаёт_классы_набора_и_кеширует(client):
    got = client.get(f"/api/projects/x/trainsets/{client.tset.id}/sizes")
    assert got.status_code == 200
    body = got.get_json()
    assert body["octaves"] == SIZE_OCTAVES and body["steps"] == SIZE_STEPS
    assert body["frames"] == [{"w": 2560, "h": 1080, "frames": 1}]
    names = [c["name"] for c in body["classes"]]
    assert names == ["Человек", "Автомобиль", "Борщевик"]
    # Человек: 10,24 × 21,6 px на кадре 2560 → доля 10,24 / 2560
    assert body["classes"][0]["hist"][size_bin(10.24 / 2560)] == 1
    assert body["classes"][2]["hist"] == []
    assert (client.root / "object-sizes.json").is_file()


def test_несобранный_набор_мерить_нечего(client):
    client.tset.status = "building"
    got = client.get(f"/api/projects/x/trainsets/{client.tset.id}/sizes")
    assert got.status_code == 409
