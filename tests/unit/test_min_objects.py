"""Порог мелких объектов (``training_svc/min_objects.py``) — числами и на настоящем ``YOLODataset``.

Порог меряет меньшую сторону объекта в пикселях кадра, уже приведённого к
входу модели. Ловится здесь то, что на обучении видно только по метрикам:
ушёл не тот объект, закраска стёрла соседа, испорчен кадр в буфере загрузчика,
проверка считается по другим правилам, чем обучение.
"""
import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from training_svc import min_objects, trainer  # noqa: E402

W, H = 320, 180
BG = 200
CFG = {"px": 16, "paint": True, "val": True}


def box(x0, y0, x1, y1):
    """Рамка в пикселях → xywh в долях кадра."""
    return [(x0 + x1) / 2 / W, (y0 + y1) / 2 / H, (x1 - x0) / W, (y1 - y0) / H]


def ring(*pts):
    return np.asarray(pts, np.float32) / (W, H)


def label(boxes, rings=None):
    return {
        "img": np.full((H, W, 3), BG, np.uint8),
        "cls": np.arange(len(boxes), dtype=np.float32).reshape(-1, 1),
        "bboxes": np.asarray(boxes, np.float32).reshape(-1, 4),
        "segments": rings if rings is not None else [],
        "normalized": True, "bbox_format": "xywh",
    }


def classes(got):
    return got["cls"].reshape(-1).astype(int).tolist()


# --------------------------------------------------------------------------- #
# Что уходит
# --------------------------------------------------------------------------- #
def test_меньше_порога_уходит_а_ровно_в_порог_остаётся():
    got = min_objects.apply(label([box(10, 10, 25, 60), box(100, 10, 116, 26), box(200, 50, 260, 70)]), CFG)
    assert classes(got) == [1, 2]
    assert len(got["bboxes"]) == 2


def test_меряется_меньшая_сторона_а_не_площадь():
    # 10 × 120: площадь как у квадрата 35 × 35, но тоньше ячейки P3 вдвое
    got = min_objects.apply(label([box(50, 20, 60, 140)]), CFG)
    assert classes(got) == []


def test_без_порога_и_без_объектов_кадр_тот_же():
    lab = label([box(10, 10, 12, 12)])
    assert min_objects.apply(lab, None) is lab
    empty = label([])
    assert min_objects.apply(empty, CFG) is empty
    assert classes(min_objects.apply(label([box(0, 0, 40, 40)]), CFG)) == [0]


def test_контуры_уходят_вместе_со_своими_объектами():
    rings = [ring((10, 10), (20, 10), (20, 20)), ring((100, 50), (200, 50), (200, 150)), ring((5, 150), (14, 150), (14, 170))]
    boxes = [box(10, 10, 20, 20), box(100, 50, 200, 150), box(5, 150, 14, 170)]
    got = min_objects.apply(label(boxes, rings), CFG)
    assert classes(got) == [1]
    assert len(got["segments"]) == 1 and np.allclose(got["segments"][0], rings[1])


# --------------------------------------------------------------------------- #
# Закраска
# --------------------------------------------------------------------------- #
def test_мелкая_рамка_закрашивается_серым_остальное_нетронуто():
    got = min_objects.apply(label([box(10, 10, 20, 20), box(100, 50, 200, 150)]), CFG)
    img = got["img"]
    assert (img[15, 15] == min_objects.GRAY).all()
    assert (img[100, 150] == BG).all()     # внутри оставшегося
    assert (img[170, 300] == BG).all()     # фон вдали
    assert (img[10:20, 10:20] == min_objects.GRAY).all()


def test_без_закраски_пиксели_остаются():
    lab = label([box(10, 10, 20, 20)])
    got = min_objects.apply(lab, {"px": 16, "paint": False})
    assert classes(got) == []
    assert (got["img"] == BG).all()


def test_контур_закрашивается_по_контуру_а_не_по_рамке():
    tri = ring((10, 10), (24, 10), (10, 24))
    got = min_objects.apply(label([box(10, 10, 24, 24)], [tri]), CFG)
    img = got["img"]
    assert (img[12, 12] == min_objects.GRAY).all()
    assert (img[23, 23] == BG).all()       # в рамке, но далеко за гипотенузой


def test_мелкий_объект_на_крупном_не_стирает_крупный():
    person, vest = box(100, 40, 160, 170), box(120, 80, 132, 92)
    got = min_objects.apply(label([person, vest]), CFG)
    assert classes(got) == [0]
    assert (got["img"] == BG).all()        # жилет целиком на человеке — красить нечего


def test_кадр_в_буфере_загрузчика_не_портится():
    lab = label([box(10, 10, 20, 20)])
    original = lab["img"]
    got = min_objects.apply(lab, CFG)
    assert got["img"] is not original
    assert (original == BG).all()


# --------------------------------------------------------------------------- #
# Параметры запуска
# --------------------------------------------------------------------------- #
def test_умолчание_16_px_закраска_и_проверка():
    assert trainer.min_object_params({}) == {"min_object": 16, "min_object_mode": "paint", "min_object_val": True}


def test_ноль_выключает_порог_целиком():
    got = trainer.min_object_params({"min_object": 0, "min_object_mode": "drop", "min_object_val": False})
    assert got == {"min_object": 0}
    assert trainer.min_object_of(got) is None


def test_обучение_до_порога_продолжается_без_него():
    assert trainer.min_object_of({"epochs": 100, "imgsz": 960}) is None


def test_порог_для_загрузчика_из_запроса():
    got = trainer.filter_params({"min_object": "12", "min_object_mode": "drop", "min_object_val": "false"})
    assert trainer.min_object_of(got) == {"px": 12, "paint": False, "val": False}


def test_пределы_и_неизвестный_режим():
    assert trainer.filter_params({"min_object": 999})["min_object"] == 256
    assert "min_object_mode" not in trainer.filter_params({"min_object_mode": "blur"})
    assert "min_object" not in trainer.train_overrides(trainer.filter_params({"min_object": 16}))


# --------------------------------------------------------------------------- #
# Настоящий YOLODataset
# --------------------------------------------------------------------------- #
FRAME_W, FRAME_H, IMGSZ = 640, 360, 320


@pytest.fixture
def dataset(tmp_path):
    """Два кадра 640×360: крупный объект 120 × 120 и мелкий 24 × 24 — при входе 320 это 60 и 12 px."""
    pytest.importorskip("ultralytics")
    from ultralytics.cfg import get_cfg
    from ultralytics.data.build import build_yolo_dataset

    images, labels = tmp_path / "images" / "val", tmp_path / "labels" / "val"
    images.mkdir(parents=True)
    labels.mkdir(parents=True)
    for k in range(2):
        img = np.zeros((FRAME_H, FRAME_W, 3), np.uint8)
        cv2.rectangle(img, (100, 100), (219, 219), (0, 255, 0), -1)
        cv2.rectangle(img, (400, 200), (423, 223), (0, 0, 255), -1)
        cv2.imwrite(str(images / f"{k}.png"), img)
        lines = [f"0 {160 / FRAME_W} {160 / FRAME_H} {120 / FRAME_W} {120 / FRAME_H}",
                 f"1 {412 / FRAME_W} {212 / FRAME_H} {24 / FRAME_W} {24 / FRAME_H}"]
        (labels / f"{k}.txt").write_text("\n".join(lines) + "\n")
    off = dict(trainer.DISABLED_AUG)
    off.pop("auto_augment")
    cfg = get_cfg(overrides={"task": "detect", "imgsz": IMGSZ, "cache": False, **off})
    trainer._disable_builtin_albumentations()
    data = {"names": {0: "a", 1: "b"}, "nc": 2, "channels": 3}
    return build_yolo_dataset(cfg, str(images), 2, data, mode="val", stride=32)


def test_на_настоящем_датасете_мелкий_уходит_и_закрашен(dataset):
    from training_svc.progress import MagYOLODataset

    plain = dataset.get_image_and_label(0)
    assert len(plain["cls"]) == 2
    min_objects.attach(dataset, MagYOLODataset, CFG)
    got = dataset.get_image_and_label(0)
    assert got["cls"].reshape(-1).tolist() == [0]
    assert len(got["instances"].bboxes) == 1
    img = got["img"]
    assert img.shape[:2] == (FRAME_H * IMGSZ // FRAME_W, IMGSZ)
    assert (img[106, 206] == min_objects.GRAY).all()     # центр мелкого — серый
    assert img[80, 80, 1] > 200                          # крупный — зелёный, как был


def test_проверка_получает_порог_только_по_выбору(dataset, monkeypatch):
    from ultralytics.data.dataset import YOLODataset

    from training_svc import progress

    monkeypatch.setattr(progress, "MIN_OBJECT", {"px": 16, "paint": True, "val": False})
    assert type(progress._with_min_object(dataset, "val")) is YOLODataset
    monkeypatch.setattr(progress, "MIN_OBJECT", {"px": 16, "paint": True, "val": True})
    assert type(progress._with_min_object(dataset, "val")) is progress.MagYOLODataset
    assert dataset.min_object["px"] == 16
    monkeypatch.setattr(progress, "MIN_OBJECT", False)
    assert progress.validator_for("segment").__name__ == "MagSegmentationValidator"


def test_порог_и_онлайн_граф_на_одном_датасете(dataset):
    from training_svc import online_aug
    from training_svc.progress import MagYOLODataset

    doc = {
        "nodes": [{"id": "src", "type": "source"},
                  {"id": "f", "type": "flow", "params": {"ops": [{"op": "YoloHSV", "args": {}, "chance": 1.0}]}},
                  {"id": "out", "type": "output"}],
        "edges": [{"from": "src", "out": "out", "to": "f", "in": "in"},
                  {"from": "f", "out": "out", "to": "out", "in": "in"}],
    }
    online_aug.attach(dataset, MagYOLODataset, {"doc": doc, "min_visibility": 0.0})
    min_objects.attach(dataset, MagYOLODataset, CFG)
    got = dataset.get_image_and_label(1)
    assert got["cls"].reshape(-1).tolist() == [0]
