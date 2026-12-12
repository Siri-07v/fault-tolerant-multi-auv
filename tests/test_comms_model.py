"""Step 2B-2 unit & regression tests: normalized packet-loss model, structured
message envelope, propagation/serialization/processing/jitter delays,
deterministic delivery scheduling, and legacy SmartCom compatibility."""
import copy
import math
import os
import random
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from comms import CommsMesh, MessageEnvelope
from physics import OceanEnvironment


def _legacy_plp_reference(distance: float, eff_range: float) -> float:
    exponent = -(distance - 0.7 * eff_range) / 300.0
    return 1.0 / (1.0 + math.exp(exponent))


def _normalized_plp_reference(distance: float, eff_range: float, u0: float = 0.70, s: float = 0.10) -> float:
    return 1.0 / (1.0 + math.exp(-((distance / eff_range) - u0) / s))


# ─── 1. Normalized & Legacy Packet Loss ────────────────────────────────────────

def test_legacy_packet_loss_exact_equivalence(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", False)

    for eff_range in (600.0, 493.3, 400.0):
        for dist in (0.0, 0.5 * eff_range, 0.7 * eff_range, eff_range):
            assert CommsMesh._packet_loss_prob(dist, eff_range) == pytest.approx(
                _legacy_plp_reference(dist, eff_range), rel=1e-12, abs=1e-12
            )
    # Confirm known legacy baseline values remain preserved under legacy flag
    assert CommsMesh._packet_loss_prob(0.0, 600.0) == pytest.approx(0.19781611, abs=1e-6)
    assert CommsMesh._packet_loss_prob(0.0, 400.0) == pytest.approx(0.28224815, abs=1e-6)


@pytest.mark.parametrize("eff_range", [600.0, 493.3, 400.0])
def test_normalized_packet_loss_curve_points(monkeypatch, eff_range):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "PLP_MIDPOINT_FRACTION", 0.70)
    monkeypatch.setattr(config, "PLP_SLOPE_FRACTION", 0.10)
    monkeypatch.setattr(config, "PLP_MAX_PROB", 1.0)

    # Zero distance
    p0 = CommsMesh._packet_loss_prob(0.0, eff_range)
    assert p0 == pytest.approx(_normalized_plp_reference(0.0, eff_range), abs=1e-12)
    assert p0 < 0.001

    # Half range (0.50 R)
    p50 = CommsMesh._packet_loss_prob(0.5 * eff_range, eff_range)
    assert p50 == pytest.approx(_normalized_plp_reference(0.5 * eff_range, eff_range), abs=1e-12)

    # Midpoint (0.70 R)
    p70 = CommsMesh._packet_loss_prob(0.70 * eff_range, eff_range)
    assert p70 == pytest.approx(0.50, abs=1e-12)

    # Maximum effective range (1.0 R)
    p100 = CommsMesh._packet_loss_prob(eff_range, eff_range)
    assert p100 == pytest.approx(_normalized_plp_reference(eff_range, eff_range), abs=1e-12)
    assert p100 > 0.95


def test_thermocline_penalty_and_probability_clamping(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "THERMOCLINE_PENALTY", 0.15)
    monkeypatch.setattr(config, "PLP_MAX_PROB", 1.0)

    eff_range = 500.0
    in_range, base_plp = CommsMesh.compute_link_packet_loss(0.70 * eff_range, eff_range, thermocline_cross=False)
    in_range_cross, cross_plp = CommsMesh.compute_link_packet_loss(0.70 * eff_range, eff_range, thermocline_cross=True)
    assert in_range is True and in_range_cross is True
    assert base_plp == pytest.approx(0.50, abs=1e-12)
    assert cross_plp == pytest.approx(0.65, abs=1e-12)

    # Clamped at PLP_MAX_PROB near boundary
    _, near_edge_cross = CommsMesh.compute_link_packet_loss(0.99 * eff_range, eff_range, thermocline_cross=True)
    assert near_edge_cross == pytest.approx(1.0, abs=1e-12)

    monkeypatch.setattr(config, "PLP_MAX_PROB", 0.85)
    _, clamped_custom = CommsMesh.compute_link_packet_loss(0.99 * eff_range, eff_range, thermocline_cross=True)
    assert clamped_custom == pytest.approx(0.85, abs=1e-12)


def test_out_of_range_distinct_from_probabilistic_loss(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    env = OceanEnvironment()
    # Surface range at depth=0m is 600m; place AMVs 650m apart
    assert CommsMesh.is_link_in_range(600.0, 600.0) is False
    assert CommsMesh.compute_link_packet_loss(600.0, 600.0) == (False, None)
    assert CommsMesh.compute_link_packet_loss(650.0, 600.0) == (False, None)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (650.0, 0.0)}, {0: 0.0, 1: 0.0}, ocean_env=env, rng_seed=7)
    assert not mesh.graph.has_edge(0, 1)

    state_before = random.getstate()
    ok = mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=1)
    state_after = random.getstate()

    assert ok is False
    assert state_before == state_after  # out-of-range drop must NOT draw probabilistic RNG
    stats = mesh.get_transport_stats()
    assert stats["drop_reasons"]["out_of_range"] == 1
    assert stats["drop_reasons"]["packet_loss"] == 0


def test_invalid_range_and_overflow_handling(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    for bad_rng in (0.0, -50.0, float("nan"), float("inf"), None):
        if bad_rng is None:
            continue
        with pytest.raises(ValueError):
            CommsMesh._packet_loss_prob(100.0, bad_rng)

    for bad_dist in (-1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            CommsMesh._packet_loss_prob(bad_dist, 500.0)

    # Extreme distance ratio must not trigger OverflowError in exp
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    assert CommsMesh._packet_loss_prob(1e9, 500.0) == pytest.approx(1.0)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", False)
    assert CommsMesh._packet_loss_prob(1e9, 500.0) == pytest.approx(1.0)
    assert CommsMesh._packet_loss_prob(0.0, 1e9) == pytest.approx(0.0)


# ─── 2. Message Envelope & Payload Separation ─────────────────────────────────

def test_envelope_metadata_reproducibility_and_no_payload_mutation(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_TTL_STEPS", 12)
    monkeypatch.setattr(config, "DEFAULT_MSG_BITS", 512)

    original_payload = {
        "type": "cbba",
        "amv_id": 0,
        "y": {"1": 0.8},
        "nested": {"step": 1},
    }
    snapshot = copy.deepcopy(original_payload)

    mesh_a = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=11)
    mesh_b = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=11)

    random.seed(123)
    assert mesh_a.send_message(0, 1, original_payload, current_timestep=3) is True
    random.seed(123)
    assert mesh_b.send_message(0, 1, original_payload, current_timestep=3) is True

    # Caller payload must never be modified in place
    assert original_payload == snapshot
    assert "checksum" not in original_payload

    env_a = mesh_a._message_queue[0]
    env_b = mesh_b._message_queue[0]
    assert isinstance(env_a, MessageEnvelope)
    assert env_a.message_id == env_b.message_id
    assert env_a.message_type == "cbba"
    assert env_a.sender_id == 0 and env_a.receiver_id == 1
    assert env_a.created_at == 3 and env_a.sent_at == 3
    assert env_a.delivery_at > 3
    assert env_a.expires_at == 3 + 12
    assert env_a.size_bits == 512
    # Metadata remains strictly outside delivered application payload
    for key in ("message_id", "created_at", "sent_at", "delivery_at", "expires_at", "size_bits"):
        assert key not in env_a.payload


def test_envelope_validation_rejects_malformed():
    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    bad_empty_id = MessageEnvelope(
        message_id="",
        message_type="auction",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=2,
        expires_at=None,
        payload={"type": "auction"},
        size_bits=512,
    )
    bad_delivery = MessageEnvelope(
        message_id="msg-1",
        message_type="auction",
        sender_id=0,
        receiver_id=1,
        created_at=5,
        sent_at=5,
        delivery_at=4,
        expires_at=None,
        payload={"type": "auction"},
        size_bits=512,
    )
    bad_size = MessageEnvelope(
        message_id="msg-2",
        message_type="auction",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=2,
        expires_at=None,
        payload={"type": "auction"},
        size_bits=0,
    )
    assert CommsMesh.validate_envelope(bad_empty_id) is False
    assert CommsMesh.validate_envelope(bad_delivery) is False
    assert CommsMesh.validate_envelope(bad_size) is False

    assert mesh.enqueue_envelope(bad_empty_id) is False
    assert mesh.get_transport_stats()["drop_reasons"]["malformed"] == 1


# ─── 3, 4, 5. Propagation, Serialization, Processing & Jitter ─────────────────

def test_propagation_serialization_and_processing_delays(monkeypatch):
    env = OceanEnvironment()
    mesh = CommsMesh({0: (0.0, 0.0), 1: (150.0, 0.0)}, {0: 20.0, 1: 120.0}, ocean_env=env)

    # Zero distance & invalid checks
    assert mesh.compute_propagation_latency_ms(0.0, avg_depth=50.0) == 0.0
    with pytest.raises(ValueError):
        mesh.compute_propagation_latency_ms(-5.0)
    with pytest.raises(ValueError):
        mesh.compute_propagation_latency_ms(10.0, sender_depth=-1.0)

    # Midpoint sound speed symmetry for different sender/receiver depths
    lat_ab = mesh.compute_propagation_latency_ms(300.0, sender_depth=20.0, receiver_depth=120.0)
    lat_ba = mesh.compute_propagation_latency_ms(300.0, sender_depth=120.0, receiver_depth=20.0)
    expected_ss = env.sound_speed(70.0)
    assert lat_ab == pytest.approx((300.0 / expected_ss) * 1000.0, rel=1e-12)
    assert lat_ab == pytest.approx(lat_ba, rel=1e-12)

    # Serialization disabled -> propagation only
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)
    prop_only = mesh.compute_latency_breakdown(propagation_ms=120.0, size_bits=512, seq_num=1)
    assert prop_only["serialization_ms"] == 0.0
    assert prop_only["processing_ms"] == 0.0
    assert prop_only["total_latency_ms"] == pytest.approx(120.0)

    # Serialization enabled -> prop + bits/bitrate*1000 + proc
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 2400.0)
    monkeypatch.setattr(config, "COMM_PROCESSING_DELAY_MS", 10.0)
    full = mesh.compute_latency_breakdown(propagation_ms=120.0, size_bits=512, seq_num=1)
    expected_ser = (512.0 / 2400.0) * 1000.0
    assert full["serialization_ms"] == pytest.approx(expected_ser, rel=1e-12)
    assert full["processing_ms"] == pytest.approx(10.0)
    assert full["total_latency_ms"] == pytest.approx(120.0 + expected_ser + 10.0, rel=1e-12)


def test_bounded_deterministic_jitter_without_global_rng(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 25.0)
    monkeypatch.setattr(config, "COMM_PROCESSING_DELAY_MS", 10.0)

    mesh1 = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=99)
    mesh2 = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=99)

    global_state_before = random.getstate()
    j1 = [mesh1.compute_latency_breakdown(10.0, 512, seq)["jitter_ms"] for seq in range(1, 6)]
    global_state_after = random.getstate()
    j2 = [mesh2.compute_latency_breakdown(10.0, 512, seq)["jitter_ms"] for seq in range(1, 6)]

    assert global_state_before == global_state_after
    assert j1 == j2
    assert all(0.0 <= val <= 25.0 for val in j1)
    assert len(set(j1)) > 1


# ─── 6 & 7. Delivery Scheduling, Tie-Breaking & Legacy Compatibility ──────────

def test_delivery_scheduling_and_deterministic_tie_breaking(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "MIN_DELIVERY_DELAY_STEPS", 1)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 2400.0)
    monkeypatch.setattr(config, "COMM_PROCESSING_DELAY_MS", 10.0)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=1)
    # 50m / 1500 = 33.33 ms prop + 213.33 ms ser + 10 ms proc = 256.67 ms -> ceil(256.67/100) = 3 steps
    random.seed(0)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.4}, current_timestep=5)
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 2, "winner_id": 0}, current_timestep=5)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 3, "bid_value": 0.9}, current_timestep=5)

    # Not delivered early at t=6 or t=7
    assert mesh.deliver_messages(6) == {}
    assert mesh.deliver_messages(7) == {}

    # Delivered cleanly at t=8 with deterministic critical-first + sequence tie-breaking
    delivered = mesh.deliver_messages(8)
    assert 1 in delivered
    types_and_tasks = [(m["type"], m["task_id"]) for m in delivered[1]]
    assert types_and_tasks == [("outbid", 2), ("auction", 1), ("auction", 3)]


def test_legacy_mode_zero_delay_and_hmac_regression(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "SPOOF_MESSAGES", [])
    monkeypatch.setattr(config, "SPOOF_MODE", None)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (200.0, 0.0)}, {0: 10.0, 1: 10.0})
    random.seed(42)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 4, "bid_value": 0.7}, current_timestep=10)
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 5, "winner_id": 0}, current_timestep=10)

    # At t=10 in legacy mode: auction delivers immediately; outbid stays queued until ceil(latency/100)
    d10 = mesh.deliver_messages(10)
    assert len(d10.get(1, [])) == 1
    assert d10[1][0]["type"] == "auction"
    assert d10[1][0]["task_id"] == 4
    assert "checksum" in d10[1][0]

    # Outbid arrives at t=12 (200m / 1500m/s = 133.3ms -> ceil(133.3/100) = 2 steps)
    assert mesh.deliver_messages(11) == {}
    d12 = mesh.deliver_messages(12)
    assert len(d12.get(1, [])) == 1
    assert d12[1][0]["type"] == "outbid"
    assert d12[1][0]["task_id"] == 5


def test_retry_asymmetry_preserved_in_legacy_and_uniform_in_taas(monkeypatch):
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)

    mesh_legacy = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh_legacy.graph.edges[0, 1]["packet_loss_prob"] = 0.5
    draws = iter([0.1, 0.9])  # fail first draw (0.1 < 0.5), succeed on second (0.9 >= 0.5)
    monkeypatch.setattr(random, "random", lambda: next(draws))
    assert mesh_legacy.send_message(0, 1, {"type": "outbid", "task_id": 1, "winner_id": 0}, current_timestep=1) is True
    assert mesh_legacy._message_queue[-1].attempt_count == 2

    # In uniform retry mode, a single failure (0.1 < 0.5) drops immediately with 1 attempt
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_MAX_ATTEMPTS", 1)
    mesh_uniform = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh_uniform.graph.edges[0, 1]["packet_loss_prob"] = 0.5
    draws_u = iter([0.1, 0.9])
    monkeypatch.setattr(random, "random", lambda: next(draws_u))
    assert mesh_uniform.send_message(0, 1, {"type": "outbid", "task_id": 1, "winner_id": 0}, current_timestep=1) is False
    assert mesh_uniform.get_transport_stats()["drop_reasons"]["packet_loss"] == 1


def test_bypass_checksum_rejected_and_caller_payload_untouched(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "SPOOF_MESSAGES", ["auction"])
    monkeypatch.setattr(config, "SPOOF_MODE", "bypass_checksum")

    mesh = CommsMesh({0: (0.0, 0.0), 1: (10.0, 0.0), 2: (10.0, 0.0)}, {0: 10.0, 1: 10.0, 2: 10.0})
    mesh.graph.edges[1, 2]["packet_loss_prob"] = 0.0
    payload = {"type": "auction", "amv_id": 1, "task_id": 2, "bid_value": 0.4}
    snap = copy.deepcopy(payload)

    assert mesh.send_message(1, 2, payload, current_timestep=1) is True
    assert payload == snap  # original payload bid_value stays 0.4 and no checksum mutated
    delivered = mesh.deliver_messages(1)
    assert delivered == {}
    assert mesh.get_transport_stats()["drop_reasons"]["checksum_invalid"] == 1


# ─── 8. Explicit Feature Flag Independence Matrix ─────────────────────────────

@pytest.mark.parametrize("legacy_mode", [True, False])
def test_individual_features_remain_off_regardless_of_legacy_mode(monkeypatch, legacy_mode):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", legacy_mode)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)

    # Packet loss remains legacy (non-normalized) when PLP_NORMALIZED_ENABLED=False
    assert CommsMesh._packet_loss_prob(0.0, 400.0) == pytest.approx(
        _legacy_plp_reference(0.0, 400.0), abs=1e-12
    )

    mesh = CommsMesh({0: (0.0, 0.0), 1: (150.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=5)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=4)
    env = mesh._message_queue[-1]

    # Negotiation remains zero-delay, propagation-only latency, no expiry set
    assert env.delivery_at == 4
    assert env.serialization_ms == 0.0
    assert env.processing_ms == 0.0
    assert env.total_latency_ms == pytest.approx(env.propagation_ms, rel=1e-12)
    assert env.expires_at is None


def test_legacy_off_with_only_normalized_plp_enabled(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)

    assert CommsMesh._packet_loss_prob(0.0, 400.0) == pytest.approx(
        _normalized_plp_reference(0.0, 400.0), abs=1e-12
    )

    mesh = CommsMesh({0: (0.0, 0.0), 1: (150.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=5)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0}, current_timestep=2)
    env = mesh._message_queue[-1]
    assert env.delivery_at == 2  # NEGOTIATION_DELAY_ENABLED=False keeps zero delay
    assert env.serialization_ms == 0.0
    assert env.processing_ms == 0.0


@pytest.mark.parametrize("legacy_mode", [True, False])
@pytest.mark.parametrize("tx_enabled", [True, False])
def test_serialization_controlled_exclusively_by_flag(monkeypatch, legacy_mode, tx_enabled):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", legacy_mode)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", tx_enabled)
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 2400.0)
    monkeypatch.setattr(config, "COMM_PROCESSING_DELAY_MS", 10.0)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (100.0, 0.0)}, {0: 10.0, 1: 10.0})
    bd = mesh.compute_latency_breakdown(propagation_ms=50.0, size_bits=512, seq_num=1)
    if tx_enabled:
        expected_ser = (512.0 / 2400.0) * 1000.0
        assert bd["serialization_ms"] == pytest.approx(expected_ser, rel=1e-12)
        assert bd["processing_ms"] == pytest.approx(10.0)
        assert bd["total_latency_ms"] == pytest.approx(50.0 + expected_ser + 10.0, rel=1e-12)
    else:
        assert bd["serialization_ms"] == 0.0
        assert bd["processing_ms"] == 0.0
        assert bd["total_latency_ms"] == pytest.approx(50.0)


@pytest.mark.parametrize("legacy_mode", [True, False])
@pytest.mark.parametrize("neg_delay_enabled", [True, False])
def test_negotiation_delay_controlled_explicitly_by_flag(monkeypatch, legacy_mode, neg_delay_enabled):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", legacy_mode)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", neg_delay_enabled)
    monkeypatch.setattr(config, "MIN_DELIVERY_DELAY_STEPS", 1)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (150.0, 0.0)}, {0: 10.0, 1: 10.0})
    delivery_ts = mesh.compute_delivery_timestep(current_timestep=10, msg_type="auction", total_latency_ms=250.0)
    if neg_delay_enabled:
        assert delivery_ts == 13
    else:
        assert delivery_ts == 10


@pytest.mark.parametrize("neg_delay_enabled", [True, False])
def test_min_delivery_delay_applies_only_to_negotiation_messages(monkeypatch, neg_delay_enabled):
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", neg_delay_enabled)
    monkeypatch.setattr(config, "MIN_DELIVERY_DELAY_STEPS", 3)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})

    # Negotiation message types: 50ms -> raw_steps=1, clamped to 3 iff NEGOTIATION_DELAY_ENABLED=True
    for neg_type in ("auction", "pause_rank", "edmc", "cbba"):
        expected_neg = 10 + 3 if neg_delay_enabled else 10
        assert mesh.compute_delivery_timestep(10, neg_type, 50.0) == expected_neg
        # When calculated latency exceeds MIN_DELIVERY_DELAY_STEPS (350ms -> 4 steps), uses 4 steps
        expected_large = 10 + 4 if neg_delay_enabled else 10
        assert mesh.compute_delivery_timestep(10, neg_type, 350.0) == expected_large

    # Non-negotiation message types must always use their calculated latency, unaffected by MIN_DELIVERY_DELAY_STEPS
    for non_neg_type in ("outbid", "deadlock_alert", "telemetry", "generic"):
        assert mesh.compute_delivery_timestep(10, non_neg_type, 0.0) == 10
        assert mesh.compute_delivery_timestep(10, non_neg_type, 50.0) == 11
        assert mesh.compute_delivery_timestep(10, non_neg_type, 350.0) == 14

    # End-to-end send_message check on short propagation-only link (~33.3 ms -> 1 step)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=10)
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 1, "winner_id": 0}, current_timestep=10)
    neg_env, outbid_env = mesh._message_queue[-2], mesh._message_queue[-1]
    assert neg_env.delivery_at == (13 if neg_delay_enabled else 10)
    assert outbid_env.delivery_at == 11
