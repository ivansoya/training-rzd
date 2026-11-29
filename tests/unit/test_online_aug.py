"""Онлайн-граф в загрузчике ultralytics (``training_svc/online_aug.py``).

Настоящий ``YOLODataset`` над крошечным набором на диске: объекты нарисованы
своим цветом по своему контуру, и после графа контур из ``instances`` обязан
лежать на пикселях своего цвета. Это и есть обещание онлайн-графа: те же
точные контуры, что у сборки, но на каждой эпохе свои.
"""
import copy
import random

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
pytest.importorskip("ultralytics")

from training_svc import online_aug, trainer  # noqa: E402

FRAME_W, FRAME_H = 640, 360
IMGSZ = 320
# BGR: класс 0 — красный, класс 1 — зелёный.
COLOURS = {0: (0, 0, 255), 1: (0, 255, 0)}


def star(cx, cy, n=11, low=25, high=70, seed=0):
    rng = np.random.default_rng(seed)
    ang = np.sort(rng.uniform(0, 2 * np.pi, n))
    rad = rng.uniform(low, high, n)
    return np.c_[cx + np.cos(ang) * rad, cy + np.sin(ang) * rad]


def paint(image, rings, colour):
    pts = [np.round((np.asarray(r, dtype=float) - 0.5) * 16).astype(np.int32) for r in rings]
    cv2.fillPoly(image, pts, colour, lineType=cv2.LINE_8, shift=4)
    return image


def raster(rings, w, h):
    return paint(np.zeros((h, w, 3), np.uint8), rings, (255, 255, 255))[..., 0] > 0


def iou(a, b):
    union = (a | b).sum()
    return (a & b).sum() / union if union else 1.0


def flow(*ops):
    return {
        "nodes": [
            {"id": "src", "type": "source"},
            {"id": "f", "type": "flow", "params": {"ops": [
                {"op": op, "args": args, "chance": 1.0} for op, args in ops]}},
            {"id": "out", "type": "output"},
        ],
        "edges": [
            {"from": "src", "out": "out", "to": "f", "in": "in"},
            {"from": "f", "out": "out", "to": "out", "in": "in"},
        ],
    }


@pytest.fixture
def dataset(tmp_path):
    """Четыре кадра 640×360, на каждом по объекту класса 0 и 1."""
    from ultralytics.cfg import get_cfg
    from ultralytics.data.build import build_yolo_dataset

    from training_svc.progress import GraphYOLODataset

    images, labels = tmp_path / "images" / "train", tmp_path / "labels" / "train"
    images.mkdir(parents=True)
    labels.mkdir(parents=True)
    for k in range(4):
        img = np.zeros((FRAME_H, FRAME_W, 3), np.uint8)
        lines = []
        for cls, cx in ((0, 180 + 20 * k), (1, 460 - 20 * k)):
            ring = star(cx, 180, seed=10 * k + cls)
            paint(img, [ring], COLOURS[cls])
            coords = " ".join(f"{x / FRAME_W:.6f} {y / FRAME_H:.6f}" for x, y in ring)
            lines.append(f"{cls} {coords}")
        cv2.imwrite(str(images / f"{k}.png"), img)
        (labels / f"{k}.txt").write_text("\n".join(lines) + "\n")

    off = dict(trainer.DISABLED_AUG)
    off.pop("auto_augment")
    cfg = get_cfg(overrides={"task": "segment", "imgsz": IMGSZ, "cache": False, **off})
    trainer._disable_builtin_albumentations()
    data = {"names": {0: "a", 1: "b"}, "nc": 2, "channels": 3}
    ds = build_yolo_dataset(cfg, str(images), 2, data, mode="train", stride=32)

    def attach(doc):
        # Порог видимости 0: объект, срезанный краем до клочка, остаётся в
        # разметке — иначе его пиксели без контура выглядели бы ошибкой сверки.
        return online_aug.attach(ds, GraphYOLODataset, {"doc": doc, "min_visibility": 0.0})

    ds.attach, ds.cfg = attach, cfg
    return ds


def check_alignment(label):
    """Контуры ``instances`` против пикселей своего цвета, с допуском в пиксель.

    Поштучно растры не сравнить: fillPoly щедро берёт граничные пиксели, а
    цвет на краю после уменьшения и поворота смешан с фоном. Замер 29.11.2026:
    растр больше маски на полосу по периметру (до 142 px на 4472), маска за
    растром — ноль. Поэтому считаются только расхождения дальше пикселя от
    контура: сдвиг или неверный масштаб дали бы их сотнями.
    """
    img = label["img"]
    h, w = img.shape[:2]
    inst = copy.deepcopy(label["instances"])
    inst.denormalize(w, h)
    cls = label["cls"].reshape(-1).astype(int)
    kernel = np.ones((3, 3), np.uint8)
    for c in set(cls):
        rings = [inst.segments[i] for i in np.nonzero(cls == c)[0]]
        b, g, r = COLOURS[c]
        mask = ((img[..., 2] > 127) == bool(r)) & ((img[..., 1] > 127) == bool(g)) \
            & ((img[..., 0] > 127) == bool(b)) & (img.max(axis=-1) > 127)
        ras = raster(rings, w, h).astype(np.uint8)
        wide = cv2.dilate(ras, kernel).astype(bool)
        core = cv2.erode(ras, kernel).astype(bool)
        assert (mask & ~wide).sum() <= max(10, 0.01 * mask.sum()), c
        assert (core & ~mask).sum() <= max(10, 0.01 * core.sum()), c
    return set(cls)


def test_кадр_и_разметка_туда_и_обратно_без_потерь():
    img = np.zeros((180, 320, 3), np.uint8)
    seg = [star(100, 90, low=10, high=40) / (320, 180), star(220, 90, seed=2, low=10, high=40) / (320, 180)]
    label = {"img": img, "cls": np.array([[0], [1]], np.float32),
             "bboxes": np.zeros((2, 4), np.float32), "segments": seg,
             "ori_shape": (360, 640), "resized_shape": (180, 320)}
    got = online_aug.label_of(label, online_aug.sample_of(label), 320)
    assert got["img"].shape == (180, 320, 3)
    for want, have, box in zip(seg, got["segments"], got["bboxes"]):
        assert np.allclose(have, want, atol=1e-5)
        (x0, y0), (x1, y1) = want.min(0), want.max(0)
        assert np.allclose(box, [(x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0], atol=1e-5)

    boxes = {"img": img, "cls": np.array([[1]], np.float32),
             "bboxes": np.array([[0.5, 0.5, 0.2, 0.3]], np.float32), "segments": []}
    got = online_aug.label_of(boxes, online_aug.sample_of(boxes), 320)
    assert np.allclose(got["bboxes"], [[0.5, 0.5, 0.2, 0.3]]) and got["segments"] == []


def test_мозаика_и_аффинное_держат_контуры_на_пикселях(dataset):
    dataset.attach(flow(("YoloMosaic", {}), ("YoloAffine", {"degrees": 10, "scale": 0.3})))
    random.seed(0)
    seen = set()
    for k in range(12):
        label = dataset.get_image_and_label(k % 4)
        assert label["img"].shape[:2] == (IMGSZ, IMGSZ)   # мозаика — квадрат
        seen |= check_alignment(label)
    assert seen == {0, 1}


def test_каждая_эпоха_даёт_новый_кадр(dataset):
    dataset.attach(flow(("YoloAffine", {"degrees": 30, "scale": 0.3})))
    random.seed(1)
    a = dataset.get_image_and_label(0)["img"]
    b = dataset.get_image_and_label(0)["img"]
    assert not np.array_equal(a, b)


def test_весь_путь_ultralytics_собирает_батч(dataset):
    pytest.importorskip("albumentations")
    dataset.attach(flow(("YoloMosaic", {}), ("YoloAffine", {}), ("YoloHSV", {}),
                        ("HorizontalFlip", {})))
    random.seed(2)
    items = [dataset[k] for k in range(4)]
    for item in items:
        assert tuple(item["img"].shape) == (3, IMGSZ, IMGSZ)
        assert len(item["cls"]) == len(item["bboxes"])
    batch = type(dataset).collate_fn(items)
    assert batch["img"].shape[0] == 4


def test_последние_эпохи_без_мозаики(dataset):
    dataset.attach(flow(("YoloMosaic", {})))
    random.seed(3)
    assert dataset.get_image_and_label(0)["img"].shape[:2] == (IMGSZ, IMGSZ)
    dataset.close_mosaic(copy.copy(dataset.cfg))
    label = dataset.get_image_and_label(0)
    assert label["img"].shape[:2] == (IMGSZ * FRAME_H // FRAME_W, IMGSZ)
    check_alignment(label)


def test_граф_увёл_всю_разметку_кадр_идёт_как_есть(dataset):
    pytest.importorskip("albumentations")
    # Окно — узкая полоса у края, объекты в него не попадают.
    dataset.attach(flow(("FractionCrop", {"x_range": [0.0, 0.05], "y_range": [0.0, 0.05],
                                          "min_visibility": 1.0})))
    label = dataset.get_image_and_label(1)
    assert label["img"].shape[:2] == (IMGSZ * FRAME_H // FRAME_W, IMGSZ)
    assert len(label["cls"]) == 2
    check_alignment(label)
