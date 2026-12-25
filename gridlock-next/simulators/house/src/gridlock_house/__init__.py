"""GridLock house: a heated building simulated with EnergySim."""

import jax

# In single precision the temperature change of a heavy wall within a substep is
# close to the rounding error, and the energy balance drifts. JAX reads this once,
# so it has to happen before any array exists.
jax.config.update("jax_enable_x64", True)
# One house is far too small for an accelerator; looking for one only logs errors.
jax.config.update("jax_platforms", "cpu")

from gridlock_house.house import House  # noqa: E402

__all__ = ["House"]
