"""Rule-based control: keep the energy of the home in the home."""

from collections.abc import Sequence

from gridlock_hems.storage import Storage


def self_consumption(
    net_load_w: float, storages: Sequence[Storage], step_h: float
) -> list[float]:
    """Return set points that bring the grid exchange of this step closest to zero.

    Storages are used in the given order, each up to its power and energy limits.
    """
    setpoints = []
    remaining_w = net_load_w
    for storage in storages:
        room_wh = max(storage.max_energy_wh - storage.energy_wh, 0.0)
        stock_wh = max(storage.energy_wh - storage.min_energy_wh, 0.0)
        charge_w = min(
            storage.max_charge_w, room_wh / storage.charge_efficiency / step_h
        )
        discharge_w = min(
            storage.max_discharge_w, stock_wh * storage.discharge_efficiency / step_h
        )
        setpoint_w = min(max(-remaining_w, -discharge_w), charge_w)
        setpoints.append(setpoint_w)
        remaining_w += setpoint_w
    return setpoints
