import numpy as np
from sklearn.cluster import KMeans, SpectralClustering

RANDOM_STATE = 282026
BOUNDARY_SUPPORT = 0.96


def classify(graph, features, family_count):
    labels = SpectralClustering(
        n_clusters=family_count,
        affinity="precomputed",
        assign_labels="cluster_qr",
        random_state=RANDOM_STATE,
    ).fit_predict(graph)
    if len(np.unique(labels)) != family_count:
        raise ValueError("谱分族未分出请求的族数。请减少目标夹具族数或补录样片。")
    baseline = KMeans(n_clusters=family_count, random_state=RANDOM_STATE, n_init=10).fit_predict(features)
    return labels, baseline


def _family_rows(swatches, weights, member_indices, family):
    """Build result rows for one family; representative/share logic is unchanged."""
    same_family = weights[np.ix_(member_indices, member_indices)].sum(axis=1)
    total = weights[member_indices].sum(axis=1)
    share = same_family / total
    # Use large same-family edge weight as evidence the representative contacts many similar samples.
    representative_offset = int(np.argmax(same_family * share))
    representative_index = int(member_indices[representative_offset])
    representative_id = swatches[representative_index]["sample_id"]
    rows = []
    for offset, source_index in enumerate(member_indices):
        swatch = swatches[source_index]
        sample_id = swatch["sample_id"]
        if share[offset] < BOUNDARY_SUPPORT:
            action = "返台对照"
        elif sample_id == representative_id:
            action = "夹具代表样"
        else:
            action = "归族试拼"
        rows.append({
            "sample_id": sample_id,
            "source_tray": swatch["source_tray"],
            "side_mm": int(swatch["side_mm"]),
            "family": family,
            "representative_id": representative_id,
            "same_family_share": round(float(share[offset]), 5),
            "affinity_degree": int(np.count_nonzero(weights[source_index])),
            "is_representative": sample_id == representative_id,
            "decision": action,
        })
    return rows, representative_id


def describe_families(swatches, weights, labels):
    # Re-number scikit-learn labels by the earliest sample code of each family.
    groups = sorted(np.unique(labels), key=lambda group: np.flatnonzero(labels == group)[0])
    output = []
    for index, group in enumerate(groups, 1):
        member_indices = np.flatnonzero(labels == group)
        if len(member_indices) < 2:
            raise ValueError("至少一个谱族只有一块样片，无法计划共享夹具。")
        family = f"F-{index:02}"
        rows, _representative = _family_rows(swatches, weights, member_indices, family)
        output.extend(rows)
    return output


def describe_zone_families(swatches, weights, zone_plan):
    """
    将分区优化结果展开为导出行。

    族号按拼样区顺序、区内按最早样片编号全局连续编号（F-01、F-02…），
    保证跨区不重号、样片不跨区混分；每行附带 zone_id。
    """
    output = []
    zone_views = []
    family_counter = 0
    for zone in zone_plan["zones"]:
        zone_id = zone["zone_id"]
        local_labels = zone["plan"]["labels"]
        local_groups = sorted(
            np.unique(local_labels),
            key=lambda group: int(zone["indices"][np.flatnonzero(local_labels == group)[0]]),
        )
        family_ids = []
        zone_representatives = []
        for group in local_groups:
            local_members = np.flatnonzero(local_labels == group)
            member_indices = zone["indices"][local_members]
            if len(member_indices) < 2:
                raise ValueError(f"{zone_id} 中至少一个谱族只有一块样片，无法计划共享夹具。")
            family_counter += 1
            family = f"F-{family_counter:02}"
            family_ids.append(family)
            rows, representative_id = _family_rows(swatches, weights, member_indices, family)
            for row in rows:
                row["zone_id"] = zone_id
            output.extend(rows)
            zone_representatives.append({"family": family, "representative_id": representative_id})
        zone_views.append({
            "zone_id": zone_id,
            "index": zone["index"],
            "sample_count": zone["size"],
            "family_count": len(family_ids),
            "family_ids": family_ids,
            "representatives": zone_representatives,
            "normalized_cut": round(zone["plan"]["normalized_cut"], 6),
            "baseline_normalized_cut": round(zone["plan"]["baseline_normalized_cut"], 6),
            "sample_ids": [swatches[int(i)]["sample_id"] for i in zone["indices"]],
        })
    return output, zone_views
