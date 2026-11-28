"""Контуры через узлы графа — вершинами, с точностью до пикселя.

Обещание простое: контур после узла лежит ровно там, куда уехали пиксели
объекта. Нарушение не видно ни в отчёте сборки, ни глазом на превью в
полтораста пикселей, поэтому каждое свойство закрыто числом. Подрезка кадром
сверяется с пересечением по сетке точек, перенос узлом — с тем, что узел
сделал с картинкой: площадь и центр тяжести пикселей объекта против площади и
центра его контура.
"""
import types

import numpy as np
import pytest

from dataprep_svc import shapes


def inside(points, ring):
    """Точки внутри кольца по правилу чётности."""
    a = np.asarray(ring, dtype=float)
    x, y = points[:, 0], points[:, 1]
    odd = np.zeros(len(points), dtype=bool)
    for (ax, ay), (bx, by) in zip(a, np.roll(a, -1, axis=0)):
        cross = (ay > y) != (by > y)
        if cross.any():
            at = ax + (y[cross] - ay) * (bx - ax) / (by - ay)
            odd[cross] ^= x[cross] < at
    return odd


def star(cx, cy, n=9, low=20, high=50, seed=0):
    """Простое кольцо: углы по порядку, радиусы случайные."""
    rng = np.random.default_rng(seed)
    ang = np.sort(rng.uniform(0, 2 * np.pi, n))
    rad = rng.uniform(low, high, n)
    return np.c_[cx + np.cos(ang) * rad, cy + np.sin(ang) * rad]


# --------------------------------------------------------------------------- #
# Подрезка кадром — без albumentations
# --------------------------------------------------------------------------- #
def test_кольцо_внутри_кадра_не_пересчитывается():
    ring = np.array([[10.25, 10.5], [50.0, 12.0], [30.0, 40.75]])
    got = shapes.clip_ring(ring, 100, 100)
    assert len(got) == 1 and np.array_equal(got[0], ring)


def test_квадрат_за_краем_режется_ровно_по_краю():
    got = shapes.clip_ring([[-10, 10], [30, 10], [30, 50], [-10, 50]], 100, 100)
    assert len(got) == 1
    assert shapes.area(got[0]) == pytest.approx(30 * 40)
    assert got[0][:, 0].min() == 0.0


def test_дуга_за_краем_даёт_два_куска_без_перемычки():
    """П-образная фигура, перекладина которой ушла за левый край. Одно кольцо
    с перемычкой по краю дало бы при растеризации полосу вдоль границы."""
    u = [[-20, 0], [20, 0], [20, 10], [-5, 10], [-5, 30], [20, 30], [20, 40], [-20, 40]]
    got = shapes.clip_ring(u, 100, 100)
    assert len(got) == 2
    assert sorted(shapes.area(r) for r in got) == pytest.approx([200, 200])
    for ring in got:
        assert ring[:, 1].max() - ring[:, 1].min() == pytest.approx(10)


def test_касание_края_вершиной_не_даёт_куска():
    assert shapes.clip_ring([[-40, 50], [-20, 30], [0, 50], [-20, 70]], 100, 100) == []
    got = shapes.clip_ring([[-10, 50], [10, 30], [30, 50], [10, 70]], 100, 100)
    # Ромб 40 × 40 (площадь 800), за краем — треугольник 10 × 20.
    assert len(got) == 1 and shapes.area(got[0]) == pytest.approx(800 - 100)


def test_подрезка_совпадает_с_пересечением_на_случайных_фигурах():
    """Сто фигур через все четыре края и углы. Куски не должны перекрываться
    и вместе обязаны покрывать ровно пересечение с кадром."""
    step = np.arange(-60.0, 160.0, 0.5) + 0.25
    grid = np.stack(np.meshgrid(step, step), -1).reshape(-1, 2)
    frame = (grid[:, 0] > 0) & (grid[:, 0] < 100) & (grid[:, 1] > 0) & (grid[:, 1] < 80)
    rng = np.random.default_rng(7)
    split = 0
    for k in range(100):
        cx, cy = rng.uniform(-20, 120), rng.uniform(-20, 100)
        ring = star(cx, cy, n=int(rng.integers(5, 25)), low=5, high=60, seed=k)
        parts = shapes.clip_ring(ring, 100, 80)
        want = inside(grid, ring) & frame
        got = np.zeros(len(grid), dtype=int)
        for part in parts:
            got += inside(grid, part)
        assert got.max() <= 1, "куски перекрываются"
        assert np.array_equal(got.astype(bool), want)
        split += len(parts) > 1
    assert split > 0, "проверка не встретила ни одного распада на куски"


def test_доля_видимого_и_свой_порог_шага():
    ring = np.array([[-30.0, 0], [10, 0], [10, 10], [-30, 10]])   # в кадре четверть
    strict = shapes.Shape(1, [ring], cut=0.5, moved=True, touched=True)
    assert shapes.clip([strict], 100, 100)[0].parts == []
    mild = shapes.Shape(1, [ring], cut=0.2, moved=True, touched=True)
    got = shapes.clip([mild], 100, 100)[0]
    assert got.seen == pytest.approx(0.25)
    assert shapes.finish([got], 0.15) and not shapes.finish([got], 0.3)


def test_нетронутый_контур_выходит_теми_же_точками():
    parts = [[[1.5, 2.25], [9.0, 2.0], [5.0, 8.75]]]
    out = shapes.finish(shapes.wrap([(3, parts)]))
    assert out == [(3, parts)] and out[0][1] is parts


# --------------------------------------------------------------------------- #
# Перенос узлами каталога
# --------------------------------------------------------------------------- #
A = pytest.importorskip("albumentations")
cv2 = pytest.importorskip("cv2")
from dataprep_svc import engine, ops  # noqa: E402

SS = 8


def cover(parts, w, h):
    """Доля площади каждого пикселя внутри контура: 8×8 точек на пиксель.

    Не ``fillPoly``: тот берёт граничные субпиксели и раздувает фигуру на
    ~1/16 px, а у узла с масштабом этот перекос масштабируется вместе с
    картинкой — мерка врала бы сама.
    """
    out = np.zeros((h, w))
    rings = [np.asarray(r, dtype=float) for r in parts]
    flat = np.concatenate(rings)
    x0, y0 = np.maximum(np.floor(flat.min(axis=0)).astype(int), 0)
    x1 = min(int(np.ceil(flat[:, 0].max())), w)
    y1 = min(int(np.ceil(flat[:, 1].max())), h)
    if x1 <= x0 or y1 <= y0:
        return out
    sub = (np.arange(SS) + 0.5) / SS
    xs = (np.arange(x0, x1)[:, None] + sub).ravel()
    ys = (np.arange(y0, y1)[:, None] + sub).ravel()
    points = np.stack(np.meshgrid(xs, ys), -1).reshape(-1, 2)
    hit = np.zeros(len(points), dtype=bool)
    for ring in rings:
        hit ^= inside(points, ring)
    out[y0:y1, x0:x1] = hit.reshape(y1 - y0, SS, x1 - x0, SS).mean(axis=(1, 3))
    return out


def pixel_moments(cov):
    h, w = cov.shape
    ys, xs = np.mgrid[:h, :w] + 0.5
    m = cov.sum()
    return m, (cov * xs).sum() / m, (cov * ys).sum() / m


def ring_moments(parts):
    total = cx = cy = 0.0
    for ring in parts:
        a = np.asarray(ring, float)
        b = np.roll(a, -1, axis=0)
        c = a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]
        total += c.sum() / 2
        cx += ((a[:, 0] + b[:, 0]) * c).sum() / 6
        cy += ((a[:, 1] + b[:, 1]) * c).sum() / 6
    return abs(total), cx / total, cy / total


def graph(*steps):
    return {"v": 1, "nodes": [
        {"id": "src", "type": "source", "params": {}},
        {"id": "n", "type": "flow", "params": {"ops": [
            {"op": op, "args": args, "chance": 1.0} for op, args in steps]}},
        {"id": "out", "type": "output", "params": {}},
    ], "edges": [
        {"from": "src", "out": "out", "to": "n", "in": "in"},
        {"from": "n", "out": "out", "to": "out", "in": "in"},
    ]}


def run(steps, parts, seed, w=320, h=240, min_visibility=0.0):
    compiled = engine.compile_graph(graph(*steps), min_visibility=min_visibility)
    cov = cover(parts, w, h)
    img = np.repeat((cov * 255 + 0.5).astype(np.uint8)[:, :, None], 3, axis=2)
    sample = engine.Sample(img, [], [(0, [np.asarray(r).tolist() for r in parts])])
    return engine.apply(compiled, compiled.by_id["n"], sample, seed)


GEOMETRY = [
    ("HorizontalFlip", {}),
    ("Rotate", {"limit": 30}),
    ("ShiftScaleRotate", {"shift_limit": 0.1, "scale_limit": 0.3, "rotate_limit": 30}),
    ("Perspective", {"scale": [0.05, 0.1]}),
    ("RandomAreaCrop", {"scale": [0.4, 0.7], "min_visibility": 0.1}),
    ("FractionCrop", {"x_range": [0.3, 0.9], "y_range": [0.05, 0.6], "min_visibility": 0.0}),
    ("RandomSizedBBoxSafeCrop", {"height": 200, "width": 300}),
]


@pytest.mark.parametrize("op,args", GEOMETRY)
def test_контур_лежит_там_же_где_пиксели(op, args):
    """Площадь и центр тяжести пикселей объекта после узла — против точных
    площади и центра его контура. Сдвиг контура на пиксель (отражение без
    поправки на центр пикселя) сдвигает центр на полпикселя и больше;
    допуск — 0,05."""
    checked = 0
    for seed in range(8):
        ring = star(160, 120, n=11, low=30, high=90, seed=seed)
        got = run([(op, args)], [ring], seed)
        img = got.image[:, :, 0].astype(float) / 255
        if not got.polys:
            assert img.sum() < 0.1 * cover([ring], 320, 240).sum()
            continue
        m_img, x_img, y_img = pixel_moments(img)
        m_poly, x_poly, y_poly = ring_moments(got.polys[0][1])
        assert m_poly == pytest.approx(m_img, rel=0.01)
        assert abs(x_poly - x_img) < 0.05 and abs(y_poly - y_img) < 0.05
        checked += 1
    assert checked >= 4


def test_кроп_и_поворот_не_возвращают_отрезанное():
    """Подрежь мы только в конце цепочки — отрезанная кропом половина
    вернулась бы в разметку на чёрном углу после поворота."""
    ring = np.array([[100.0, 80], [220, 80], [220, 160], [100, 160]])
    for seed in range(6):
        got = run([("FractionCrop", {"x_range": [0.0, 0.5], "y_range": [0.0, 1.0],
                                     "min_visibility": 0.1}),
                   ("Rotate", {"limit": 40})], [ring], seed)
        h, w = got.image.shape[:2]
        img = got.image[:, :, 0].astype(float) / 255
        poly = cover(got.polys[0][1], w, h)
        assert np.clip(poly - img, 0, None).sum() < 0.01 * poly.sum()
        assert ring_moments(got.polys[0][1])[0] == pytest.approx(img.sum(), rel=0.01)


def test_узел_цвета_не_трогает_контур():
    parts = [[[12.5, 30.25], [90.75, 33.0], [60.0, 101.5]], [[150.0, 20.0], [170.0, 22.0], [160.0, 40.0]]]
    compiled = engine.compile_graph(graph(
        ("HueSaturationValue", {}), ("RandomBrightnessContrast", {}),
        ("GaussNoise", {}), ("ToGray", {})))
    img = np.full((240, 320, 3), 90, np.uint8)
    got = engine.apply(compiled, compiled.by_id["n"], engine.Sample(img, [], [(2, parts)]), 5)
    assert got.polys == [(2, parts)] and got.polys[0][1] is parts


def test_семьдесят_объектов_не_теряются():
    """Маски возили не больше 64 объектов, остальные пропадали молча."""
    polys = [(k % 5, [[[x, y], [x + 8, y], [x + 4, y + 8]]])
             for k, (x, y) in enumerate((20 + 30 * (k % 10), 20 + 30 * (k // 10)) for k in range(70))]
    img = np.zeros((240, 320, 3), np.uint8)
    for steps in ([("RandomBrightnessContrast", {})], [("HorizontalFlip", {})]):
        compiled = engine.compile_graph(graph(*steps))
        got = engine.apply(compiled, compiled.by_id["n"], engine.Sample(img, [], polys), 1)
        assert len(got.polys) == 70


@pytest.mark.parametrize("op,args", [g for g in GEOMETRY if g[0] != "RandomSizedBBoxSafeCrop"])
def test_контуры_не_меняют_случайность_картинки(op, args):
    """Пересборка тем же зерном даёт те же картинки, что и до точных
    контуров: полигоны едут рядом, жребия не трогая."""
    ring = star(160, 120, seed=3)
    compiled = engine.compile_graph(graph((op, args)))
    node = compiled.by_id["n"]
    img = np.random.default_rng(0).integers(0, 255, (240, 320, 3), dtype=np.uint8)
    for seed in range(4):
        with_poly = engine.apply(compiled, node, engine.Sample(img, [], [(0, [ring.tolist()])]), seed)
        bare = engine.apply(compiled, node, engine.Sample(img, [], []), seed)
        assert np.array_equal(with_poly.image, bare.image)


def test_безопасный_кроп_бережёт_контуры():
    """Без рамок библиотека резала кадр с одними контурами как попало."""
    objects = [(0, [[[20.0, 30], [70, 30], [70, 200], [20, 200]]]),
               (1, [[[250.0, 20], [300, 20], [300, 60], [250, 60]]])]
    pipe = ops.PolygonCompose([ops.RandomSizedBBoxSafeCrop(height=200, width=300, p=1)])
    img = np.zeros((240, 320, 3), np.uint8)
    for seed in range(10):
        pipe.set_random_seed(seed)
        done = pipe(image=img, polygons=shapes.wrap(objects))
        assert done["image"].shape[:2] == (200, 300)
        assert [s.seen for s in done["polygons"]] == pytest.approx([1.0, 1.0])


def test_кроп_держит_объект_в_окне():
    """Объект в углу кадра: кроп в половину стороны без флажка часто уводит
    его за край, и копия выпадает из набора; с флажком — ни разу. Для
    контуров и для рамок одинаково."""
    corner = np.array([[290.0, 210], [315, 210], [315, 235], [290, 235]])
    box = (0, 302.5 / 320, 222.5 / 240, 25 / 320, 25 / 240)
    img = np.zeros((240, 320, 3), np.uint8)
    lost = {}
    for keep in (False, True):
        step = ("RandomAreaCrop", {"scale": [0.5, 0.5], "min_visibility": 0.9,
                                   "keep_object": keep})
        compiled = engine.compile_graph(graph(step))
        node = compiled.by_id["n"]
        lost[keep] = 0
        for seed in range(20):
            lost[keep] += not run([step], [corner], seed).polys
            lost[keep] += not engine.apply(compiled, node, engine.Sample(img, [box], []), seed).boxes
    assert lost[True] == 0 and lost[False] > 10


def test_отражённый_край_не_даёт_неверный_контур():
    pipe = ops.PolygonCompose([ops.ShiftScaleRotate(
        shift_limit=0, scale_limit=(-0.5, -0.4), rotate_limit=0,
        border_mode=cv2.BORDER_REFLECT_101, p=1)])
    pipe.set_random_seed(1)
    img = np.zeros((240, 320, 3), np.uint8)
    with pytest.raises(ValueError, match="размножил"):
        pipe(image=img, polygons=shapes.wrap([(0, [star(160, 120).tolist()])]))


# --------------------------------------------------------------------------- #
# Рамки из контуров в боксовом наборе
# --------------------------------------------------------------------------- #
def test_рамка_повёрнутого_контура_снимается_с_контура():
    """Ромб, повёрнутый на 45°, — квадрат со стороной 70,7. Рамка ромба,
    повёрнутая так же, охватила бы 141 × 141."""
    from dataprep_svc import builder

    rhomb = [[150.0, 70], [200, 120], [150, 170], [100, 120]]
    pipe = ops.PolygonCompose([ops.Rotate(limit=(45, 45), p=1)])
    pipe.set_random_seed(0)
    done = pipe(image=np.zeros((240, 320, 3), np.uint8), polygons=shapes.wrap([(4, [rhomb])]))
    sample = engine.Sample(done["image"], [], shapes.finish(done["polygons"]))
    (line,) = builder.lines_of(sample, "bbox", 320, 240)
    _, _, _, bw, bh = map(float, line.split())
    assert bw * 320 == pytest.approx(100 / 2 ** 0.5, abs=0.02)
    assert bh * 240 == pytest.approx(100 / 2 ** 0.5, abs=0.02)


def test_кадр_как_есть_даёт_те_же_рамки_что_выгрузка():
    from common import selection
    from dataprep_svc import builder

    anns = [
        types.SimpleNamespace(class_id="a", ann_type="polygon",
                              geometry={"parts": [[[10.3, 20.7], [80.2, 25.0], [40.0, 90.9]]]}),
        types.SimpleNamespace(class_id="b", ann_type="bbox",
                              geometry={"x": 5, "y": 6, "w": 50, "h": 40}),
    ]
    image = types.SimpleNamespace(width=320, height=240, file_path="x.jpg")
    ids = {"a": 0, "b": 1}
    base = builder.sample_of(image, anns, ids, "bbox", read=False)
    want = sorted(selection.row_line(ids[a.class_id], a, 320, 240, "bbox") for a in anns)
    assert sorted(builder.lines_of(base, "bbox", 320, 240)) == want
