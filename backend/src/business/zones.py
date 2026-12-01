"""互不连通拼样区的分区谱分族与族数分配优化。

规则（来自业务口径）：

* 近邻对称图的每个连通分量是一片互不连通的「拼样区」，样片不跨区混分；
* 每个拼样区至少一族，每族至少两块样片；
* 总族数在「申请数（运行参数 family_count）」与「同规格空闲夹具数」之内
  尽量取最大；
* 总族数相同时，枚举各区族数分配，选择各区谱分族归一化割之和最小的分法。
"""

import numpy as np
from sklearn.cluster import KMeans, SpectralClustering

from .families import RANDOM_STATE
from .graph import normalized_cut

MIN_FAMILY_SIZE = 2


def detect_zones(graph, weights):
    """按无向近邻图连通分量切分拼样区，按区内最前样片编号稳定排序。"""
    from scipy.sparse.csgraph import connected_components

    count, component = connected_components(graph, directed=False, return_labels=True)
    zones = []
    for label in range(count):
        indices = np.flatnonzero(component == label)
        zones.append({"component": int(label), "indices": indices, "size": int(len(indices))})
    zones.sort(key=lambda zone: int(zone["indices"][0]))
    for order, zone in enumerate(zones, start=1):
        zone["zone_id"] = f"Z-{order:02d}"
        zone["index"] = order
    return zones


def _spectral_labels(sub_graph, family_count):
    if family_count == 1:
        return np.zeros(sub_graph.shape[0], dtype=int)
    model = SpectralClustering(
        n_clusters=family_count,
        affinity="precomputed",
        assign_labels="cluster_qr",
        random_state=RANDOM_STATE,
    )
    return model.fit_predict(sub_graph)


def _kmeans_labels(features, family_count):
    if family_count == 1:
        return np.zeros(features.shape[0], dtype=int)
    return KMeans(n_clusters=family_count, random_state=RANDOM_STATE, n_init=10).fit_predict(features)


def allocation_vectors(zone_sizes, total):
    """生成把 total 个族分给各区的全部有序分配（每区 1..size//2 族）。"""
    caps = [size // MIN_FAMILY_SIZE for size in zone_sizes]
    zone_count = len(zone_sizes)

    def recurse(position, remaining, current):
        if position == zone_count - 1:
            k = remaining
            if 1 <= k <= caps[position]:
                yield tuple(current + [k])
            return
        # 给后续每个区至少留 1 族，且本区不超过容量与剩余总量。
        upper = min(caps[position], remaining - (zone_count - position - 1))
        for k in range(1, upper + 1):
            yield from recurse(position + 1, remaining - k, current + [k])

    yield from recurse(0, total, [])


def _evaluate_allocation(zones, features, weights, graph, allocation):
    """对一个族数分配跑各区谱分族，返回割指标与标签；不可行返回 None。"""
    zone_plans = []
    spectral_sum = 0.0
    baseline_sum = 0.0
    for zone, family_count in zip(zones, allocation):
        indices = zone["indices"]
        sub_graph = graph[indices][:, indices]
        sub_weights = weights[np.ix_(indices, indices)]
        try:
            labels = _spectral_labels(sub_graph, family_count)
            baseline = _kmeans_labels(features[indices], family_count)
        except Exception:
            return None
        if len(np.unique(labels)) != family_count or len(np.unique(baseline)) != family_count:
            return None
        # 每族至少两块；谱标签按 0..k-1 计数。
        sizes = np.bincount(labels, minlength=family_count)
        if int(sizes.min()) < MIN_FAMILY_SIZE:
            return None
        spectral_nc = normalized_cut(sub_weights, labels)
        baseline_nc = normalized_cut(sub_weights, baseline)
        spectral_sum += spectral_nc
        baseline_sum += baseline_nc
        zone_plans.append({
            "zone_id": zone["zone_id"],
            "family_count": int(family_count),
            "labels": labels,
            "baseline_labels": baseline,
            "normalized_cut": float(spectral_nc),
            "baseline_normalized_cut": float(baseline_nc),
        })
    return {
        "allocation": dict(zip((zone["zone_id"] for zone in zones), (int(k) for k in allocation))),
        "allocation_tuple": tuple(int(k) for k in allocation),
        "zone_plans": zone_plans,
        "normalized_cut_sum": float(spectral_sum),
        "baseline_normalized_cut_sum": float(baseline_sum),
    }


def plan_zones(swatches, features, graph, weights, requested_families, idle_fixtures=None):
    """
    选择最优分区族数分配并完成谱分族。

    返回 dict：zones（含选中的 zone_plans）、candidates（同总族数的全部可行
    分配及割和）、planning 元信息。swatches 仅用于稳定顺序与编号。
    """
    requested = int(requested_families)
    zones = detect_zones(graph, weights)
    zone_count = len(zones)
    capacity = sum(zone["size"] // MIN_FAMILY_SIZE for zone in zones)

    cap = min(requested, capacity)
    fixture_cap = None
    if idle_fixtures is not None:
        fixture_cap = max(0, int(idle_fixtures))
        cap = min(cap, fixture_cap)

    if cap < zone_count:
        reasons = [f"{zone_count} 个互不连通拼样区每个至少一族"]
        reasons.append(f"申请数 {requested}")
        if idle_fixtures is not None:
            reasons.append(f"同规格空闲夹具 {fixture_cap} 把")
        raise ValueError(
            "夹具或申请数不足以同时覆盖各拼样区："
            + "，".join(reasons)
            + f"；至少需要 {zone_count} 个族（每族至少 {MIN_FAMILY_SIZE} 块）。"
        )

    # 先在最大可达总族数上枚举；若个别分配因聚类Singleton不可行，
    # 逐级下调总族数，保证「尽量多分族」在可行口径下成立。
    chosen = None
    chosen_total = None
    evaluated_at_level = []
    for total in range(cap, zone_count - 1, -1):
        candidates = []
        for allocation in allocation_vectors([zone["size"] for zone in zones], total):
            evaluated = _evaluate_allocation(zones, features, weights, graph, allocation)
            if evaluated is not None:
                candidates.append(evaluated)
        if candidates:
            # 总族数相同时，归一化割之和最小；并列时取字典序最小的分配（确定性）。
            candidates.sort(key=lambda item: (item["normalized_cut_sum"], item["allocation_tuple"]))
            chosen = candidates[0]
            chosen_total = total
            evaluated_at_level = candidates
            break

    if chosen is None:
        raise ValueError(
            "无法按每族至少两块完成分区谱分族。请补录过渡拼样、调整申请族数或增加样片。"
        )

    for zone, zone_plan in zip(zones, chosen["zone_plans"]):
        zone["plan"] = zone_plan

    candidates_trace = [
        {
            "allocation": candidate["allocation"],
            "family_count": chosen_total,
            "normalized_cut": round(candidate["normalized_cut_sum"], 6),
            "baseline_normalized_cut": round(candidate["baseline_normalized_cut_sum"], 6),
            "selected": candidate is chosen,
        }
        for candidate in evaluated_at_level
    ]

    planning = {
        "application_count": requested,
        "idle_fixtures": fixture_cap,
        "fixture_capacity_applied": idle_fixtures is not None,
        "zone_count": zone_count,
        "family_count": int(chosen_total),
        "allocation": chosen["allocation"],
        "normalized_cut_sum": round(chosen["normalized_cut_sum"], 6),
        "baseline_normalized_cut_sum": round(chosen["baseline_normalized_cut_sum"], 6),
        "candidates": candidates_trace,
    }
    return {"zones": zones, "chosen": chosen, "planning": planning}


# 语义别名：按拼样区优化族数分配与谱分族。
plan_partition = plan_zones
optimize_zone_allocation = plan_zones
