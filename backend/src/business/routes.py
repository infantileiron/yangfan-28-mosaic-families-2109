from fastapi import APIRouter, HTTPException

from src.config.settings import Session
from src.constants.workflow import Decision, Stage
from src.services import fixtures as fixture_service
from src.services import reviews, runs

from .fixture_board import fixture_board

router = APIRouter()


@router.get("/domain/mosaic-fixtures/{run_id}", summary="读取拼样夹具族、代表样、签发范围与实物领用状态")
def read_fixtures(run_id: str):
    with Session() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算完成后才能读取夹具族计划。")
        review = reviews.lookup(db, run_id)
        approved = review.samples if review and review.decision == Decision.APPROVE.value else []
        board = fixture_board(run.result["rows"], approved)
        claim = fixture_service.claim_summary(db, run_id)
        zones = run.result.get("zones") or []

    # 把实物编号回填到每个计划夹具条目，便于下游直接对照。
    claim_by_family = {}
    if claim:
        for item in claim.get("allocations", []):
            claim_by_family[(item.get("zone_id"), item.get("family"))] = item
    for fixture in board["fixtures"]:
        match = claim_by_family.get((fixture.get("zone_id"), fixture["family"]))
        if match is None:
            match = next((item for item in claim_by_family.values() if item.get("family") == fixture["family"]), None)
        if match:
            fixture["zone_id"] = match.get("zone_id") or fixture.get("zone_id")
            fixture["fixture_id"] = match.get("fixture_id")
            fixture["physical_fixture_code"] = match.get("fixture_code")
            fixture["fixture_code"] = match.get("fixture_code")
            fixture["physical_id"] = match.get("physical_id")
            fixture["claim_status"] = match.get("status")
            fixture["physical_ready"] = bool(match.get("fixture_code"))
        else:
            fixture.setdefault("zone_id", next(
                (z["zone_id"] for z in zones if fixture["family"] in z.get("family_ids", [])), "Z-01"))
            fixture["physical_ready"] = False

    return {
        "run_id": run.id,
        "zones": zones,
        "planning": run.result.get("planning"),
        "claim": claim,
        **board,
    }
