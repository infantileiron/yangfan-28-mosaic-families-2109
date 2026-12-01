from .families import describe_zone_families
from .graph import build_affinity
from .swatches import prepare_swatches
from .zones import plan_zones


def analyze(rows, parameter, idle_fixtures=None):
    """
    计算一批样片的分区谱分族。

    idle_fixtures 为同规格当前空闲实物夹具数；None 表示夹具台账未接管该规格，
    此时族数只受申请数与每族至少两块的可行性约束（保持旧口径）。
    """
    swatches, features, requested = prepare_swatches(rows, parameter)
    graph, weights, bandwidth = build_affinity(features)
    plan = plan_zones(swatches, features, graph, weights, requested, idle_fixtures)
    output, zone_views = describe_zone_families(swatches, weights, plan)
    planning = plan["planning"]
    needs_check = sum(row["decision"] == "返台对照" for row in output)
    zone_count = planning["zone_count"]
    family_count = planning["family_count"]

    if zone_count == 1:
        summary = f"{len(output)} 块拼样归入 {family_count} 个夹具族，{needs_check} 块安排返台对照。"
    else:
        allocation_text = "、".join(
            f"{zone_id} 分 {count} 族" for zone_id, count in planning["allocation"].items()
        )
        summary = (
            f"{len(output)} 块拼样归入 {zone_count} 个互不连通拼样区共 {family_count} 个夹具族"
            f"（{allocation_text}；各区至少一族、每族至少两块、样片不跨区），"
            f"{needs_check} 块安排返台对照。"
        )

    metrics = [
        {"label": "拼样节点", "value": len(output)},
        {"label": "无向相似边", "value": graph.nnz // 2},
        {"label": "核带宽", "value": round(bandwidth, 6)},
        {"label": "拼样区数", "value": zone_count},
        {"label": "申请族数", "value": requested},
        {"label": "同规格空闲夹具数", "value": planning["idle_fixtures"]},
        {"label": "计划族数", "value": family_count},
        {"label": "谱分族归一化割", "value": planning["normalized_cut_sum"]},
        {"label": "质心分组归一化割", "value": planning["baseline_normalized_cut_sum"]},
        {"label": "返台对照数", "value": needs_check},
    ]
    notes = [
        "源托盘和拼样号只用于交接和稳定编号，聚类只使用实测响应。",
        "归一化割衡量同一近邻图被跨族边切断的相对权重，数值较小表明局部相似关系保留较多。",
        "代表样以族内加权相似度与族内边占比的乘积排名。族内边占比低于 0.96 的样片返台对照。",
    ]
    if zone_count > 1:
        notes.append(
            "近邻图连通分量即互不连通的拼样区，各区独立谱分族且样片不跨区混分；"
            "总族数取申请数与同规格空闲夹具数允许的最大值，总族数相同时选择各区归一化割之和最小的分配。"
        )
    return {
        "summary": summary,
        "rows": output,
        "metrics": metrics,
        "notes": notes,
        "zones": zone_views,
        "planning": planning,
    }
