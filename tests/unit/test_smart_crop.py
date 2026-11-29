"""Умный кроп (``dataprep_svc/smart_crop.py``): окна заданного размера, вместе
охватывающие все объекты кадра, с точными контурами.

Главное обещание узла проверяется прямо: каждый объект целиком лежит хотя бы
в одном кропе. Перенос — числами: без масштаба кроп — это сдвиг на целые
пиксели, и вершины и пиксели обязаны совпасть точно.
"""
import random
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")
from dataprep_svc import engine, feeds, registry, shapes, smart_crop, yolo_ops  # noqa: E402

W, H = 1920, 1080
ARGS = {"width": 640, "height": 640, "min_visibility": 0.5, "min_side": 8}


def rect(x0, y0, x1, y1):
    return np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=float)


def star(cx, cy, n=11, low=10, high=30, seed=0):
    rng = np.random.default_rng(seed)
    ang = np.sort(rng.uniform(0, 2 * np.pi, n))
    rad = rng.uniform(low, high, n)
    return np.c_[cx + np.cos(ang) * rad, cy + np.sin(ang) * rad]


def frame_with(rings, w=W, h=H, seed=0):
    """Кадр-шум и объекты-контуры на нём."""
    image = np.random.default_rng(seed).integers(0, 255, (h, w, 3), dtype=np.uint8)
    return yolo_ops.Frame(image, [], shapes.wrap([(k % 5, [r]) for k, r in enumerate(rings)]))


def crops(frame, args=None, seed=1):
    return smart_crop.run(frame, registry.clamp_args("SmartCrop", args or ARGS),
                          random.Random(seed), None, None, 0.15)


def scattered(n, seed, w=W, h=H, low=10, high=40):
    rng = np.random.default_rng(seed)
    return [star(rng.uniform(60, w - 60), rng.uniform(60, h - 60), low=low, high=high,
                 seed=seed * 100 + k) for k in range(n)]


def covered_whole(frame, wins, ring):
    """Объект целиком в одном из окон."""
    x0, y0 = ring.min(axis=0)
    x1, y1 = ring.max(axis=0)
    return any(a <= x0 and b <= y0 and x1 <= c and y1 <= d for a, b, c, d in wins)


# --------------------------------------------------------------------------- #
# Каталог
# --------------------------------------------------------------------------- #
def test_узел_в_каталоге_свой_и_с_несколькими_выходами():
    from dataprep_svc import albu

    item = registry.BY_OP["SmartCrop"]
    assert item["own"] and item["fanout"] and item["group"] == "geometry"
    assert albu.resolve("SmartCrop")["available"]
    assert yolo_ops.owns("SmartCrop") and not yolo_ops.owns("NoSuchOp")
    node = next(n for n in albu.catalogue()["nodes"] if n["op"] == "SmartCrop")
    assert node["fanout"] is True and node["available"]
    assert {p["key"] for p in node["params"]} == {"width", "height", "min_visibility", "min_side"}
    # Размеры в пикселях — полем ввода, пороги — ползунком
    fields = {p["key"]: p.get("field") for p in node["params"]}
    assert fields == {"width": "input", "height": "input", "min_visibility": None, "min_side": None}
    safe = next(n for n in albu.catalogue()["nodes"] if n["op"] == "RandomSizedBBoxSafeCrop")
    assert {p["key"]: p.get("field") for p in safe["params"]} == {"width": "input", "height": "input"}


# --------------------------------------------------------------------------- #
# Покрытие
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("seed", range(8))
def test_каждый_объект_целиком_хотя_бы_в_одном_кропе(seed):
    rings = scattered(25, seed)
    frame = frame_with(rings)
    spans = smart_crop.objects_of([], frame.shapes, W, H)
    wins = smart_crop.windows(spans, W, H, 640, 640, random.Random(seed))
    assert 1 <= len(wins) <= len(rings)
    for x0, y0, x1, y1 in wins:
        assert (x1 - x0, y1 - y0) == (640, 640)
        assert 0 <= x0 and 0 <= y0 and x1 <= W and y1 <= H
    for ring in rings:
        assert covered_whole(frame, wins, ring)


@pytest.mark.parametrize("seed", range(4))
def test_в_каждом_кропе_объект_целиком_и_точно(seed):
    """Без масштаба кроп — сдвиг на целые пиксели: картинка побайтно,
    вершины целиком видимых объектов — число в число."""
    rings = scattered(12, seed)
    frame = frame_with(rings, seed=seed)
    spans = smart_crop.objects_of([], frame.shapes, W, H)
    wins = smart_crop.windows(spans, W, H, 640, 640, random.Random(seed))
    out = crops(frame, seed=seed)
    assert len(out) == len(wins)
    whole_somewhere = set()
    for (x0, y0, x1, y1), got in zip(wins, out):
        assert got.image.shape == (640, 640, 3)
        assert np.array_equal(got.image, frame.image[y0:y1, x0:x1])
        assert not np.shares_memory(got.image, frame.image)
        for k, (before, after) in enumerate(zip(frame.shapes, got.shapes)):
            ring = before.parts[0]
            inside = (ring[:, 0].min() >= x0 and ring[:, 0].max() <= x1
                      and ring[:, 1].min() >= y0 and ring[:, 1].max() <= y1)
            if inside:
                whole_somewhere.add(k)
                assert len(after.parts) == 1
                assert np.allclose(np.asarray(after.parts[0]), ring - (x0, y0), atol=1e-9)
    assert whole_somewhere == set(range(len(rings)))


def test_окон_не_больше_потолка():
    """Сто объектов, каждому нужно своё окно: потолок держит число кропов."""
    spans = np.array([[x * 700, y * 700, x * 700 + 10, y * 700 + 10]
                      for x in range(10) for y in range(10)], dtype=np.int64)
    wins = smart_crop.windows(spans, 7000, 7000, 640, 640, random.Random(0))
    assert len(wins) == smart_crop.MAX_CROPS


def test_соседние_объекты_делят_одно_окно():
    rings = [star(300 + 40 * k, 500, low=5, high=15, seed=k) for k in range(6)]
    wins = smart_crop.windows(smart_crop.objects_of([], shapes.wrap([(0, [r]) for r in rings]), W, H),
                              W, H, 640, 640, random.Random(3))
    assert len(wins) == 1


def test_одно_зерно_одни_окна_другое_другие():
    frame = frame_with(scattered(10, 4))
    spans = smart_crop.objects_of([], frame.shapes, W, H)
    a = smart_crop.windows(spans, W, H, 640, 640, random.Random(7))
    b = smart_crop.windows(spans, W, H, 640, 640, random.Random(7))
    others = [smart_crop.windows(spans, W, H, 640, 640, random.Random(s)) for s in range(8, 16)]
    assert a == b
    assert any(o != a for o in others)


def test_число_для_мастера_не_меньше_настоящего():
    for seed in range(6):
        frame = frame_with(scattered(20, seed))
        planned = smart_crop.count([], frame.shapes, W, H, registry.clamp_args("SmartCrop", ARGS))
        assert 1 <= len(crops(frame, seed=seed)) <= planned


# --------------------------------------------------------------------------- #
# Пороги
# --------------------------------------------------------------------------- #
def cut_one(ring, window, min_visibility=0.5, min_side=8, w=W, h=H):
    frame = frame_with([ring], w, h)
    got = smart_crop.cut(frame, window, 640, 640, min_visibility, min_side)
    return shapes.finish(got.shapes, 0.0)


def test_задетый_краем_объект_по_порогу_видимости():
    ring = rect(600, 100, 700, 200)                          # 100 × 100
    assert len(cut_one(ring, (0, 0, 640, 640))) == 0          # видно 40 % < 50 %
    kept = cut_one(ring, (0, 0, 640, 640), min_visibility=0.3)
    assert len(kept) == 1
    xs = np.asarray(kept[0][1][0])[:, 0]
    assert xs.min() == pytest.approx(600) and xs.max() == pytest.approx(640)


def test_тонкий_срез_выбрасывается_а_тонкий_объект_нет():
    ring = rect(634, 100, 734, 400)                           # срез 6 px из 100
    assert cut_one(ring, (0, 0, 640, 640), min_visibility=0.05) == []
    ring = rect(628, 100, 728, 400)                           # срез 12 px
    assert len(cut_one(ring, (0, 0, 640, 640), min_visibility=0.05)) == 1
    pole = rect(300, 500, 304, 800)                           # столб 4 px, срезан снизу
    kept = cut_one(pole, (0, 0, 640, 640), min_visibility=0.3)
    assert len(kept) == 1                                     # по своей ширине не выпадает


def test_целиком_видимый_крошечный_объект_остаётся():
    assert len(cut_one(rect(100, 100, 103, 103), (0, 0, 640, 640), min_side=8)) == 1


# --------------------------------------------------------------------------- #
# Крупные объекты, фон, маленький кадр, рамки
# --------------------------------------------------------------------------- #
def test_крупный_объект_окно_больше_и_уменьшено():
    ring = rect(200, 300, 1100, 600)                          # 900 × 300 при окне 640
    frame = frame_with([ring])
    out = crops(frame)
    assert len(out) == 1 and out[0].image.shape == (640, 640, 3)
    spans = smart_crop.objects_of([], frame.shapes, W, H)
    (x0, y0, x1, y1), = smart_crop.windows(spans, W, H, 640, 640, random.Random(1))
    assert x1 - x0 == y1 - y0 == 900
    got = shapes.finish(out[0].shapes, 0.0)
    assert len(got) == 1
    assert np.allclose(np.asarray(got[0][1][0]), (ring - (x0, y0)) * 640 / 900, atol=1e-9)


def test_кадр_без_объектов_один_случайный_кроп():
    frame = frame_with([])
    a, b = crops(frame, seed=5), crops(frame, seed=5)
    assert len(a) == 1 and a[0].image.shape == (640, 640, 3)
    assert np.array_equal(a[0].image, b[0].image)
    wins = {smart_crop.windows(np.zeros((0, 4), np.int64), W, H, 640, 640, random.Random(s))[0]
            for s in range(10)}
    assert len(wins) > 1
    assert all(0 <= x0 and x1 <= W and 0 <= y0 and y1 <= H for x0, y0, x1, y1 in wins)


def test_кадр_меньше_окна_добивается_серым():
    ring = star(160, 90, low=20, high=40)
    frame = frame_with([ring], 320, 180)
    out = crops(frame)
    assert len(out) == 1 and out[0].image.shape == (640, 640, 3)
    spans = smart_crop.objects_of([], frame.shapes, 320, 180)
    (x0, y0, x1, y1), = smart_crop.windows(spans, 320, 180, 640, 640, random.Random(1))
    assert x0 <= 0 and y0 <= 0 and x1 >= 320 and y1 >= 180
    img = out[0].image
    assert np.array_equal(img[-y0:-y0 + 180, -x0:-x0 + 320], frame.image)
    assert (img[0, 0] == yolo_ops.FILL).all() or (img[-1, -1] == yolo_ops.FILL).all()
    got = shapes.finish(out[0].shapes, 0.0)
    assert np.allclose(np.asarray(got[0][1][0]), ring - (x0, y0), atol=1e-9)


def test_рамки_переносятся_и_режутся_так_же():
    image = np.zeros((H, W, 3), np.uint8)
    box = (3, 330 / W, 220 / H, 60 / W, 40 / H)              # 300..360 × 200..240
    edge = (1, 650 / W, 300 / H, 40 / W, 40 / H)             # 630..670: видно 25 %
    frame = yolo_ops.Frame(image, [box, edge], [])
    got = smart_crop.cut(frame, (0, 0, 640, 640), 640, 640, 0.5, 8)
    assert len(got.boxes) == 1
    cls, cx, cy, bw, bh = got.boxes[0]
    assert cls == 3
    assert (cx * 640, cy * 640, bw * 640, bh * 640) == pytest.approx((330, 220, 60, 40))


# --------------------------------------------------------------------------- #
# Узел в графе
# --------------------------------------------------------------------------- #
def graph(*ops):
    """Источник → узел (одна операция — «Аугментация», несколько — «Поток») → Выход."""
    if len(ops) == 1:
        node = {"id": "n", "type": "aug", "params": {"op": ops[0][0], "args": ops[0][1], "chance": 1}}
    else:
        node = {"id": "n", "type": "flow", "params": {"ops": [
            {"op": op, "args": args, "chance": 1} for op, args in ops]}}
    return {"nodes": [{"id": "s", "type": "source", "params": {}}, node,
                      {"id": "o", "type": "output", "params": {}}],
            "edges": [{"from": "s", "out": "out", "to": "n", "in": "in"},
                      {"from": "n", "out": "out", "to": "o", "in": "in"}]}


def sample_of(rings, seed=0, flat=False):
    if flat:
        image = np.full((H, W, 3), (150, 90, 60), dtype=np.uint8)
    else:
        image = np.random.default_rng(seed).integers(0, 255, (H, W, 3), dtype=np.uint8)
    return engine.Sample(image, [], [(k, [r.tolist()]) for k, r in enumerate(rings)], sid="")


def test_из_узла_выходит_несколько_образцов_со_своими_номерами():
    rings = scattered(15, 2)
    compiled = engine.compile_graph(graph(("SmartCrop", ARGS)))
    made = engine.run_frame(compiled, sample_of(rings), "set", "img-1")
    assert len(made) > 1
    sids = [s.sid for _, s in made]
    assert sids == [f".c{k}" for k in range(len(made))]
    assert len({s.ordinal for _, s in made}) == len(made)
    again = engine.run_frame(compiled, sample_of(rings), "set", "img-1")
    assert all(np.array_equal(a.image, b.image) for (_, a), (_, b) in zip(made, again))


def test_шаги_после_кропа_идут_по_каждому_со_своим_зерном():
    rings = scattered(15, 3)
    flow = engine.compile_graph(graph(("SmartCrop", ARGS), ("YoloHSV", {"hsv_h": 0.5, "hsv_s": 0.5, "hsv_v": 0.5})))
    plain = engine.compile_graph(graph(("SmartCrop", ARGS)))
    coloured = engine.run_frame(flow, sample_of(rings), "set", "img-2")
    bare = engine.run_frame(plain, sample_of(rings), "set", "img-2")
    assert len(coloured) == len(bare) > 1
    # Окна — те же (зерно кропа то же), контуры — те же
    for (_, c), (_, b) in zip(coloured, bare):
        assert c.image.shape == b.image.shape and not np.array_equal(c.image, b.image)
        assert [p for _, p in c.polys] == [p for _, p in b.polys]
    # Однотонный кадр: кропы одинаковы, и разный цвет после HSV даёт только
    # своё зерно у каждого кропа.
    flat = engine.run_frame(flow, sample_of(rings, flat=True), "set", "img-2")
    colours = {tuple(s.image[0, 0]) for _, s in flat}
    assert len(colours) > 1


def test_онлайн_не_принимает_умный_кроп():
    got = engine.online_problems(graph(("SmartCrop", ARGS)), polygons=True)
    assert any("только для сборки набора" in p for p in got)


def test_apply_не_прячет_несколько_образцов():
    compiled = engine.compile_graph(graph(("SmartCrop", ARGS)))
    with pytest.raises(ValueError, match="apply_all"):
        engine.apply(compiled, compiled.by_id["n"], sample_of(scattered(3, 1)), 1)


def test_мастер_считает_кропы_по_разметке():
    """План сборки берёт число кропов из разметки кадров строки."""
    images, anns = [], {}
    for k in range(4):
        img = SimpleNamespace(id=f"i{k}", width=W, height=H, file_path="")
        rings = scattered(6 + k, 10 + k)
        anns[img.id] = [SimpleNamespace(class_id="c", ann_type="polygon",
                                        geometry={"parts": [r.tolist()]}) for r in rings]
        images.append(img)
    picked = SimpleNamespace(images=images, tags_of={}, anns=anns, export_id={"c": 0},
                             ann_type="polygon")
    from dataprep_svc import builder

    doc = graph(("SmartCrop", ARGS))
    fan = feeds.crop_fanout(doc, images, picked)
    args = registry.clamp_args("SmartCrop", ARGS)
    want = sum(smart_crop.count([], builder.sample_of(i, anns[i.id], {"c": 0}, "polygon", read=False).polys,
                                W, H, args) for i in images) / 4
    assert fan == {"n": pytest.approx(want)} and want > 1
    rows = [{"part": "train", "position": 0, "graph_version_id": "v",
             "bindings": [{"source_node": "s", "feed": "train", "tag_ids": []}]}]
    units = feeds.plan_units(rows, lambda _v: doc, picked, {i.id: "train" for i in images})
    assert units[0]["expected"] == pytest.approx(want * 4)
