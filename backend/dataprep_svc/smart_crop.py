"""Умный кроп: окна заданного размера, которые вместе охватывают все объекты кадра.

Обычный кроп берёт одно окно, и что не влезло, то пропало. Этот берёт столько
окон, сколько нужно, чтобы **каждый объект хотя бы раз попал в окно целиком**:
из одного кадра выходит несколько кропов. Мелкие объекты сохраняют все свои
пиксели — кадр не уменьшается, а режется. Ради этого узел и нужен: камера даёт
1920×1080, сеть учится на 640, и человек в 20 px после уменьшения втрое
превращается в семь.

Решения пользователя 29.11.2026:

- Размер кропа — один на все окна, ``width × height``.
- Объект крупнее окна берётся окном побольше с теми же пропорциями, и оно
  уменьшается до ``width × height``: объект виден целиком, просто мельче.
- Объект, задетый окном лишь частично (целиком он охвачен другим окном),
  остаётся в разметке этого кропа, пока от него видно не меньше
  ``min_visibility`` площади и срез не тоньше ``min_side`` пикселей. Иначе его
  на этом кропе нет. Целиком видимый объект остаётся всегда, даже крошечный.
- Окно ставится случайно — в пределах, где охваченные им объекты остаются
  целиком. Жребий от зерна узла: пересборка набора даёт те же кропы.
- Кадр без объектов даёт один случайный кроп: фон остаётся в наборе в том же
  масштабе, что и кропы с объектами.
- Только при сборке набора: онлайн-загрузчик отдаёт кадр, уже уменьшенный до
  imgsz, и окно в 640 px вырезало бы там вдвое больше сцены
  (``engine.online_problems``).

Как ставятся окна — жадно. Берём самый левый (затем верхний) ещё не охваченный
объект и ищем, где поставить окно, чтобы оно целиком накрыло его и как можно
больше других неохваченных. Кандидаты — края самого объекта и выравнивание по
краям остальных: оптимум всегда лежит на одном из них. Счёт по всем парам
кандидатов — одно матричное умножение. Это не минимальное покрытие (задача
NP-трудная), но каждый объект охвачен, и окон не больше, чем объектов.

Координаты — как в ``shapes.py``: пиксель i занимает [i, i+1]. Окна стоят на
целых пикселях, поэтому без масштаба кроп переносит контуры и картинку точно,
сдвигом. С масштабом — тем же ``x → x · new / old``, что у ``cv2.resize``.
"""
import math

import numpy as np

from dataprep_svc import shapes, yolo_ops

OP = "SmartCrop"
# Потолок окон с одного кадра. Больше — почти наверняка кадр-толпа на тысячу
# объектов, и сборка утонула бы в копиях; объекты сверх потолка не охватываются.
MAX_CROPS = 64
# Доля площади, начиная с которой объект считается видимым целиком: подрезка
# кольца по краю, совпавшему с вершиной, оставляет следы порядка 1e-12.
WHOLE = 1.0 - 1e-9


# --------------------------------------------------------------------------- #
# Объекты кадра
# --------------------------------------------------------------------------- #
def objects_of(boxes, items, width, height):
    """Охваты объектов в пикселях: целыми, наружу, в пределах кадра.

    ``boxes`` — рамки YOLO в долях, ``items`` — ``shapes.Shape`` или пары
    ``(класс, кольца)``. Целые края нужны окнам: окно стоит на целых пикселях,
    и объект, накрытый целыми краями, накрыт и настоящими.
    """
    out = []
    for _, cx, cy, bw, bh in boxes:
        out.append(((cx - bw / 2) * width, (cy - bh / 2) * height,
                    (cx + bw / 2) * width, (cy + bh / 2) * height))
    for item in items:
        parts = item.parts if isinstance(item, shapes.Shape) else item[1]
        box = shapes.bounds(parts or [])
        if box is not None:
            out.append(box)
    spans = []
    for x0, y0, x1, y1 in out:
        a, b = max(0, math.floor(x0)), min(width, math.ceil(x1))
        c, d = max(0, math.floor(y0)), min(height, math.ceil(y1))
        if b > a and d > c:
            spans.append((a, c, b, d))
    return np.array(spans, dtype=np.int64).reshape(-1, 4)


def size_for(span, cw, ch):
    """Окно под объект: заданное, а если объект крупнее — больше с теми же
    пропорциями, чтобы потом уменьшиться до ``cw × ch``."""
    bw, bh = int(span[2] - span[0]), int(span[3] - span[1])
    if bw <= cw and bh <= ch:
        return cw, ch
    s = max(bw / cw, bh / ch)
    return max(bw, math.ceil(cw * s)), max(bh, math.ceil(ch * s))


def axis_range(a, b, length, frame):
    """С каких мест может начинаться окно длины ``length``, чтобы отрезок
    [a, b] вошёл в него целиком.

    Окно не длиннее кадра остаётся внутри кадра. Длиннее — накрывает кадр
    целиком, а лишнее уходит в поля."""
    lo, hi = (0, frame - length) if length <= frame else (frame - length, 0)
    return max(b - length, lo), min(a, hi)


# --------------------------------------------------------------------------- #
# Где ставить окна
# --------------------------------------------------------------------------- #
def windows(spans, width, height, cw, ch, rnd=None):
    """Окна ``(x0, y0, x1, y1)`` в пикселях кадра, вместе охватывающие все
    объекты ``spans`` (из ``objects_of``).

    ``rnd`` — ``random.Random`` узла: окно встаёт случайно в пределах, где его
    объекты остаются целиком. Без него — посередине этих пределов: так
    мастер сборки считает число кропов, не трогая жребия.
    """
    def place(lo, hi):
        if rnd is None:
            return (lo + hi) // 2
        return rnd.randint(lo, hi)

    if not len(spans):
        # Фон: одно окно где угодно — в кадре, а если кадр меньше, то накрывая его.
        x = place(*((0, width - cw) if cw <= width else (width - cw, 0)))
        y = place(*((0, height - ch) if ch <= height else (height - ch, 0)))
        return [(x, y, x + cw, y + ch)]

    order = sorted(range(len(spans)), key=lambda i: (spans[i][0], spans[i][1], i))
    todo = np.array(order, dtype=np.int64)
    out = []
    while len(todo) and len(out) < MAX_CROPS:
        anchor = spans[todo[0]]
        ww, wh = size_for(anchor, cw, ch)
        cand = spans[todo]
        fits = ((cand[:, 2] - cand[:, 0]) <= ww) & ((cand[:, 3] - cand[:, 1]) <= wh)
        xlo, xhi = axis_range(anchor[0], anchor[2], ww, width)
        ylo, yhi = axis_range(anchor[1], anchor[3], wh, height)
        xs = np.unique(np.clip(np.r_[xlo, xhi, cand[fits, 0], cand[fits, 2] - ww], xlo, xhi))
        ys = np.unique(np.clip(np.r_[ylo, yhi, cand[fits, 1], cand[fits, 3] - wh], ylo, yhi))
        in_x = (xs[:, None] <= cand[None, :, 0]) & (xs[:, None] + ww >= cand[None, :, 2])
        in_y = (ys[:, None] <= cand[None, :, 1]) & (ys[:, None] + wh >= cand[None, :, 3])
        score = in_x.astype(np.int32) @ in_y.T.astype(np.int32)
        bx, by = np.unravel_index(int(np.argmax(score)), score.shape)
        held = cand[in_x[bx] & in_y[by]]
        # Окно гуляет там, где держит все свои объекты, — и внутри кадра.
        x0 = place(max(xlo, int(held[:, 2].max()) - ww), min(xhi, int(held[:, 0].min())))
        y0 = place(max(ylo, int(held[:, 3].max()) - wh), min(yhi, int(held[:, 1].min())))
        out.append((x0, y0, x0 + ww, y0 + wh))
        inside = ((cand[:, 0] >= x0) & (cand[:, 2] <= x0 + ww)
                  & (cand[:, 1] >= y0) & (cand[:, 3] <= y0 + wh))
        todo = todo[~inside]
    return out


def count(boxes, items, width, height, args):
    """Сколько кропов даст кадр — без картинки и без жребия, для мастера
    сборки. Со жребием окна гуляют, и случайно накрытый целиком сосед может
    сэкономить окно: настоящее число бывает меньше, но не больше."""
    spans = objects_of(boxes, items, width, height)
    return len(windows(spans, width, height, int(args["width"]), int(args["height"])))


# --------------------------------------------------------------------------- #
# Кроп
# --------------------------------------------------------------------------- #
def _keeps(full, kept, share, min_visibility, min_side):
    """Объект в кропе: целиком — всегда; задетый — по порогам.

    Срез тоньше ``min_side`` проверяется только по оси, по которой объект
    обрезан: тонкий от природы столб, срезанный сверху, не выпадает из-за
    своей ширины."""
    if share >= WHOLE:
        return True
    if share < min_visibility:
        return False
    for i in (0, 1):
        whole = full[i + 2] - full[i]
        seen = kept[i + 2] - kept[i]
        if seen < whole - 1e-6 and seen < min_side:
            return False
    return True


def _shapes_in(items, fn, rect, frame, min_visibility, min_side):
    moved = yolo_ops.move_shapes(items, fn, rect, frame=frame)
    out = []
    for before, after in zip(items, moved):
        if not after.parts:
            out.append(after)
            continue
        share = after.seen / before.seen if before.seen > 0 else 0.0
        full = shapes.bounds([fn(r) for r in before.parts if len(r)])
        kept = shapes.bounds(after.parts)
        if full is None or kept is None or not _keeps(full, kept, share, min_visibility, min_side):
            out.append(shapes.Shape(after.cls, [], 0.0, None, False, True))
            continue
        out.append(after)
    return out


def _boxes_in(boxes, size_in, fn, rect, size_out, min_visibility, min_side):
    w_in, h_in = size_in
    w_out, h_out = size_out
    out = []
    for cls, cx, cy, bw, bh in boxes:
        corners = np.array([[(cx - bw / 2) * w_in, (cy - bh / 2) * h_in],
                            [(cx + bw / 2) * w_in, (cy + bh / 2) * h_in]])
        (a0, b0), (a1, b1) = fn(corners)
        c0, d0 = max(a0, rect[0]), max(b0, rect[1])
        c1, d1 = min(a1, rect[2]), min(b1, rect[3])
        whole = (a1 - a0) * (b1 - b0)
        if whole <= 0 or c1 <= c0 or d1 <= d0:
            continue
        share = (c1 - c0) * (d1 - d0) / whole
        if not _keeps((a0, b0, a1, b1), (c0, d0, c1, d1), share, min_visibility, min_side):
            continue
        out.append((int(cls), (c0 + c1) / 2 / w_out, (d0 + d1) / 2 / h_out,
                    (c1 - c0) / w_out, (d1 - d0) / h_out))
    return out


def cut(frame, window, cw, ch, min_visibility, min_side):
    """Один кроп: окно кадра — в ``cw × ch``, разметка — следом.

    Окно, вылезшее за кадр (кадр меньше окна или окно крупного объекта),
    добивается серым, как поля у YOLO, и уменьшается целиком: так у картинки и
    у вершин один и тот же масштаб ``cw / ширина окна``."""
    x0, y0, x1, y1 = (int(v) for v in window)
    ww, wh = x1 - x0, y1 - y0
    h, w = frame.image.shape[:2]
    ix0, iy0, ix1, iy1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)
    if (ix0, iy0, ix1, iy1) == (x0, y0, x1, y1):
        src = frame.image[y0:y1, x0:x1]
    else:
        src = np.full((wh, ww, 3), yolo_ops.FILL, dtype=frame.image.dtype)
        src[iy0 - y0:iy1 - y0, ix0 - x0:ix1 - x0] = frame.image[iy0:iy1, ix0:ix1]
    image = np.ascontiguousarray(yolo_ops.resize_to(src, cw, ch))
    if image is frame.image or np.shares_memory(image, frame.image):
        image = image.copy()
    sx, sy = cw / ww, ch / wh

    def fn(ring):
        return (np.asarray(ring, dtype=float) - (x0, y0)) * (sx, sy)

    rect = ((ix0 - x0) * sx, (iy0 - y0) * sy, (ix1 - x0) * sx, (iy1 - y0) * sy)
    return yolo_ops.Frame(
        image,
        _boxes_in(frame.boxes, (w, h), fn, rect, (cw, ch), min_visibility, min_side),
        _shapes_in(frame.shapes, fn, rect, (w, h), min_visibility, min_side),
    )


def run(frame, args, rnd, gen, ctx, min_visibility):
    """Узел: список кропов, вместе охватывающих все объекты кадра."""
    h, w = frame.image.shape[:2]
    cw, ch = int(args["width"]), int(args["height"])
    spans = objects_of(frame.boxes, frame.shapes, w, h)
    return [cut(frame, win, cw, ch, float(args["min_visibility"]), float(args["min_side"]))
            for win in windows(spans, w, h, cw, ch, rnd)]
