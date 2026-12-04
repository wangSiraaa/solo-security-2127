"""Compatibility entry point for the night gear/equipment counter.

The implementation lives in :mod:`gear_desk`; this module re-exports the
public API under the equipment-domain name so either import path works.
"""

from gear_desk import (  # noqa: F401
    ACTIVE_CONTRACT,
    CONTRACT_PER_SLOT,
    CONTRACT_WHOLE_SET,
    DEFAULT_DB,
    GearDesk,
    GearError,
    fingerprint,
    jdumps,
    jloads,
    main,
    ts,
)

# Domain-friendly aliases.
EquipmentDesk = GearDesk
WarehouseDesk = GearDesk
RecoveryCabinetDesk = GearDesk
Desk = GearDesk

__all__ = [
    "GearDesk",
    "EquipmentDesk",
    "WarehouseDesk",
    "RecoveryCabinetDesk",
    "Desk",
    "GearError",
    "ACTIVE_CONTRACT",
    "CONTRACT_PER_SLOT",
    "CONTRACT_WHOLE_SET",
    "DEFAULT_DB",
    "fingerprint",
    "jdumps",
    "jloads",
    "ts",
    "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
