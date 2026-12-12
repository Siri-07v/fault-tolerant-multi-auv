"""Step 2B-1 unit tests: communication configuration invariants, SmartCom defaults,
communication latency scheduling convention, and physics documentation alignment."""
import math
import os
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from physics import OceanEnvironment
from comms import CommsMesh


def test_smartcom_defaults_preserved():
    assert config.USE_TAAS_MODEL is False
    assert config.TIMESTEP_DURATION_MS == 100
    assert config.ACOUSTIC_RANGE == 3000
    assert config.SOUND_SPEED == 1500
    assert config.GRAPH_REBUILD_INTERVAL == 10
    assert config.ACOUSTIC_RANGE_SURFACE == 600
    assert config.ACOUSTIC_RANGE_DEEP == 400
    assert config.THERMOCLINE_PENALTY == pytest.approx(0.15)
    assert config.MAX_MESSAGES_PER_LINK == 5

    # Stage 2B opt-in flags must leave SmartCom behavior intact by default
    assert config.LEGACY_COMMS_MODE is True
    assert config.PLP_NORMALIZED_ENABLED is False
    assert config.NEGOTIATION_DELAY_ENABLED is False
    assert config.TX_SERIALIZATION_DELAY_ENABLED is False
    assert config.UNIFORM_RETRIES_ENABLED is False
    assert config.TYPED_INBOX_ENABLED is False
    assert config.MESSAGE_TTL_ENABLED is False
    assert config.TELEMETRY_ENABLED is False


def test_stage_2b_parameter_defaults():
    assert config.validate_comms_config() is True
    assert config.PLP_MIDPOINT_FRACTION == pytest.approx(0.70)
    assert config.PLP_SLOPE_FRACTION == pytest.approx(0.10)
    assert config.PLP_LEGACY_SCALE_M == pytest.approx(300.0)
    assert config.PLP_MAX_PROB == pytest.approx(1.0)
    assert config.MIN_DELIVERY_DELAY_STEPS == 1
    assert config.ACOUSTIC_BITRATE_BPS == pytest.approx(2400.0)
    assert config.DEFAULT_MSG_BITS == 512
    assert config.TELEMETRY_MSG_BITS == 512
    assert config.COMM_PROCESSING_DELAY_MS == pytest.approx(10.0)
    assert config.COMM_JITTER_MS == pytest.approx(0.0)
    assert config.MESSAGE_MAX_ATTEMPTS == 1
    assert config.DEFAULT_MESSAGE_TTL_STEPS == 10
    assert config.NEGOTIATION_TTL_STEPS == 10
    assert config.TELEMETRY_TTL_STEPS == 10
    assert config.TELEMETRY_INTERVAL_STEPS == 1
    assert config.TELEMETRY_STALENESS_WINDOW == 10


def test_physics_acoustic_range_and_docstring():
    doc = OceanEnvironment.effective_acoustic_range.__doc__ or ""
    assert "3000" not in doc
    assert "1800" not in doc
    assert "600" in doc and "400" in doc

    assert OceanEnvironment.effective_acoustic_range(0.0) == pytest.approx(600.0)
    assert OceanEnvironment.effective_acoustic_range(75.0) == pytest.approx(500.0)
    assert OceanEnvironment.effective_acoustic_range(150.0) == pytest.approx(400.0)
    assert OceanEnvironment.effective_acoustic_range(200.0) == pytest.approx(400.0)


@pytest.mark.parametrize(
    "attr,bad_value",
    [
        ("LEGACY_COMMS_MODE", "yes"),
        ("TIMESTEP_DURATION_MS", 0),
        ("ACOUSTIC_RANGE_SURFACE", 300),
        ("PLP_MIDPOINT_FRACTION", 1.0),
        ("PLP_SLOPE_FRACTION", 0.0),
        ("THERMOCLINE_PENALTY", 1.5),
        ("ACOUSTIC_BITRATE_BPS", -100.0),
        ("DEFAULT_MESSAGE_TTL_STEPS", 0),
        ("TELEMETRY_STALENESS_WINDOW", 0),
    ],
)
def test_validate_comms_config_rejects_invalid_values(monkeypatch, attr, bad_value):
    monkeypatch.setattr(config, attr, bad_value)
    with pytest.raises(ValueError):
        config.validate_comms_config()


def test_comms_scheduling_interval_convention():
    # TIMESTEP_DURATION_MS is the configured conversion interval for comms delivery steps.
    assert config.TIMESTEP_DURATION_MS == 100
    assert math.ceil(250.0 / config.TIMESTEP_DURATION_MS) == 3

    # Mission parameters remain timestep-indexed (not recalibrated to ms/s).
    assert config.SPEED["normal"] == pytest.approx(5.0)
    assert config.TASK_DWELL_TIME == 8
    assert config.FAULT_UPDATE_INTERVAL == 10
    assert config.DEADLOCK_TIMEOUT == 30


def test_comms_mesh_instantiates_cleanly_with_defaults():
    env = OceanEnvironment()
    mesh = CommsMesh({0: (0.0, 0.0), 1: (100.0, 0.0)}, {0: 10.0, 1: 10.0}, ocean_env=env)
    assert mesh.graph.has_edge(0, 1)
