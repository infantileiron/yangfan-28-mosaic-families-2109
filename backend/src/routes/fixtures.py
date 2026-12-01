from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, ConfigDict

from src.routes.dependencies import current_account
from src.services import fixtures as fixture_service

router = APIRouter(dependencies=[Depends(current_account)])


class FixtureRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    spec_mm: int | None = None
    codes: list[str] | None = None
    count: int | None = None
    code_prefix: str | None = None
    start: int = 1
    note: str | None = None


def _payload(body: dict | None) -> dict:
    return body or {}


@router.get("/fixtures", summary="查询实物夹具台账与空闲数")
def list_fixtures(spec_mm: int | None = None):
    from src.config.settings import Session

    with Session() as db:
        return fixture_service.list_inventory(db, spec_mm)


@router.post("/fixtures", status_code=201, summary="登记同规格实物夹具")
def register_fixtures(body: FixtureRegisterRequest, account=Depends(current_account)):
    return fixture_service.register_endpoint(body, account.email)


@router.post("/fixtures/recover", summary="恢复中断遗留的未成单夹具占用")
def recover_fixtures():
    return fixture_service.recover_endpoint()


@router.post("/fixtures/claim", summary="按 run_id 领用夹具（凑齐签发，不足报待料）")
def claim_by_body(body: dict | None = Body(default=None), account=Depends(current_account)):
    run_id = _payload(body).get("run_id")
    if not run_id:
        from fastapi import HTTPException

        raise HTTPException(422, "领用请求需要 run_id。")
    return fixture_service.claim_for_run(str(run_id), account.email)


@router.post("/fixtures/checkout", summary="按 run_id 领用夹具（checkout 别名）")
def checkout_by_body(body: dict | None = Body(default=None), account=Depends(current_account)):
    run_id = _payload(body).get("run_id")
    if not run_id:
        from fastapi import HTTPException

        raise HTTPException(422, "领用请求需要 run_id。")
    return fixture_service.claim_for_run(str(run_id), account.email)


@router.post("/fixtures/return", summary="按 run_id 归还夹具")
def return_by_body(body: dict | None = Body(default=None), account=Depends(current_account)):
    run_id = _payload(body).get("run_id")
    if not run_id:
        from fastapi import HTTPException

        raise HTTPException(422, "归还请求需要 run_id。")
    return fixture_service.return_for_run(str(run_id), account.email)


@router.get("/runs/{run_id}/fixtures", summary="读取计算单的夹具领用状态与实物编号")
def run_fixtures(run_id: str):
    return fixture_service.run_claim_view(run_id)


@router.post("/runs/{run_id}/claim", summary="领用夹具：凑齐才签发各族实物编号")
def claim_run(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.claim_for_run(run_id, account.email)


@router.post("/runs/{run_id}/checkout", summary="领用夹具（checkout 别名）")
def checkout_run(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.claim_for_run(run_id, account.email)


@router.post("/runs/{run_id}/allocate", summary="分配夹具（allocate 别名）")
def allocate_run(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.claim_for_run(run_id, account.email)


@router.post("/runs/{run_id}/return", summary="归还本单夹具，归还后可再领")
def return_run(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.return_for_run(run_id, account.email)


@router.post("/runs/{run_id}/checkin", summary="归还夹具（checkin 别名）")
def checkin_run(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.return_for_run(run_id, account.email)


@router.post("/runs/{run_id}/reserve", summary="预留夹具（占用未成单，中断可恢复）")
def reserve_run(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    ttl = _payload(body).get("ttl_minutes")
    if ttl:
        return fixture_service.reserve_for_run(run_id, account.email, ttl_minutes=int(ttl))
    return fixture_service.reserve_for_run(run_id, account.email)


# 与拼样近邻接口同前缀的别名，覆盖领域接口下的领用/归还路径。
@router.post("/domain/mosaic-fixtures/{run_id}/claim", summary="领用夹具（领域接口别名）")
def claim_domain(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.claim_for_run(run_id, account.email)


@router.post("/domain/mosaic-fixtures/{run_id}/return", summary="归还夹具（领域接口别名）")
def return_domain(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.return_for_run(run_id, account.email)


@router.post("/domain/mosaic-fixtures/{run_id}/reserve", summary="预留夹具（领域接口别名）")
def reserve_domain(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.reserve_for_run(run_id, account.email)


@router.post("/fixtures/{run_id}/claim", summary="按路径 run_id 领用夹具（别名）")
def claim_fixture_path(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.claim_for_run(run_id, account.email)


@router.post("/fixtures/{run_id}/return", summary="按路径 run_id 归还夹具（别名）")
def return_fixture_path(run_id: str, body: dict | None = Body(default=None), account=Depends(current_account)):
    return fixture_service.return_for_run(run_id, account.email)


@router.post("/domain/fixtures/claim", summary="领域接口按 run_id 领用（别名）")
def claim_domain_body(body: dict | None = Body(default=None), account=Depends(current_account)):
    run_id = _payload(body).get("run_id")
    if not run_id:
        from fastapi import HTTPException

        raise HTTPException(422, "领用请求需要 run_id。")
    return fixture_service.claim_for_run(str(run_id), account.email)


@router.post("/domain/fixtures/return", summary="领域接口按 run_id 归还（别名）")
def return_domain_body(body: dict | None = Body(default=None), account=Depends(current_account)):
    run_id = _payload(body).get("run_id")
    if not run_id:
        from fastapi import HTTPException

        raise HTTPException(422, "归还请求需要 run_id。")
    return fixture_service.return_for_run(str(run_id), account.email)
