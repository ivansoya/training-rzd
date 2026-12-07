"""Постоянные группы похожих кадров проекта.

До 01.12.2026 группы умного деления считались заново на каждый набор:
k-means по выбранным кадрам, зерно набора. Добавили кадры — число групп и
их состав менялись целиком, и проверка нового набора не имела ничего общего
с проверкой прошлого. Сравнивать обучения между собой было не на чем.

Теперь группа — свойство кадра, как его вектор: получена один раз, дальше
не меняется. Новый кадр подсаживается к ближайшей группе проекта или
открывает новую. Существующие вектора остаются без группы и получат её при
первом умном делении.

Revision ID: b4c5d6e7f8a9
Revises: a2b3c4d5e6f7
"""
import sqlalchemy as sa
from alembic import op

revision = "b4c5d6e7f8a9"
down_revision = "a2b3c4d5e6f7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "embedding_groups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model", sa.String(48), nullable=False),
        sa.Column("center", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_emb_groups_project", "embedding_groups", ["project_id", "model"])
    op.add_column("image_embeddings", sa.Column(
        "group_id", sa.Uuid(), sa.ForeignKey("embedding_groups.id", ondelete="SET NULL"), nullable=True,
    ))


def downgrade():
    op.drop_column("image_embeddings", "group_id")
    op.drop_index("ix_emb_groups_project", table_name="embedding_groups")
    op.drop_table("embedding_groups")
