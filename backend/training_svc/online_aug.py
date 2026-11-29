"""Онлайн-граф: граф аугментаций на каждом кадре каждой эпохи, в загрузчике.

Граф набора работает один раз, при сборке: копия ложится на диск и все эпохи
остаётся той же. При ×2 это две картинки на кадр на сто эпох — первое
обучение «Искры» 28.11.2026 выучило их наизусть к пятой эпохе. Онлайн-граф
исполняется там же, где у ultralytics мозаика и HSV, — в процессах загрузчика,
пока карта считает прошлый батч, — и каждый раз со своим жребием.

Исполнитель тот же, что у сборки (``dataprep_svc.engine``), — те же узлы, та
же точность контуров. Встраивание одно: ``update_labels_info`` датасета, куда
ultralytics приносит кадр, уже уменьшенный до ``imgsz`` по длинной стороне,
с разметкой в долях. Его же зовёт и собственная мозаика ultralytics, но она
при онлайн-графе выключена вместе со всеми встроенными аугментациями.

Правила графа (``engine.online_problems``): один «Источник»; контуры — только
через узлы, которые везут их точно; для рамок — без copy-paste. «Умножение»
онлайн не размножает: из нескольких выходов кадра берётся один, жребием.
Соседей для мозаики и mixup даёт сам датасет — любой кадр обучающей половины.
"""
import os
import random
import uuid

import cv2
import numpy as np

from common import polygon as polylib


def _uuid(raw):
    try:
        return uuid.UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        return None


# --------------------------------------------------------------------------- #
# Граф обучения
# --------------------------------------------------------------------------- #
def version_of(db, version_id):
    """Версия графа аугментаций — или None, в том числе у версии агента:
    агент собрал бы кадр детектором, а не трансформами."""
    from common.models import AugGraph, AugGraphVersion

    row = db.get(AugGraphVersion, _uuid(version_id)) if version_id else None
    if row is None:
        return None
    graph = db.get(AugGraph, row.graph_id)
    return row if graph is not None and graph.kind == "aug" else None


def loader_of(db):
    def load(_graph_id, version_id):
        row = version_of(db, version_id)
        return row.doc if row is not None else None
    return load


def problems(db, version, task):
    """Почему граф не годится онлайн для задачи ``task``. Пусто — годится."""
    from dataprep_svc import engine

    return engine.online_problems(version.doc, loader_of(db),
                                  polygons=task == "segment")


def label_of_version(db, version_id):
    """Как назвать онлайн-граф на странице обучения."""
    from common.models import AugGraph

    version = version_of(db, version_id)
    if version is None:
        return None
    graph = db.get(AugGraph, version.graph_id)
    return {"id": str(version.graph_id), "name": graph.name if graph else "— удалён —",
            "version": version.version, "version_id": str(version.id)}


def load_config(db, run):
    """Что нужно загрузчику: развёрнутый граф и порог видимости набора.

    Блоки разворачиваются здесь, в бегуне: в процессах загрузчика базы нет, и
    граф туда едет готовым словарём. ``None`` — обучение не онлайн.
    """
    from common.models import TrainSet
    from dataprep_svc.graph import plan

    params = run.params or {}
    if params.get("augment_mode") != "online":
        return None
    version = version_of(db, params.get("aug_graph"))
    if version is None:
        raise ValueError("Граф онлайн-аугментаций обучения не найден — учиться "
                         "с ним нечем.")
    nodes, edges = plan.expand(version.doc, loader_of(db))
    tset = db.get(TrainSet, run.set_id) if run.set_id else None
    spec = (tset.spec or {}) if tset is not None else {}
    return {
        "doc": {"nodes": nodes, "edges": edges},
        "min_visibility": float(spec.get("min_visibility", 0.15)),
    }


def config_from_env():
    """То же для процесса карты при обучении на нескольких картах: он поднят
    заново, бегуна в нём нет, есть только ``MAG_RUN_ID``."""
    run_id = os.environ.get("MAG_RUN_ID")
    if not run_id:
        return None
    from common.db import SessionLocal
    from common.models import TrainRun

    db = SessionLocal()
    try:
        run = db.get(TrainRun, run_id)
        return load_config(db, run) if run is not None else None
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# Кадр ultralytics ⇄ образец исполнителя
# --------------------------------------------------------------------------- #
def sample_of(label):
    """Кадр ultralytics (BGR, разметка в долях) — в образец графа (RGB, контуры
    в пикселях, рамки в долях).

    Контуры — если они есть у каждого объекта: так YOLO-seg хранит разметку.
    Иначе это рамки. Перемычки склеенных частей (``polygon.merge``) едут
    как часть кольца: разобрать их обратно нечем, и ultralytics поступает с
    ними так же.
    """
    from dataprep_svc import engine

    image = cv2.cvtColor(label["img"], cv2.COLOR_BGR2RGB)
    h, w = image.shape[:2]
    cls = np.asarray(label.get("cls", ()), dtype=float).reshape(-1).astype(int)
    segments = label.get("segments")
    segments = [] if segments is None else list(segments)
    if len(cls) and len(segments) == len(cls) and all(len(s) >= 3 for s in segments):
        polys = [(int(c), [np.asarray(s, dtype=float) * (w, h)])
                 for c, s in zip(cls, segments)]
        return engine.Sample(image, [], polys)
    boxes = np.asarray(label.get("bboxes", ()), dtype=float).reshape(-1, 4)
    return engine.Sample(image, [(int(c), *map(float, b)) for c, b in zip(cls, boxes)], [])


def label_of(label, sample, imgsz):
    """Образец после графа — обратно в кадр ultralytics.

    Кадр приводится к ``imgsz`` по длинной стороне, как его отдаёт
    ``load_image``: кроп после этого — приближение, а не мелкий кадр в
    рамке, ровно как кроп при сборке набора, который ultralytics потом
    растягивает тем же способом. Контуры — по одному кольцу на объект
    (``polygon.merge``), рамка — охват всех частей.
    """
    image = sample.image
    h, w = image.shape[:2]
    r = imgsz / max(h, w)
    if r != 1:
        nw, nh = max(1, round(w * r)), max(1, round(h * r))
        image = cv2.resize(image, (nw, nh),
                           interpolation=cv2.INTER_AREA if r < 1 else cv2.INTER_LINEAR)
    H, W = image.shape[:2]
    sx, sy = W / w, H / h

    cls, boxes, segments = [], [], []
    for c, parts in sample.polys:
        scaled = [np.asarray(ring, dtype=float) * (sx, sy) for ring in parts]
        kept = polylib.clamp([[tuple(p) for p in ring] for ring in scaled], W, H)
        if not kept:
            continue
        ring = polylib.merge(kept)
        if len(ring) < polylib.MIN_POINTS:
            continue
        flat = np.asarray([p for part in kept for p in part], dtype=float)
        (x0, y0), (x1, y1) = flat.min(axis=0), flat.max(axis=0)
        cls.append(c)
        boxes.append(((x0 + x1) / 2 / W, (y0 + y1) / 2 / H, (x1 - x0) / W, (y1 - y0) / H))
        segments.append((np.asarray(ring, dtype=np.float32) / (W, H)).astype(np.float32))
    for c, cx, cy, bw, bh in sample.boxes:
        cls.append(c)
        boxes.append((cx, cy, bw, bh))
        if segments:
            # Рамка рядом с контурами — прямоугольником: ultralytics ждёт
            # контур у каждого объекта или ни у одного.
            x0, y0, x1, y1 = cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2
            segments.append(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]],
                                     dtype=np.float32))
    if segments and len(segments) != len(cls):
        segments = []

    out = dict(label)
    out["img"] = np.ascontiguousarray(cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
    out["cls"] = np.asarray(cls, dtype=np.float32).reshape(-1, 1)
    out["bboxes"] = np.asarray(boxes, dtype=np.float32).reshape(-1, 4)
    out["segments"] = segments
    out["normalized"], out["bbox_format"] = True, "xywh"
    out["resized_shape"] = (H, W)
    h0, w0 = label.get("ori_shape") or (H, W)
    out["ratio_pad"] = (H / h0, W / w0)
    return out


# --------------------------------------------------------------------------- #
# Датасет
# --------------------------------------------------------------------------- #
def compiled_for(dataset):
    """Собранный граф датасета — лениво и в каждом процессе загрузчика свой:
    процессы рождаются форком, и трансформы albumentations пусть собираются
    там, где работают."""
    if getattr(dataset, "graph_compiled", None) is None or dataset.graph_pid != os.getpid():
        from dataprep_svc import engine

        dataset.graph_compiled = engine.compile_graph(
            dataset.graph["doc"], min_visibility=dataset.graph["min_visibility"])
        dataset.graph_pid = os.getpid()
    return dataset.graph_compiled


def neighbour_of(dataset, rnd):
    """Сосед для мозаики и mixup: любой кадр обучающей половины, как есть."""
    n = len(dataset.labels)
    if not n:
        return None
    index = rnd.randrange(n)
    label = dataset.labels[index]
    image = dataset.load_image(index)[0]
    near = {"img": image, "cls": label.get("cls"),
            "bboxes": label.get("bboxes"), "segments": label.get("segments")}
    # Сосед идёт мимо update_labels_info — порог мелких объектов ему отдельно
    if getattr(dataset, "min_object", None):
        from training_svc import min_objects

        near = min_objects.apply(near, dataset.min_object)
    return sample_of(near)


def through_graph(dataset, label):
    """Кадр ultralytics через онлайн-граф датасета.

    Жребий — из ``random`` процесса, который ultralytics садит на зерно в
    ``seed_worker``: повторяемость та же, что у его собственных аугментаций, и
    каждая эпоха даёт другие картинки.
    """
    from dataprep_svc import engine

    sample = sample_of(label)
    # Номер для «Разделителя долями» — жребием: онлайн у кадра нет места в
    # очереди, и с постоянным номером он уходил бы в одну и ту же ветку.
    sample.ordinal = random.getrandbits(32)
    made = engine.run_frame(
        compiled_for(dataset), sample, random.getrandbits(63), "online",
        ctx=engine.Context(lambda rnd: neighbour_of(dataset, rnd), dataset.graph_skip),
    )
    if not made:
        # Граф увёл всю разметку — учимся на кадре как есть, а не теряем его.
        return label
    _, item = made[random.randrange(len(made))]
    return label_of(label, item, dataset.imgsz)


def close_mosaic(dataset):
    """Последние эпохи — без мозаики, mixup и copy-paste, как у YOLO. Зовёт
    ultralytics и сразу перезапускает загрузчики, так что флаг доезжает до
    каждого процесса."""
    from dataprep_svc import yolo_ops

    dataset.graph_skip = yolo_ops.CLOSING


def attach(dataset, graph_class, config):
    """Сделать из готового датасета ultralytics датасет онлайн-графа.

    Подменой класса, а не своим вызовом конструктора: доводы ``YOLODataset``
    меняются между версиями, а построить его ultralytics умеет сам.
    ``graph_class`` — прямой наследник класса датасета без своих полей: только
    такому Python разрешает подменить класс готового объекта (примесь первой
    базой меняет «основу» класса, и подмена падает — проверено 29.11.2026).
    """
    base = graph_class.__bases__[0]
    if type(dataset) not in (base, graph_class):
        raise ValueError(
            f"Онлайн-граф умеет только {base.__name__}, "
            f"а набор читается как {type(dataset).__name__}."
        )
    dataset.__class__ = graph_class
    dataset.graph = config
    dataset.graph_skip = frozenset()
    dataset.graph_compiled = None
    dataset.graph_pid = None
    return dataset
