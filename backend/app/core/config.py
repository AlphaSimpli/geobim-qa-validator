"""Application configuration loaded from environment variables (12-factor)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Runtime settings.

    Switching object storage between SeaweedFS (dev), AWS S3 and Cloudflare R2
    only requires changing the ``S3_*`` / ``STORAGE_BACKEND`` environment
    variables – no code changes.
    """

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ------------------------------------------------------
    app_name: str = "GeoBIM QA Validator"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "production"] = "development"
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"
    default_author: str = "qa@geobim-validator.dev"

    # --- CORS -------------------------------------------------------------
    cors_origins: Annotated[list[str], NoDecode] = [
        "http://localhost:5173",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:3000",
    ]

    # --- Database ---------------------------------------------------------
    database_url: str = "postgresql+psycopg://geobim:geobim@localhost:5432/geobim"

    # --- Queue ------------------------------------------------------------
    redis_url: str = "redis://localhost:6379/0"
    rq_queue_name: str = "geobim-audits"
    # "rq" -> enqueue jobs on Redis/RQ. "inline" -> run pipeline synchronously
    # inside the request (used by tests and single-process local dev).
    task_mode: Literal["rq", "inline"] = "rq"

    # --- Object storage ---------------------------------------------------
    # "s3" works with SeaweedFS, AWS S3 and Cloudflare R2 (any S3-compatible endpoint).
    # "local" stores objects on the local filesystem (unit tests / offline dev).
    storage_backend: Literal["s3", "local"] = "s3"
    local_storage_dir: Path = Path("./var/storage")
    s3_endpoint_url: str = "http://localhost:8333"
    s3_access_key_id: str = "geobim"
    s3_secret_access_key: str = "geobim-secret-key"
    s3_bucket: str = "geobim-qa"
    s3_region: str = "us-east-1"
    s3_addressing_style: Literal["path", "virtual"] = "path"
    s3_auto_create_bucket: bool = True

    # --- Uploads / processing --------------------------------------------
    max_upload_mb: int = 100
    samples_dir: Path = REPO_ROOT / "samples"
    ifcconvert_bin: str = "IfcConvert"
    gltf_fallback_enabled: bool = True
    clash_job_timeout_seconds: int = 1800

    # --- Scene (/models georeferencing anchor) ---------------------------
    # IFC local coordinates (metres, +X east, +Y north, +Z up) are anchored at
    # this lon/lat in the ArcGIS SceneView.
    scene_origin_lon: float = 2.3522
    scene_origin_lat: float = 48.8566
    scene_origin_label: str = "Paris — Coordination Site"
    scene_origin_z: float = 0.0

    # --- Georeferencing checks (federated audits) -------------------------
    # When set (e.g. "EPSG:26918"), every federated model must declare this CRS.
    expected_epsg: str | None = None
    georef_origin_tolerance_m: float = 0.05
    georef_scale_tolerance: float = 0.001
    georef_grid_north_tolerance_deg: float = 0.05

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                return value
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        return value

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def default_ids_path(self) -> Path:
        return self.samples_dir / "default_rules.ids"

    @property
    def demo_ifc_path(self) -> Path:
        return self.samples_dir / "geobim_demo_building.ifc"


@lru_cache
def get_settings() -> Settings:
    return Settings()
