"""Обвязка ultralytics: модели, параметры обучения, аугментации.

Тяжёлые зависимости (torch, ultralytics) берутся лениво, чтобы остальной
сервис работал и без них.

Три вещи решаются здесь, а не в бегуне.

**Встроенные модели — предобученные.** ``spec`` у каждой — файл ``.pt``;
описание сети ``.yaml`` лежит рядом в ``scratch`` и берётся только по явной
галочке «с нуля». До 08.09.2026 было наоборот, и никто этого не видел:
``pretrained: true`` в args.yaml при yaml-модели ничего не значит.

**Аугментации на лету — либо YOLO, либо онлайн-граф, но не обе.** Без них
сто эпох на одних и тех же кадрах — это запоминание: потери обучения падают в
тридцать раз, а на проверке растут. Так и вышло 28.11.2026 с первым обучением
«Искры»: набор с графом ×2 — одна застывшая копия на кадр — учился вовсе без
аугментаций, и проверка росла с пятой эпохи. Поэтому и на наборе с графом
теперь выбирают: встроенные YOLO (умолчание), онлайн-граф или ничего.

Онлайн-граф — граф аугментаций с одним «Источником», который загрузчик
обучения прогоняет на каждом кадре каждой эпохи (``online_aug.py``). Его узлы
— те же, что у сборки набора, включая мозаику и прочее «в стиле YOLO»
(``dataprep_svc/yolo_ops.py``); встроенные аугментации ultralytics при нём
выключены целиком.

**Параметры проходят через спецификацию.** Что можно задать, какого типа и
в каких пределах — одно место; ручка и бегун берут отсюда, интерфейс
получает то же самое по API и не держит своих умолчаний.
"""
import contextlib
import os

# Keep ultralytics' writable config/cache off the data volume.
os.environ.setdefault("YOLO_CONFIG_DIR", "/tmp/ultralytics")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl")

# Все ручки аугментаций YOLO в положении «выключено». Применяется к наборам
# из графа и по выбору «без аугментаций».
DISABLED_AUG = {
    "hsv_h": 0.0, "hsv_s": 0.0, "hsv_v": 0.0,
    "degrees": 0.0, "translate": 0.0, "scale": 0.0, "shear": 0.0,
    "perspective": 0.0, "flipud": 0.0, "fliplr": 0.0, "bgr": 0.0,
    "mosaic": 0.0, "mixup": 0.0, "copy_paste": 0.0, "erasing": 0.0,
    "auto_augment": None, "close_mosaic": 0,
}

# Рекомендуемые значения ultralytics (default.yaml, 8.4) — то, с чем сама
# библиотека учит детекторы на COCO. `erasing` и `auto_augment` сюда не
# входят: они про классификацию.
YOLO_AUG_DEFAULTS = {
    "hsv_h": 0.015, "hsv_s": 0.7, "hsv_v": 0.4,
    "degrees": 0.0, "translate": 0.1, "scale": 0.5, "shear": 0.0,
    "perspective": 0.0, "flipud": 0.0, "fliplr": 0.5, "bgr": 0.0,
    "mosaic": 1.0, "mixup": 0.0, "copy_paste": 0.0, "close_mosaic": 10,
}
AUG_KEYS = tuple(YOLO_AUG_DEFAULTS)

# Спецификация параметров: тип, пределы, умолчание. Единственный источник и
# для проверки на входе, и для формы запуска (уезжает в /api/models).
# `group` — только для формы; `ultralytics: False` — параметр наш, а не
# библиотеки, и в model.train() не передаётся.
PARAM_SPEC = {
    # --- основное ---
    "epochs": {"type": "int", "min": 1, "max": 1000, "default": 100,
               "group": "main"},
    "imgsz": {"type": "int", "min": 64, "max": 2048, "default": 640,
              "step": 32, "group": "main"},
    "batch": {"type": "int", "min": 1, "max": 128, "default": 16,
              "group": "main"},
    "pretrained": {"type": "bool", "default": True, "group": "main",
                   "ultralytics": False},
    # --- остановка ---
    # Сколько эпох ждать улучшения. У ultralytics умолчание 100 — на
    # стоэпоховом обучении это «никогда». Тридцать: пик на «Варане» был на
    # 24-й эпохе, а дальше два часа ушли впустую. Ноль — не останавливать.
    "patience": {"type": "int", "min": 0, "max": 1000, "default": 30,
                 "group": "stop"},
    # --- оптимизация ---
    "optimizer": {"type": "str", "default": "auto", "group": "optim",
                  "choices": ["auto", "SGD", "Adam", "AdamW", "NAdam",
                              "RAdam", "RMSProp"]},
    "lr0": {"type": "float", "min": 1e-6, "max": 1.0, "default": 0.01,
            "group": "optim"},
    "lrf": {"type": "float", "min": 1e-4, "max": 1.0, "default": 0.01,
            "group": "optim"},
    "momentum": {"type": "float", "min": 0.0, "max": 0.999, "default": 0.937,
                 "group": "optim"},
    "weight_decay": {"type": "float", "min": 0.0, "max": 0.1,
                     "default": 0.0005, "group": "optim"},
    "warmup_epochs": {"type": "float", "min": 0.0, "max": 20.0,
                      "default": 3.0, "group": "optim"},
    "cos_lr": {"type": "bool", "default": False, "group": "optim"},
    # --- регуляризация и дообучение ---
    "freeze": {"type": "int", "min": 0, "max": 30, "default": 0,
               "group": "reg"},
    "dropout": {"type": "float", "min": 0.0, "max": 0.9, "default": 0.0,
                "group": "reg"},
    "label_smoothing": {"type": "float", "min": 0.0, "max": 0.5,
                        "default": 0.0, "group": "reg"},
    # --- прочее ---
    "seed": {"type": "int", "min": 0, "max": 2**31 - 1, "default": 0,
             "group": "misc"},
    "workers": {"type": "int", "min": 0, "max": 16, "default": None,
                "group": "misc"},
    # --- карты ---
    # Обучение на нескольких картах: батч — на каждую карту, общий = батч × карт
    # (решение 11.10.2026: до общего 64 шаг и нормализация как на одной карте).
    "gpus": {"type": "int", "min": 1, "max": 16, "default": 1, "group": "gpu",
             "ultralytics": False},
    # --- мелкие объекты ---
    # Объект, у которого меньшая сторона на входе модели (кадр уже приведён к
    # imgsz по длинной стороне) меньше порога, уходит из разметки
    # (min_objects.py). Уровни окна запуска — 4, 8, 16, 24, 32, 64 px: 8 —
    # одна ячейка самой мелкой головы YOLO (P3, шаг 8). Умолчание 16 —
    # «минимально допустимый», закраска серым и то же правило в проверке
    # (решение 29.11.2026). Ноль — не отбрасывать.
    "min_object": {"type": "int", "min": 0, "max": 256, "default": 16,
                   "group": "data", "ultralytics": False},
    "min_object_mode": {"type": "str", "default": "paint", "group": "data",
                        "choices": ["paint", "drop"], "ultralytics": False},
    "min_object_val": {"type": "bool", "default": True, "group": "data",
                       "ultralytics": False},
    # --- аугментации YOLO ---
    # «graph» — прежние обучения на наборе с графом, где поверх ничего не
    # применялось. Новым запуском не выбирается: маршрут превращает его в «off».
    "augment_mode": {"type": "str", "default": "yolo", "group": "aug",
                     "choices": ["yolo", "online", "off", "graph"],
                     "ultralytics": False},
    # Онлайн-граф: версия графа аугментаций и сколько последних эпох его
    # мозаика, mixup и copy-paste пропускают кадр как есть (close_mosaic YOLO).
    "aug_graph": {"type": "str", "default": None, "group": "aug",
                  "ultralytics": False},
    "graph_close_mosaic": {"type": "int", "min": 0, "max": 1000, "default": 10,
                           "group": "aug", "ultralytics": False},
    "hsv_h": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "hsv_s": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "hsv_v": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "degrees": {"type": "float", "min": 0.0, "max": 180.0, "group": "aug"},
    "translate": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "scale": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "shear": {"type": "float", "min": 0.0, "max": 180.0, "group": "aug"},
    "perspective": {"type": "float", "min": 0.0, "max": 0.001, "group": "aug"},
    "flipud": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "fliplr": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "bgr": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "mosaic": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "mixup": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "copy_paste": {"type": "float", "min": 0.0, "max": 1.0, "group": "aug"},
    "close_mosaic": {"type": "int", "min": 0, "max": 1000, "group": "aug"},
}
for _key in AUG_KEYS:
    PARAM_SPEC[_key]["default"] = YOLO_AUG_DEFAULTS[_key]

ALLOWED_PARAMS = frozenset(PARAM_SPEC)
# Что уходит в model.train() как есть. Аугментации идут отдельно — через
# aug_overrides, где решается, включать ли их вообще.
TRAIN_KEYS = tuple(
    k for k, s in PARAM_SPEC.items()
    if s.get("ultralytics", True) and k not in AUG_KEYS
)


# Встроенные модели. `spec` — предобученные веса (COCO), `scratch` — описание
# сети для обучения с нуля. Вид набора решает, какие показать: набор боксов
# и сегментационная модель — несовместимая пара, и выбрать её должно быть
# просто невозможно, а не «можно, но потом не обучится».
#
# YOLO26 — новое семейство ultralytics (конец 2025): без NMS, с той же
# обвязкой обучения; веса лежат в том же выпуске, что и yolo11.
def _family(prefix, title, sizes, note=""):
    out = []
    for letter, size in sizes:
        for suffix, task in (("", "detect"), ("-seg", "segment")):
            ident = f"{prefix}{letter}{suffix}"
            out.append({
                "id": ident,
                "name": f"{title}{letter}{suffix}",
                "spec": f"{ident}.pt",
                "scratch": f"{ident}.yaml",
                "task": task,
                "size": size,
                "note": note,
            })
    return out


BUILTIN_MODELS = (
    _family("yolo11", "YOLO11", [("n", "самая лёгкая"), ("s", "лёгкая"),
                                 ("m", "средняя")])
    + _family("yolo26", "YOLO26", [("n", "самая лёгкая"), ("s", "лёгкая"),
                                   ("m", "средняя")],
              note="без NMS, новее")
    + _family("yolov8", "YOLOv8", [("n", "самая лёгкая"), ("s", "лёгкая")])
)

# Задача набора → задача модели.
TASK_OF_KIND = {"bbox": "detect", "polygon": "segment"}

# Сколько видеопамяти просить, пока нет ни одного замера. Числа сняты с
# RTX 4090 и умножены на полтора: недооценка стоит нехватки памяти посреди
# трёхчасового обучения, переоценка — минут ожидания.
FALLBACK_VRAM_MB = {
    ("detect", "n"): 3200, ("detect", "s"): 5200,
    ("detect", "m"): 8600, ("detect", "l"): 12800,
    ("segment", "n"): 4200, ("segment", "s"): 6800,
    ("segment", "m"): 11000, ("segment", "l"): 16000,
}


def estimate_vram(model_id, task, imgsz, batch):
    """Прикидка расхода видеопамяти до первого замера.

    Растёт с площадью кадра и линейно с батчем: и то, и другое множит размер
    промежуточных карт признаков.
    """
    letter = "s"
    for mark in ("n", "s", "m", "l", "x"):
        if model_id.replace("-seg", "").endswith(mark):
            letter = mark
            break
    base = FALLBACK_VRAM_MB.get((task, letter), 6000)
    area = (float(imgsz or 640) / 640.0) ** 2
    return int(base * area * (float(batch or 16) / 16.0))


# Сверх оценки на каждую карту обучения на нескольких картах: у каждой свой процесс
# со своим контекстом CUDA и буферами обмена градиентами.
DDP_EXTRA_MB = 1024


def card_vram(model_id, task, imgsz, batch, gpus):
    """Сколько просить на каждую карту: у каждой свой батч целиком."""
    return estimate_vram(model_id, task, imgsz, batch) + (DDP_EXTRA_MB if int(gpus or 1) > 1 else 0)


def ultra_batch(batch, gpus):
    """Батч для ultralytics: он делит его между картами, а у нас батч — на каждую."""
    return max(1, int(batch or 16)) * max(1, int(gpus or 1))


def vram_want(db, model_id, task, imgsz, batch, gpus):
    """Сколько просить на каждую карту и откуда число — (МБ, «по опыту»/«прикидка», подпись).
    Одна функция на запуск и на окно обучения: число в окне и бронь не расходятся.
    Подпись одной карты прежняя — накопленные замеры не теряются; у нескольких своя:
    на каждой ещё свой процесс и обмен градиентами."""
    from common import gpu

    gpus = max(1, int(gpus or 1))
    sig = gpu.signature("train", model=model_id, task=task, imgsz=imgsz, batch=batch,
                        **({"gpus": gpus} if gpus > 1 else {}))
    want, source = gpu.estimate(db, "train", sig, card_vram(model_id, task, imgsz, batch, gpus))
    # Замер (max_memory_reserved) идёт без CUDA-контекста процесса — прибавляем, как агентам.
    return want + gpu.CONTEXT_MB, source, sig


def fit_hint(model_id, task, imgsz, batch, gpus, cap_mb, scale=1.0):
    """Что поправить, чтобы обучение влезло на карту: {"batch": N}, {"imgsz": S, "batch": 1} или None.
    По прикидке, растянутой замером (`scale` — во сколько раз замер больше прикидки)."""
    need = lambda s, b: card_vram(model_id, task, s, b, gpus) * scale  # noqa: E731
    for b in range(int(batch) - 1, 0, -1):
        if need(imgsz, b) <= cap_mb:
            return {"batch": b}
    for s in range(int(imgsz) - 32, 63, -32):
        if need(s, 1) <= cap_mb:
            return {"imgsz": s, "batch": 1}
    return None


def card_gate(db, model_id, task, params):
    """Почему обучение не стартует на карте — тело ответа 409 для окна «на процессоре или отменить»
    (решение 11.10.2026) — или None. Карт нет вовсе — None: считает процессор, как раньше."""
    from common import gpu

    caps = gpu.capacities(db)
    if not caps:
        return {"code": "gpu_off", "error": "Видеокарты сервера выключены или не отвечают."} \
            if gpu.known_devices(db) else None
    imgsz, batch = int(params.get("imgsz") or 640), int(params.get("batch") or 16)
    gpus = max(1, int(params.get("gpus") or 1))
    want = vram_want(db, model_id, task, imgsz, batch, gpus)[0]
    roomy = sum(1 for cap in caps if cap >= want)
    if roomy >= gpus:
        return None
    cap = max(caps)
    error = (f"Не поместится на карту: нужно {gpu._gb(want)}, а под задачи отдаётся {gpu._gb(cap)}." if gpus == 1
             else f"Нужно карт: {gpus} по {gpu._gb(want)}, а таких на сервере {roomy}.")
    # Контекст от батча не зависит — растягивается и подбирается только сама обучающая часть.
    scale = max(1.0, (want - gpu.CONTEXT_MB) / max(1, card_vram(model_id, task, imgsz, batch, gpus)))
    return {"code": "gpu_never", "error": error, "need_mb": want, "cap_mb": cap,
            "fit": fit_hint(model_id, task, imgsz, batch, gpus, cap - gpu.CONTEXT_MB, scale)}


def is_available():
    try:
        import torch  # noqa: F401
        import ultralytics  # noqa: F401
        return True
    except Exception:
        return False


def list_devices():
    """Report CPU + any available CUDA GPUs."""
    info = {"cuda_available": False, "gpus": []}
    try:
        import torch
        if torch.cuda.is_available():
            info["cuda_available"] = True
            for i in range(torch.cuda.device_count()):
                info["gpus"].append({"index": i, "name": torch.cuda.get_device_name(i)})
    except Exception:
        pass
    return info


# --------------------------------------------------------------------------- #
# Параметры
# --------------------------------------------------------------------------- #
_TRUE = ("1", "true", "yes", "on", "да")


def _coerce(spec, value):
    """Значение по спецификации — или None, если не привести."""
    kind = spec["type"]
    try:
        if kind == "bool":
            if isinstance(value, str):
                return value.strip().lower() in _TRUE
            return bool(value)
        if kind == "int":
            got = int(round(float(value)))
        elif kind == "float":
            got = float(value)
        else:
            got = str(value).strip()
            if "choices" in spec and got not in spec["choices"]:
                return None
            return got
    except (TypeError, ValueError):
        return None
    if got != got:   # NaN
        return None
    lo, hi = spec.get("min"), spec.get("max")
    if lo is not None and got < lo:
        got = lo
    if hi is not None and got > hi:
        got = hi
    return got


def filter_params(params):
    """Только известные ключи, приведённые к типу и зажатые в пределы.

    Зажимаем, а не отвергаем: форма и так не даст выйти за пределы, а
    запрос по API с `lr0: 5` пусть учится с единицей, чем падает с 400 на
    сороковой минуте очереди.
    """
    out = {}
    for key, value in (params or {}).items():
        spec = PARAM_SPEC.get(key)
        if spec is None or value is None or value == "":
            continue
        got = _coerce(spec, value)
        if got is not None:
            out[key] = got
    return out


def param_spec_view():
    """Спецификация для формы: те же пределы и умолчания, что и здесь."""
    return {
        key: {k: v for k, v in spec.items() if k != "ultralytics"}
        for key, spec in PARAM_SPEC.items()
    }


AUG_MODES = ("yolo", "online", "off", "graph")


def aug_overrides(params, has_graph):
    """Ручки аугментаций для model.train() и словом — какой режим вышел.

    ``yolo`` — встроенные с рекомендуемыми значениями и правками человека.
    ``online`` — встроенные выключены, кадры искажает онлайн-граф в
    загрузчике; ``close_mosaic`` остаётся ultralytics: на нужной эпохе он сам
    зовёт ``close_mosaic`` датасета и перезапускает загрузчики, а датасет
    онлайн-графа выключает свои мозаику, mixup и copy-paste.
    ``off`` и прежний ``graph`` — ничего. Режима нет (обучения до 29.11.2026):
    у набора с графом это ``graph``, без графа — ``yolo``.
    """
    params = params or {}
    mode = params.get("augment_mode")
    if mode not in AUG_MODES:
        mode = "graph" if has_graph else "yolo"
    out = dict(DISABLED_AUG)
    if mode == "online":
        spec = PARAM_SPEC["graph_close_mosaic"]
        out["close_mosaic"] = int(params.get("graph_close_mosaic", spec["default"]))
        return out, mode
    if mode != "yolo":
        return out, mode
    out.update(YOLO_AUG_DEFAULTS)
    for key in AUG_KEYS:
        if key in params:
            out[key] = params[key]
    return out, "yolo"


def train_overrides(params):
    """Параметры, которые уходят в model.train() как есть."""
    return {k: params[k] for k in TRAIN_KEYS if k in params}


MIN_OBJECT_KEYS = ("min_object", "min_object_mode", "min_object_val")


def min_object_params(params):
    """Порог мелких объектов нового обучения — целиком в параметрах.

    Не задан — умолчание: так учится и запуск по API, и повтор обучения,
    сделанного до порога. Ноль — порога нет, и режима с проверкой тоже: на
    странице обучения им нечего описывать.
    """
    out = dict(params or {})
    out.setdefault("min_object", PARAM_SPEC["min_object"]["default"])
    if int(out["min_object"]) <= 0:
        out["min_object"] = 0
        out.pop("min_object_mode", None)
        out.pop("min_object_val", None)
        return out
    for key in ("min_object_mode", "min_object_val"):
        out.setdefault(key, PARAM_SPEC[key]["default"])
    return out


def min_object_of(params):
    """Порог для загрузчика: ``{"px", "paint", "val"}`` или None.

    Ключа нет — порога нет: обучения до 29.11.2026 его не знали, и
    продолжение такого с last.pt не должно учиться на других данных.
    """
    params = params or {}
    px = int(params.get("min_object") or 0)
    if px <= 0:
        return None
    return {
        "px": px,
        "paint": params.get("min_object_mode", "paint") != "drop",
        "val": bool(params.get("min_object_val", True)),
    }


def resolve_weights(spec, on_progress=None):
    """Что отдать в ``YOLO(...)``: путь к весам на томе или описание сети.

    Порядок: готовый путь → файл под DATA_DIR (свои модели) → голое имя
    ``.pt`` (встроенная предобученная, качается на том) → всё остальное
    как есть (``.yaml`` — сеть с нуля).
    """
    from common import config
    from training_svc import weights

    spec = str(spec or "").strip()
    if os.path.isabs(spec) and os.path.isfile(spec):
        return spec
    under = os.path.join(config.DATA_DIR, spec)
    if spec and os.path.isfile(under):
        return under
    bare = os.path.basename(spec) == spec
    if bare and spec.endswith(".pt"):
        return weights.ensure(spec, on_progress)
    return spec


# Ключи data.yaml, которые идут в ultralytics. Остальное отбрасываем: ключ
# `download` ultralytics исполняет как Python, и любая инъекция в yaml — это код.
DATA_KEYS = ("train", "val", "test", "nc", "names")


def safe_data_yaml(src, out_dir):
    """Очищенная копия data.yaml набора в каталоге прогона; возвращает её путь.

    `path` ставится явно на каталог набора: копия лежит в другом месте, а пути
    train/val в наборе относительные."""
    import yaml

    with open(src, encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError("data.yaml набора повреждён: ожидался словарь.")
    clean = {"path": os.path.dirname(os.path.abspath(src))}
    for key in DATA_KEYS:
        value = data.get(key)
        if value is None:
            continue
        if key in ("train", "val", "test") and not isinstance(value, str):
            raise ValueError(f"data.yaml набора: «{key}» должен быть путём.")
        clean[key] = value
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "data.yaml")
    with open(dst, "w", encoding="utf-8") as fh:
        yaml.safe_dump(clean, fh, allow_unicode=True, sort_keys=False)
    return dst


def _disable_builtin_albumentations():
    """Neutralize ultralytics' optional Albumentations block (Blur/CLAHE/…)."""
    try:
        from ultralytics.data import augment as _aug
        _aug.Albumentations.__call__ = lambda self, labels: labels
    except Exception:
        pass


# Закреплённая память загрузчиков. По умолчанию выключена — и это не вкус.
# 07.09.2026 на этом стенде (Docker Desktop, WSL2) измерено: закрепить
# получается ровно 1 ГиБ, дальше «CUDA error: out of memory» — при
# одиннадцати свободных гигабайтах на карте. Обучение доходило до первой
# проверки и падало в потоке закрепления: проверочный загрузчик берёт
# батч вдвое больше, и с четырьмя воркерами их буферы через гигабайт
# переваливают. Ultralytics 8.4 переключателя не даёт — ``build_dataloader``
# принимает ``pin_memory`` доводом, но трейнер и валидатор его не передают,
# поэтому довод подставляется здесь. Цена — чуть медленнее копирование на
# карту; на настоящем железе можно вернуть: ``TRAIN_PIN_MEMORY=true``.
PIN_MEMORY = os.environ.get("TRAIN_PIN_MEMORY", "false").strip().lower() in (
    "1", "true", "yes", "да",
)


def pin_memory_policy():
    if PIN_MEMORY:
        return
    import functools

    from ultralytics.data import build as build_mod

    original = build_mod.build_dataloader
    if getattr(original, "_magistral_pinned_off", False):
        return

    @functools.wraps(original)
    def unpinned(*args, **kwargs):
        kwargs["pin_memory"] = False
        return original(*args, **kwargs)

    unpinned._magistral_pinned_off = True
    # Имя привязано в каждом модуле при импорте — подменяем везде, где оно
    # уже взято, иначе трейнер продолжит звать оригинал.
    import ultralytics.data as data_pkg
    from ultralytics.models.yolo.detect import train as det_train
    from ultralytics.models.yolo.detect import val as det_val

    for mod in (build_mod, data_pkg, det_train, det_val):
        setattr(mod, "build_dataloader", unpinned)


# Матрица ошибок считается только при `plots=True` — тот же довод включает
# отрисовку png через matplotlib. Нам нужны числа: картинку сайт рисует сам,
# своей палитрой, с наведением и рядом со вторым обучением. Поэтому на время
# проверки рисование подменяется пустышкой, а счёт остаётся.
#
# Это и есть причина, по которой матрица всегда приходила пустой: обучение
# идёт с `plots=False` ради скорости, и `process_batch` за ним не звался.
@contextlib.contextmanager
def confusion_enabled():
    from ultralytics.utils.metrics import ConfusionMatrix

    original = ConfusionMatrix.plot
    ConfusionMatrix.plot = lambda self, *a, **k: None
    try:
        yield
    finally:
        ConfusionMatrix.plot = original


# --------------------------------------------------------------------------- #
# Осиротевшие обучения
# --------------------------------------------------------------------------- #
LIVE_STATES = ("preparing", "running", "stopping")
ORPHAN_TEXT = "Прерван перезапуском воркера обучения."


def orphan_verdict(status, cancel_requested, beat_at, now, stale_seconds):
    """Во что перевести ран, которого, похоже, никто не ведёт, — или None.

    Признак жизни — ``lease_until`` рана: его раз в пятнадцать секунд
    продлевает ``watch_run`` вместе с бронью карты, и горячий путь бегуна.
    Воркер перезапустили — процесс обучения умер вместе с контейнером,
    продлевать некому, и ран навсегда оставался «идёт», а «Остановить»
    отвечала 200 и ничего не меняла. Срок — аренда брони: раньше неё живой
    ран молчать не может, позже — уже чужая бронь истекла бы.

    Просили остановить — «остановлено», иначе — ошибка с причиной.
    """
    if status not in LIVE_STATES:
        return None
    if beat_at is not None and (now - beat_at).total_seconds() < stale_seconds:
        return None
    return "stopped" if (cancel_requested or status == "stopping") else "error"


def beat_of(run):
    """Когда ран последний раз подавал признак жизни. До первого пульса —
    время старта или постановки: ран, взятый секунду назад, не сирота."""
    return run.lease_until or run.started_at or run.created_at


def last_checkpoint(run) -> str:
    """last.pt прогона: с него продолжают остановленное обучение."""
    from common import config

    return os.path.join(config.run_dir(run.project_id, run.id), "train", "weights", "last.pt")


def adopt_weights(run) -> bool:
    """Веса прерванного обучения — в строку рана, иначе их не скачать.

    Остановка и гибель процесса обходили запись `weights_path`: best.pt лежал
    на томе, а кнопки «Скачать веса» не было."""
    if run.weights_path:
        return True
    from common import config

    folder = os.path.join(config.run_dir(run.project_id, run.id), "train", "weights")
    for name in ("best.pt", "last.pt"):
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            run.weights_path = os.path.relpath(path, config.DATA_DIR)
            run.weights_bytes = os.path.getsize(path)
            return True
    return False


def requeue(run, now):
    """Ран — в конец очереди продолжать с last.pt: ход и исполнитель с нуля. Общее у кнопки и сторожа."""
    run.status, run.queued_at, run.cancel_requested = "queued", now, False
    run.error = run.queue_reason = run.finished_at = run.phase = run.pid = run.worker_id = None
    run.gpu_lease_id = run.total_batches = run.val_total = run.batch_metrics = None
    run.current_batch = run.val_batch = 0


AUTO_RESUMES = 1  # решение 21.10.2026: одно продолжение с last.pt без человека


def auto_resume(run, now) -> bool:
    """Процесс обучения пропал — сторож снял, упал, воркер перезапущен. Один раз продолжаем сами;
    нечем (нет last.pt, набора) или уже продолжали — False, ран закрывается ошибкой."""
    tries = int((run.params or {}).get("auto_resumes") or 0)
    if run.cancel_requested or run.status == "stopping" or tries >= AUTO_RESUMES or run.set_id is None \
            or not os.path.isfile(last_checkpoint(run)):
        return False
    requeue(run, now)
    run.params = {**(run.params or {}), "auto_resumes": tries + 1}
    return True


def close_orphan(db, run, verdict, now):
    """Закрыть ран без исполнителя: состояние, причина, бронь, событие."""
    from common import gpu, live

    run.status = verdict
    if verdict == "error":
        run.error = ORPHAN_TEXT
    adopt_weights(run)
    run.phase = None
    run.finished_at = now
    db.commit()
    if run.gpu_lease_id:
        gpu.cancel(db, run.gpu_lease_id, ORPHAN_TEXT)
    live.notify(db, "run", run.id, run.project_id, s=verdict)
