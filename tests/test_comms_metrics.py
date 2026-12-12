"""Step 2B-4 tests: unambiguous communication counters, denominators, latency
quantiles, queue depth, duplicate prevention, reset isolation, telemetry
staleness reporting, and legacy vs. TAAS integration verification."""
import copy
import os
import random
import sys
import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import comms as comms_module
from comms import CommsMesh, MessageEnvelope
import metrics
from security.message_integrity import MessageIntegrityVerifier


def _build_two_node_mesh(dist: float = 50.0, max_link: int = 10) -> CommsMesh:
    mesh = CommsMesh({0: (0.0, 0.0), 1: (dist, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=7)
    if mesh.graph.has_edge(0, 1):
        mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    return mesh


def test_single_offered_message_one_successful_attempt(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_MSG_BITS", 512)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)

    mesh = _build_two_node_mesh(50.0)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=1) is True
    delivered = mesh.deliver_messages(1)
    assert len(delivered[1]) == 1

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1
    assert rep["transmission_attempts"] == 1
    assert rep["successful_channel_transmissions"] == 1
    assert rep["messages_delivered"] == 1
    assert rep["packet_delivery_ratio"] == pytest.approx(1.0)
    assert rep["attempt_success_ratio"] == pytest.approx(1.0)
    assert rep["overhead"]["offered_bits"] == 512
    assert rep["overhead"]["transmitted_bits"] == 512
    assert rep["overhead"]["delivered_bits"] == 512
    assert rep["overhead"]["transmitted_bytes"] == pytest.approx(64.0)


def test_single_offered_message_multiple_attempts_retry(monkeypatch):
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)
    monkeypatch.setattr(config, "DEFAULT_MSG_BITS", 512)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)

    mesh = _build_two_node_mesh(50.0)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.5
    draws = iter([0.1, 0.8])  # fail 1st draw, succeed on 2nd retry
    monkeypatch.setattr(random, "random", lambda: next(draws))

    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 2, "winner_id": 0}, current_timestep=1) is True
    assert len(mesh.deliver_messages(2)[1]) == 1

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1          # retries do NOT inflate offered messages
    assert rep["transmission_attempts"] == 2     # includes retry
    assert rep["successful_channel_transmissions"] == 1
    assert rep["messages_delivered"] == 1
    assert rep["packet_delivery_ratio"] == pytest.approx(1.0)
    assert rep["attempt_success_ratio"] == pytest.approx(0.5)
    assert rep["overhead"]["offered_bits"] == 512
    assert rep["overhead"]["transmitted_bits"] == 1024
    assert rep["overhead"]["delivered_bits"] == 512


def test_random_packet_loss_accounting(monkeypatch):
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(config, "DEFAULT_MSG_BITS", 512)

    mesh = _build_two_node_mesh(50.0)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 1.0
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.4}, current_timestep=1) is False

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1
    assert rep["transmission_attempts"] == 1
    assert rep["successful_channel_transmissions"] == 0
    assert rep["messages_delivered"] == 0
    assert rep["packet_loss"]["counts"]["packet_loss"] == 1
    assert rep["packet_loss"]["counts"]["out_of_range"] == 0
    assert rep["packet_delivery_ratio"] == pytest.approx(0.0)
    assert rep["attempt_success_ratio"] == pytest.approx(0.0)


def test_out_of_range_drop_distinct_from_packet_loss(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_MSG_BITS", 512)
    mesh = CommsMesh({0: (0.0, 0.0), 1: (5000.0, 0.0)}, {0: 10.0, 1: 10.0})
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.4}, current_timestep=1) is False

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1
    assert rep["transmission_attempts"] == 0
    assert rep["messages_delivered"] == 0
    assert rep["packet_loss"]["counts"]["out_of_range"] == 1
    assert rep["packet_loss"]["counts"]["packet_loss"] == 0
    assert rep["overhead"]["transmitted_bits"] == 0
    assert rep["attempt_success_ratio"] is None


def test_congestion_drop_accounting(monkeypatch):
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 2)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    mesh = _build_two_node_mesh(50.0)

    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.1}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 2, "bid_value": 0.2}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 3, "bid_value": 0.3}, current_timestep=1) is False

    delivered = mesh.deliver_messages(1)
    assert len(delivered[1]) == 2
    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 3
    assert rep["transmission_attempts"] == 2
    assert rep["messages_delivered"] == 2
    assert rep["packet_loss"]["counts"]["congestion"] == 1
    assert rep["packet_loss"]["counts"]["packet_loss"] == 0


def test_ttl_expiry_accounting(monkeypatch):
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 1000.0)
    monkeypatch.setattr(config, "COMM_PROCESSING_DELAY_MS", 0.0)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)

    mesh = _build_two_node_mesh(200.0)
    # prop ~133ms + ser 500ms -> 633ms -> 7 steps; ttl=2 -> expires_at=3 < delivery_at=8
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 1, "winner_id": 0}, current_timestep=1, size_bits=500, ttl_steps=2) is True
    assert mesh.deliver_messages(10) == {}

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1
    assert rep["transmission_attempts"] == 1
    assert rep["successful_channel_transmissions"] == 1
    assert rep["messages_delivered"] == 0
    assert rep["packet_loss"]["counts"]["expired"] == 1
    assert rep["packet_delivery_ratio"] == pytest.approx(0.0)
    assert rep["latency_ms"]["count"] == 0
    assert rep["latency_ms"]["mean"] is None


def test_authentication_rejection_accounting(monkeypatch):
    monkeypatch.setattr(config, "SPOOF_MESSAGES", ["auction"])
    monkeypatch.setattr(config, "SPOOF_MODE", "bypass_checksum")
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (20.0, 0.0), 2: (20.0, 0.0)}, {0: 10.0, 1: 10.0, 2: 10.0})
    mesh.graph.edges[1, 2]["packet_loss_prob"] = 0.0
    assert mesh.send_message(1, 2, {"type": "auction", "amv_id": 1, "task_id": 1, "bid_value": 0.4}, current_timestep=1) is True
    assert mesh.deliver_messages(1) == {}

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1
    assert rep["messages_delivered"] == 0
    assert rep["packet_loss"]["counts"]["checksum_invalid"] == 1
    assert rep["packet_delivery_ratio"] == pytest.approx(0.0)


def test_duplicate_delivery_prevention(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_MSG_BITS", 512)
    mesh = _build_two_node_mesh(50.0)

    payload = {"type": "auction", "task_id": 1, "bid_value": 0.5}
    payload["checksum"] = MessageIntegrityVerifier.generate_checksum(payload)

    env1 = MessageEnvelope(
        message_id="dup-env-001",
        message_type="auction",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=1,
        expires_at=None,
        payload=dict(payload),
        size_bits=512,
        total_latency_ms=33.0,
    )
    env2 = MessageEnvelope(
        message_id="dup-env-001",
        message_type="auction",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=1,
        expires_at=None,
        payload=dict(payload),
        size_bits=512,
        total_latency_ms=33.0,
    )

    assert mesh.enqueue_envelope(env1) is True
    assert mesh.enqueue_envelope(env2) is False  # rejected as duplicate before delivery
    delivered = mesh.deliver_messages(1)
    assert len(delivered[1]) == 1

    # Duplicate enqueueing / already-received ID must be suppressed without creating a
    # second offered logical message or counting an already-received message as dropped
    assert mesh.enqueue_envelope(env2, count_as_transmission_attempt=True) is False
    assert mesh.deliver_messages(2) == {}

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 1
    assert rep["messages_received"] == 1
    assert rep["messages_consumed"] == 1
    assert rep["final_message_drops"] == 0
    assert rep["duplicate_attempts_suppressed"] == 2
    assert rep["transmission_attempts"] == 1
    assert rep["packet_delivery_ratio"] == pytest.approx(1.0)
    assert rep["application_consumption_ratio"] == pytest.approx(1.0)
    assert rep["overhead"]["received_bits"] == 512
    assert rep["overhead"]["consumed_bits"] == 512
    assert rep["accounting_identities_valid"] is True


def test_pdr_and_attempt_success_denominators(monkeypatch):
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 20)

    mesh = CommsMesh(
        {0: (0.0, 0.0), 1: (50.0, 0.0), 2: (5000.0, 0.0)},
        {0: 10.0, 1: 10.0, 2: 10.0},
    )
    # Link (0, 1) with plp=0.5:
    # 1. single-try auction succeeds (1 draw: 0.9 >= 0.5)
    # 2. 2-try outbid fails first then succeeds (2 draws: 0.1, 0.9)
    # 3. single-try auction fails (1 draw: 0.1 < 0.5)
    # 4. out-of-range (0, 2) dropped pre-channel (0 draws)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.5
    draws = iter([0.9, 0.1, 0.9, 0.1])
    monkeypatch.setattr(random, "random", lambda: next(draws))

    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 2, "winner_id": 0}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 3, "bid_value": 0.5}, current_timestep=1) is False
    assert mesh.send_message(0, 2, {"type": "auction", "task_id": 4, "bid_value": 0.5}, current_timestep=1) is False

    assert len(mesh.deliver_messages(2)[1]) == 2
    rep = metrics.compute_communication_report(mesh.get_transport_stats())

    # Conservation: offered (4) == delivered (2) + dropped (2) + queued_remaining (0)
    assert rep["messages_offered"] == 4
    assert rep["transmission_attempts"] == 4          # 1 + 2 + 1 + 0
    assert rep["successful_channel_transmissions"] == 2
    assert rep["messages_delivered"] == 2
    assert rep["packet_loss"]["total_dropped"] == 2
    assert rep["packet_delivery_ratio"] == pytest.approx(2.0 / 4.0)
    assert rep["attempt_success_ratio"] == pytest.approx(2.0 / 4.0)
    assert rep["negotiation_delivery"]["offered"] == 4
    assert rep["negotiation_delivery"]["received"] == 2
    assert rep["negotiation_delivery"]["consumed"] == 2
    assert rep["negotiation_delivery"]["delivery_ratio"] == pytest.approx(0.5)


def test_latency_aggregation_mean_median_p95_and_queue_depth():
    mesh = _build_two_node_mesh(50.0)
    latencies = [float(i * 10) for i in range(1, 21)]  # 10, 20, ..., 200 ms
    for idx, lat in enumerate(latencies, start=1):
        payload = {"type": "outbid", "task_id": idx, "winner_id": 0}
        payload["checksum"] = MessageIntegrityVerifier.generate_checksum(payload)
        env = MessageEnvelope(
            message_id=f"lat-{idx:03d}",
            message_type="outbid",
            sender_id=0,
            receiver_id=1,
            created_at=1,
            sent_at=1,
            delivery_at=2,
            expires_at=None,
            payload=payload,
            size_bits=512,
            total_latency_ms=lat,
        )
        assert mesh.enqueue_envelope(env) is True

    # Deliver all 20 at t=2
    assert len(mesh.deliver_messages(2)[1]) == 20
    rep = metrics.compute_communication_report(mesh.get_transport_stats())

    assert rep["latency_ms"]["count"] == 20
    assert rep["latency_ms"]["mean"] == pytest.approx(float(np.mean(latencies)), rel=1e-12)
    assert rep["latency_ms"]["median"] == pytest.approx(float(np.median(latencies)), rel=1e-12)
    assert rep["latency_ms"]["p95"] == pytest.approx(float(np.percentile(latencies, 95)), rel=1e-12)
    assert rep["delay_steps"]["mean"] == pytest.approx(1.0)
    assert rep["queue_length"]["max_queue_length"] == 20
    assert rep["queue_length"]["avg_queue_length"] == pytest.approx(20.0)


def test_counter_reset_between_independent_runs(monkeypatch):
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 1)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    comms_module.reset_global_counters()

    mesh = _build_two_node_mesh(50.0)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.4}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 2, "bid_value": 0.4}, current_timestep=1) is False  # congestion
    assert comms_module.RAW_CONGESTION_DROPS == 1
    assert len(mesh.deliver_messages(1)[1]) == 1

    mesh.reset_metrics(clear_queues=True, reset_global=True)
    assert comms_module.RAW_CONGESTION_DROPS == 0
    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 0
    assert rep["transmission_attempts"] == 0
    assert rep["messages_delivered"] == 0
    assert rep["packet_loss"]["total_dropped"] == 0
    assert rep["latency_ms"]["count"] == 0
    assert rep["queue_length"]["max_queue_length"] == 0
    assert rep["overhead"]["transmitted_bits"] == 0

    # Independent second run starts cleanly from zero
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 3, "bid_value": 0.8}, current_timestep=2) is True
    assert len(mesh.deliver_messages(2)[1]) == 1
    rep2 = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep2["messages_offered"] == 1
    assert rep2["messages_delivered"] == 1
    assert rep2["packet_loss"]["counts"]["congestion"] == 0


def test_telemetry_staleness_and_unreliable_metrics_handling(monkeypatch):
    mesh = _build_two_node_mesh(50.0)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)

    # Telemetry disabled -> staleness must stay None (never fabricated as 0.0)
    tel_off = {"enabled": False, "stale_neighbour_ratio": None, "avg_telemetry_age": None}
    rep_off = metrics.compute_communication_report(mesh.get_transport_stats(), telemetry_metrics=tel_off)
    assert rep_off["telemetry_staleness_ratio"] is None
    assert rep_off["telemetry_avg_age_steps"] is None
    assert "telemetry_staleness_ratio" in rep_off["unreliable_metrics"]
    assert "delay_steps" in rep_off["unreliable_metrics"]

    # Telemetry enabled -> exact measured ratio preserved
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    tel_on = {"enabled": True, "stale_neighbour_ratio": 0.25, "avg_telemetry_age": 3.5}
    rep_on = metrics.compute_communication_report(mesh.get_transport_stats(), telemetry_metrics=tel_on)
    assert rep_on["telemetry_staleness_ratio"] == pytest.approx(0.25)
    assert rep_on["telemetry_avg_age_steps"] == pytest.approx(3.5)
    assert "telemetry_staleness_ratio" not in rep_on["unreliable_metrics"]
    assert "delay_steps" not in rep_on["unreliable_metrics"]


def test_smartcom_legacy_vs_taas_simulation_integration(monkeypatch):
    import main as main_module

    common_cfg = {
        "ALLOCATOR_MODE": "auction",
        "STRESS_SCENARIO": "none",
        "FIXED_SEED": 42,
        "SIMULATION_TIMESTEPS": 30,
        "LIVE_VIZ_ENABLED": False,
        "SAVE_PLOTS": False,
        "TELEMETRY_LOG_PATH": None,
    }
    for k, v in common_cfg.items():
        monkeypatch.setattr(config, k, v)

    # 1. SmartCom legacy defaults
    comms_module.reset_global_counters()
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", False)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", False)
    res_legacy = main_module.main()

    cm_legacy = res_legacy["communication_metrics"]
    assert res_legacy["total_sent"] == cm_legacy["messages_offered"]
    assert cm_legacy["telemetry_staleness_ratio"] is None
    assert "delay_steps" in cm_legacy["unreliable_metrics"]
    assert "telemetry_staleness_ratio" in cm_legacy["unreliable_metrics"]

    # 2. Full Stage 2B TAAS comms mode
    comms_module.reset_global_counters()
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    res_taas = main_module.main()

    cm_taas = res_taas["communication_metrics"]
    assert cm_taas["messages_offered"] > 0
    assert cm_taas["transmission_attempts"] > 0
    assert cm_taas["messages_delivered"] > 0
    assert 0.0 <= cm_taas["packet_delivery_ratio"] <= 1.0
    assert 0.0 <= cm_taas["attempt_success_ratio"] <= 1.0
    assert cm_taas["latency_ms"]["median"] is not None
    assert cm_taas["latency_ms"]["p95"] >= cm_taas["latency_ms"]["median"]
    assert cm_taas["queue_length"]["avg_queue_length"] is not None
    assert cm_taas["overhead"]["transmitted_bytes"] >= cm_taas["overhead"]["delivered_bytes"] > 0
    assert cm_taas["telemetry"]["generated"] > 0
    assert 0.0 <= cm_taas["telemetry_staleness_ratio"] <= 1.0
    assert "telemetry_staleness_ratio" not in cm_taas["unreliable_metrics"]
    assert "delay_steps" not in cm_taas["unreliable_metrics"]
    assert cm_taas["accounting_identities_valid"] is True
    assert cm_legacy["accounting_identities_valid"] is True


# ─── 14. Receipt vs. Consumption, Unconsumed Inbox & Latency Separation ────────

def test_inbox_receipt_before_consumption_and_later_consume(monkeypatch):
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "MIN_DELIVERY_DELAY_STEPS", 1)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)

    mesh = _build_two_node_mesh(150.0)  # 150m / 1500m/s = 100ms -> 1 step (sent t=1 -> arrival t=2)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=1) is True

    # Before arrival (t=1): in transit, not yet received or consumed
    mesh.advance_queue(1)
    rep1 = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep1["messages_offered"] == 1
    assert rep1["messages_received"] == 0
    assert rep1["messages_consumed"] == 0
    assert rep1["messages_in_transit"] == 1
    assert rep1["packet_delivery_ratio"] == pytest.approx(0.0)
    assert rep1["application_consumption_ratio"] is None
    assert rep1["accounting_identities_valid"] is True

    # Arrival at t=2 without consumer pop (e.g., another subsystem popped only "telemetry")
    assert mesh.deliver_messages(2, message_types=("telemetry",)) == {}
    rep2 = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep2["messages_received"] == 1
    assert rep2["messages_consumed"] == 0
    assert rep2["messages_waiting_in_inbox"] == 1
    assert rep2["final_message_drops"] == 0
    assert rep2["packet_delivery_ratio"] == pytest.approx(1.0)
    assert rep2["application_consumption_ratio"] == pytest.approx(0.0)
    assert rep2["latency_ms"]["count"] == 1
    assert rep2["delay_steps"]["mean"] == pytest.approx(1.0)
    assert rep2["accounting_identities_valid"] is True

    # Message stays unconsumed across multiple timesteps (t=3, t=4, t=5) -> NOT counted as failed
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    for t_step in (3, 4, 5):
        mesh.advance_queue(t_step)
        rep_wait = metrics.compute_communication_report(mesh.get_transport_stats())
        assert rep_wait["messages_received"] == 1
        assert rep_wait["messages_consumed"] == 0
        assert rep_wait["final_message_drops"] == 0
        assert rep_wait["packet_delivery_ratio"] == pytest.approx(1.0)

    # Consumed much later at t=8 -> latency remains recorded from transport receipt at t=2 (delay_steps=1)
    got = mesh.deliver_messages(8, message_types=("auction",))
    assert len(got[1]) == 1
    rep8 = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep8["messages_received"] == 1
    assert rep8["messages_consumed"] == 1
    assert rep8["messages_waiting_in_inbox"] == 0
    assert rep8["application_consumption_ratio"] == pytest.approx(1.0)
    assert rep8["delay_steps"]["mean"] == pytest.approx(1.0)
    assert rep8["overhead"]["received_bits"] == rep8["overhead"]["consumed_bits"] == 512
    assert rep8["accounting_identities_valid"] is True


def test_partial_inbox_consumption_and_pdr_vs_consumption_ratio(monkeypatch):
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)

    mesh = _build_two_node_mesh(50.0)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.4}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "edmc", "mb_prev": 2}, current_timestep=1) is True

    # Both arrive at t=2; only auction is consumed
    assert len(mesh.deliver_messages(2, message_types=("auction",))[1]) == 1
    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 2
    assert rep["messages_received"] == 2
    assert rep["messages_consumed"] == 1
    assert rep["messages_waiting_in_inbox"] == 1
    assert rep["final_message_drops"] == 0
    assert rep["packet_delivery_ratio"] == pytest.approx(1.0)
    assert rep["application_consumption_ratio"] == pytest.approx(0.5)
    assert rep["negotiation_delivery"]["packet_delivery_ratio"] == pytest.approx(1.0)
    assert rep["negotiation_delivery"]["application_consumption_ratio"] == pytest.approx(0.5)
    assert rep["accounting_identities_valid"] is True


def test_expired_without_receipt_and_duplicate_retry_after_receipt(monkeypatch):
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 20)

    mesh = _build_two_node_mesh(50.0)
    payload_ok = {"type": "outbid", "task_id": 1, "winner_id": 0}
    payload_ok["checksum"] = MessageIntegrityVerifier.generate_checksum(payload_ok)
    payload_exp = {"type": "outbid", "task_id": 2, "winner_id": 0}
    payload_exp["checksum"] = MessageIntegrityVerifier.generate_checksum(payload_exp)

    # 1. Delivered envelope arriving at t=2 (ttl ok)
    ok_env = MessageEnvelope(
        message_id="msg-ok-1",
        message_type="outbid",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=2,
        expires_at=5,
        payload=dict(payload_ok),
        size_bits=512,
        total_latency_ms=40.0,
    )
    # 2. Envelope scheduled at t=6 whose TTL expires at t=3 without ever reaching inbox
    exp_env = MessageEnvelope(
        message_id="msg-exp-2",
        message_type="outbid",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=6,
        expires_at=3,
        payload=dict(payload_exp),
        size_bits=512,
        total_latency_ms=520.0,
    )
    # 3. Future envelope still in transit past t=4 (expires_at=20)
    future_env = MessageEnvelope(
        message_id="msg-fut-3",
        message_type="outbid",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=10,
        expires_at=20,
        payload=dict(payload_ok),
        size_bits=512,
        total_latency_ms=900.0,
    )

    assert mesh.enqueue_envelope(ok_env) is True
    assert mesh.enqueue_envelope(exp_env) is True
    assert mesh.enqueue_envelope(future_env) is True

    # At t=4: ok_env is received into inbox (unconsumed); exp_env expired; future_env still in transit
    mesh.advance_queue(4)
    # Simulate a duplicate retry attempt arriving after ok_env was already received
    dup_copy = MessageEnvelope(
        message_id="msg-ok-1",
        message_type="outbid",
        sender_id=0,
        receiver_id=1,
        created_at=1,
        sent_at=1,
        delivery_at=4,
        expires_at=5,
        payload=dict(payload_ok),
        size_bits=512,
        total_latency_ms=40.0,
    )
    assert mesh.enqueue_envelope(dup_copy, count_as_transmission_attempt=True) is False

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    # Logical offered == 3 (ok_env, exp_env, future_env); duplicate retry did NOT inflate offered!
    assert rep["messages_offered"] == 3
    assert rep["messages_received"] == 1
    assert rep["messages_consumed"] == 0
    assert rep["final_message_drops"] == 1
    assert rep["packet_loss"]["counts"]["expired"] == 1
    assert rep["messages_in_transit"] == 1
    assert rep["messages_waiting_in_inbox"] == 1
    assert rep["duplicate_attempts_suppressed"] == 1
    assert rep["transmission_attempts"] == 1  # the explicit retry attempt
    assert rep["packet_delivery_ratio"] == pytest.approx(1.0 / 3.0)
    assert rep["application_consumption_ratio"] == pytest.approx(0.0)
    assert rep["accounting_identities_valid"] is True


def test_consistent_accounting_with_retries_duplicates_and_queued_messages(monkeypatch):
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", False)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 20)

    mesh = _build_two_node_mesh(150.0)  # 150m / 1500 = 100ms -> 1 step delay
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.5
    # 1) outbid fails draw 1 (0.1 < 0.5), succeeds draw 2 (0.9 >= 0.5) -> offered=1, attempts=2
    # 2) auction succeeds draw 1 (0.8 >= 0.5) -> offered=2, attempts=3
    # 3) pause_rank (1-try non-critical) fails draw 1 (0.2 < 0.5) -> offered=3, attempts=4, packet_loss=1
    draws = iter([0.1, 0.9, 0.8, 0.2, 0.9])
    monkeypatch.setattr(random, "random", lambda: next(draws))

    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 1, "winner_id": 0}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 2, "bid_value": 0.6}, current_timestep=1) is True
    assert mesh.send_message(0, 1, {"type": "pause_rank", "rank": 1}, current_timestep=1) is False

    # Send a 4th message at t=2 (arrives at t=3, still in transit at t=2)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0, "y": {}, "z": {}, "s": {}, "timestamp": 2}, current_timestep=2) is True

    # At t=2, consume ONLY outbid; auction stays waiting in inbox; cbba stays in transit
    assert len(mesh.deliver_messages(2, message_types=("outbid",))[1]) == 1

    # Simulate duplicate retry for already-received outbid envelope
    dup_outbid = copy.deepcopy(mesh.last_delivered_envelopes[1][0])
    assert mesh.enqueue_envelope(dup_outbid, count_as_transmission_attempt=True) is False

    rep = metrics.compute_communication_report(mesh.get_transport_stats())
    assert rep["messages_offered"] == 4
    assert rep["transmission_attempts"] == 6           # 2 + 1 + 1 + 1 + 1 dup retry
    assert rep["successful_channel_transmissions"] == 3
    assert rep["attempt_failures"] == 2                # retry fail + edmc fail
    assert rep["messages_received"] == 2               # outbid + auction
    assert rep["messages_consumed"] == 1               # only outbid
    assert rep["final_message_drops"] == 1             # edmc only (duplicate NOT dropped)
    assert rep["messages_in_transit"] == 1             # cbba
    assert rep["messages_waiting_in_inbox"] == 1       # auction
    assert rep["duplicate_attempts_suppressed"] == 1
    assert rep["packet_delivery_ratio"] == pytest.approx(2.0 / 4.0)
    assert rep["application_consumption_ratio"] == pytest.approx(1.0 / 2.0)
    assert rep["accounting_identities_valid"] is True
