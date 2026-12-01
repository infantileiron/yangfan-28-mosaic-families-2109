import numpy as np

MAX_SWATCHES = 600
NEIGHBORS = 5
MIN_ROWS = 2


def prepare_swatches(rows, desired_families):
    if int(desired_families) != desired_families:
        raise ValueError("目标夹具族数必须是整数。")
    families = int(desired_families)
    if families < 1:
        raise ValueError("目标夹具族数至少为 1。")
    if len(rows) < MIN_ROWS:
        raise ValueError("拼样布点不足：至少需要两块样片才能分族。")
    if len(rows) > MAX_SWATCHES:
        raise ValueError("一次最多处理 600 块拼样。请按试铺区拆分。")
    sizes = {row["side_mm"] for row in rows}
    if any(int(side) != side for side in sizes):
        raise ValueError("样片边长须按整数毫米登记。")
    if len(sizes) != 1:
        raise ValueError("同次分族要求样片边长一致。请按夹具规格分别计算。")

    ordered = sorted(rows, key=lambda row: row["sample_id"])
    features = np.asarray([
        [
            row["rotation_match"] - row["mirror_match"],
            row["vertical_continuity"] - row["horizontal_continuity"],
            0.25 * row["interior_density"],
        ]
        for row in ordered
    ])
    # 每个拼样区至少一族、每族至少两块；具体族数分配由 zones.plan_zones 在
    # 连通分量（拼样区）与申请数/空闲夹具数约束下枚举决定。
    return ordered, features, families
