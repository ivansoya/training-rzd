"""Файл собранного набора: превью для плитки и кеш браузера, без рабочей БД."""
from io import BytesIO
from types import SimpleNamespace
import uuid

import pytest
from flask import Flask
from PIL import Image

from dataprep_svc import routes


@pytest.fixture
def client(tmp_path, monkeypatch):
    (tmp_path / "images" / "train").mkdir(parents=True)
    Image.new("RGB", (2688, 1520), (90, 140, 60)).save(tmp_path / "images" / "train" / "a.jpg", "JPEG", quality=95)
    project = SimpleNamespace(id=uuid.uuid4())
    tset = SimpleNamespace(id=uuid.uuid4(), project_id=project.id, status="ready")
    db = SimpleNamespace(get=lambda cls, key: tset, close=lambda: None)
    monkeypatch.setattr(routes, "_resolve", lambda code, needed="viewer": (db, project, SimpleNamespace(), None))
    monkeypatch.setattr(routes.config, "trainset_dir", lambda project_id, set_id: str(tmp_path))
    app = Flask(__name__)
    app.register_blueprint(routes.bp)
    with app.test_client() as c:
        c.tset = tset
        yield c


def url(c, extra=""):
    return f"/api/projects/x/trainsets/{c.tset.id}/file?path=images/train/a.jpg{extra}"


def test_плитка_получает_превью_а_не_образец(client, tmp_path):
    full = (tmp_path / "images" / "train" / "a.jpg").stat().st_size
    got = client.get(url(client, "&thumb=1"))
    assert got.status_code == 200
    assert got.headers["Content-Type"] == "image/jpeg"
    with Image.open(BytesIO(got.data)) as small:
        assert small.size == (320, 181)
    assert len(got.data) * 5 < full


def test_просмотр_получает_образец_целиком(client, tmp_path):
    got = client.get(url(client))
    assert got.status_code == 200
    assert got.data == (tmp_path / "images" / "train" / "a.jpg").read_bytes()
    got.close()


def test_файлы_готового_набора_кешируются_навсегда(client):
    for extra in ("", "&thumb=1"):
        got = client.get(url(client, extra))
        assert got.headers["Cache-Control"] == "private, max-age=31536000, immutable"
        got.close()


def test_файлы_собираемого_набора_не_кешируются(client):
    client.tset.status = "building"
    got = client.get(url(client, "&thumb=1"))
    assert got.status_code == 200
    assert "immutable" not in got.headers.get("Cache-Control", "")


def test_путь_наружу_и_для_превью_отвергается(client):
    got = client.get(f"/api/projects/x/trainsets/{client.tset.id}/file?path=../secret&thumb=1")
    assert got.status_code == 404
