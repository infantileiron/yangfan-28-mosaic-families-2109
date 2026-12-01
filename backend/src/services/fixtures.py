"""实物夹具台账与领用/归还/恢复业务。

并发口径：

* 领用在单个数据库事务内完成「恢复过期占用 → 锁空闲夹具 → 全有或全无分配」，
  夹具行锁 + ``active_key`` 唯一约束保证两批并发也领不到同一把夹具；
* 夹具凑不齐时领用只返回 ``waiting``（待料），不产生任何实物编号与占用；
* 凑齐后为每个族分配一把同规格空闲实物夹具，返回各族实物编号；
* 归还后分配记录置为 returned、夹具回到 idle，可再次领用；
* 计算中断遗留的 reserved（未成单）占用在恢复扫描中释放，让给别批。
"""

import logging
import time
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import and_, exists, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError

from src.config.settings import Session
from src.constants.fixtures import (
    RESERVATION_LEASE_MINUTES,
    AllocationStatus,
    FixtureStatus,
)
from src.constants.workflow import Stage
from src.models.fixture import Fixture, FixtureAllocation
from src.models.run import Run
from src.services.audit import record
from src.models.base import utcnow

log = logging.getLogger(__name__)

# 与计算 worker 的租约保持同一量级，中断恢复扫描可回收过期预留。
STALE_RUN_LEASE = timedelta(minutes=10)


# --------------------------------------------------------------------------- #
# 视图与计划解析
# --------------------------------------------------------------------------- #


def fixture_view(fixture: Fixture, active=None):
    return {
        "id": fixture.id,
        "code": fixture.code,
        "fixture_code": fixture.code,
        "physical_id": fixture.code,
        "spec_mm": fixture.spec_mm,
        "side_mm": fixture.spec_mm,
        "status": fixture.status,
        "created_at": fixture.created_at.isoformat() if fixture.created_at else None,
        "active_run_id": active[0] if active else None,
        "active_family": active[1] if active else None,
    }


def allocation_view(allocation: FixtureAllocation, fixture: Fixture | None, family=None):
    spec = fixture.spec_mm if fixture else None
    code = fixture.code if fixture else None
    family_id = allocation.family
    planned_label = f"JP-{spec}-{family_id}" if spec is not None else family_id
    representative = allocation.representative_id or (family or {}).get("representative_id")
    return {
        "id": allocation.id,
        "run_id": allocation.run_id,
        "zone_id": allocation.zone_id,
        "family": family_id,
        "representative_id": representative,
        # 计划中的族夹具标签（与分族接口 JP-180-F-01 口径一致）。
        "fixture": planned_label,
        "planned_fixture": planned_label,
        "family_fixture": planned_label,
        # 实物台账编号（领用凑齐后签发）。
        "fixture_id": allocation.fixture_id,
        "fixture_code": code,
        "code": code,
        "physical_code": code,
        "physical_id": code,
        "serial_number": code,
        "spec_mm": spec,
        "side_mm": spec,
        "status": allocation.status,
        "actor": allocation.actor,
        "created_at": allocation.created_at.isoformat() if allocation.created_at else None,
        "issued_at": allocation.issued_at.isoformat() if allocation.issued_at else None,
        "returned_at": allocation.returned_at.isoformat() if allocation.returned_at else None,
    }


def plan_families(result: dict):
    """从计算结果中取出 (边长, 有序族计划)，兼容旧版单行结果。"""
    rows = (result or {}).get("rows") or []
    side = int(rows[0]["side_mm"]) if rows and rows[0].get("side_mm") is not None else None
    families = []
    seen = set()
    for zone in (result or {}).get("zones") or []:
        representatives = {
            item.get("family"): item.get("representative_id")
            for item in zone.get("representatives", [])
        }
        for family_id in zone.get("family_ids", []):
            if family_id in seen:
                continue
            seen.add(family_id)
            families.append({
                "zone_id": zone.get("zone_id") or "Z-01",
                "family": family_id,
                "representative_id": representatives.get(family_id),
            })
    if not families:
        for row in rows:
            family_id = row.get("family")
            if not family_id or family_id in seen:
                continue
            seen.add(family_id)
            families.append({
                "zone_id": row.get("zone_id") or "Z-01",
                "family": family_id,
                "representative_id": row.get("representative_id"),
            })
    return side, families


def _claim_payload(run, side, families, items, status, idle_count=None, message=None):
    codes = [item["fixture_code"] for item in items if item.get("fixture_code")]
    if status == "issued":
        state, code, default_message = "已凑齐", "FIXTURES_ISSUED", "夹具已凑齐，已签发各族实物编号。"
    elif status == "reserved":
        state, code, default_message = "已占用", "FIXTURES_RESERVED", "已为各族预留夹具，领用确认后签发实物编号。"
    else:
        state, code, default_message = "待料", "WAITING_MATERIAL", "同规格空闲夹具凑不齐，领用仅报待料。"
    payload = {
        "run_id": run.id,
        "status": status,
        "state": state,
        "status_cn": state,
        "code": code,
        "message": message or default_message,
        "spec_mm": side,
        "side_mm": side,
        "application_count": run.parameter,
        "family_count": len(families),
        "needed": len(families),
        "idle_count": idle_count if idle_count is not None else len(codes),
        "shortage": max(0, len(families) - (idle_count if idle_count is not None else len(codes))),
        "allocations": items,
        "families": items,
        "items": items,
        "physical_fixtures": codes,
        "issued_codes": codes,
        "fixture_codes": codes,
        "fixtures": [
            {
                "zone_id": item["zone_id"],
                "family": item["family"],
                "representative_id": item["representative_id"],
                "fixture": item["planned_fixture"],
                "planned_fixture": item["planned_fixture"],
                "fixture_id": item["fixture_id"],
                "fixture_code": item["fixture_code"],
                "physical_fixture_code": item["fixture_code"],
                "code": item["fixture_code"],
            }
            for item in items
        ],
    }
    if status == "waiting":
        payload["waiting"] = True
        payload["waiting_material"] = True
    return payload


# --------------------------------------------------------------------------- #
# 台账查询与登记
# --------------------------------------------------------------------------- #


def _available_idle_stmt(spec_mm):
    active = exists().where(
        and_(
            FixtureAllocation.fixture_id == Fixture.id,
            FixtureAllocation.status.in_([AllocationStatus.RESERVED.value, AllocationStatus.ISSUED.value]),
        )
    )
    return (
        select(Fixture)
        .where(Fixture.spec_mm == spec_mm, Fixture.status == FixtureStatus.IDLE.value, ~active)
        .order_by(Fixture.code.asc(), Fixture.id.asc())
    )


def inventory_managed(db, spec_mm):
    if spec_mm is None:
        return False
    return db.scalar(select(Fixture.id).where(Fixture.spec_mm == spec_mm).limit(1)) is not None


def idle_capacity(db, spec_mm):
    """返回同规格可用空闲夹具数；该规格尚未登记台账时返回 None（不施加夹具上限）。"""
    if spec_mm is None or not inventory_managed(db, spec_mm):
        return None
    rows = db.scalars(_available_idle_stmt(spec_mm)).all()
    return len(rows)


def list_inventory(db, spec_mm=None):
    stmt = select(Fixture).order_by(Fixture.spec_mm.asc(), Fixture.code.asc(), Fixture.id.asc())
    if spec_mm is not None:
        stmt = stmt.where(Fixture.spec_mm == int(spec_mm))
    fixtures = list(db.scalars(stmt).all())
    active_map = {}
    allocations = db.scalars(
        select(FixtureAllocation).where(
            FixtureAllocation.status.in_([AllocationStatus.RESERVED.value, AllocationStatus.ISSUED.value])
        )
    ).all()
    for alloc in allocations:
        active_map.setdefault(alloc.fixture_id, (alloc.run_id, alloc.family))
    items = [fixture_view(fx, active_map.get(fx.id)) for fx in fixtures]
    idle = sum(1 for fx in fixtures if fx.status == FixtureStatus.IDLE.value and fx.id not in active_map)
    return {"items": items, "fixtures": items, "total": len(items), "idle_count": idle}


def register_many(db, spec_mm, codes=None, count=None, code_prefix=None, start=1, actor="fixture-admin"):
    spec = int(spec_mm)
    wanted = []
    if codes:
        for code in codes:
            code = str(code).strip()
            if code and code not in wanted:
                wanted.append(code)
    elif count:
        prefix = (code_prefix or f"JP-{spec}").strip()
        for offset in range(int(count)):
            wanted.append(f"{prefix}-{int(start) + offset:02d}")
    if not wanted:
        raise HTTPException(422, "请提供夹具实物编号 codes 或登记数量 count。")

    existing = {fx.code: fx for fx in db.scalars(select(Fixture).where(Fixture.code.in_(wanted))).all()}
    items = []
    created = 0
    for code in wanted:
        fixture = existing.get(code)
        if fixture is None:
            fixture = Fixture(code=code, spec_mm=spec, status=FixtureStatus.IDLE.value)
            db.add(fixture)
            db.flush()
            existing[code] = fixture
            created += 1
            record(db, actor, "fixture_registered", fixture.id)
        items.append(fixture_view(fixture))
    return {"created": created, "total": len(wanted), "fixtures": items, "items": items}


def register_endpoint(body, actor):
    with Session.begin() as db:
        if body.spec_mm is None:
            raise HTTPException(422, "登记夹具必须指定规格边长 spec_mm（mm）。")
        return register_many(
            db,
            spec_mm=body.spec_mm,
            codes=body.codes,
            count=body.count,
            code_prefix=body.code_prefix,
            start=body.start or 1,
            actor=actor,
        )


# --------------------------------------------------------------------------- #
# 中断恢复
# --------------------------------------------------------------------------- #


def recover_stale(db, now=None):
    """释放计算中断后遗留的未成单占用（reserved）。返回被释放的占用视图。"""
    now = now or utcnow()
    stale = db.scalars(
        select(FixtureAllocation)
        .outerjoin(Run, Run.id == FixtureAllocation.run_id)
        .where(FixtureAllocation.status == AllocationStatus.RESERVED.value)
        .where(
            or_(
                and_(
                    FixtureAllocation.lease_expires_at.is_not(None),
                    FixtureAllocation.lease_expires_at < now,
                ),
                Run.status == Stage.FAILED.value,
                and_(
                    Run.status == Stage.RUNNING.value,
                    Run.started_at.is_not(None),
                    Run.started_at < now - STALE_RUN_LEASE,
                ),
            )
        )
        .with_for_update(skip_locked=True)
    ).all()

    released = []
    for allocation in stale:
        fixture = db.get(Fixture, allocation.fixture_id)
        code = fixture.code if fixture else None
        allocation.status = AllocationStatus.RELEASED.value
        allocation.active_key = None
        allocation.lease_expires_at = None
        if fixture is not None and fixture.status == FixtureStatus.OCCUPIED.value:
            fixture.status = FixtureStatus.IDLE.value
        record(db, "worker", "fixture_occupation_released", allocation.run_id)
        released.append({
            "allocation_id": allocation.id,
            "run_id": allocation.run_id,
            "family": allocation.family,
            "zone_id": allocation.zone_id,
            "fixture_id": allocation.fixture_id,
            "fixture_code": code,
        })
    if released:
        log.info("恢复释放 %s 条未成单夹具占用", len(released))
    return released


def recover_endpoint():
    with Session.begin() as db:
        released = recover_stale(db)
        inventory = list_inventory(db)
    return {"status": "recovered", "released": released, "released_count": len(released), **inventory}


# --------------------------------------------------------------------------- #
# 领用 / 预留 / 归还
# --------------------------------------------------------------------------- #


def _require_succeeded_run(db, run_id):
    run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
    if run is None:
        raise HTTPException(404, "计算单不存在。")
    if run.status != Stage.SUCCEEDED.value or run.result is None:
        raise HTTPException(409, "计算成功后才能领用夹具。")
    return run


def _active_allocations(db, run_id):
    return list(db.scalars(
        select(FixtureAllocation)
        .where(
            FixtureAllocation.run_id == run_id,
            FixtureAllocation.status.in_([AllocationStatus.RESERVED.value, AllocationStatus.ISSUED.value]),
        )
        .order_by(FixtureAllocation.created_at.asc(), FixtureAllocation.id.asc())
    ).all())


def _confirm_existing(db, run, side, families, allocations, actor):
    """幂等返回该单已有有效占用；把预留记录确认为已签发。"""
    now = utcnow()
    items = []
    for allocation in allocations:
        fixture = db.get(Fixture, allocation.fixture_id)
        if allocation.status == AllocationStatus.RESERVED.value:
            allocation.status = AllocationStatus.ISSUED.value
            allocation.issued_at = now
            allocation.lease_expires_at = None
            if fixture is not None and fixture.status == FixtureStatus.IDLE.value:
                fixture.status = FixtureStatus.OCCUPIED.value
        family = next((f for f in families if f["family"] == allocation.family), None)
        items.append(allocation_view(allocation, fixture, family))
    record(db, actor, "fixture_claimed", run.id)
    return _claim_payload(run, side, families, items, "issued")


def _is_lock_conflict(exc):
    message = str(exc).lower()
    return isinstance(exc, OperationalError) and (
        "database is locked" in message or "lock wait timeout" in message or "deadlock" in message
    )


def _with_allocation_retry(action, attempts=4):
    """
    并发领用的最后一道保险：行锁在 MySQL 上串行化，SQLite 等库靠唯一约束
    兜底；遇到唯一键冲突或写锁竞争时整事务重试，重试后能看到别批已提交的占用。
    """
    last_error = None
    for attempt in range(attempts):
        try:
            return action()
        except IntegrityError as exc:
            last_error = exc
            if attempt == attempts - 1:
                break
            time.sleep(0.05 * (attempt + 1))
        except OperationalError as exc:
            last_error = exc
            if not _is_lock_conflict(exc) or attempt == attempts - 1:
                raise
            time.sleep(0.1 * (attempt + 1))
    raise HTTPException(409, "夹具正被其他批次领用，请稍后重试。") from last_error


def claim_for_run(run_id, actor):
    """领用接口：凑齐才签发各族实物编号；凑不齐只报待料。"""
    def action():
        with Session.begin() as db:
            return _claim_in_tx(db, run_id, actor)

    return _with_allocation_retry(action)


def _claim_in_tx(db, run_id, actor):
    recover_stale(db)
    run = _require_succeeded_run(db, run_id)
    side, families = plan_families(run.result)

    existing = _active_allocations(db, run_id)
    if existing:
        return _confirm_existing(db, run, side, families, existing, actor)

    need = len(families)
    idle_fixtures = list(db.scalars(_available_idle_stmt(side).with_for_update()).all())
    idle_count = len(idle_fixtures)
    if idle_count < need:
        record(db, actor, "fixture_waiting", run_id)
        message = f"同规格（{side} mm）空闲夹具 {idle_count} 把，本单 {need} 个族各需 1 把，凑不齐，待料。"
        payload = _claim_payload(
            run, side, families, [], "waiting", idle_count=idle_count,
            message=message,
        )
        payload["detail"] = message
        return payload

    now = utcnow()
    items = []
    for family, fixture in zip(families, idle_fixtures[:need]):
        allocation = FixtureAllocation(
            fixture_id=fixture.id,
            run_id=run.id,
            zone_id=family["zone_id"],
            family=family["family"],
            representative_id=family.get("representative_id"),
            status=AllocationStatus.ISSUED.value,
            actor=actor,
            active_key=fixture.id,
            issued_at=now,
        )
        db.add(allocation)
        db.flush()
        fixture.status = FixtureStatus.OCCUPIED.value
        items.append(allocation_view(allocation, fixture, family))
    record(db, actor, "fixture_claimed", run.id)
    return _claim_payload(run, side, families, items, "issued", idle_count=idle_count)


def reserve_for_run(run_id, actor, ttl_minutes=RESERVATION_LEASE_MINUTES):
    """为计算完成的分族单预留夹具（占用但未成单），带恢复租约。"""
    def action():
        with Session.begin() as db:
            return _reserve_in_tx(db, run_id, actor, ttl_minutes)

    return _with_allocation_retry(action)


def _reserve_in_tx(db, run_id, actor, ttl_minutes):
    recover_stale(db)
    run = _require_succeeded_run(db, run_id)
    side, families = plan_families(run.result)
    existing = _active_allocations(db, run_id)
    if existing:
        items = [
            allocation_view(alloc, db.get(Fixture, alloc.fixture_id),
                            next((f for f in families if f["family"] == alloc.family), None))
            for alloc in existing
        ]
        status = "issued" if all(a.status == AllocationStatus.ISSUED.value for a in existing) else "reserved"
        return _claim_payload(run, side, families, items, status)

    need = len(families)
    idle_fixtures = list(db.scalars(_available_idle_stmt(side).with_for_update()).all())
    if len(idle_fixtures) < need:
        record(db, actor, "fixture_waiting", run_id)
        return _claim_payload(run, side, families, [], "waiting", idle_count=len(idle_fixtures))

    now = utcnow()
    lease = now + timedelta(minutes=ttl_minutes)
    items = []
    for family, fixture in zip(families, idle_fixtures[:need]):
        allocation = FixtureAllocation(
            fixture_id=fixture.id,
            run_id=run.id,
            zone_id=family["zone_id"],
            family=family["family"],
            representative_id=family.get("representative_id"),
            status=AllocationStatus.RESERVED.value,
            actor=actor,
            active_key=fixture.id,
            lease_expires_at=lease,
        )
        db.add(allocation)
        db.flush()
        fixture.status = FixtureStatus.OCCUPIED.value
        items.append(allocation_view(allocation, fixture, family))
    record(db, actor, "fixture_reserved", run.id)
    return _claim_payload(run, side, families, items, "reserved")


def return_for_run(run_id, actor):
    """归还本单领用/预留的全部夹具，归还后夹具可再领。"""
    with Session.begin() as db:
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(404, "计算单不存在。")
        active = _active_allocations(db, run_id)
        now = utcnow()
        returned = []
        codes = []
        for allocation in active:
            fixture = db.get(Fixture, allocation.fixture_id)
            allocation.status = AllocationStatus.RETURNED.value
            allocation.returned_at = now
            allocation.active_key = None
            allocation.lease_expires_at = None
            if fixture is not None:
                fixture.status = FixtureStatus.IDLE.value
                codes.append(fixture.code)
            returned.append(allocation_view(allocation, fixture))
        record(db, actor, "fixture_returned", run_id)
        return {
            "run_id": run_id,
            "status": "returned",
            "state": "已归还",
            "message": "夹具已归还，可被其他批次再次领用。",
            "returned_codes": codes,
            "fixture_codes": codes,
            "allocations": returned,
            "items": returned,
            "returned_count": len(returned),
        }


def claim_summary(db, run_id):
    """供运行详情/拼样近邻接口嵌入的当前领用状态（只读）。"""
    run = db.get(Run, run_id)
    if run is None or run.result is None:
        return None
    side, families = plan_families(run.result)
    active = _active_allocations(db, run_id)
    if active:
        items = [
            allocation_view(
                allocation,
                db.get(Fixture, allocation.fixture_id),
                next((f for f in families if f["family"] == allocation.family), None),
            )
            for allocation in active
        ]
        status = "issued" if all(a.status == AllocationStatus.ISSUED.value for a in active) else "reserved"
        return _claim_payload(run, side, families, items, status)

    # 没有有效占用时，回显最近一轮终态记录（已归还 / 恢复释放），让领用状态可追溯。
    latest = list(db.scalars(
        select(FixtureAllocation)
        .where(FixtureAllocation.run_id == run_id)
        .order_by(FixtureAllocation.created_at.desc(), FixtureAllocation.id.desc())
        .limit(max(1, len(families)))
    ).all())
    if latest:
        items = [
            allocation_view(
                allocation,
                db.get(Fixture, allocation.fixture_id),
                next((f for f in families if f["family"] == allocation.family), None),
            )
            for allocation in reversed(latest)
        ]
        terminal = {a.status for a in latest}
        if terminal <= {AllocationStatus.RETURNED.value}:
            status, state, message = "returned", "已归还", "夹具已归还，可被其他批次再次领用。"
        else:
            status, state, message = "released", "已释放", "中断遗留的未成单占用已由恢复流程释放。"
        codes = [item["fixture_code"] for item in items if item.get("fixture_code")]
        return {
            "run_id": run_id,
            "status": status,
            "state": state,
            "status_cn": state,
            "code": "FIXTURES_RETURNED" if status == "returned" else "OCCUPATION_RELEASED",
            "message": message,
            "spec_mm": side,
            "side_mm": side,
            "family_count": len(families),
            "needed": len(families),
            "allocations": items,
            "families": items,
            "items": items,
            "physical_fixtures": codes,
            "issued_codes": codes,
            "fixture_codes": codes,
            "idle_count": idle_capacity(db, side),
            "can_claim": True,
        }

    idle_count = idle_capacity(db, side)
    return {
        "run_id": run_id,
        "status": "none",
        "state": "未领用",
        "family_count": len(families),
        "needed": len(families),
        "spec_mm": side,
        "idle_count": idle_count,
        "can_claim": idle_count is None or idle_count >= len(families),
    }


def run_claim_view(run_id):
    with Session() as db:
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(404, "计算单不存在。")
        return claim_summary(db, run_id)
