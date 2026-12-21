"""CDP and LLDP settings of a router or switch: what it says about itself, and how often."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Discovery(BaseModel):
    """``cdp run`` is on by default on Cisco devices; ``lldp run`` is off."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cdp_run: bool = True
    cdp_timer: int = Field(default=60, ge=5, le=254)  # seconds between advertisements
    cdp_holdtime: int = Field(default=180, ge=10, le=255)  # seconds a neighbor is kept
    lldp_run: bool = False
    lldp_timer: int = Field(default=30, ge=5, le=65534)
    lldp_holdtime: int = Field(default=120, ge=0, le=65535)


__all__ = ["Discovery"]
