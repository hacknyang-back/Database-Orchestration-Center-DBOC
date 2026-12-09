"""Controller-wide settings. Values can be overridden with DBOC_* environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    master_key_path: Path
    listen_host: str
    listen_port: int
    controller_ip: str  # address DB nodes see the Controller as (used for account host restrictions)
    ssh_max_concurrency: int = 8
    ssh_connect_timeout: float = 10.0
    collect_sql_interval: float = 10.0
    collect_os_interval: float = 30.0
    metrics_retention_hours: int = 24
    session_hours: int = 12

    @property
    def db_path(self) -> Path:
        return self.data_dir / "dboc.sqlite3"

    @property
    def tls_dir(self) -> Path:
        return self.data_dir / "tls"


def load_settings() -> Settings:
    data_dir = Path(os.environ.get("DBOC_DATA_DIR", PROJECT_ROOT / "var"))
    key_path = Path(os.environ.get("DBOC_MASTER_KEY", Path.home() / ".config" / "dboc" / "master.key"))
    return Settings(
        data_dir=data_dir,
        master_key_path=key_path,
        listen_host=os.environ.get("DBOC_LISTEN", "127.0.0.1"),
        listen_port=int(os.environ.get("DBOC_PORT", "8004")),
        controller_ip=os.environ.get("DBOC_CONTROLLER_IP", "127.0.0.1"),
    )


settings = load_settings()
