"""Clash / clearance rule configuration endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.audit import ClashSetConfig
from app.schemas import ClashSetCreate, ClashSetRead

router = APIRouter(tags=["clash-sets"])


def _get_or_404(db: Session, clash_set_id: uuid.UUID) -> ClashSetConfig:
    config = db.get(ClashSetConfig, clash_set_id)
    if config is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Clash set not found")
    return config


@router.get("", response_model=list[ClashSetRead])
def list_clash_sets(db: Session = Depends(get_db)) -> list[ClashSetConfig]:
    """List every clash set; default configurations come first."""

    return list(
        db.scalars(
            select(ClashSetConfig).order_by(ClashSetConfig.is_default.desc(), ClashSetConfig.name.asc())
        ).all()
    )


@router.get("/{clash_set_id}", response_model=ClashSetRead)
def get_clash_set(clash_set_id: uuid.UUID, db: Session = Depends(get_db)) -> ClashSetConfig:
    return _get_or_404(db, clash_set_id)


@router.post("", response_model=ClashSetRead, status_code=status.HTTP_201_CREATED)
def create_clash_set(payload: ClashSetCreate, db: Session = Depends(get_db)) -> ClashSetConfig:
    """Create a custom clash / clearance rule evaluated on future audits."""

    existing = db.scalar(select(ClashSetConfig).where(ClashSetConfig.name == payload.name))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A clash set named '{payload.name}' already exists",
        )
    config = ClashSetConfig(is_default=False, **payload.model_dump())
    db.add(config)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A clash set named '{payload.name}' already exists",
        ) from exc
    db.refresh(config)
    return config


@router.delete("/{clash_set_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_clash_set(clash_set_id: uuid.UUID, db: Session = Depends(get_db)) -> Response:
    config = _get_or_404(db, clash_set_id)
    if config.is_default:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Built-in default clash sets cannot be deleted",
        )
    db.delete(config)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
