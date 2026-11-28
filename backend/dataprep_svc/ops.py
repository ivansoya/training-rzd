"""Свои трансформы — то, чего в albumentations нет.

Каждый здесь появился потому, что библиотека либо не умеет нужного, либо умеет
не тем способом. Наследуемся от её же ``DualTransform`` и зовём её же функции
кропа: геометрию, пересчёт разметки и посадку на зерно она делает правильно, и
переписывать это ради одной новой мерки было бы глупо.

Полигонов библиотека не знает вовсе. Поэтому у каждого геометрического узла
каталога здесь есть одноимённый наследник с ключом данных ``polygons``: вершины
он везёт своей же функцией ключевых точек, а ``PolygonCompose`` подрезает их
краем кадра после каждого шага. Имена те же нарочно — ``albu._cls`` ищет
сперва здесь, и сохранённые графы получают точные контуры без правки.
Геометрия — в ``shapes.py``.
"""
import math
import os

os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")

import albumentations as A
import albumentations.augmentations.crops.functional as F
import numpy as np

from dataprep_svc import shapes


class PolygonTarget:
    """Ключ данных ``polygons``: вершины контуров тем же переносом, что точки.

    ``pixel_centres`` — соглашение функции точек узла (см. ``shapes.move``):
    у отражения и матриц OpenCV целое число — центр пикселя, у кропа с
    масштабом — угол. Ошибка здесь не видна глазом: отражение без поправки
    промахивается ровно на пиксель, что и показал замер 28.11.2026.
    """

    pixel_centres = True

    @property
    def targets(self):
        return {**super().targets, "polygons": self.apply_to_polygons}

    def polygon_cut(self):
        """Свой порог видимости шага. У кропа он есть, у поворота — нет."""
        return None

    def apply_to_polygons(self, polygons, **params):
        return shapes.move(
            polygons,
            lambda points: self.apply_to_keypoints(points, **params),
            frame=params["shape"], centres=self.pixel_centres,
            cut=self.polygon_cut(),
        )


class PolygonCompose(A.Compose):
    """``Compose``, который подрезает контуры после каждого шага.

    Не в конце: после кропа и поворота подрезка только в конце вернула бы на
    чёрный угол ту часть объекта, что кроп уже отрезал. Форма кадра после
    шага видна только здесь — сам узел знает форму входа, а не выхода.
    """

    def check_data_post_transform(self, data):
        data = super().check_data_post_transform(data)
        if data.get("polygons"):
            h, w = data["image"].shape[:2]
            data["polygons"] = shapes.clip(data["polygons"], w, h)
        return data


def polygons_ok(step):
    """Везёт ли шаг контуры точно: цвет их не трогает, геометрия — наша."""
    return isinstance(step, A.ImageOnlyTransform) or "polygons" in step.targets


class HorizontalFlip(PolygonTarget, A.HorizontalFlip):
    pass


class Rotate(PolygonTarget, A.Rotate):
    pass


class ShiftScaleRotate(PolygonTarget, A.ShiftScaleRotate):
    pass


class Perspective(PolygonTarget, A.Perspective):
    pass


class RandomSizedBBoxSafeCrop(PolygonTarget, A.RandomSizedBBoxSafeCrop):
    """Кадрирование, которое бережёт и контуры, а не только рамки.

    Библиотека выбирает окно по ``bboxes``. Контуры туда не попадают, и
    кадр с одними полигонами она резала как попало, а потом растягивала в
    квадрат. Здесь окно выбирается по рамкам вместе с охватом контуров.
    Масштаб у её функции точек — ``x * s``, как у ``cv2.resize``: углы.
    """

    pixel_centres = False

    def get_params_dependent_on_data(self, params, data):
        h, w = params["shape"][:2]
        extra = []
        for s in data.get("polygons") or ():
            box = shapes.bounds(s.parts) if s.parts else None
            if box is not None:
                x0, y0, x1, y1 = box
                extra.append([max(x0, 0.0) / w, max(y0, 0.0) / h,
                              min(x1, w) / w, min(y1, h) / h])
        if not extra:
            return super().get_params_dependent_on_data(params, data)
        own = np.asarray(data.get("bboxes", ()), dtype=float)
        own = own[:, :4] if own.ndim == 2 else np.zeros((0, 4))
        union = np.vstack([own, np.asarray(extra)])
        return super().get_params_dependent_on_data(params, {**data, "bboxes": union})


class RandomAreaCrop(PolygonTarget, A.DualTransform):
    """Случайный кусок кадра с порогом видимости объекта.

    Чем отличается от соседей по палитре:

    ``RandomSizedBBoxSafeCrop`` обрезает так, чтобы **вся** разметка осталась
    внутри. Кадр с объектами по разным углам он почти не режет, а модель так и
    не видит наполовину вошедшего в кадр предмета — хотя в жизни он именно
    таким на границе и появляется.

    ``RandomCrop`` библиотеки берёт размер в пикселях. Набор же собирается из
    кадров разных размеров, и «640 на 640» вырежет из 2688×1520 угол, а из
    720×480 — почти весь кадр. Поэтому размер здесь задаётся **долей стороны**:
    одна и та же настройка значит одно и то же на любом кадре.

    Доля берётся общая на обе стороны — пропорции кадра сохраняются. Иначе
    кроп растягивал бы предметы по одной оси, а разглядывать их модели потом на
    настоящих, неискажённых кадрах.

    Порог видимости — свой, а не общий для всей цепочки. Обрезка тем и
    отличается от поворота, что уводит объекты за край намеренно, и спрашивать
    с неё надо строже: объект, от которого осталась половина, ещё узнаваем, а
    от которого четверть — уже нет.
    """

    # Кроп — сдвиг на целое число пикселей: соглашение о центрах тут ни при чём.
    pixel_centres = False

    def __init__(self, scale=(0.6, 0.9), min_visibility=0.5, keep_object=False,
                 p=0.5):
        super().__init__(p=p)
        low, high = (float(scale[0]), float(scale[1])) if len(scale) == 2 \
            else (float(scale), float(scale))
        self.scale = (min(low, high), max(low, high))
        self.min_visibility = float(min_visibility)
        self.keep_object = bool(keep_object)

    def get_params_dependent_on_data(self, params, data):
        height, width = params["shape"][:2]
        share = self.py_random.uniform(*self.scale)
        crop_h = max(1, min(height, round(height * share)))
        crop_w = max(1, min(width, round(width * share)))
        # Окно целиком внутри кадра: чёрных поле́й от выхода за край быть не
        # должно — модель приняла бы их за часть сцены.
        held = objects_in(data, width, height) if self.keep_object else []
        if held:
            # Жребием один объект — и окно туда, где он целиком. Без этого
            # кроп в 55 % стороны на Искре терял каждую пятую копию: все
            # объекты кадра уходили за край, и копия выпадала из набора.
            x0, y0, x1, y1 = held[self.py_random.randrange(len(held))]
            left = place(self.py_random, x0, x1, crop_w, width)
            top = place(self.py_random, y0, y1, crop_h, height)
        else:
            top = self.py_random.randint(0, height - crop_h)
            left = self.py_random.randint(0, width - crop_w)
        return {"crop_coords": (left, top, left + crop_w, top + crop_h)}

    def apply(self, img, crop_coords, **params):
        return F.crop(img, *crop_coords)

    def apply_to_mask(self, mask, crop_coords, **params):
        return F.crop(mask, *crop_coords)

    def apply_to_bboxes(self, bboxes, crop_coords, **params):
        if len(bboxes) == 0:
            return bboxes
        moved = F.crop_bboxes_by_coords(
            bboxes, crop_coords, params["shape"][:2], normalized_input=True
        )
        return moved[visible(moved) >= self.min_visibility]

    def apply_to_keypoints(self, keypoints, crop_coords, **params):
        return F.crop_keypoints_by_coords(keypoints, crop_coords)

    def polygon_cut(self):
        # Тот же порог, что у рамок. До 28.11.2026 контуры его не знали и
        # проходили по общему 0,15 набора.
        return self.min_visibility

    def get_transform_init_args_names(self):
        return ("scale", "min_visibility", "keep_object")


def objects_in(data, width, height):
    """Охваты объектов кадра в пикселях: контуры и рамки, подрезанные кадром."""
    out = []
    for s in data.get("polygons") or ():
        box = shapes.bounds(s.parts) if s.parts else None
        if box is not None:
            out.append(box)
    boxes = np.asarray(data.get("bboxes", ()), dtype=float)
    if boxes.ndim == 2 and len(boxes):
        # Внутри Compose рамки уже в нормированном виде albumentations.
        out.extend((b[0] * width, b[1] * height, b[2] * width, b[3] * height)
                   for b in boxes[:, :4])
    held = []
    for x0, y0, x1, y1 in out:
        x0, x1 = max(x0, 0.0), min(x1, float(width))
        y0, y1 = max(y0, 0.0), min(y1, float(height))
        if x1 > x0 and y1 > y0:
            held.append((x0, y0, x1, y1))
    return held


def place(rng, low, high, size, limit):
    """Начало окна длины ``size`` в [0, limit − size], при котором отрезок
    [low, high] целиком внутри. Не влезает — окно по середине отрезка."""
    first = max(0, math.ceil(high) - size)
    last = min(limit - size, math.floor(low))
    if first <= last:
        return rng.randint(first, last)
    middle = round((low + high) / 2 - size / 2)
    return min(max(middle, 0), limit - size)


class FractionCrop(RandomAreaCrop):
    """Кроп заданного окна: четыре границы долями стороны, от 0 до 1.

    Не ``A.Crop`` библиотеки: тот берёт пиксели, а кадры в наборе разного
    размера — «x от 0,1 до 0,9» должно значить одно и то же на любом. Порог
    видимости и пересчёт разметки — от ``RandomAreaCrop``: отличается только
    то, какое окно режем.
    """

    def __init__(self, x_range=(0.0, 1.0), y_range=(0.0, 1.0),
                 min_visibility=0.5, p=0.5):
        A.DualTransform.__init__(self, p=p)
        self.x_range = _span(x_range)
        self.y_range = _span(y_range)
        self.min_visibility = float(min_visibility)

    def get_params_dependent_on_data(self, params, data):
        height, width = params["shape"][:2]
        return {"crop_coords": window(self.x_range, self.y_range, width, height)}

    def get_transform_init_args_names(self):
        return ("x_range", "y_range", "min_visibility")


def _span(pair):
    low, high = sorted(min(max(float(v), 0.0), 1.0) for v in pair)
    return (low, high)


def window(x_range, y_range, width, height):
    """Окно кропа в пикселях. Не уже пикселя: окно нулевой ширины дало бы
    пустую картинку, и сборка упала бы на записи файла, а не здесь."""
    left = min(int(round(x_range[0] * width)), width - 1)
    top = min(int(round(y_range[0] * height)), height - 1)
    right = max(int(round(x_range[1] * width)), left + 1)
    bottom = max(int(round(y_range[1] * height)), top + 1)
    return (left, top, right, bottom)


def visible(boxes):
    """Какая доля каждого бокса осталась в кадре, от 0 до 1.

    Считается уже после переноса в координаты куска: библиотека не подрезает
    вылезшее, и разница между «сколько было» и «сколько влезло в 0..1» — это и
    есть видимая доля. Отдельной функцией, потому что вся ценность узла в этом
    числе, а закрыть его тестом надо без картинок и без библиотеки.
    """
    boxes = np.asarray(boxes, dtype=float)
    if len(boxes) == 0:
        return np.zeros(0)
    whole = (
        (boxes[:, 2] - boxes[:, 0]).clip(0)
        * (boxes[:, 3] - boxes[:, 1]).clip(0)
    )
    inside = np.clip(boxes[:, :4], 0.0, 1.0)
    seen = (
        (inside[:, 2] - inside[:, 0]).clip(0)
        * (inside[:, 3] - inside[:, 1]).clip(0)
    )
    # Бокс нулевой площади видимым не считается: делить на ноль нечем, а
    # «сохранить на всякий случай» здесь означало бы строку разметки без объекта.
    return np.divide(seen, whole, out=np.zeros_like(seen), where=whole > 0)
