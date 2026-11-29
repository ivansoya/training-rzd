"""Мелкие объекты: убрать из разметки то, что модель на входе не различит.

Порог — меньшая сторона объекта в пикселях входа модели. К месту, где он
действует (``update_labels_info`` датасета ultralytics), кадр уже приведён к
``imgsz`` по длинной стороне, а разметка лежит в долях кадра. Окно запуска
считает по тем же правилам размеры объектов набора
(``dataprep_svc.samples.object_sizes``), поэтому «уйдёт 812 объектов» в окне и
в загрузчике — одно и то же. Мерится охват: у контура — охват его точек, как
и рамка объекта в разметке YOLO. Мерится до аугментаций на лету: мозаика и
масштаб потом уменьшают объекты ещё, а совсем крошечные (меньше 2 px)
ultralytics убирает сам.

Отброшенный объект по умолчанию закрашивается серым 114 — цветом полей
letterbox. Иначе его пиксели остались бы в кадре без разметки, и модель
училась бы считать такой объект фоном, а потом пропускала бы похожие крупные.
Закраска не трогает пиксели оставшихся объектов: мелкий жилет на крупном
человеке не должен стирать человека.

Чистая часть — ``apply`` — не знает ни базы, ни ultralytics и закрыта
``tests/unit/test_min_objects.py``.
"""
import os

import numpy as np

GRAY = 114


def _rings(label, n):
    """Контуры объектов — если они есть у каждого, иначе None (рамки)."""
    segments = label.get("segments")
    if segments is None or len(segments) != n:
        return None
    segments = list(segments)
    return segments if all(len(s) >= 3 for s in segments) else None


def _draw(mask, i, boxes, rings, w, h, value):
    import cv2

    if rings is not None:
        pts = np.round(np.asarray(rings[i], dtype=float) * (w, h)).astype(np.int32)
        cv2.fillPoly(mask, [pts], int(value))
        return
    cx, cy, bw, bh = (float(v) for v in boxes[i])
    x0, x1 = int(np.floor((cx - bw / 2) * w)), int(np.ceil((cx + bw / 2) * w)) - 1
    y0, y1 = int(np.floor((cy - bh / 2) * h)), int(np.ceil((cy + bh / 2) * h)) - 1
    cv2.rectangle(mask, (max(x0, 0), max(y0, 0)), (min(x1, w - 1), min(y1, h - 1)), int(value), -1)


def apply(label, cfg):
    """Кадр ultralytics без объектов меньше порога.

    ``label`` — словарь кадра до ``update_labels_info``: ``img`` (уже
    уменьшенный), ``cls`` (n×1), ``bboxes`` (n×4, xywh в долях),
    ``segments`` (контуры в долях или пусто). ``cfg`` — ``{"px", "paint"}``
    из ``trainer.min_object_of``. Объект ровно в порог остаётся.
    """
    if not cfg:
        return label
    cls = np.asarray(label.get("cls", ()))
    n = len(cls)
    # Разметка в пикселях бывает только у чужих датасетов; наши — всегда в долях.
    if not n or not label.get("normalized", True):
        return label
    img = label["img"]
    h, w = img.shape[:2]
    boxes = np.asarray(label["bboxes"], dtype=np.float32).reshape(-1, 4)
    side = np.minimum(boxes[:, 2] * w, boxes[:, 3] * h)
    small = side < float(cfg["px"])
    if not small.any():
        return label
    keep = ~small
    rings = _rings(label, n)
    if cfg.get("paint", True):
        import cv2

        mask = np.zeros((h, w), np.uint8)
        for i in np.flatnonzero(small):
            _draw(mask, i, boxes, rings, w, h, 255)
        # Край объекта после уменьшения кадра размыт — пиксель запаса вокруг.
        mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
        for i in np.flatnonzero(keep):
            _draw(mask, i, boxes, rings, w, h, 0)
        if mask.any():
            img = img.copy()
            img[mask > 0] = GRAY
            label["img"] = img
    label["cls"] = cls[keep]
    label["bboxes"] = boxes[keep]
    segments = label.get("segments")
    if segments is not None and len(segments) == n:
        label["segments"] = [s for s, k in zip(segments, keep) if k]
    keypoints = label.get("keypoints")
    if keypoints is not None and len(keypoints) == n:
        label["keypoints"] = keypoints[keep]
    return label


def attach(dataset, mag_class, cfg):
    """Повесить порог на готовый датасет ultralytics.

    Подменой класса, как онлайн-граф (``online_aug.attach``): ``mag_class`` —
    прямой наследник класса датасета без своих полей. Граф мог подменить
    класс раньше — тогда класс уже тот.
    """
    base = mag_class.__bases__[0]
    if type(dataset) is base:
        dataset.__class__ = mag_class
    elif type(dataset) is not mag_class:
        raise ValueError(
            f"Порог мелких объектов умеет только {base.__name__}, "
            f"а набор читается как {type(dataset).__name__}."
        )
    dataset.min_object = cfg
    return dataset


def config_from_env():
    """Порог для процесса карты при обучении на нескольких картах: бегуна в нём
    нет, есть только ``MAG_RUN_ID``."""
    run_id = os.environ.get("MAG_RUN_ID")
    if not run_id:
        return None
    from common.db import SessionLocal
    from common.models import TrainRun
    from training_svc import trainer

    db = SessionLocal()
    try:
        run = db.get(TrainRun, run_id)
        return trainer.min_object_of(trainer.filter_params(run.params or {})) if run is not None else None
    finally:
        db.close()
