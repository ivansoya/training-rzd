"""Деление на обучение и проверку: четыре стратегии, закрытые числами.

Ни базы, ни ORM — только кадры, их группы и их классы. Ловится здесь ровно то,
что иначе обнаруживается через месяц по неправдоподобно хорошим метрикам:
кадры одного перегона, разъехавшиеся по обеим половинам.
"""
from collections import Counter

from common.splitting import (
    by_clusters, by_groups, bucket_key, coverage_warnings, group_warnings,
    pinned_split, pinned_warnings,
)


class Frame:
    """Кадр — это здесь только его номер: остальное делению не нужно."""

    __slots__ = ("id",)

    def __init__(self, n):
        self.id = f"img-{n:04d}"

    def __repr__(self):
        return self.id


def frames(n, start=0):
    return [Frame(i) for i in range(start, start + n)]


def sides(placed, rows):
    c = Counter(placed[f.id] for f in rows)
    return c["train"], c["val"]


# --------------------------------------------------------------------------- #
# Случайное деление: одна группа на всё
# --------------------------------------------------------------------------- #
def test_доля_проверки_соблюдается():
    rows = frames(1000)
    placed = by_groups(rows, {f.id: "" for f in rows}, 0.2, seed=0)
    train, val = sides(placed, rows)
    assert train + val == 1000
    assert val == 200


def test_повтор_даёт_то_же_самое():
    """Пересобрать набор тем же зерном — значит получить те же файлы. Без
    этого «повторить обучение ровно на том же» превращается в обещание."""
    rows = frames(300)
    one = {f.id: "" for f in rows}
    first = by_groups(rows, one, 0.2, seed=42)
    second = by_groups(list(reversed(rows)), one, 0.2, seed=42)
    assert first == second


def test_другое_зерно_даёт_другое_деление():
    rows = frames(300)
    one = {f.id: "" for f in rows}
    a = by_groups(rows, one, 0.2, seed=1)
    b = by_groups(rows, one, 0.2, seed=2)
    assert a != b


def test_новые_кадры_не_перетасовывают_старых():
    """Порядок берётся из отпечатка, а не из положения в списке."""
    old = frames(100)
    one = {f.id: "" for f in old}
    before = by_groups(old, one, 0.2, seed=7)

    grown = old + frames(20, start=100)
    one_grown = {f.id: "" for f in grown}
    after = by_groups(grown, one_grown, 0.2, seed=7)

    moved = [f.id for f in old if before[f.id] != after[f.id]]
    # Сдвиг возможен только на границе доли, и он мал: это не перетасовка.
    assert len(moved) <= 5


# --------------------------------------------------------------------------- #
# Деление с оглядкой на классы
# --------------------------------------------------------------------------- #
def test_редкий_класс_попадает_в_проверку():
    """Класс из трёх кадров обязан дать хотя бы один проверочный. Ради этого
    стратификация и затевалась — иначе редкий класс целиком уезжает в
    обучение, и измерить его нечем."""
    common = frames(200)
    rare = frames(3, start=1000)
    group_of = {f.id: "вагон" for f in common}
    group_of.update({f.id: "стрелка" for f in rare})

    placed = by_groups(common + rare, group_of, 0.2, seed=0)
    _, rare_val = sides(placed, rare)
    assert rare_val == 1


def test_класс_из_одного_кадра_остаётся_в_обучении():
    """Один кадр нельзя одновременно учить и проверять. Молча делить его
    пополам нечем, поэтому он идёт в обучение — а мастер об этом скажет."""
    one = frames(1, start=2000)
    placed = by_groups(one, {one[0].id: "уникум"}, 0.2, seed=0)
    assert placed[one[0].id] == "train"


# --------------------------------------------------------------------------- #
# Умное деление: группа едет целиком
# --------------------------------------------------------------------------- #
def test_группа_не_разъезжается():
    """Главное свойство умного деления. Кадры одного перегона обязаны
    оказаться по одну сторону, иначе проверка мерит запоминание."""
    rows = frames(300)
    cluster_of = {f.id: f"перегон-{i // 30}" for i, f in enumerate(rows)}
    classes_of = {f.id: {"вагон"} for f in rows}

    placed = by_clusters(rows, cluster_of, 0.2, seed=0)
    by_cluster = {}
    for f in rows:
        by_cluster.setdefault(cluster_of[f.id], set()).add(placed[f.id])
    assert all(len(s) == 1 for s in by_cluster.values())


def test_умное_деление_держится_доли():
    """Сторону группы решает её отпечаток, поэтому доля держится только в
    среднем — но на двухстах группах промах невелик."""
    rows = frames(2000)
    cluster_of = {f.id: f"г{i // 10}" for i, f in enumerate(rows)}
    placed = by_clusters(rows, cluster_of, 0.25, seed=0)
    train, val = sides(placed, rows)
    assert train + val == 2000
    assert abs(val / 2000 - 0.25) <= 0.08


def test_прибавка_кадров_не_двигает_старых():
    """Ради этого всё и переделано 01.12.2026: кадры подсели в старые группы,
    появились новые группы — а проверка старых кадров та же, и метрики
    обучений до и после прибавки сравнимы."""
    old = frames(300)
    cluster_of = {f.id: f"г{i // 15}" for i, f in enumerate(old)}
    before = by_clusters(old, cluster_of, 0.2, seed=7)

    joined = frames(100, start=1000)    # подсели в старые группы
    cluster_of.update({f.id: f"г{i % 20}" for i, f in enumerate(joined)})
    fresh = frames(200, start=2000)     # открыли новые
    cluster_of.update({f.id: f"новая{i // 10}" for i, f in enumerate(fresh)})
    after = by_clusters(old + joined + fresh, cluster_of, 0.2, seed=7)

    assert all(after[f.id] == before[f.id] for f in old)
    # Подсевший кадр едет туда же, куда его группа.
    assert all(after[f.id] == before[f"img-{(i % 20) * 15:04d}"] for i, f in enumerate(joined))


def test_большая_доля_только_добавляет_группы():
    """Подняли долю — проверка выросла, но прежняя проверка внутри неё."""
    rows = frames(600)
    cluster_of = {f.id: f"г{i // 10}" for i, f in enumerate(rows)}
    small = by_clusters(rows, cluster_of, 0.2, seed=3)
    big = by_clusters(rows, cluster_of, 0.3, seed=3)
    val_small = {k for k, v in small.items() if v == "val"}
    val_big = {k for k, v in big.items() if v == "val"}
    assert val_small < val_big


def test_зерно_меняет_умное_деление():
    rows = frames(600)
    cluster_of = {f.id: f"г{i // 10}" for i, f in enumerate(rows)}
    assert by_clusters(rows, cluster_of, 0.2, seed=1) != by_clusters(rows, cluster_of, 0.2, seed=2)


def test_пустая_проверка_названа():
    rows = frames(20)
    cluster_of = {f.id: "одна" for f in rows}
    placed = {f.id: "train" for f in rows}
    said = group_warnings(placed, cluster_of, 0.2)
    assert any("В проверку не попала ни одна группа" in w for w in said)


def test_промах_доли_назван():
    rows = frames(100)
    cluster_of = {f.id: f"г{i // 50}" for i, f in enumerate(rows)}
    placed = {f.id: "val" if i < 50 else "train" for i, f in enumerate(rows)}
    said = group_warnings(placed, cluster_of, 0.2)
    assert any("50 % кадров вместо 20 %" in w for w in said)
    exact = {f.id: "val" if i < 50 else "train" for i, f in enumerate(rows)}
    assert group_warnings(exact, cluster_of, 0.5) == []


# --------------------------------------------------------------------------- #
# Отпечаток
# --------------------------------------------------------------------------- #
def test_отпечаток_без_зерна_совпадает_со_старым():
    """Выгрузка проекта делила по отпечатку без зерна с самого начала. Ключ
    обязан остаться тем же, иначе старый архив и новый разойдутся при
    одинаковых галочках."""
    import hashlib

    ident = "img-0001"
    assert bucket_key(ident, 0) == hashlib.sha1(ident.encode()).hexdigest()
    assert bucket_key(ident, 5) != bucket_key(ident, 0)


# --------------------------------------------------------------------------- #
# Закрепление датасета за половиной
# --------------------------------------------------------------------------- #
class Shot:
    """Кадр, у которого делению важны двое: номер и датасет."""

    __slots__ = ("id", "dataset_id")

    def __init__(self, n, dataset_id):
        self.id = f"img-{n:04d}"
        self.dataset_id = dataset_id


def test_закреплённый_датасет_едет_целиком():
    """То, ради чего закрепление и заводили: синтетика учит, съёмка проверяет."""
    synth = [Shot(i, "ds-synth") for i in range(90)]
    real = [Shot(100 + i, "ds-real") for i in range(20)]
    forced, free = pinned_split(
        synth + real, {"ds-synth": "train", "ds-real": "val"}
    )
    assert free == []
    assert {forced[s.id] for s in synth} == {"train"}
    assert {forced[r.id] for r in real} == {"val"}


def test_незакреплённый_датасет_уходит_делению():
    rows = [Shot(i, "ds-synth") for i in range(50)]
    mixed = [Shot(100 + i, "ds-mixed") for i in range(100)]
    forced, free = pinned_split(rows + mixed, {"ds-synth": "train"})
    assert len(forced) == 50 and free == mixed

    placed = by_groups(free, {f.id: "" for f in free}, 0.2, seed=0)
    train, val = sides(placed, mixed)
    assert val == 20 and train == 80


def test_чужая_половина_в_закреплении_игнорируется():
    """В словарь может прийти что угодно: половина кадра — только train/val."""
    rows = [Shot(i, "ds-x") for i in range(4)]
    forced, free = pinned_split(rows, {"ds-x": "обучение"})
    assert forced == {} and free == rows


def test_пустая_половина_названа():
    rows = [Shot(i, "ds-synth") for i in range(10)]
    forced, free = pinned_split(rows, {"ds-synth": "train"})
    said = pinned_warnings(forced, free, forced)
    assert any("проверке не осталось" in w for w in said)
    assert any("Закреплено за половинами: 10" in w for w in said)


def test_обе_половины_заполнены_молчание_про_пустоту():
    rows = [Shot(i, "ds-a") for i in range(6)]
    rows += [Shot(100 + i, "ds-b") for i in range(6)]
    forced, free = pinned_split(rows, {"ds-a": "train", "ds-b": "val"})
    said = pinned_warnings(forced, free, forced)
    assert not any("не осталось" in w for w in said)


def test_покрытие_с_генератором_видит_и_тонкую_проверку():
    rows = (r for r in [("a", 5, 0), ("b", 4, 1)])
    out = coverage_warnings(rows)
    assert len(out) == 2 and "b" in out[1]


def test_совет_только_про_доступное():
    rows = [("a", 5, 0)]
    assert "оглядкой" in coverage_warnings(rows, mode="random")[0]
    assert "оглядкой" not in coverage_warnings(rows, mode="balanced")[0]
    assert "Перемешать по-другому" in coverage_warnings(rows)[0]
