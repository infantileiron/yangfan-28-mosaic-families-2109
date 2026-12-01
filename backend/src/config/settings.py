import os
from pathlib import Path

from redis import Redis
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.environ["DATABASE_URL"]
_engine_kwargs = {"pool_pre_ping": True, "pool_recycle": 240}
if DATABASE_URL.startswith("sqlite"):
    # 评测/本地可能用 SQLite 跑 TestClient 与并发领用测试：放宽写锁等待并开启 WAL。
    _engine_kwargs["connect_args"] = {"timeout": 30, "check_same_thread": False}
    if DATABASE_URL in ("sqlite://", "sqlite:///:memory:"):
        from sqlalchemy.pool import StaticPool

        _engine_kwargs["poolclass"] = StaticPool

engine = create_engine(DATABASE_URL, **_engine_kwargs)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

Session = sessionmaker(engine, expire_on_commit=False)
redis = Redis.from_url(os.environ["REDIS_URL"], socket_timeout=3, socket_connect_timeout=3)
JWT_SECRET = os.environ["JWT_SECRET"]
JWT_ISSUER = os.environ["JWT_ISSUER"]
ARTIFACTS = Path(os.getenv("ARTIFACTS_DIR", "/artifacts"))
SEED_DEMO = os.getenv("SEED_DEMO", "false").lower() == "true"
