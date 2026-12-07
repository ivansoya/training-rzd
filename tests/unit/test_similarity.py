"""Группы похожих кадров: подсаживание к центрам и повторяемость k-means.

Без базы: только матрицы. Хранение групп проверяет test_similarity_groups.py.
"""
import numpy as np

from common.similarity import cluster, place


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def test_кадр_садится_к_похожему_центру():
    centers = np.stack([unit([1, 0, 0]), unit([0, 1, 0])])
    frames = np.stack([unit([1, 0.1, 0]), unit([0.1, 1, 0]), unit([0, 0, 1])])
    got = place(frames, centers, join=0.8)
    assert list(got) == [0, 1, -1]


def test_без_центров_никто_не_садится():
    frames = np.stack([unit([1, 0, 0])])
    assert list(place(frames, None)) == [-1]


def test_kmeans_повторяется_на_тех_же_кадрах():
    rng = np.random.default_rng(5)
    matrix = rng.normal(size=(300, 16)).astype(np.float32)
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    assert (cluster(matrix, 0) == cluster(matrix, 0)).all()
