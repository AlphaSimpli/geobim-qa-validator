"""Aggregated API v1 router."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import audits, clash_sets, exports, health, issues

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(clash_sets.router, prefix="/clash-sets")
api_router.include_router(audits.router, prefix="/audits")
api_router.include_router(issues.router)
api_router.include_router(exports.router)
