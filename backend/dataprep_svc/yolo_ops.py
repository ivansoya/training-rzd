"""Узлы «в стиле YOLO»: мозаика, аффинное, HSV, отражение ↕, mixup, copy-paste, BGR.

Своим кодом, без albumentations: numpy и OpenCV. Формулы — те же, что у
ultralytics 8.4 (``ultralytics/data/augment.py``), чтобы «как у YOLO» значило
ровно это. Разница одна, и она нарочно: контуры едут вершинами той же матрицей,
что пиксели, и подрезаются краем (``shapes.py``), а не охватом рамки и не
растром.

Четыре узла смотрят на соседние кадры: мозаика берёт ещё три, mixup и
copy-paste «из другого кадра» — ещё один. Соседа даёт исполнитель
(``engine.Context.neighbour``): при сборке — кадр той же строки набора, при
онлайн-обучении — кадр того же датасета, в превью — кадр проекта. Сосед
приходит как есть, из «Источника», мимо узлов до мозаики: ставьте её первой,
как у YOLO. Соседа нет — мозаика берёт сам кадр, mixup и copy-paste из
другого кадра не срабатывают.

Координаты — как в ``shapes.py``: пиксель i занимает отрезок [i, i+1]. OpenCV
считает целое число центром пикселя, поэтому вершины идут через его матрицу со
сдвигом на полпикселя туда и обратно.
"""
import math
import random

import cv2
import numpy as np

from dataprep_svc import shapes

# Пустые места — серым, как у ultralytics.
FILL = 114
# Мельче двух пикселей по стороне объект после аффинного выбрасывается — как
# ``box_candidates`` у YOLO: такую рамку модель всё равно не выучит.
MIN_SIDE = 2.0
# Copy-paste не кладёт объект, который закрыл бы больше этой доли рамки
# уже размеченного. Порог ultralytics.
PASTE_IOA = 0.30
# Перспектива у YOLO задана в пикселях кадра 640. Здесь — в тех же единицах,
# пересчитанных на размер кадра: одна настройка значит одно и то же и на
# 960 в загрузчике, и на 3040 при сборке набора.
PERSPECTIVE_SIDE = 640.0

# Что обучение выключает в последние эпохи вместе с мозаикой — как
# ``close_mosaic`` у ultralytics (он гасит mosaic, mixup и copy_paste).
CLOSING = frozenset({"YoloMosaic", "YoloMixup", "YoloCopyPaste"})


class Frame:
    """Кадр между шагами узла: картинка RGB, рамки YOLO и контуры-объекты.

    ``boxes`` — ``(класс, cx, cy, w, h)`` в долях кадра, ``shapes`` — объекты
    ``shapes.Shape`` в пикселях.
    """

    __slots__ = ("image", "boxes", "shapes")

    def __init__(self, image, boxes, items):
        self.image = image
        self.boxes = list(boxes)
        self.shapes = list(items)


def frame_of(sample):
    """Образец исполнителя — в кадр шага."""
    return Frame(sample.image, sample.boxes, shapes.wrap(sample.polys))


def many():
    """Свои операции, из которых выходит несколько кадров: ``{операция: функция}``.

    Пока одна — умный кроп (``smart_crop.py``). Импорт местный: тот модуль сам
    берёт отсюда ``Frame`` и перенос разметки."""
    from dataprep_svc import smart_crop

    return {smart_crop.OP: smart_crop.run}


def owns(op):
    """Своя ли операция — исполняет ли её ``Step``, а не albumentations."""
    return op in RUN or op in many()


class Step:
    """Один свой шаг цепочки узла: операция, её доводы и вероятность.

    ``fanout`` — шаг отдаёт список кадров (``many``); не сработав по
    вероятности, он, как любой шаг, пропускает кадр как есть."""

    polygons_ok = True

    def __init__(self, op, args, chance):
        from dataprep_svc import registry

        self.op = op
        self.args = registry.clamp_args(op, args)
        self.chance = float(chance)
        self.fanout = op not in RUN
        self.fn = RUN[op] if op in RUN else many()[op]

    def __call__(self, frame, seed, ctx, min_visibility):
        """(кадр или список кадров, сработал ли). Случайность — только от ``seed``."""
        if ctx is not None and self.op in ctx.skip:
            return frame, False
        rnd = random.Random(int(seed))
        if rnd.random() >= self.chance:
            return frame, False
        gen = np.random.default_rng(int(seed) % (2 ** 64))
        got = self.fn(frame, self.args, rnd, gen, ctx, float(min_visibility))
        return (frame, False) if got is None else (got, True)


# --------------------------------------------------------------------------- #
# Перенос разметки
# --------------------------------------------------------------------------- #
def project(M, ring):
    """Вершины через матрицу OpenCV 3×3. ``None`` — точка ушла за горизонт
    перспективы: кольцо из такого не собрать."""
    r = np.asarray(ring, dtype=float) - 0.5
    w = r @ M[2, :2] + M[2, 2]
    if (w <= 1e-6).any():
        return None
    q = r @ M[:2, :2].T + M[:2, 2]
    return q / w[:, None] + 0.5


def clip_rect(ring, rect):
    """Кольцо, подрезанное прямоугольником ``(x0, y0, x1, y1)``, — списком колец."""
    x0, y0, x1, y1 = rect
    if x1 <= x0 or y1 <= y0:
        return []
    r = np.asarray(ring, dtype=float)
    off = np.array([x0, y0], dtype=float)
    return [part + off for part in shapes.clip_ring(r - off, x1 - x0, y1 - y0)]


def move_shapes(items, fn, rect, *, frame=None, min_side=0.0):
    """Объекты через функцию вершин ``fn`` и подрезку прямоугольником ``rect``.

    ``frame`` — (w, h) кадра до шага: сперва подрезаем им, за краем пикселей
    нет. Доля видимого — по площади после переноса и после подрезки, от
    масштаба шага она не зависит; общий порог проверит ``shapes.finish``.
    """
    out = []
    for s in items:
        rings = list(s.parts or ())
        if frame is not None:
            rings = [r for ring in rings for r in shapes.clip_ring(ring, *frame)]
        moved = []
        for ring in rings:
            got = fn(ring)
            if got is None:
                moved = []
                break
            moved.append(got)
        before = sum(shapes.area(r) for r in moved)
        kept = [part for r in moved for part in clip_rect(r, rect)]
        box = shapes.bounds(kept) if kept else None
        if (not kept or before <= 0 or box is None
                or box[2] - box[0] < min_side or box[3] - box[1] < min_side):
            out.append(shapes.Shape(s.cls, [], 0.0, None, False, True))
            continue
        share = sum(shapes.area(r) for r in kept) / before
        out.append(shapes.Shape(s.cls, kept, s.seen * share, None, False, True))
    return out


def move_boxes(boxes, size_in, fn, rect, size_out, min_visibility, *, min_side=0.0):
    """Рамки YOLO через ту же функцию вершин: углы → охват → подрезка.

    Рамка, от которой в ``rect`` осталось меньше ``min_visibility`` её охвата
    после переноса, выпадает — как ``BboxParams(min_visibility)`` у узлов
    albumentations.
    """
    w_in, h_in = size_in
    w_out, h_out = size_out
    x0r, y0r, x1r, y1r = rect
    out = []
    for cls, cx, cy, bw, bh in boxes:
        x0, x1 = (cx - bw / 2) * w_in, (cx + bw / 2) * w_in
        y0, y1 = (cy - bh / 2) * h_in, (cy + bh / 2) * h_in
        got = fn(np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], dtype=float))
        if got is None:
            continue
        a0, b0 = got.min(axis=0)
        a1, b1 = got.max(axis=0)
        whole = (a1 - a0) * (b1 - b0)
        c0, d0 = max(a0, x0r), max(b0, y0r)
        c1, d1 = min(a1, x1r), min(b1, y1r)
        if whole <= 0 or c1 <= c0 or d1 <= d0:
            continue
        if (c1 - c0) * (d1 - d0) / whole < min_visibility:
            continue
        if c1 - c0 < min_side or d1 - d0 < min_side:
            continue
        out.append((int(cls), (c0 + c1) / 2 / w_out, (d0 + d1) / 2 / h_out,
                    (c1 - c0) / w_out, (d1 - d0) / h_out))
    return out


def resize_to(image, width, height):
    """Кадр — в ``width × height``. Масштаб по осям — точный для вершин:
    ``cv2.resize`` совмещает углы кадра, то есть x → x · new / old."""
    h, w = image.shape[:2]
    if (w, h) == (width, height):
        return image
    shrink = width * height < w * h
    return cv2.resize(image, (width, height),
                      interpolation=cv2.INTER_AREA if shrink else cv2.INTER_LINEAR)


def fit_into(frame, width, height, min_visibility):
    """Кадр — внутрь ``width × height`` с сохранением пропорций, по центру,
    поля серым. Так берёт второй кадр mixup и copy-paste «из другого кадра»."""
    h, w = frame.image.shape[:2]
    r = min(width / w, height / h)
    nw, nh = max(1, round(w * r)), max(1, round(h * r))
    dx, dy = (width - nw) // 2, (height - nh) // 2
    canvas = np.full((height, width, 3), FILL, dtype=np.uint8)
    canvas[dy:dy + nh, dx:dx + nw] = resize_to(frame.image, nw, nh)
    sx, sy = nw / w, nh / h

    def fn(ring):
        return np.asarray(ring, dtype=float) * (sx, sy) + (dx, dy)

    rect = (dx, dy, dx + nw, dy + nh)
    return Frame(
        canvas,
        move_boxes(frame.boxes, (w, h), fn, rect, (width, height), min_visibility),
        move_shapes(frame.shapes, fn, rect, frame=(w, h)),
    )


# --------------------------------------------------------------------------- #
# Узлы
# --------------------------------------------------------------------------- #
def mosaic(frame, args, rnd, gen, ctx, min_visibility):
    """Четыре кадра в одном, как ``Mosaic`` ultralytics (n = 4).

    Холст — два кадра по стороне, центр сшивки — случайно в средней его
    половине, кадр-хозяин — в левом верхнем углу сшивки. Выход — середина
    холста, квадрат со стороной длинной стороны кадра: то же окно, что
    вырезает из мозаики ``RandomPerspective`` YOLO без масштаба и сдвига.
    Холст целиком не строится — только окно, иначе на кадре 3040 это был бы
    массив в сотню мегабайт.
    """
    h, w = frame.image.shape[:2]
    s = max(h, w)
    half = s // 2
    tiles = [frame]
    for _ in range(3):
        other = ctx.neighbour(rnd) if ctx is not None else None
        tiles.append(frame_of(other) if other is not None else frame)
    xc = int(rnd.uniform(half, half + s))
    yc = int(rnd.uniform(half, half + s))

    out = np.full((s, s, 3), FILL, dtype=np.uint8)
    boxes, items = [], []
    for i, tile in enumerate(tiles):
        th0, tw0 = tile.image.shape[:2]
        r = s / max(th0, tw0)
        tw, th = max(1, round(tw0 * r)), max(1, round(th0 * r))
        img = resize_to(tile.image, tw, th)
        if i == 0:
            x1a, y1a, x2a, y2a = max(xc - tw, 0), max(yc - th, 0), xc, yc
            x1b, y1b = tw - (x2a - x1a), th - (y2a - y1a)
        elif i == 1:
            x1a, y1a, x2a, y2a = xc, max(yc - th, 0), min(xc + tw, 2 * s), yc
            x1b, y1b = 0, th - (y2a - y1a)
        elif i == 2:
            x1a, y1a, x2a, y2a = max(xc - tw, 0), yc, xc, min(2 * s, yc + th)
            x1b, y1b = tw - (x2a - x1a), 0
        else:
            x1a, y1a, x2a, y2a = xc, yc, min(xc + tw, 2 * s), min(2 * s, yc + th)
            x1b, y1b = 0, 0
        # Ячейка в координатах окна [half, half + s).
        wx0, wy0 = max(x1a, half), max(y1a, half)
        wx1, wy1 = min(x2a, half + s), min(y2a, half + s)
        if wx1 <= wx0 or wy1 <= wy0:
            continue
        sx0, sy0 = x1b + (wx0 - x1a), y1b + (wy0 - y1a)
        out[wy0 - half:wy1 - half, wx0 - half:wx1 - half] = \
            img[sy0:sy0 + (wy1 - wy0), sx0:sx0 + (wx1 - wx0)]

        sx, sy = tw / tw0, th / th0
        dx, dy = x1a - x1b - half, y1a - y1b - half

        def fn(ring, sx=sx, sy=sy, dx=dx, dy=dy):
            return np.asarray(ring, dtype=float) * (sx, sy) + (dx, dy)

        rect = (wx0 - half, wy0 - half, wx1 - half, wy1 - half)
        items += move_shapes(tile.shapes, fn, rect, frame=(tw0, th0))
        boxes += move_boxes(tile.boxes, (tw0, th0), fn, rect, (s, s), min_visibility)
    return Frame(out, boxes, items)


def affine_matrix(width, height, args, rnd):
    """Матрица ``RandomPerspective.affine_transform`` ultralytics: центр,
    перспектива, поворот с масштабом, скос, сдвиг — в этом порядке."""
    C = np.eye(3)
    C[0, 2], C[1, 2] = -width / 2, -height / 2
    P = np.eye(3)
    k = float(args["perspective"]) * PERSPECTIVE_SIDE / max(width, height)
    P[2, 0], P[2, 1] = rnd.uniform(-k, k), rnd.uniform(-k, k)
    R = np.eye(3)
    angle = rnd.uniform(-args["degrees"], args["degrees"])
    scale = rnd.uniform(1 - args["scale"], 1 + args["scale"])
    R[:2] = cv2.getRotationMatrix2D(angle=angle, center=(0, 0), scale=scale)
    S = np.eye(3)
    S[0, 1] = math.tan(math.radians(rnd.uniform(-args["shear"], args["shear"])))
    S[1, 0] = math.tan(math.radians(rnd.uniform(-args["shear"], args["shear"])))
    T = np.eye(3)
    t = args["translate"]
    T[0, 2] = rnd.uniform(0.5 - t, 0.5 + t) * width
    T[1, 2] = rnd.uniform(0.5 - t, 0.5 + t) * height
    return T @ S @ R @ P @ C


def affine(frame, args, rnd, gen, ctx, min_visibility):
    """Поворот, сдвиг, масштаб, скос и перспектива одной матрицей, как у YOLO."""
    h, w = frame.image.shape[:2]
    M = affine_matrix(w, h, args, rnd)
    if np.allclose(M, np.eye(3)):
        return frame
    border = (FILL, FILL, FILL)
    if M[2, 0] or M[2, 1]:
        image = cv2.warpPerspective(frame.image, M, dsize=(w, h), borderValue=border)
    else:
        image = cv2.warpAffine(frame.image, M[:2], dsize=(w, h), borderValue=border)

    def fn(ring):
        return project(M, ring)

    rect = (0, 0, w, h)
    return Frame(
        image,
        move_boxes(frame.boxes, (w, h), fn, rect, (w, h), min_visibility,
                   min_side=MIN_SIDE),
        move_shapes(frame.shapes, fn, rect, frame=(w, h), min_side=MIN_SIDE),
    )


def hsv(frame, args, rnd, gen, ctx, min_visibility):
    """``RandomHSV`` ultralytics 8.4: тон сдвигом, насыщенность и яркость
    множителем, чистый белый не окрашивается. Контуры не трогаются."""
    gains = (args["hsv_h"], args["hsv_s"], args["hsv_v"])
    if not any(gains):
        return None
    r = np.array([rnd.uniform(-1, 1) * g for g in gains])
    x = np.arange(0, 256, dtype=float)
    lut_hue = ((x + r[0] * 180) % 180).astype(np.uint8)
    lut_sat = np.clip(x * (r[1] + 1), 0, 255).astype(np.uint8)
    lut_val = np.clip(x * (r[2] + 1), 0, 255).astype(np.uint8)
    lut_sat[0] = 0
    hue, sat, val = cv2.split(cv2.cvtColor(frame.image, cv2.COLOR_RGB2HSV))
    merged = cv2.merge((cv2.LUT(hue, lut_hue), cv2.LUT(sat, lut_sat),
                        cv2.LUT(val, lut_val)))
    return Frame(cv2.cvtColor(merged, cv2.COLOR_HSV2RGB), frame.boxes, frame.shapes)


def flip_vertical(frame, args, rnd, gen, ctx, min_visibility):
    """Отражение сверху вниз: y → h − y, точно до float."""
    h, w = frame.image.shape[:2]

    def fn(ring):
        r = np.asarray(ring, dtype=float)
        return np.c_[r[:, 0], h - r[:, 1]]

    return Frame(
        np.ascontiguousarray(frame.image[::-1]),
        [(c, cx, 1.0 - cy, bw, bh) for c, cx, cy, bw, bh in frame.boxes],
        move_shapes(frame.shapes, fn, (0, 0, w, h), frame=(w, h)),
    )


def flip_horizontal(frame):
    """Отражение слева направо — для copy-paste из того же кадра."""
    h, w = frame.image.shape[:2]

    def fn(ring):
        r = np.asarray(ring, dtype=float)
        return np.c_[w - r[:, 0], r[:, 1]]

    return Frame(
        np.ascontiguousarray(frame.image[:, ::-1]),
        [(c, 1.0 - cx, cy, bw, bh) for c, cx, cy, bw, bh in frame.boxes],
        move_shapes(frame.shapes, fn, (0, 0, w, h), frame=(w, h)),
    )


def mixup(frame, args, rnd, gen, ctx, min_visibility):
    """Наложение второго кадра, как ``MixUp`` ultralytics: доля из Beta(32, 32),
    разметка — обоих кадров."""
    other = ctx.neighbour(rnd) if ctx is not None else None
    if other is None:
        return None
    h, w = frame.image.shape[:2]
    second = fit_into(frame_of(other), w, h, min_visibility)
    lam = float(gen.beta(32.0, 32.0))
    image = (frame.image.astype(np.float32) * lam
             + second.image.astype(np.float32) * (1.0 - lam)).astype(np.uint8)
    return Frame(image, frame.boxes + second.boxes, frame.shapes + second.shapes)


def _box_px(box, w, h):
    _, cx, cy, bw, bh = box
    return ((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h)


def _cover(a, b):
    """Площадь пересечения двух рамок ``(x0, y0, x1, y1)``."""
    return (max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
            * max(0.0, min(a[3], b[3]) - max(a[1], b[1])))


def copy_paste(frame, args, rnd, gen, ctx, min_visibility):
    """Объекты вырезаются по контуру и кладутся на кадр, как ``CopyPaste``
    ultralytics: отражённые из этого же кадра или с другого кадра.

    Объект, который закрыл бы больше 30 % рамки уже размеченного, не кладётся:
    иначе спрятанный под ним объект остался бы в разметке. Рамки без контура
    вырезать нечем — они не переносятся.
    """
    h, w = frame.image.shape[:2]
    if args["other_frame"]:
        other = ctx.neighbour(rnd) if ctx is not None else None
        if other is None:
            return None
        source = fit_into(frame_of(other), w, h, min_visibility)
    else:
        source = flip_horizontal(frame)
    candidates = [s for s in shapes.finish(source.shapes, min_visibility) if s[1]]
    if not candidates:
        return None
    taken = [shapes.bounds(s.parts) for s in frame.shapes if s.parts]
    taken += [_box_px(b, w, h) for b in frame.boxes]
    taken = [t for t in taken if t is not None and (t[2] - t[0]) * (t[3] - t[1]) > 0]
    free = []
    for cls, parts in candidates:
        box = shapes.bounds(parts)
        if all(_cover(box, t) < PASTE_IOA * (t[2] - t[0]) * (t[3] - t[1]) for t in taken):
            free.append((cls, parts))
    count = round(len(free) * float(args["share"]))
    if count <= 0:
        return None
    chosen = rnd.sample(free, count)
    mask = np.zeros((h, w), dtype=np.uint8)
    for _, parts in chosen:
        # Подпиксельная заливка: 4 бита дроби, центр пикселя — целое число.
        rings = [np.round((np.asarray(r, dtype=float) - 0.5) * 16).astype(np.int32)
                 for r in parts]
        cv2.fillPoly(mask, rings, 1, lineType=cv2.LINE_8, shift=4)
    image = frame.image.copy()
    keep = mask.astype(bool)
    image[keep] = source.image[keep]
    pasted = [shapes.Shape(cls, [np.asarray(r, dtype=float) for r in parts],
                           1.0, None, False, True) for cls, parts in chosen]
    return Frame(image, frame.boxes, frame.shapes + pasted)


def bgr(frame, args, rnd, gen, ctx, min_visibility):
    """Каналы задом наперёд: RGB → BGR. Контуры не трогаются."""
    return Frame(np.ascontiguousarray(frame.image[..., ::-1]), frame.boxes, frame.shapes)


RUN = {
    "YoloMosaic": mosaic,
    "YoloAffine": affine,
    "YoloHSV": hsv,
    "YoloFlipUD": flip_vertical,
    "YoloMixup": mixup,
    "YoloCopyPaste": copy_paste,
    "YoloBGR": bgr,
}
