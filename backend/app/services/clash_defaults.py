"""Built-in clash/clearance rule set configurations.

Idempotently seeded on API startup and used as the default selection for the
demo audit.  All selectors are IfcOpenShell selector queries.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.logging import get_logger
from app.models.audit import ClashSetConfig
from app.models.enums import ClashMode, SourceMode

logger = get_logger(__name__)

STRUCTURE_SELECTORS = "IfcBeam, IfcColumn, IfcSlab, IfcFooting"
# IFC2X3 exposes generic flow classes where IFC4 models may use specific types.
MEP_SELECTORS = ", ".join(
    (
        "IfcPipeSegment",
        "IfcDuctSegment",
        "IfcCableCarrierSegment",
        "IfcFlowSegment",
        "IfcFlowFitting",
        "IfcFlowController",
        "IfcFlowTerminal",
    )
)


def default_clash_set_definitions() -> list[dict[str, Any]]:
    """Return fresh dicts describing the three built-in clash sets."""

    return [
        {
            "name": "MEP vs Structure — Hard Clash",
            "description": (
                "Detects physical interpenetration between structural framing "
                "(beams, columns, slabs, footings) and MEP services (pipe, duct and "
                "cable-carrier segments)."
            ),
            "mode": ClashMode.COLLISION,
            "selector_a": STRUCTURE_SELECTORS,
            "selector_b": MEP_SELECTORS,
            "source_mode_a": SourceMode.INCLUDE,
            "source_mode_b": SourceMode.INCLUDE,
            "allow_touching": False,
            "check_all": True,
            "tolerance": None,
            "clearance": None,
        },
        {
            "name": "MEP vs Structure — Clearance 100 mm",
            "description": (
                "Flags MEP services routed closer than 100 mm to structural elements, "
                "including hard clashes. Severity scales with the distance / clearance ratio."
            ),
            "mode": ClashMode.CLEARANCE,
            "selector_a": STRUCTURE_SELECTORS,
            "selector_b": MEP_SELECTORS,
            "source_mode_a": SourceMode.INCLUDE,
            "source_mode_b": SourceMode.INCLUDE,
            "allow_touching": False,
            "check_all": True,
            "clearance": 0.1,
            "tolerance": None,
        },
        {
            "name": "Architecture vs MEP — Hard Clash",
            "description": (
                "Detects hard clashes between walls and MEP services (e.g. pipes or "
                "ducts embedded in or passing through walls)."
            ),
            "mode": ClashMode.COLLISION,
            "selector_a": "IfcWall",
            "selector_b": MEP_SELECTORS,
            "source_mode_a": SourceMode.INCLUDE,
            "source_mode_b": SourceMode.INCLUDE,
            "allow_touching": False,
            "check_all": True,
            "tolerance": None,
            "clearance": None,
        },
    ]


def seed_default_clash_sets(db: Session) -> int:
    """Create defaults on a new database and refresh their maintained selectors.

    Returns the number of inserted configurations. Existing built-in sets keep
    their IDs while receiving selector updates from the current definitions.
    """

    existing = db.scalar(select(func.count()).select_from(ClashSetConfig)) or 0
    if existing:
        selectors_by_name = {
            definition["name"]: definition["selector_b"] for definition in default_clash_set_definitions()
        }
        updated = 0
        defaults = db.scalars(select(ClashSetConfig).where(ClashSetConfig.is_default.is_(True))).all()
        for config in defaults:
            selector = selectors_by_name.get(config.name)
            if selector is not None and config.selector_b != selector:
                config.selector_b = selector
                updated += 1
        if updated:
            db.commit()
            logger.info("Updated MEP selectors on %d default clash sets", updated)
        return 0
    for definition in default_clash_set_definitions():
        db.add(ClashSetConfig(is_default=True, **definition))
    db.commit()
    logger.info("Seeded %d default clash sets", len(default_clash_set_definitions()))
    return len(default_clash_set_definitions())


__all__ = [
    "MEP_SELECTORS",
    "STRUCTURE_SELECTORS",
    "default_clash_set_definitions",
    "seed_default_clash_sets",
]
