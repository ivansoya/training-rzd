"""Группы похожих кадров: от векторов до кластеров.

Зачем это нужно, стоит сказать прямо. Соседние кадры одного перегона похожи
почти как копии. Если они разъедутся по обучению и проверке, метрики выйдут
неправдоподобно хорошими, и понять это будет нельзя: модель просто узнаёт
кадры, которые уже видела. Группы не дают им разъехаться.

Считаем k-means вручную на numpy, а не через sklearn: ради одного места тянуть
в образ ещё сорок мегабайт и целое дерево зависимостей незачем. Косинусная
близость сводится к скалярному произведению, потому что вектора нормированы,
а матрица считается кусками — держать N×N в памяти нельзя даже на десяти
тысячах кадров.

Группы постоянные (с 01.12.2026): кадр получает группу один раз и хранит её
рядом с вектором. Раньше k-means шёл заново на каждый набор, и с каждым новым
кадром группы — а с ними и проверка — менялись целиком.
"""
import os

from sqlalchemy import select, update

from common.models import EmbeddingGroup, ImageEmbedding, Project

MODEL = os.environ.get("EMBED_MODEL", "dinov2_vits14")
DIM = int(os.environ.get("EMBED_DIM", "384"))
# Сколько кадров в группе считаем осмысленным. Сорок — это примерно полторы
# секунды съёмки на 25 кадрах в секунду: столько соседних кадров действительно
# похожи как копии.
TARGET_GROUP_SIZE = int(os.environ.get("EMBED_GROUP", "40"))
MIN_CLUSTERS = 8
MAX_CLUSTERS = 512
BATCH = 4096
ITERATIONS = 15
# Сколько кадров берём в подвыборку для начальной расстановки центров.
SEED_SAMPLE = 20000
# Косинус к центру группы, с которого новый кадр садится в неё. Ниже — кадр
# никому не сосед и вместе с такими же открывает новую группу. Слишком низкий
# порог сваливает непохожее в старые группы, слишком высокий плодит новые.
JOIN = float(os.environ.get("EMBED_JOIN", "0.8"))
# Зерно k-means для новых групп. Постоянное: группы — свойство кадров проекта.
GROUP_SEED = 0


def missing_for(db, image_ids, model=MODEL):
    """Кадры, у которых вектора ещё нет."""
    if not image_ids:
        return []
    have = set(db.execute(
        select(ImageEmbedding.image_id).where(
            ImageEmbedding.image_id.in_(image_ids),
            ImageEmbedding.model == model,
        )
    ).scalars())
    return [i for i in image_ids if i not in have]


def load_vectors(db, image_ids, model=MODEL):
    """Вектора выбранных кадров одним запросом.

    Сто тысяч по 768 байт — это 77 МБ: одна поездка в базу, а не сто тысяч.
    """
    import numpy as np

    if not image_ids:
        return [], None
    # По номеру кадра: k-means берёт центры по номерам строк, и порядок,
    # который база выбрала сама, давал бы разные группы на тех же кадрах.
    rows = db.execute(
        select(ImageEmbedding).where(
            ImageEmbedding.image_id.in_(image_ids),
            ImageEmbedding.model == model,
        ).order_by(ImageEmbedding.image_id)
    ).scalars().all()
    if not rows:
        return [], None
    ids = [r.image_id for r in rows]
    matrix = np.stack([
        np.frombuffer(r.vector, dtype=np.float16).astype(np.float32)
        for r in rows
    ])
    # На всякий случай нормируем ещё раз: вектор мог прийти из старой версии
    # счётчика, а косинус через скалярное произведение это молча испортит.
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return ids, matrix / norms


def _kmeanspp(matrix, k, rng):
    """Начальные центры: подальше друг от друга, а не наугад.

    Случайные центры на сплошном видеоряде сходятся к одному месту, и половина
    кластеров остаётся пустой.
    """
    import numpy as np

    n = matrix.shape[0]
    first = int(rng.integers(n))
    centers = [matrix[first]]
    closest = 1.0 - matrix @ centers[0]
    for _ in range(1, k):
        weights = np.maximum(closest, 0) ** 2
        total = weights.sum()
        if total <= 0:
            centers.append(matrix[int(rng.integers(n))])
        else:
            pick = int(rng.choice(n, p=weights / total))
            centers.append(matrix[pick])
        closest = np.minimum(closest, 1.0 - matrix @ centers[-1])
    return np.stack(centers)


def cluster(matrix, seed, target=TARGET_GROUP_SIZE, least=MIN_CLUSTERS):
    """Номер группы для каждой строки матрицы."""
    import numpy as np

    n = matrix.shape[0]
    if n == 0:
        return np.zeros(0, dtype=np.int32)
    k = max(least, min(MAX_CLUSTERS, int(round(n / max(1, target)))))
    k = min(k, n)
    rng = np.random.default_rng(int(seed) & 0xFFFFFFFF)

    sample = matrix
    if n > SEED_SAMPLE:
        sample = matrix[rng.choice(n, SEED_SAMPLE, replace=False)]
    centers = _kmeanspp(sample, k, rng)

    for _ in range(ITERATIONS):
        batch = matrix
        if n > BATCH:
            batch = matrix[rng.choice(n, BATCH, replace=False)]
        assign = np.argmax(batch @ centers.T, axis=1)
        for j in range(k):
            rows = batch[assign == j]
            if rows.shape[0] == 0:
                continue
            mid = rows.mean(axis=0)
            norm = np.linalg.norm(mid)
            if norm > 0:
                centers[j] = mid / norm

    # Итоговая раскладка — кусками: матрица n×k целиком на ста тысячах кадров
    # и пятистах центрах это двести мегабайт на пустом месте.
    out = np.empty(n, dtype=np.int32)
    for start in range(0, n, BATCH):
        chunk = matrix[start:start + BATCH]
        out[start:start + chunk.shape[0]] = np.argmax(chunk @ centers.T, axis=1)
    return out


def _unit(blob):
    import numpy as np

    vec = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def place(matrix, centers, join=JOIN):
    """Куда подсаживать кадры: номер ближайшего центра или -1, если ни один
    центр не похож настолько, чтобы кадр считался его соседом."""
    import numpy as np

    n = matrix.shape[0]
    out = np.full(n, -1, dtype=np.int64)
    if centers is None or not len(centers):
        return out
    for start in range(0, n, BATCH):
        sims = matrix[start:start + BATCH] @ centers.T
        best = np.argmax(sims, axis=1)
        top = sims[np.arange(sims.shape[0]), best]
        out[start:start + sims.shape[0]] = np.where(top >= join, best, -1)
    return out


def groups_for(db, project_id, image_ids, model=MODEL):
    """{номер кадра: группа}. Без вектора кадра в ответе нет.

    Группа ставится кадру один раз и больше не меняется. Новый кадр
    подсаживается к ближайшему центру проекта; те, кому подсесть некуда,
    делятся k-means между собой и открывают новые группы. Поэтому прибавка
    кадров не трогает групп старых, а значит и их половину.
    """
    if not image_ids:
        return {}
    have = _grouped(db, image_ids, model)
    if any(g is None for g in have.values()):
        # Две вкладки мастера разом открыли бы две разные группы одним и тем
        # же кадрам. Под замком проекта второй увидит, что первый уже успел.
        db.execute(select(Project.id).where(Project.id == project_id).with_for_update())
        have = _grouped(db, image_ids, model)
        fresh = [i for i, g in have.items() if g is None]
        if fresh:
            have.update(_settle(db, project_id, fresh, model))
        db.commit()
    return {ident: str(group) for ident, group in have.items()}


def _grouped(db, image_ids, model):
    """{кадр: группа или None} для кадров, у которых вектор уже есть."""
    rows = db.execute(
        select(ImageEmbedding.image_id, ImageEmbedding.group_id).where(
            ImageEmbedding.image_id.in_(image_ids),
            ImageEmbedding.model == model,
        )
    ).all()
    return {r.image_id: r.group_id for r in rows}


def _settle(db, project_id, image_ids, model):
    """Раздать группы кадрам, у которых их ещё нет."""
    import uuid

    import numpy as np

    ids, matrix = load_vectors(db, image_ids, model)
    if matrix is None:
        return {}
    groups = db.execute(
        select(EmbeddingGroup).where(
            EmbeddingGroup.project_id == project_id,
            EmbeddingGroup.model == model,
        ).order_by(EmbeddingGroup.created_at, EmbeddingGroup.id)
    ).scalars().all()
    centers = np.stack([_unit(g.center) for g in groups]) if groups else None
    near = place(matrix, centers)

    out = {}
    for row, hit in enumerate(near):
        if hit >= 0:
            out[ids[row]] = groups[int(hit)].id

    alone = [row for row, hit in enumerate(near) if hit < 0]
    if alone:
        # Зерно постоянное: группы принадлежат проекту, а не набору, и зерно
        # набора меняет только сторону группы, но не её состав.
        #
        # Не меньше восьми групп — только при первом счёте проекта. Порцию
        # новых кадров (часто это один новый ролик) дробить незачем: соседние
        # кадры, разнесённые по разным группам, могли бы разъехаться по
        # половинам. Слить непохожее безвредно, разрезать похожее — нет.
        labels = cluster(matrix[alone], GROUP_SEED, least=1 if groups else MIN_CLUSTERS)
        for label in sorted(set(int(x) for x in labels)):
            members = [alone[k] for k in range(len(alone)) if labels[k] == label]
            mid = matrix[members].mean(axis=0)
            norm = np.linalg.norm(mid)
            group = EmbeddingGroup(
                id=uuid.uuid4(), project_id=project_id, model=model,
                center=(mid / norm if norm > 0 else mid).astype(np.float16).tobytes(),
            )
            db.add(group)
            for row in members:
                out[ids[row]] = group.id
        db.flush()

    by_group = {}
    for ident, group in out.items():
        by_group.setdefault(group, []).append(ident)
    for group, members in by_group.items():
        db.execute(
            update(ImageEmbedding).where(
                ImageEmbedding.image_id.in_(members),
                ImageEmbedding.model == model,
            ).values(group_id=group)
        )
    return out


def save_vectors(db, items, model=MODEL, dim=DIM):
    """Сохранить посчитанные вектора. ``items`` — [(image_id, вектор)]."""
    import numpy as np

    for image_id, vector in items:
        arr = np.asarray(vector, dtype=np.float32).ravel()
        norm = float(np.linalg.norm(arr))
        unit = arr / norm if norm > 0 else arr
        row = db.get(ImageEmbedding, (image_id, model))
        blob = unit.astype(np.float16).tobytes()
        if row is None:
            db.add(ImageEmbedding(
                image_id=image_id, model=model, dim=dim,
                vector=blob, norm=norm,
            ))
        else:
            row.dim = dim
            row.vector = blob
            row.norm = norm
    db.commit()
