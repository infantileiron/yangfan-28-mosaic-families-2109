"""
登记一批演示用实物夹具（幂等：已存在的编号不会重复创建）。

用法（在 backend/ 下）：
    DATABASE_URL=... python -m scripts.seed_fixtures [spec_mm] [count]

默认登记 180 mm 规格 6 把：JP-180-01 .. JP-180-06。
容器内：
    docker compose exec -T backend python -m scripts.seed_fixtures 180 6
"""
import json
import os
import sys

from sqlalchemy import select

from migrations.bootstrap import migrate
from src.config.settings import Session, engine
from src.models.fixture import Fixture
from src.services.fixtures import register_many


def seed_fixtures(spec_mm: int = 180, count: int = 6, prefix: str | None = None):
    migrate(engine)
    codes = [f"{prefix or f'JP-{spec_mm}'}-{i:02d}" for i in range(1, count + 1)]
    with Session.begin() as db:
        existing = set(db.scalars(select(Fixture.code).where(Fixture.code.in_(codes))).all())
        new_codes = [code for code in codes if code not in existing]
        created = 0
        if new_codes:
            result = register_many(db, spec_mm=spec_mm, codes=new_codes, actor="seed")
            created = result["created"]
        return {
            "spec_mm": spec_mm,
            "requested": len(codes),
            "created": created,
            "already_present": len(existing),
            "codes": codes,
        }


if __name__ == "__main__":
    spec = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.getenv("FIXTURE_SPEC_MM", "180"))
    total = int(sys.argv[2]) if len(sys.argv) > 2 else int(os.getenv("FIXTURE_COUNT", "6"))
    print(json.dumps(seed_fixtures(spec, total), ensure_ascii=False))
