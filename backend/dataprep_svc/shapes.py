"""Полигоны через узел графа — вершинами, без растра.

До 28.11.2026 контуры ехали масками: кольцо растеризовали, крутили вместе с
кадром и снимали обратно ``findContours``. Замер на 190 настоящих полигонах
Искры показал цену. Даже узел цвета менял 155 контуров из 190: граница
уходила до 3 px, вершины перекладывались по растру. Куски, отрезанные краем,
пропадали, а порог видимости у кропов для контуров не действовал вовсе.

Геометрические узлы каталога — отражение, поворот, сдвиг с масштабом,
перспектива, кропы — переводят прямые в прямые. Поэтому хватает двух вещей:
перенести вершины той же матрицей, что и пиксели, и подрезать кольцо краем
кадра. Результат точен до округления float.

Перенос делает сам узел (``ops.py``, ключ данных ``polygons``): он зовёт свою
же функцию ключевых точек, и матрица у пикселей и вершин одна. Подрезка — после
каждого шага (``ops.PolygonCompose``), а не в конце цепочки. Кроп, а за ним
поворот: подрезав один раз в конце, мы вернули бы на чёрный угол ту часть
объекта, которую кроп уже отрезал.

Координаты — как в редакторе: пиксель i занимает отрезок [i, i+1], кадр —
[0, w]×[0, h]. Модуль не знает albumentations: геометрию закрывают числами
(``tests/unit/test_polygon_aug.py``).
"""
import numpy as np

# Площадь, меньше которой кольцо — не фигура, а след подрезки по краю.
AREA_EPS = 1e-6
# Совпадающие соседние вершины: подрезка по вершине на краю даёт их парой.
SAME_EPS = 1e-9


class Shape:
    """Объект-полигон по дороге через один узел.

    ``parts`` — кольца в пикселях. ``seen`` — какая доля объекта осталась
    после пройденных шагов. ``cut`` — порог видимости шага, который только
    что сдвинул объект (у кропа он свой), ``moved`` — сдвинут и ещё не
    подрезан. ``touched`` — объект хоть раз двигали: не двигали — на выходе
    те же самые кольца, что пришли, без единой пересчитанной точки.
    """

    __slots__ = ("cls", "parts", "seen", "cut", "moved", "touched")

    def __init__(self, cls, parts, seen=1.0, cut=None, moved=False,
                 touched=False):
        self.cls = cls
        self.parts = parts
        self.seen = seen
        self.cut = cut
        self.moved = moved
        self.touched = touched


def wrap(polys):
    """Разметка образца ``[(класс, кольца)]`` — в объекты для узла."""
    return [Shape(cls, parts) for cls, parts in polys]


def finish(shapes, min_visibility=0.0):
    """Обратно в ``[(класс, кольца)]``. Объект, от которого в кадре осталось
    меньше ``min_visibility``, выпадает: учить по углу предмета нечему."""
    out = []
    for s in shapes:
        if not s.touched:
            out.append((s.cls, s.parts))
            continue
        if not s.parts or s.seen < min_visibility:
            continue
        out.append((s.cls, [[[float(x), float(y)] for x, y in ring]
                            for ring in s.parts]))
    return out


# --------------------------------------------------------------------------- #
# Перенос и подрезка
# --------------------------------------------------------------------------- #
def move(shapes, keypoints, *, frame, centres, cut=None):
    """Вершины всех объектов — через ``keypoints``, функцию точек узла.

    ``frame`` — (h, w, …) кадра до шага. Кольца сперва подрезаются им:
    за краем исходного кадра пикселей нет, и после поворота такая часть легла
    бы на пустое поле. Внутри кадра подрезка ничего не меняет.

    ``centres`` — соглашение функции узла. У albumentations оно разное:
    отражение и матрицы OpenCV считают целое число центром пикселя
    (``(cols - 1) - x``), кроп с масштабом — углом (``x * s``, как
    ``cv2.resize``). Сдвигом на полпикселя туда и обратно здесь его и
    учитываем; какое у узла — знает сам узел.
    """
    h, w = frame[:2]
    half = 0.5 if centres else 0.0
    out = []
    for s in shapes:
        rings = [r for ring in (s.parts or ()) for r in clip_ring(ring, w, h)]
        if not rings:
            out.append(Shape(s.cls, [], 0.0, None, False, True))
            continue
        flat = np.concatenate(rings)
        points = np.zeros((len(flat), 5))
        points[:, :2] = flat - half
        points[:, 4] = 1.0   # масштаб точки: его читает перспектива
        got = np.asarray(keypoints(points), dtype=float)
        if len(got) != len(flat):
            # Отражённые края размножают точки (keypoints_affine при
            # BORDER_REFLECT): кольцо из такого не собрать, и молча
            # отдать неверный контур хуже, чем упасть.
            raise ValueError(
                "Узел размножил вершины контура (отражение края?): "
                "полигон так не перенести."
            )
        xy = got[:, :2] + half
        cuts = np.cumsum([len(r) for r in rings])[:-1]
        out.append(Shape(s.cls, np.split(xy, cuts), s.seen, cut, True, True))
    return out


def clip(shapes, w, h):
    """Сдвинутые шагом объекты — подрезать краем кадра ``w × h``.

    Доля, оставшаяся в кадре, считается по площади колец до и после
    подрезки на этом шаге: от масштаба шага она не зависит. Ниже порога
    шага (``cut``) объект выпадает здесь же, а общий порог узла проверяет
    ``finish`` по произведению долей всех шагов.
    """
    out = []
    for s in shapes:
        if not s.moved:
            out.append(s)
            continue
        before = sum(area(r) for r in s.parts)
        rings = [r for ring in s.parts for r in clip_ring(ring, w, h)]
        share = sum(area(r) for r in rings) / before if before > 0 else 0.0
        if not rings or (s.cut is not None and share < s.cut):
            out.append(Shape(s.cls, [], 0.0, None, False, True))
            continue
        out.append(Shape(s.cls, rings, s.seen * share, None, False, True))
    return out


def bounds(parts):
    """(x0, y0, x1, y1) всех колец объекта или None."""
    rings = [np.asarray(r, dtype=float) for r in parts if len(r)]
    if not rings:
        return None
    flat = np.concatenate(rings)
    x0, y0 = flat.min(axis=0)
    x1, y1 = flat.max(axis=0)
    return float(x0), float(y0), float(x1), float(y1)


# --------------------------------------------------------------------------- #
# Подрезка кольца прямоугольником
# --------------------------------------------------------------------------- #
def area(ring):
    """Площадь кольца по формуле шнурков, без знака."""
    return abs(signed_area(ring))


def signed_area(ring):
    r = np.asarray(ring, dtype=float)
    if len(r) < 3:
        return 0.0
    x, y = r[:, 0], r[:, 1]
    return float(np.dot(x, np.roll(y, -1)) - np.dot(np.roll(x, -1), y)) / 2.0


def clip_ring(ring, w, h):
    """Кольцо, подрезанное кадром [0, w]×[0, h], — списком колец.

    Списком, потому что объект распадается: дуга, ушедшая за край и
    вернувшаяся, оставляет в кадре два куска, и это два куска, а не один с
    перемычкой по краю кадра. Перемычка по краю при растеризации маски даёт
    полосу пикселей вдоль границы — разметку там, где объекта нет.

    Кольцо целиком внутри возвращается тем же массивом, без пересчёта.
    """
    r = np.asarray(ring, dtype=float)
    if len(r) < 3:
        return []
    lo, hi = r.min(axis=0), r.max(axis=0)
    if lo[0] >= 0 and lo[1] >= 0 and hi[0] <= w and hi[1] <= h:
        return [r]
    rings = [r]
    for axis, bound, above in ((0, 0.0, True), (0, float(w), False),
                               (1, 0.0, True), (1, float(h), False)):
        rings = [part for x in rings for part in _half(x, axis, bound, above)]
        if not rings:
            return []
    return rings


def _half(ring, axis, bound, above):
    """Кольцо по одну сторону прямой ``coord[axis] = bound``.

    ``above`` — оставить сторону, где координата не меньше ``bound``.
    Внутренние дуги кольца собираются в цепочки «вход на прямую → выход», а
    цепочки сшиваются по отрезкам прямой, лежащим внутри фигуры. У простого
    многоугольника такие отрезки — между соседними по прямой точками
    пересечения, первой и второй, третьей и четвёртой.

    Самопересекающееся кольцо (рука разметчика) может это правило нарушить.
    Поэтому сшитое сверяется по площади с отсечением Сазерленда — Ходжмана,
    которое площадь даёт верно всегда, а при расхождении берётся оно: одно
    кольцо с перемычкой по краю лучше, чем неверная фигура.
    """
    d = ring[:, axis] - bound if above else bound - ring[:, axis]
    if (d >= 0).all():
        return [ring]
    if (d <= 0).all():
        return []
    n = len(ring)
    start = int(np.argmin(d))   # вершина снаружи: с неё цепочки не рвутся
    chains, chain = [], None
    for k in range(n):
        i = (start + k) % n
        j = (i + 1) % n
        if d[i] < 0:
            if d[j] >= 0:
                chain = [_cross(ring[i], ring[j], d[i], d[j], axis, bound)]
            continue
        chain.append(ring[i])
        if d[j] < 0:
            chain.append(_cross(ring[i], ring[j], d[i], d[j], axis, bound))
            chains.append(chain)
            chain = None
    # Цепочка целиком на прямой — касание вершиной или ребро по краю:
    # площади она не даёт, а сшивку по порядку точек сбила бы.
    chains = [c for c in chains if any(p[axis] != bound for p in c)]
    if not chains:
        return []
    whole = _hodgman(ring, d, axis, bound)
    rings = _stitch(chains, 1 - axis)
    if rings is None or abs(sum(signed_area(r) for r in rings)
                            - signed_area(whole)) > AREA_EPS * max(1.0, area(whole)):
        rings = [whole]
    return [t for t in (_tidy(r) for r in rings) if t is not None]


def _cross(p, q, dp, dq, axis, bound):
    """Точка, где ребро p→q пересекает прямую. Координата по оси ставится
    ровно в ``bound``: иначе округление оставило бы вершину на волос снаружи,
    и следующая подрезка резала бы её ещё раз."""
    t = dp / (dp - dq)
    point = p + t * (q - p)
    point[axis] = bound
    return point


def _stitch(chains, along):
    """Цепочки — в кольца, по отрезкам прямой между соседними точками.

    ``None`` — порядок точек на прямой не сложился в пары «выход → вход»:
    так бывает только у самопересекающегося кольца.
    """
    events = []
    for c, chain in enumerate(chains):
        events.append((float(chain[0][along]), 0, c))    # вход
        events.append((float(chain[-1][along]), 1, c))   # выход
    events.sort()
    after = {}
    for a, b in zip(events[0::2], events[1::2]):
        if a[1] == b[1]:
            return None
        leave, enter = (a, b) if a[1] == 1 else (b, a)
        after[leave[2]] = enter[2]
    if len(after) != len(chains):
        return None
    rings, used = [], set()
    for first in range(len(chains)):
        if first in used:
            continue
        points, at = [], first
        while True:
            if at in used:
                return None
            used.add(at)
            points.extend(chains[at])
            at = after[at]
            if at == first:
                break
        rings.append(np.array(points, dtype=float))
    return rings


def _hodgman(ring, d, axis, bound):
    """Классическое отсечение полуплоскостью: одно кольцо, площадь верная."""
    out = []
    n = len(ring)
    for i in range(n):
        j = (i + 1) % n
        if d[i] >= 0:
            out.append(ring[i])
        if (d[i] >= 0) != (d[j] >= 0):
            out.append(_cross(ring[i], ring[j], d[i], d[j], axis, bound))
    return np.array(out, dtype=float) if out else np.zeros((0, 2))


def _tidy(ring):
    """Без повторов подряд; ``None`` — кольцо выродилось в линию или точку."""
    r = np.asarray(ring, dtype=float)
    if len(r) < 3:
        return None
    keep = np.ones(len(r), dtype=bool)
    keep[1:] = np.abs(np.diff(r, axis=0)).max(axis=1) > SAME_EPS
    r = r[keep]
    while len(r) > 1 and np.abs(r[0] - r[-1]).max() <= SAME_EPS:
        r = r[:-1]
    if len(r) < 3 or area(r) <= AREA_EPS:
        return None
    return r
