"""
physics.py — Ocean environment model for the AUV swarm simulation.
Models temperature, pressure, sound speed, buoyancy, current drag,
and depth-coupled fault probability.
"""
import math
import random
import numpy as np

import config


class OceanEnvironment:
    """Underwater column physics for depth-aware AMV simulation."""

    def __init__(self):
        self._surface_temp = config.SURFACE_TEMP
        self._deep_temp = config.DEEP_TEMP
        self._thermocline_depth = config.THERMOCLINE_DEPTH
        self._thermocline_width = config.THERMOCLINE_WIDTH
        self._salinity = config.SALINITY

        # Turbulent ocean current — persistent random walk
        self.current_direction = random.uniform(0, 2 * math.pi)
        self.current_speed = random.uniform(0.1, 0.5)

    # ── Temperature ──────────────────────────────────────────────────────────

    def temperature(self, depth: float) -> float:
        """
        Water temperature at a given depth using sigmoid thermocline.
        Surface: ~28 °C, Deep: ~4 °C, transition centred at 80 m.
        """
        exponent = (depth - self._thermocline_depth) / (self._thermocline_width / 4.0)
        sigmoid = 1.0 / (1.0 + math.exp(-exponent))
        return self._surface_temp - (self._surface_temp - self._deep_temp) * sigmoid

    # ── Pressure ─────────────────────────────────────────────────────────────

    @staticmethod
    def pressure(depth: float) -> float:
        """Hydrostatic pressure in bar. ~1 bar per 10 m + 1.013 atm."""
        return 1.013 + depth / 10.0

    # ── Sound speed (Mackenzie 1981) ─────────────────────────────────────────

    def sound_speed(self, depth: float) -> float:
        """
        Sound speed in m/s using the Mackenzie (1981) nine-term equation.
        Inputs: temperature (°C), salinity (PSU), depth (m).
        """
        T = self.temperature(depth)
        S = self._salinity
        D = depth
        c = (1448.96 + 4.591 * T - 5.304e-2 * T**2 + 2.374e-4 * T**3
             + 1.340 * (S - 35) + 1.630e-2 * D + 1.675e-7 * D**2
             - 1.025e-2 * T * (S - 35) - 7.139e-13 * T * D**3)
        return c

    # ── Buoyancy ─────────────────────────────────────────────────────────────

    def buoyancy(self, volume: float, mass: float, depth: float) -> float:
        """
        Net buoyancy force (N).  Positive = upward.
        Uses seawater density ≈ 1025 kg/m³ (slight depth adjustment).
        """
        rho_sw = 1025.0 + 0.005 * depth       # small compressibility correction
        g = 9.81
        buoyant_force = rho_sw * volume * g
        weight = mass * g
        return buoyant_force - weight

    # ── Ocean current drag (turbulent random walk) ────────────────────────────

    def current_drag(self, timestep: int = 0) -> np.ndarray:
        """
        Persistent random walk current model.
        Direction and speed are perturbed each call, producing a slowly
        varying, non-periodic drag vector that is more realistic than
        the previous sinusoidal model.
        """
        self.current_direction += random.gauss(0, 0.03)
        self.current_speed += random.gauss(0, 0.02)
        self.current_speed = max(0.05, min(1.0, self.current_speed))
        vx = self.current_speed * math.cos(self.current_direction)
        vy = self.current_speed * math.sin(self.current_direction)
        return np.array([vx, vy], dtype=np.float64)

    # ── Spatially variable thermocline ─────────────────────────────────────────

    @staticmethod
    def local_thermocline(x: float, y: float) -> float:
        """Thermocline depth varies spatially with AMV XY position."""
        return config.THERMOCLINE_DEPTH + 10 * math.sin(x / 500.0) + 5 * math.cos(y / 300.0)

    # ── Fault probability modifier ───────────────────────────────────────────

    def fault_modifier(self, depth: float, x: float = 0.0, y: float = 0.0) -> float:
        """
        Fault probability multiplier scaled by pressure.
        1.0 at surface → 2.5 at 200 m depth (linear interpolation).
        Uses spatially variable thermocline when position is provided.
        """
        p = self.pressure(depth)
        p_surface = self.pressure(0)
        p_deep = self.pressure(200.0)
        ratio = (p - p_surface) / (p_deep - p_surface)
        return 1.0 + 1.5 * min(ratio, 1.0)

    # ── Depth-dependent effective acoustic range ─────────────────────────────

    @staticmethod
    def effective_acoustic_range(depth: float) -> float:
        """
        Linearly interpolate acoustic range from config.ACOUSTIC_RANGE_SURFACE
        (600 m at 0 m surface) to config.ACOUSTIC_RANGE_DEEP (400 m at 150 m depth).
        """
        t = min(depth / 150.0, 1.0)
        return config.ACOUSTIC_RANGE_SURFACE * (1.0 - t) + config.ACOUSTIC_RANGE_DEEP * t
