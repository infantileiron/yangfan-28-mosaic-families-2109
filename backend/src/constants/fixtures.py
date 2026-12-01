from enum import Enum


class FixtureStatus(str, Enum):
    IDLE = "idle"        # 空闲，可被领用
    OCCUPIED = "occupied"  # 已被批次领用/占用
    RETIRED = "retired"  # 停用


class AllocationStatus(str, Enum):
    RESERVED = "reserved"  # 已占用但未成单（计算/预留中断后可回收）
    ISSUED = "issued"      # 领用凑齐，已成单并签发实物编号
    RETURNED = "returned"  # 已归还，夹具重新空闲
    RELEASED = "released"  # 中断恢复时释放的未成单占用


# 未成单占用的预留租期；超过租期仍未领用的占用可被恢复流程让给别批。
RESERVATION_LEASE_MINUTES = 30
