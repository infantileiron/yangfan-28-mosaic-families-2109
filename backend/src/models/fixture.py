from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.constants.fixtures import AllocationStatus, FixtureStatus
from src.models.base import Base, new_id, utcnow


class Fixture(Base):
    """实物夹具台账：每把夹具一个唯一实物编号，按样片边长（规格）归类。"""

    __tablename__ = "fixtures"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    code: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    spec_mm: Mapped[int] = mapped_column(Integer, index=True)
    status: Mapped[str] = mapped_column(String(20), default=FixtureStatus.IDLE.value, index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class FixtureAllocation(Base):
    """
    夹具占用/领用记录。

    一个族对应一条记录；同一把夹具同一时刻最多一条有效占用
    （active_key 在 reserved/issued 时等于 fixture_id，归还/释放后置空，
    借助唯一约束在 MySQL 与 SQLite 上都能挡住并发重复领用）。
    """

    __tablename__ = "fixture_allocations"
    __table_args__ = (
        # 同一把夹具同一时刻最多一条有效占用；终态行 active_key 置空，
        # 唯一索引在 MySQL/SQLite 上均允许多个 NULL。
        UniqueConstraint("active_key", name="uq_fixture_allocation_active_key"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    fixture_id: Mapped[str] = mapped_column(ForeignKey("fixtures.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    zone_id: Mapped[str] = mapped_column(String(20), default="Z-01")
    family: Mapped[str] = mapped_column(String(20))
    representative_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=AllocationStatus.ISSUED.value, index=True)
    actor: Mapped[str] = mapped_column(String(160))
    # 有效占用时等于 fixture_id，终态（returned/released）置空。
    active_key: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
