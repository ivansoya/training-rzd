"""Узлы «в стиле YOLO» (``dataprep_svc/yolo_ops.py``): контуры там, где пиксели.

Каждый узел проверяется одним способом: объект рисуется на кадре своим
контуром, кадр идёт через узел, и контур на выходе сравнивается с тем, куда
уехали пиксели объекта, — растром контура против маски цвета. Где пиксели
переносятся без пересчёта (отражение, ячейки мозаики), совпадение точное;
где их пересчитывает OpenCV (аффинное), — по IoU с запасом на края.
"""
import random

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
from dataprep_svc import engine, registry, shapes, yolo_ops  # noqa: E402

W, H = 320, 180
WHITE = (255, 255, 255)


def star(cx, cy, n=11, low=15, high=40, seed=0):
    rng = np.random.default_rng(seed)
    ang = np.sort(rng.uniform(0, 2 * np.pi, n))
    rad = rng.uniform(low, high, n)
    return np.c_[cx + np.cos(ang) * rad, cy + np.sin(ang) * rad]


def paint(image, parts, colour=WHITE):
    rings = [np.round((np.asarray(r, dtype=float) - 0.5) * 16).astype(np.int32)
             for r in parts]
    cv2.fillPoly(image, rings, colour, lineType=cv2.LINE_8, shift=4)
    return image


def raster(parts, w, h):
    return paint(np.zeros((h, w, 3), np.uint8), parts)[..., 0] > 0


def iou(a, b):
    union = (a | b).sum()
    return (a & b).sum() / union if union else 1.0


def sample(ring, colour=WHITE, cls=0, size=(W, H)):
    img = np.zeros((size[1], size[0], 3), np.uint8)
    paint(img, [ring], colour)
    return engine.Sample(img, [], [(cls, [np.asarray(ring, dtype=float)])])


def run(op, smp, args=None, seed=1, ctx=None, mv=0.0):
    step = yolo_ops.Step(op, args or {}, 1.0)
    frame, did = step(yolo_ops.frame_of(smp), seed, ctx, mv)
    return frame, did, shapes.finish(frame.shapes, mv)


class Around:
    """Соседи по очереди — как их выдал бы набор."""

    def __init__(self, *samples):
        self.queue = list(samples)

    def __call__(self, rnd):
        return self.queue.pop(0) if self.queue else None


# --------------------------------------------------------------------------- #
# Каталог
# --------------------------------------------------------------------------- #
def test_свои_узлы_в_каталоге_и_доступны_без_библиотеки():
    from dataprep_svc import albu

    for op in yolo_ops.RUN:
        item = registry.BY_OP[op]
        assert item["own"] and item["group"] == "yolo" and item["name"] and item["why"]
        assert albu.resolve(op)["available"], op
    assert set(yolo_ops.CLOSING) <= set(yolo_ops.RUN)


# --------------------------------------------------------------------------- #
# Геометрия
# --------------------------------------------------------------------------- #
def test_отражение_вертикальное_точно_до_пикселя():
    """Вершины — числами, картинка — побайтно. Растры здесь сравнивать
    поштучно нельзя: построчная заливка fillPoly несимметрична, и растр
    отражённого контура расходится с отражённым растром на 9 пикселей из 2217
    сам по себе (замер 29.11.2026)."""
    ring = star(100.3, 60.7, seed=3)
    smp = sample(ring)
    frame, did, polys = run("YoloFlipUD", smp)
    assert did and len(polys) == 1
    assert np.array_equal(frame.image, smp.image[::-1])
    assert np.allclose(np.asarray(polys[0][1][0]), np.c_[ring[:, 0], H - ring[:, 1]],
                       atol=1e-9)
    assert iou(frame.image[..., 0] > 0, raster(polys[0][1], W, H)) >= 0.99


def test_аффинное_везёт_контур_той_же_матрицей():
    ring = star(160, 90, n=15, low=25, high=60, seed=5)
    args = {"degrees": 25, "translate": 0.1, "scale": 0.4, "shear": 6,
            "perspective": 0.0006}
    # Порог — с запасом на растеризацию: fillPoly в OpenCV 4.10 (dataprep) и
    # 4.11 (обучение, opencv-python от ultralytics) закрашивает края по-разному,
    # и верный код даёт IoU 0,9716 и 0,9692, а контур, сдвинутый на 1 px или на
    # полпикселя по обеим осям, — не выше 0,938 (замер 29.11.2026). Соглашение
    # о центре пикселя проверяет тест ниже — по центру пятна, без растров.
    for seed in range(6):
        frame, did, polys = run("YoloAffine", sample(ring), args, seed=seed)
        assert did
        mask = frame.image[..., 0] > 127   # серые поля — 114, ниже порога
        want = raster(polys[0][1], W, H) if polys else np.zeros_like(mask)
        assert iou(mask, want) >= 0.95, seed


def test_аффинное_ведёт_вершины_туда_же_куда_warpaffine_пиксели():
    """Центр пикселя — без растеризации контура: пятно Гаусса едет тем же
    warpAffine, и центр его яркости обязан лечь в центр перенесённого
    квадрата вокруг пятна. Аффинное переносит центр яркости точно, так что
    расходиться им нечему, кроме дискретизации. Потерянная поправка в
    полпикселя уводит центр на десятые доли пикселя, а растры fillPoly разных
    сборок OpenCV такую ошибку не различают."""
    cx, cy = 158.3, 91.7
    yy, xx = np.mgrid[0:H, 0:W]
    blob = np.exp(-((xx + 0.5 - cx) ** 2 + (yy + 0.5 - cy) ** 2) / (2 * 4.0 ** 2))
    image = np.repeat((blob * 255).round().astype(np.uint8)[..., None], 3, axis=2)
    square = np.array([[cx - 2, cy - 2], [cx + 2, cy - 2], [cx + 2, cy + 2], [cx - 2, cy + 2]])
    smp = engine.Sample(image, [], [(0, [square])])
    args = {"degrees": 25, "translate": 0.1, "scale": 0.4, "shear": 6, "perspective": 0.0}
    for seed in range(8):
        frame, did, polys = run("YoloAffine", smp, args, seed=seed)
        assert did and len(polys) == 1
        want = np.asarray(polys[0][1][0]).mean(axis=0)
        x0, y0 = np.floor(want - 24).astype(int)
        win = frame.image[y0:y0 + 48, x0:x0 + 48, 0].astype(float)
        wy, wx = np.mgrid[0:48, 0:48]
        far = np.hypot(wx + x0 + 0.5 - want[0], wy + y0 + 0.5 - want[1]) > 16
        assert win.shape == (48, 48) and win[far].max() < 10, seed   # окно в кадре, полей 114 нет
        got = np.array([(win * (wx + x0 + 0.5)).sum(), (win * (wy + y0 + 0.5)).sum()]) / win.sum()
        assert np.hypot(*(got - want)) <= 0.05, (seed, got, want)


def test_аффинное_подрезает_уехавшее_за_край():
    ring = star(300, 160, n=13, low=20, high=40, seed=8)   # у правого нижнего угла
    frame, _, polys = run("YoloAffine", sample(ring), {"translate": 0.3, "scale": 0.0,
                                                        "degrees": 0, "shear": 0,
                                                        "perspective": 0.0}, seed=2)
    for _, parts in polys:
        for r in parts:
            r = np.asarray(r)
            assert r[:, 0].min() >= 0 and r[:, 0].max() <= W
            assert r[:, 1].min() >= 0 and r[:, 1].max() <= H
    mask = frame.image[..., 0] > 127
    want = raster(polys[0][1], W, H) if polys else np.zeros_like(mask)
    assert iou(mask, want) >= 0.95   # 0,9722 и 0,9682 в OpenCV 4.10/4.11, сдвиг на 1 px — 0,93


def test_аффинное_без_движения_отдаёт_тот_же_кадр():
    smp = sample(star(100, 80))
    zero = {"degrees": 0, "translate": 0.0, "scale": 0.0, "shear": 0, "perspective": 0.0}
    frame, did, polys = run("YoloAffine", smp, zero)
    assert frame.image is smp.image and polys[0][1] is smp.polys[0][1]


def test_одно_зерно_одна_картинка_другое_другая():
    smp = sample(star(150, 90, seed=1))
    a = run("YoloAffine", smp, {"degrees": 30}, seed=11)
    b = run("YoloAffine", smp, {"degrees": 30}, seed=11)
    c = run("YoloAffine", smp, {"degrees": 30}, seed=12)
    assert np.array_equal(a[0].image, b[0].image)
    assert np.array_equal(a[2][0][1][0], b[2][0][1][0])
    assert not np.array_equal(a[0].image, c[0].image)


# --------------------------------------------------------------------------- #
# Мозаика
# --------------------------------------------------------------------------- #
COLOURS = [(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0)]


def test_мозаика_кладёт_четыре_кадра_и_их_контуры_точно():
    tiles = [sample(star(150 + 10 * k, 90, n=9, low=30, high=70, seed=k),
                    COLOURS[k], cls=k) for k in range(4)]
    seen = set()
    for seed in range(16):
        ctx = engine.Context(Around(*tiles[1:]))
        frame, did, polys = run("YoloMosaic", tiles[0], seed=seed, ctx=ctx)
        assert did and frame.image.shape == (W, W, 3)   # квадрат по длинной стороне
        for cls in {c for c, _ in polys}:
            seen.add(cls)
            mask = np.all(frame.image == COLOURS[cls], axis=-1)
            parts = [p for c, ps in polys if c == cls for p in ps]
            # Сдвиг на целые пиксели: расходятся только края заливки у
            # вершин, добавленных подрезкой, — до 7 пикселей и на полоске в
            # 97 px, и на объекте в 5900 (замер 29.11.2026). Поэтому мера —
            # число пикселей, а не IoU: на полоске IoU ничего не значит.
            # fillPoly OpenCV 4.11 (образ обучения) расходится сильнее 4.10 —
            # до 1,66 прежнего предела max(8, 1,5 %); предел вдвое шире, а
            # контур, сдвинутый на 1 px, всё равно даёт от 2,75 нового.
            wrong = (mask != raster(parts, W, W)).sum()
            assert wrong <= max(16, 0.03 * mask.sum()), (seed, cls, wrong)
    assert seen == {0, 1, 2, 3}


def test_мозаика_масштабирует_соседа_другого_размера():
    big = sample(star(320, 180, n=9, low=60, high=140, seed=4), COLOURS[1], cls=1,
                 size=(640, 360))
    own = sample(star(160, 90, n=9, low=30, high=70), COLOURS[0], cls=0)
    for seed in range(6):
        ctx = engine.Context(Around(big, big, big))
        frame, _, polys = run("YoloMosaic", own, seed=seed, ctx=ctx)
        parts = [p for c, ps in polys if c == 1 for p in ps]
        if not parts:
            continue
        # Сосед уменьшен вдвое: края цвета смешались, середина на месте.
        mask = np.abs(frame.image.astype(int) - COLOURS[1]).sum(-1) < 200
        assert iou(mask, raster(parts, W, W)) >= 0.97, seed


def test_мозаика_без_соседей_сшивает_сам_кадр():
    frame, did, polys = run("YoloMosaic", sample(star(160, 90)), seed=3)
    assert did and frame.image.shape == (W, W, 3) and polys


def test_выключенная_мозаика_пропускает_кадр():
    smp = sample(star(160, 90))
    frame, did, _ = run("YoloMosaic", smp, ctx=engine.Context(skip=yolo_ops.CLOSING))
    assert not did and frame.image is smp.image


# --------------------------------------------------------------------------- #
# Цвет и два кадра
# --------------------------------------------------------------------------- #
def test_hsv_меняет_цвет_и_не_трогает_контур():
    smp = sample(star(160, 90), (40, 160, 90))
    smp.image[:] = np.clip(smp.image.astype(int) + (60, 30, 120), 0, 255).astype(np.uint8)
    frame, did, polys = run("YoloHSV", smp, {"hsv_h": 0.1, "hsv_s": 0.7, "hsv_v": 0.4}, seed=4)
    assert did and not np.array_equal(frame.image, smp.image)
    assert polys[0][1] is smp.polys[0][1]
    _, did, _ = run("YoloHSV", smp, {"hsv_h": 0.0, "hsv_s": 0.0, "hsv_v": 0.0})
    assert not did


def test_hsv_повторяет_формулу_ultralytics_на_bgr():
    """Та же формула, что ``RandomHSV`` 8.4, только кадр у нас RGB."""
    rgb = np.random.default_rng(0).integers(0, 256, (40, 60, 3), dtype=np.uint8)
    args = {"hsv_h": 0.2, "hsv_s": 0.6, "hsv_v": 0.3}
    got, _, _ = run("YoloHSV", engine.Sample(rgb, [], []), args, seed=9)
    rnd = random.Random(9)
    rnd.random()   # жребий вероятности узла
    r = np.array([rnd.uniform(-1, 1) * g for g in args.values()])
    x = np.arange(0, 256, dtype=r.dtype)
    lut_hue = ((x + r[0] * 180) % 180).astype(np.uint8)
    lut_sat = np.clip(x * (r[1] + 1), 0, 255).astype(np.uint8)
    lut_val = np.clip(x * (r[2] + 1), 0, 255).astype(np.uint8)
    lut_sat[0] = 0
    bgr = np.ascontiguousarray(rgb[..., ::-1])
    hue, sat, val = cv2.split(cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV))
    im = cv2.merge((cv2.LUT(hue, lut_hue), cv2.LUT(sat, lut_sat), cv2.LUT(val, lut_val)))
    want = cv2.cvtColor(im, cv2.COLOR_HSV2BGR)[..., ::-1]
    assert np.array_equal(got.image, want)


def test_bgr_переставляет_каналы():
    smp = sample(star(160, 90), (10, 20, 30))
    frame, did, polys = run("YoloBGR", smp)
    assert did and np.array_equal(frame.image, smp.image[..., ::-1])
    assert polys[0][1] is smp.polys[0][1]


def test_mixup_складывает_кадры_и_разметку():
    own = sample(star(90, 90, seed=1))
    other = sample(star(230, 90, seed=2), cls=1)
    frame, did, polys = run("YoloMixup", own, ctx=engine.Context(Around(other)))
    assert did and sorted(c for c, _ in polys) == [0, 1]
    mask = frame.image[..., 0] > 60
    union = raster(polys[0][1], W, H) | raster(polys[1][1], W, H)
    assert iou(mask, union) >= 0.99
    _, did, _ = run("YoloMixup", own)          # соседа нет — не срабатывает
    assert not did


def test_copy_paste_кладёт_отражённый_объект_по_контуру():
    smp = sample(star(70, 90, n=13, low=20, high=45, seed=6))
    frame, did, polys = run("YoloCopyPaste", smp, {"share": 1.0, "other_frame": False})
    assert did and len(polys) == 2
    pasted = polys[1][1]
    assert np.asarray(pasted[0])[:, 0].min() > W / 2      # отражён вправо
    mask = frame.image[..., 0] > 0
    right = np.zeros_like(mask)
    right[:, W // 2:] = True
    assert iou(mask & right, raster(pasted, W, H)) >= 0.99


def test_copy_paste_не_кладёт_поверх_размеченного():
    smp = sample(star(160, 90, n=13, low=20, high=45, seed=6))   # отражение ляжет на него же
    _, did, polys = run("YoloCopyPaste", smp, {"share": 1.0, "other_frame": False})
    assert not did and len(polys) == 1


# --------------------------------------------------------------------------- #
# Исполнитель
# --------------------------------------------------------------------------- #
def flow(*ops, sources=1):
    nodes = [{"id": f"src{k}", "type": "source"} for k in range(sources)]
    nodes += [
        {"id": "f", "type": "flow", "params": {"ops": [
            {"op": op, "args": args, "chance": 1.0} for op, args in ops]}},
        {"id": "out", "type": "output"},
    ]
    edges = [{"from": f"src{k}", "out": "out", "to": "f", "in": "in"} for k in range(sources)]
    edges.append({"from": "f", "out": "out", "to": "out", "in": "in"})
    return {"nodes": nodes, "edges": edges}


def test_узел_из_одних_шагов_библиотеки_исполняется_как_прежде():
    pytest.importorskip("albumentations")
    from dataprep_svc import ops

    compiled = engine.compile_graph(flow(("HorizontalFlip", {})))
    assert isinstance(compiled.pipelines["f"], ops.PolygonCompose)


def test_цепочка_из_своих_и_библиотечных_шагов_везёт_контур():
    pytest.importorskip("albumentations")
    compiled = engine.compile_graph(
        # Без яркости: она подняла бы серые поля 114 выше порога маски.
        flow(("HorizontalFlip", {}), ("YoloAffine", {"degrees": 20, "scale": 0.3}),
             ("YoloHSV", {"hsv_h": 0.3, "hsv_s": 0.5, "hsv_v": 0.0})),
        trace=True,
    )
    stages = compiled.pipelines["f"]
    assert isinstance(stages, engine.Stages) and stages.polygons_ok
    smp = sample(star(110, 80, n=13, low=25, high=50, seed=9))
    made = engine.run_frame(compiled, smp, 7, "frame")
    assert len(made) == 1
    item = made[0][1]
    assert item.step["fired"][:1] == ["HorizontalFlip"] and "YoloAffine" in item.step["fired"]
    mask = item.image.max(axis=-1) > 127
    assert iou(mask, raster(item.polys[0][1], W, H)) >= 0.95


def test_мозаика_в_графе_берёт_соседей_из_контекста():
    tiles = [sample(star(160, 90, n=9, low=30, high=70, seed=k), COLOURS[k], cls=k)
             for k in range(4)]
    compiled = engine.compile_graph(flow(("YoloMosaic", {})))
    seen = set()
    for seed in range(12):
        made = engine.run_frame(compiled, tiles[0], seed, "frame",
                                ctx=engine.Context(Around(*tiles[1:])))
        seen |= {c for c, _ in made[0][1].polys}
    assert seen == {0, 1, 2, 3}


def test_онлайн_нужен_один_источник():
    got = engine.online_problems(flow(("YoloHSV", {}), sources=2), polygons=True)
    assert got and "одним «Источником»" in got[0]
    assert engine.online_problems(flow(("YoloMosaic", {}), ("YoloAffine", {})),
                                  polygons=True) == []


def test_онлайн_copy_paste_на_рамках_нельзя():
    got = engine.online_problems(flow(("YoloCopyPaste", {})), polygons=False)
    assert got and "контуру" in got[0]
    assert engine.online_problems(flow(("YoloCopyPaste", {})), polygons=True) == []


def test_соседи_строки_набора_по_жребию_и_без_себя():
    from types import SimpleNamespace

    from dataprep_svc import builder

    images = [SimpleNamespace(id=k) for k in range(5)]
    reads = []

    def load(image):
        reads.append(image.id)
        return image.id

    around = builder.Neighbours(images, load)
    first = [around.pick(random.Random(s), exclude=2) for s in range(30)]
    again = [around.pick(random.Random(s), exclude=2) for s in range(30)]
    assert first == again and 2 not in first
    assert len(reads) < 60                     # повторы берутся из памяти
    assert builder.Neighbours(images[:1], load).pick(random.Random(0), exclude=0) is None
