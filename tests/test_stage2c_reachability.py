"""Stage 2C-2 tests: Neighbor Reachability Monitoring & Local Partition Inference.

Covers all 21+ scenarios from TAAS_PROGRESS/STAGE_2C_2_AUDIT_AND_DESIGN.md:
- Never-discovered neighbors vs lost neighbors
- Physical graph teardown & in-flight packet delivery (10-step rebuild + manual cut)
- Single loss, consecutive loss, high propagation delay, congestion, temporary loss
- Stale-payload newer envelopes, duplicates, out-of-order delayed (Scenario D)
- TTL expiration and HMAC checksum failures
- Continuous recovery (Scenario A), early arrival inside UNREACHABLE residence,
  same-step non-inflation, gap reset (Scenario B), post-gap recovery (Scenario C)
- Intermittent communication and multi-group subset splits
- Tier A / Tier B config validation, I > 1 phase-aligned recovery, Stage 2C-1 parity
- Execution-order invariant (step once per timestep, _rx_this_step cleared after step)
- Zero oracle (`comms.graph`) and zero sibling-AMV access enforcement
"""
import copy
import glob
import os
import sys
import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from comms import CommsMesh
from physics import OceanEnvironment
from simulation import AMV, NeighborReachabilityRecord


def _sample_csv() -> str:
    normal_dir = os.path.join(config.DATASET_PATH, "Normal")
    csvs = sorted(glob.glob(os.path.join(normal_dir, "*.csv")))
    assert csvs, f"No sample Normal CSV found under {normal_dir}"
    return csvs[0]


def _make_amv(amv_id: int, pos, energy: float = 95.0, depth: float = 20.0, ocean_env=None) -> AMV:
    amv = AMV(amv_id, pos, energy, _sample_csv(), ocean_env=ocean_env)
    amv.depth = float(depth)
    return amv


def _enable_reachability(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    assert config.validate_stage2c_config() is True


def _tel_payload(sender: AMV, timestamp: int, seq_num: int = None) -> dict:
    snap = sender.generate_telemetry(current_timestep=timestamp)
    if seq_num is not None:
        sender._telemetry_seq = int(seq_num)
        snap["seq_num"] = int(seq_num)
    return snap


# ── Scenario 1: Never-discovered neighbors ───────────────────────────────────

def test_scenario_01_never_discovered_neighbors(monkeypatch):
    _enable_reachability(monkeypatch)
    solo = _make_amv(0, [100.0, 100.0])

    for t in range(1, 21):
        solo.step_reachability_monitor(t)
        assert solo.neighbor_reachability == {}
        assert solo.get_reachable_neighbors() == set()
        assert solo.get_suspect_neighbors() == set()
        assert solo.get_unreachable_neighbors() == set()
        assert solo.get_local_connectivity_state() == "NO_PEERS_DISCOVERED"
        assert solo.is_locally_partitioned() is False
        assert solo.is_locally_isolated() is False
        assert solo.startup_isolated is (t > config.PARTITION_STARTUP_GRACE_STEPS)


# ── Scenario 2: Discovered neighbors -> unreachable (rebuild & manual cut) ───

@pytest.mark.parametrize("teardown_mode", ["geometry_rebuild", "manual_edge_cut"])
def test_scenario_02_discovered_neighbors_become_unreachable_and_inflight_delivery(monkeypatch, teardown_mode):
    _enable_reachability(monkeypatch)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)

    ocean = OceanEnvironment()
    a0 = _make_amv(0, [100.0, 100.0], depth=20.0, ocean_env=ocean)
    a1 = _make_amv(1, [220.0, 100.0], depth=20.0, ocean_env=ocean)
    a2 = _make_amv(2, [100.0, 220.0], depth=20.0, ocean_env=ocean)
    amvs = [a0, a1, a2]

    mesh = CommsMesh(
        {a.amv_id: tuple(a.position) for a in amvs},
        {a.amv_id: a.depth for a in amvs},
        ocean_env=ocean,
        rng_seed=7,
    )
    for u, v in list(mesh.graph.edges()):
        mesh.graph.edges[u, v]["packet_loss_prob"] = 0.0

    last_rx_on_0 = {1: None, 2: None}
    history_0 = {}

    for t in range(1, 40):
        # Teardown after t=10 telemetry window
        if t == config.FAULT_UPDATE_INTERVAL + 1:  # t = 11 (immediately post t=10 rebuild cadence)
            if teardown_mode == "geometry_rebuild":
                a0.position = np.array([2500.0, 2500.0], dtype=np.float64)
                mesh.rebuild_graph({a.amv_id: tuple(a.position) for a in amvs}, {a.amv_id: a.depth for a in amvs})
                assert list(mesh.graph.neighbors(0)) == []
            else:
                mesh.graph.remove_edges_from([(0, 1), (0, 2)])

        # Step-start delivery + ingest + Step-end broadcast/ingest + step_reachability_monitor
        for rid, env_list in mesh.deliver_envelopes(t, message_types=("telemetry",)).items():
            recv = amvs[rid]
            for env in env_list:
                res = recv.receive_telemetry(
                    env.payload, received_timestep=t, message_id=env.message_id, expires_at=env.expires_at
                )
                if rid == 0 and res.get("accepted"):
                    last_rx_on_0[env.sender_id] = t

        for sender in amvs:
            snap = sender.generate_telemetry(t)
            for nb in list(mesh.graph.neighbors(sender.amv_id)):
                mesh.send_message(sender.amv_id, nb, snap, t, message_type="telemetry")

        for rid, env_list in mesh.deliver_envelopes(t, message_types=("telemetry",)).items():
            recv = amvs[rid]
            for env in env_list:
                res = recv.receive_telemetry(
                    env.payload, received_timestep=t, message_id=env.message_id, expires_at=env.expires_at
                )
                if rid == 0 and res.get("accepted"):
                    last_rx_on_0[env.sender_id] = t

        for amv in amvs:
            amv.step_reachability_monitor(t)

        history_0[t] = {
            "state": a0.get_local_connectivity_state(),
            "part": a0.is_locally_partitioned(),
            "iso": a0.is_locally_isolated(),
            "p1": a0.get_neighbor_reachability(1),
            "p2": a0.get_neighbor_reachability(2),
        }

    # In-flight packets queued at t=10 must still arrive after t=10 teardown (t_last > 10, <= 10 + 5)
    for pid in (1, 2):
        t_last = last_rx_on_0[pid]
        assert t_last is not None
        assert 10 < t_last <= 15

    # Transitions on AMV 0 are anchored strictly to t_last
    t_last_1 = last_rx_on_0[1]
    assert history_0[t_last_1 + 7]["p1"].state == "REACHABLE"
    assert history_0[t_last_1 + 8]["p1"].state == "SUSPECT"
    assert history_0[t_last_1 + 8]["p1"].last_state_change_timestep == t_last_1 + 8
    assert history_0[t_last_1 + 17]["p1"].state == "SUSPECT"
    assert history_0[t_last_1 + 18]["p1"].state == "UNREACHABLE"
    assert history_0[t_last_1 + 18]["p1"].missed_intervals == 18
    assert history_0[t_last_1 + 18]["p1"].link_quality_ewma == pytest.approx(0.8 ** 18, abs=1e-6)

    t_iso = max(last_rx_on_0[1], last_rx_on_0[2]) + 18
    assert history_0[t_iso]["state"] == "ISOLATED"
    assert history_0[t_iso]["part"] is True
    assert history_0[t_iso]["iso"] is True


# ── Scenario 3: One lost packet ──────────────────────────────────────────────

def test_scenario_03_one_lost_packet(monkeypatch):
    _enable_reachability(monkeypatch)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])

    for t in range(1, 11):
        a1.receive_telemetry(_tel_payload(a0, t), received_timestep=t, message_id=f"m{t}")
        a1.step_reachability_monitor(t)

    # Miss t=11
    a1.step_reachability_monitor(11)
    rec11 = a1.get_neighbor_reachability(0)
    assert rec11.state == "REACHABLE"
    assert rec11.missed_intervals == 1
    assert rec11.link_quality_ewma == pytest.approx(0.80)
    assert a1.get_local_connectivity_state() == "CONNECTED"
    assert a1.is_locally_partitioned() is False

    # Resume t=12 with contiguous sequence (note t=11 was never generated in real missed RX)
    # Wait: telemetry seq=11 dropped in transit, seq=12 arrives at t=12
    a0.generate_telemetry(11)
    a1.receive_telemetry(_tel_payload(a0, 12), received_timestep=12, message_id="m12")
    a1.step_reachability_monitor(12)
    rec12 = a1.get_neighbor_reachability(0)
    assert rec12.state == "REACHABLE"
    assert rec12.missed_intervals == 0
    assert rec12.link_quality_ewma == pytest.approx(0.84)
    assert a1.get_local_connectivity_state() == "CONNECTED"


# ── Scenario 4: Consecutive lost packets (7 / 9 / 20) ────────────────────────

def test_scenario_04_consecutive_lost_packets(monkeypatch):
    _enable_reachability(monkeypatch)
    a0 = _make_amv(0, [0.0, 0.0])

    # Warm up each receiver through t=5
    for drops, expected_state, expected_conn, expected_part in [
        (7, "REACHABLE", "CONNECTED", False),
        (9, "SUSPECT", "DEGRADED", False),
        (20, "UNREACHABLE", "ISOLATED", True),
    ]:
        rx = _make_amv(1, [50.0, 0.0])
        a0._telemetry_seq = 0
        for t in range(1, 6):
            rx.receive_telemetry(_tel_payload(a0, t), received_timestep=t, message_id=f"w-{drops}-{t}")
            rx.step_reachability_monitor(t)
        assert rx.get_neighbor_reachability(0).state == "REACHABLE"

        for k in range(1, drops + 1):
            t = 5 + k
            rx.step_reachability_monitor(t)
            rec_mid = rx.get_neighbor_reachability(0)
            if k < 8:
                assert rec_mid.state == "REACHABLE"
            elif k < 18:
                assert rec_mid.state == "SUSPECT"
            else:
                assert rec_mid.state == "UNREACHABLE"

        rec_final = rx.get_neighbor_reachability(0)
        assert rec_final.state == expected_state
        assert rec_final.missed_intervals == drops
        if drops == 7:
            # EWMA = 0.8^7 = 0.2097152, yet remains REACHABLE (proves silence controls SUSPECT)
            assert rec_final.link_quality_ewma == pytest.approx(0.8 ** 7, abs=1e-6)
        assert rx.get_local_connectivity_state() == expected_conn
        assert rx.is_locally_partitioned() is expected_part


# ── Scenario 5: High propagation delay + jitter within OceanEnvironment ──────

def test_scenario_05_high_propagation_delay(monkeypatch):
    _enable_reachability(monkeypatch)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 250.0)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)

    ocean = OceanEnvironment()
    a0 = _make_amv(0, [0.0, 0.0], depth=10.0, ocean_env=ocean)
    a1 = _make_amv(1, [580.0, 0.0], depth=10.0, ocean_env=ocean)
    mesh = CommsMesh({0: tuple(a0.position), 1: tuple(a1.position)}, {0: 10.0, 1: 10.0}, ocean_env=ocean, rng_seed=3)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    for t in range(1, 35):
        snap = a0.generate_telemetry(t)
        mesh.send_message(0, 1, snap, t, message_type="telemetry")
        for env in mesh.deliver_envelopes(t, message_types=("telemetry",)).get(1, []):
            a1.receive_telemetry(env.payload, received_timestep=t, message_id=env.message_id)
        a1.step_reachability_monitor(t)
        assert a1.get_local_connectivity_state() != "ISOLATED"

    rec = a1.get_neighbor_reachability(0)
    assert rec is not None
    assert rec.state == "REACHABLE"
    assert a1.get_local_connectivity_state() == "CONNECTED"
    assert a1.is_locally_partitioned() is False


# ── Scenario 6: Queue congestion (MAX_MESSAGES_PER_LINK=5) ───────────────────

def test_scenario_06_queue_congestion(monkeypatch):
    _enable_reachability(monkeypatch)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0}, rng_seed=5)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    for t in range(1, 6):
        mesh.send_message(0, 1, a0.generate_telemetry(t), t, message_type="telemetry")
        for env in mesh.deliver_envelopes(t, message_types=("telemetry",)).get(1, []):
            a1.receive_telemetry(env.payload, received_timestep=t, message_id=env.message_id)
        a1.step_reachability_monitor(t)

    # Flood link with 5 auction frames per step for 6 steps (< 8), forcing telemetry congestion drops
    for t in range(6, 12):
        for env in mesh.deliver_envelopes(t, message_types=("telemetry",)).get(1, []):
            a1.receive_telemetry(env.payload, received_timestep=t, message_id=env.message_id)
        for k in range(config.MAX_MESSAGES_PER_LINK):
            assert mesh.send_message(0, 1, {"type": "auction", "task_id": k, "bid_value": 0.5}, t) is True
        assert mesh.send_message(0, 1, a0.generate_telemetry(t), t, message_type="telemetry") is False
        a1.step_reachability_monitor(t)
        mesh.deliver_messages(t, message_types=("auction",))

    assert mesh.congestion_drops >= 6
    assert a1.get_neighbor_reachability(0).state == "REACHABLE"
    assert a1.is_locally_partitioned() is False

    # Clear link and deliver clean telemetry
    for t in range(12, 16):
        mesh.send_message(0, 1, a0.generate_telemetry(t), t, message_type="telemetry")
        for env in mesh.deliver_envelopes(t, message_types=("telemetry",)).get(1, []):
            a1.receive_telemetry(env.payload, received_timestep=t, message_id=env.message_id)
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).missed_intervals == 0
    assert a1.get_local_connectivity_state() == "CONNECTED"


# ── Scenario 7: Temporary packet loss ────────────────────────────────────────

def test_scenario_07_temporary_packet_loss(monkeypatch):
    _enable_reachability(monkeypatch)
    # (a) 5-step gap (<8): stays REACHABLE, EWMA reflects dip
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    for t in range(1, 6):
        a1.receive_telemetry(_tel_payload(a0, t), received_timestep=t, message_id=f"a-{t}")
        a1.step_reachability_monitor(t)
    for t in range(6, 11):
        a0.generate_telemetry(t)
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).state == "REACHABLE"
    assert a1.get_neighbor_reachability(0).link_quality_ewma < 0.40

    # (b) 10-step outage (8..17): enters SUSPECT at miss 8, never UNREACHABLE, recovers cleanly on 4 contiguous seqs
    b0 = _make_amv(0, [0.0, 0.0])
    b1 = _make_amv(1, [50.0, 0.0])
    for t in range(1, 6):
        b1.receive_telemetry(_tel_payload(b0, t), received_timestep=t, message_id=f"b-{t}")
        b1.step_reachability_monitor(t)
    for t in range(6, 16):  # 10 misses
        b0.generate_telemetry(t)
        b1.step_reachability_monitor(t)
        assert b1.get_neighbor_reachability(0).state != "UNREACHABLE"
    assert b1.get_neighbor_reachability(0).state == "SUSPECT"
    assert b1.get_local_connectivity_state() == "DEGRADED"
    assert b1.is_locally_partitioned() is False

    # Recover with 4 contiguous receipts (t=16..19); reset EWMA low first to verify EWMA gate
    b1.neighbor_reachability[0].link_quality_ewma = 0.0
    for t in range(16, 20):
        b1.receive_telemetry(_tel_payload(b0, t), received_timestep=t, message_id=f"b-{t}")
        b1.step_reachability_monitor(t)
    rec = b1.get_neighbor_reachability(0)
    assert rec.state == "REACHABLE"
    assert rec.consecutive_recent_receipts == 4
    assert b1.get_local_connectivity_state() == "CONNECTED"


# ── Scenario 8: Delayed newer packet (> cache staleness window) ──────────────

def test_scenario_08_delayed_newer_packet_beyond_cache_staleness(monkeypatch):
    _enable_reachability(monkeypatch)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])

    # Initial packet seq=1 at t=2
    s1 = _tel_payload(a0, 2)
    assert a1.receive_telemetry(s1, received_timestep=2, message_id="m1")["accepted"] is True
    a1.step_reachability_monitor(2)

    # Silence until t=14 (SUSPECT entered at t=10)
    for t in range(3, 15):
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).state == "SUSPECT"

    # Delayed newer packet: generated at t=2 with seq=6 (next seq + 5 gap), arrives at t=15 (age=13 > 10)
    late_newer = _tel_payload(a0, timestamp=2, seq_num=6)
    res = a1.receive_telemetry(late_newer, received_timestep=15, message_id="m6-late")
    a1.step_reachability_monitor(15)

    assert res == {"accepted": False, "reason": "stale", "age": 13, "is_stale": True}
    # Telemetry cache stays unmutated at seq=1, yet liveness watermark & receipt timestamp advance!
    assert a1.neighbor_telemetry[0]["seq_num"] == 1
    rec = a1.get_neighbor_reachability(0)
    assert rec.last_seq_num == 6
    assert rec.last_msg_received_timestep == 15
    assert rec.consecutive_recent_receipts == 1  # gap reset streak to 1
    assert rec.state == "SUSPECT"
    assert a1.is_locally_partitioned() is False


# ── Scenario 9 (Scenario D): Duplicate & out-of-order delayed delivery ───────

def test_scenario_09_scenario_d_duplicate_and_out_of_order_delayed(monkeypatch):
    _enable_reachability(monkeypatch)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])

    # Receive seq=105 first (even as stale-rejected from cache!)
    p105 = _tel_payload(a0, timestamp=1, seq_num=105)
    a1.receive_telemetry(p105, received_timestep=15, message_id="m105")
    a1.step_reachability_monitor(15)
    ewma_15 = a1.get_neighbor_reachability(0).link_quality_ewma
    consec_15 = a1.get_neighbor_reachability(0).consecutive_recent_receipts

    # Duplicate by message_id and duplicate seq with new message_id must both fail without liveness refresh
    assert a1.receive_telemetry(p105, received_timestep=18, message_id="m105")["reason"] == "duplicate"
    assert a1.receive_telemetry(copy.deepcopy(p105), received_timestep=18, message_id="m105-dup")["reason"] == "duplicate"

    # Out-of-order delayed seq=103 after seq=105 must be rejected even though cache lacks 105!
    p103 = _tel_payload(a0, timestamp=10, seq_num=103)
    res_ooo = a1.receive_telemetry(p103, received_timestep=18, message_id="m103")
    assert res_ooo == {"accepted": False, "reason": "out_of_order"}

    # Right after rejected duplicate/out-of-order calls, liveness & streak remain untouched
    rec_pre = a1.get_neighbor_reachability(0)
    assert rec_pre.last_seq_num == 105
    assert rec_pre.last_msg_received_timestep == 15
    assert rec_pre.consecutive_recent_receipts == consec_15
    assert rec_pre.link_quality_ewma == pytest.approx(ewma_15)

    # Stepping monitor at t=18 treats t=18 as silence despite rejected packets arriving
    a1.step_reachability_monitor(18)
    rec = a1.get_neighbor_reachability(0)
    assert rec.last_seq_num == 105
    assert rec.last_msg_received_timestep == 15
    assert rec.missed_intervals == 1
    assert rec.consecutive_recent_receipts == 0
    assert rec.link_quality_ewma < ewma_15


# ── Scenario 10: TTL expiration ──────────────────────────────────────────────

def test_scenario_10_ttl_expiration(monkeypatch):
    _enable_reachability(monkeypatch)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 500.0)

    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [200.0, 0.0])
    mesh = CommsMesh({0: (0.0, 0.0), 1: (200.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    # Latency > 1000ms (>10 steps) exceeds ttl_steps=10 -> expired drop at CommsMesh
    assert mesh.send_message(0, 1, a0.generate_telemetry(1), 1, size_bits=600, ttl_steps=10, message_type="telemetry")
    assert mesh.deliver_envelopes(20, message_types=("telemetry",)) == {}
    assert mesh.get_telemetry_metrics()["expired_drops"] == 1
    assert a1.neighbor_reachability == {}

    # Defense-in-depth direct check: expired envelope passed directly must be rejected cleanly
    snap2 = _tel_payload(a0, 5, seq_num=2)
    res_direct = a1.receive_telemetry(snap2, received_timestep=12, message_id="direct-exp", expires_at=10)
    assert res_direct == {"accepted": False, "reason": "expired"}
    assert a1.neighbor_reachability == {}
    assert a1.on_valid_telemetry_liveness(0, 12, 2, 5, expires_at=10) is False


# ── Scenario 11: Invalid checksum ────────────────────────────────────────────

def test_scenario_11_invalid_checksum(monkeypatch):
    _enable_reachability(monkeypatch)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [100.0, 0.0])
    mesh = CommsMesh({0: (0.0, 0.0), 1: (100.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    snap = a0.generate_telemetry(1)
    assert mesh.send_message(0, 1, snap, 1, message_type="telemetry")
    mesh._message_queue[0].payload["energy"] = 1.0  # tamper after HMAC signing
    assert mesh.deliver_envelopes(5, message_types=("telemetry",)) == {}
    assert mesh.get_telemetry_metrics()["checksum_invalid_drops"] == 1
    assert a1.neighbor_reachability == {}

    # Direct tampered payload & explicit checksum_valid=False must not update liveness
    bad_payload = copy.deepcopy(snap)
    bad_payload["checksum"] = "0" * 64
    assert a1.receive_telemetry(bad_payload, received_timestep=5, message_id="bad-sig") == {
        "accepted": False,
        "reason": "checksum_invalid",
    }
    assert a1.on_valid_telemetry_liveness(0, 5, 2, 5, checksum_valid=False) is False
    assert a1.neighbor_reachability == {}


# ── Scenario 12: Scenario A continuous recovery, Early Arrival, Same-step ───

def test_scenario_12_scenario_a_early_arrival_and_same_step_non_inflation(monkeypatch):
    _enable_reachability(monkeypatch)

    # (a) Scenario A: Post-residence contiguous recovery (119, 120, 121, 122) at t=35..38
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    a1.receive_telemetry(_tel_payload(a0, 10, seq_num=100), received_timestep=10, message_id="init-10")
    a1.step_reachability_monitor(10)
    for t in range(11, 29):  # 18 silent steps -> UNREACHABLE at t=28
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).state == "UNREACHABLE"
    assert a1.get_neighbor_reachability(0).last_state_change_timestep == 28

    for step, seq in [(35, 119), (36, 120), (37, 121), (38, 122)]:
        a1.receive_telemetry(_tel_payload(a0, step, seq_num=seq), received_timestep=step, message_id=f"r-{seq}")
        a1.step_reachability_monitor(step)
        rec = a1.get_neighbor_reachability(0)
        if step < 38:
            assert rec.state == "SUSPECT"
        else:
            assert rec.state == "REACHABLE"
            assert rec.consecutive_recent_receipts == 4
            assert rec.link_quality_ewma >= config.LINK_QUALITY_RECOVER_THRESHOLD
            assert rec.last_state_change_timestep == 38
    assert a1.get_local_connectivity_state() == "CONNECTED"

    # (b) Early arrival 1 step after entering UNREACHABLE (t_u=28, packets at t=29..34)
    b0 = _make_amv(0, [0.0, 0.0])
    b1 = _make_amv(1, [50.0, 0.0])
    b1.receive_telemetry(_tel_payload(b0, 10, seq_num=100), received_timestep=10, message_id="e-init")
    b1.step_reachability_monitor(10)
    for t in range(11, 29):
        b1.step_reachability_monitor(t)
    assert b1.get_neighbor_reachability(0).state == "UNREACHABLE"
    assert b1.get_neighbor_reachability(0).last_state_change_timestep == 28

    expected_early = {
        29: ("UNREACHABLE", 1, 28, "ISOLATED"),
        30: ("UNREACHABLE", 2, 28, "ISOLATED"),
        31: ("SUSPECT", 3, 31, "DEGRADED"),
        32: ("SUSPECT", 4, 31, "DEGRADED"),
        33: ("SUSPECT", 5, 31, "DEGRADED"),
        34: ("REACHABLE", 6, 34, "CONNECTED"),
    }
    for t_step, (exp_st, exp_consec, exp_chg, exp_conn) in expected_early.items():
        seq = 100 + (t_step - 28)
        b1.receive_telemetry(_tel_payload(b0, t_step, seq_num=seq), received_timestep=t_step, message_id=f"e-{seq}")
        b1.step_reachability_monitor(t_step)
        rec = b1.get_neighbor_reachability(0)
        assert rec.state == exp_st
        assert rec.consecutive_recent_receipts == exp_consec
        assert rec.last_state_change_timestep == exp_chg
        assert b1.get_local_connectivity_state() == exp_conn

    # (c) Multiple contiguous packets in the SAME timestep must NOT inflate streak or EWMA twice
    c0 = _make_amv(0, [0.0, 0.0])
    c1 = _make_amv(1, [50.0, 0.0])
    c1.receive_telemetry(_tel_payload(c0, 10, seq_num=100), received_timestep=10, message_id="s-init")
    c1.step_reachability_monitor(10)
    for t in range(11, 29):
        c1.step_reachability_monitor(t)
    c1.neighbor_reachability[0].link_quality_ewma = 0.0
    # Two valid contiguous post-outage packets arrive together at t=35
    c1.receive_telemetry(_tel_payload(c0, 34, seq_num=101), received_timestep=35, message_id="s-101")
    c1.receive_telemetry(_tel_payload(c0, 35, seq_num=102), received_timestep=35, message_id="s-102")
    c1.step_reachability_monitor(35)
    rec_same = c1.get_neighbor_reachability(0)
    assert rec_same.last_seq_num == 102
    assert rec_same.consecutive_recent_receipts == 1  # only 1 timestep credit, not 2
    assert rec_same.link_quality_ewma == pytest.approx(0.20)


# ── Scenario 12b: Scenarios B & C — Sequence gap resets streak ───────────────

def test_scenario_12b_scenarios_b_and_c_sequence_gap_recovery(monkeypatch):
    _enable_reachability(monkeypatch)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])

    # Enter UNREACHABLE at t=28 (last_seq=90)
    a1.receive_telemetry(_tel_payload(a0, 10, seq_num=90), received_timestep=10, message_id="b-init")
    a1.step_reachability_monitor(10)
    for t in range(11, 29):
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).state == "UNREACHABLE"

    # Scenario B: Receive 101, 102, 105, 106 across t=35..38 -> gap at 105 resets streak!
    for t_step, seq, exp_consec in [(35, 101, 1), (36, 102, 2), (37, 105, 1), (38, 106, 2)]:
        a1.receive_telemetry(_tel_payload(a0, t_step, seq_num=seq), received_timestep=t_step, message_id=f"b-{seq}")
        a1.step_reachability_monitor(t_step)
        rec = a1.get_neighbor_reachability(0)
        assert rec.consecutive_recent_receipts == exp_consec
        assert rec.last_seq_num == seq
        assert rec.state == "SUSPECT"

    # Even with ewma >= 0.55 and res >= 3 at t=38, gap blocked REACHABLE!
    assert a1.get_neighbor_reachability(0).link_quality_ewma >= config.LINK_QUALITY_RECOVER_THRESHOLD
    assert a1.get_local_connectivity_state() == "DEGRADED"

    # Scenario C (path 1): continuing with 107, 108 completes streak 105..108 -> REACHABLE on 108
    a1.receive_telemetry(_tel_payload(a0, 39, seq_num=107), received_timestep=39, message_id="b-107")
    a1.step_reachability_monitor(39)
    assert a1.get_neighbor_reachability(0).state == "SUSPECT"
    assert a1.get_neighbor_reachability(0).consecutive_recent_receipts == 3

    a1.receive_telemetry(_tel_payload(a0, 40, seq_num=108), received_timestep=40, message_id="b-108")
    a1.step_reachability_monitor(40)
    assert a1.get_neighbor_reachability(0).state == "REACHABLE"
    assert a1.get_neighbor_reachability(0).consecutive_recent_receipts == 4
    assert a1.get_local_connectivity_state() == "CONNECTED"

    # Scenario C (path 2): fresh gap before 107 -> requires full contiguous 107, 108, 109, 110
    d0 = _make_amv(0, [0.0, 0.0])
    d1 = _make_amv(1, [50.0, 0.0])
    d1.receive_telemetry(_tel_payload(d0, 10, seq_num=90), received_timestep=10, message_id="d-init")
    d1.step_reachability_monitor(10)
    for t in range(11, 29):
        d1.step_reachability_monitor(t)
    for t_step, seq in [(35, 101), (36, 102), (37, 104), (38, 105)]:  # gap before 104
        d1.receive_telemetry(_tel_payload(d0, t_step, seq_num=seq), received_timestep=t_step, message_id=f"d-{seq}")
        d1.step_reachability_monitor(t_step)
    assert d1.get_neighbor_reachability(0).state == "SUSPECT"
    # Second gap to 107, then 108, 109, 110 -> recovers on 110
    for t_step, seq in [(39, 107), (40, 108), (41, 109), (42, 110)]:
        d1.receive_telemetry(_tel_payload(d0, t_step, seq_num=seq), received_timestep=t_step, message_id=f"d-{seq}")
        d1.step_reachability_monitor(t_step)
        assert d1.get_neighbor_reachability(0).state == ("REACHABLE" if seq == 110 else "SUSPECT")


# ── Scenario 13: Intermittent communication ────────────────────────────────────

def test_scenario_13_intermittent_communication(monkeypatch):
    _enable_reachability(monkeypatch)

    # (a) Post-outage repeating 1 delivered / 5 dropped: stays pinned in SUSPECT, zero flapping
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    a1.receive_telemetry(_tel_payload(a0, 10), received_timestep=10, message_id="i-init")
    a1.step_reachability_monitor(10)
    for t in range(11, 29):
        a0.generate_telemetry(t)
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).state == "UNREACHABLE"

    # First arrival at t=35 puts link in SUSPECT; subsequent 1-in-6 cycle must stay SUSPECT
    t_cur = 35
    for cycle in range(5):
        a1.receive_telemetry(_tel_payload(a0, t_cur), received_timestep=t_cur, message_id=f"cyc-{cycle}")
        a1.step_reachability_monitor(t_cur)
        assert a1.get_neighbor_reachability(0).state == "SUSPECT"
        t_cur += 1
        for _ in range(5):
            a0.generate_telemetry(t_cur)
            a1.step_reachability_monitor(t_cur)
            assert a1.get_neighbor_reachability(0).state == "SUSPECT"
            assert a1.get_local_connectivity_state() == "DEGRADED"
            t_cur += 1

    # (b) Healthy repeating 1 delivered / 5 dropped: gap 6 < 8 keeps REACHABLE, EWMA dips < 0.30
    b0 = _make_amv(0, [0.0, 0.0])
    b1 = _make_amv(1, [50.0, 0.0])
    t_cur = 1
    for cycle in range(8):
        b1.receive_telemetry(_tel_payload(b0, t_cur), received_timestep=t_cur, message_id=f"h-{cycle}")
        b1.step_reachability_monitor(t_cur)
        assert b1.get_neighbor_reachability(0).state == "REACHABLE"
        t_cur += 1
        for _ in range(5):
            b0.generate_telemetry(t_cur)
            b1.step_reachability_monitor(t_cur)
            assert b1.get_neighbor_reachability(0).state == "REACHABLE"
            t_cur += 1
    assert b1.get_neighbor_reachability(0).link_quality_ewma < 0.30


# ── Scenario 14: Multi-group subset split (local inference) ──────────────────

def test_scenario_14_multi_group_subset_split(monkeypatch):
    _enable_reachability(monkeypatch)
    amvs = [_make_amv(i, [100.0 + i * 20.0, 100.0]) for i in range(4)]

    # Phase 1: all connected through t=10
    for t in range(1, 11):
        for s in amvs:
            snap = s.generate_telemetry(t)
            for r in amvs:
                if r.amv_id != s.amv_id:
                    r.receive_telemetry(snap, received_timestep=t, message_id=f"c-{s.amv_id}-{r.amv_id}-{t}")
        for a in amvs:
            a.step_reachability_monitor(t)
    assert amvs[0].get_local_connectivity_state() == "CONNECTED"

    # Phase 2: split {0, 1} from {2, 3} for 18 steps
    groups = ({0, 1}, {2, 3})
    for t in range(11, 29):
        for g in groups:
            for sid in g:
                snap = amvs[sid].generate_telemetry(t)
                for rid in g:
                    if rid != sid:
                        amvs[rid].receive_telemetry(snap, received_timestep=t, message_id=f"s-{sid}-{rid}-{t}")
        for a in amvs:
            a.step_reachability_monitor(t)

    assert amvs[0].get_reachable_neighbors() == {1}
    assert amvs[0].get_unreachable_neighbors() == {2, 3}
    assert amvs[0].get_local_connectivity_state() == "DEGRADED"
    assert amvs[0].is_locally_partitioned() is True
    assert amvs[0].is_locally_isolated() is False
    assert amvs[2].get_reachable_neighbors() == {3}
    assert amvs[2].get_unreachable_neighbors() == {0, 1}


# ── Scenarios 15, 16, 17: Validation, Feature-Disabled Safety & I > 1 ────────

@pytest.mark.parametrize(
    "overrides",
    [
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": False, "TYPED_INBOX_ENABLED": True},
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": True, "TYPED_INBOX_ENABLED": False},
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_INTERVAL_STEPS": 5, "PARTITION_STARTUP_GRACE_STEPS": 12},
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "COMM_JITTER_MS": 800.0, "PARTITION_STARTUP_GRACE_STEPS": 12},
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_INTERVAL_STEPS": 5, "REACHABILITY_SUSPECT_STEPS": 8},
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "REACHABILITY_RECOVERY_STREAK": 3, "REACHABILITY_MIN_RESIDENCE_STEPS": 3},
        {"NEIGHBOR_REACHABILITY_ENABLED": True, "TELEMETRY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "REACHABILITY_UNREACHABLE_STEPS": 5, "REACHABILITY_SUSPECT_STEPS": 4},
    ],
)
def test_scenario_15_16_17a_active_validation_failures(monkeypatch, overrides):
    for k, v in overrides.items():
        monkeypatch.setattr(config, k, v)
    with pytest.raises(ValueError):
        config.validate_stage2c_config()


def test_scenario_17b_feature_disabled_protects_existing_configs(monkeypatch):
    # Config combinations that fail when NEIGHBOR_REACHABILITY_ENABLED=True MUST remain valid when False
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", False)
    monkeypatch.setattr(config, "TELEMETRY_INTERVAL_STEPS", 5)
    monkeypatch.setattr(config, "REACHABILITY_SUSPECT_STEPS", 8)
    monkeypatch.setattr(config, "PARTITION_STARTUP_GRACE_STEPS", 12)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 800.0)
    assert config.validate_stage2c_config() is True


@pytest.mark.parametrize(
    "overrides,match_pattern",
    [
        ({"NEIGHBOR_REACHABILITY_ENABLED": False, "LINK_QUALITY_EWMA_ALPHA": 0.0}, "LINK_QUALITY_EWMA_ALPHA"),
        ({"NEIGHBOR_REACHABILITY_ENABLED": False, "REACHABILITY_MIN_RESIDENCE_STEPS": -1}, "REACHABILITY_MIN_RESIDENCE_STEPS"),
        ({"NEIGHBOR_REACHABILITY_ENABLED": "true"}, "NEIGHBOR_REACHABILITY_ENABLED must be a bool"),
        ({"NEIGHBOR_REACHABILITY_ENABLED": 1}, "NEIGHBOR_REACHABILITY_ENABLED must be a bool"),
    ],
)
def test_tier_a_standalone_reachability_validation_rejects_invalid(monkeypatch, overrides, match_pattern):
    for k, v in overrides.items():
        monkeypatch.setattr(config, k, v)
    with pytest.raises(ValueError, match=match_pattern):
        config.validate_stage2c_config()


def test_tier_b_rejects_min_residence_exceeding_suspect(monkeypatch):
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    monkeypatch.setattr(config, "REACHABILITY_SUSPECT_STEPS", 8)
    monkeypatch.setattr(config, "REACHABILITY_MIN_RESIDENCE_STEPS", 9)
    with pytest.raises(ValueError, match="REACHABILITY_MIN_RESIDENCE_STEPS.*REACHABILITY_SUSPECT_STEPS"):
        config.validate_stage2c_config()


@pytest.mark.parametrize("bad_ttl", [18, 20])
def test_tier_b_ttl_boundary_validation(monkeypatch, bad_ttl):
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "REACHABILITY_UNREACHABLE_STEPS", 18)
    monkeypatch.setattr(config, "TELEMETRY_TTL_STEPS", bad_ttl)
    with pytest.raises(ValueError, match="REACHABILITY_UNREACHABLE_STEPS.*TELEMETRY_TTL_STEPS"):
        config.validate_stage2c_config()


def test_tier_b_ttl_boundary_accepts_valid_config(monkeypatch):
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_TTL_STEPS", 10)
    monkeypatch.setattr(config, "REACHABILITY_UNREACHABLE_STEPS", 18)
    assert config.validate_stage2c_config() is True

    # Strictly above equal TTL boundary also passes
    monkeypatch.setattr(config, "TELEMETRY_TTL_STEPS", 18)
    monkeypatch.setattr(config, "REACHABILITY_UNREACHABLE_STEPS", 19)
    assert config.validate_stage2c_config() is True


def test_same_timestep_recovery_boundary_at_streak_threshold(monkeypatch):
    _enable_reachability(monkeypatch)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])

    # Warm up t=1..10 -> miss 8 steps t=11..18 -> SUSPECT entered at t=18 (ewma = 0.8^8 = 0.16777216)
    for t in range(1, 11):
        assert a1.receive_telemetry(_tel_payload(a0, t), received_timestep=t, message_id=f"rb-{t}")["accepted"] is True
        a1.step_reachability_monitor(t)
    for t in range(11, 19):
        a0.generate_telemetry(t)
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).state == "SUSPECT"
    assert a1.get_neighbor_reachability(0).last_state_change_timestep == 18

    # Advance 2 contiguous steps (t=19, 20): streak=2, ewma=0.46737
    for t in (19, 20):
        assert a1.receive_telemetry(_tel_payload(a0, t), received_timestep=t, message_id=f"rb-{t}")["accepted"] is True
        a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).consecutive_recent_receipts == 2

    # At t=21 (res = 21 - 18 = 3 >= 3): deliver TWO contiguous packets N=21 and N+1=22 in same timestep
    r_n = a1.receive_telemetry(_tel_payload(a0, 20, seq_num=21), received_timestep=21, message_id="rb-21-n")
    r_n1 = a1.receive_telemetry(_tel_payload(a0, 21, seq_num=22), received_timestep=21, message_id="rb-21-n1")
    assert r_n["accepted"] is True
    assert r_n1["accepted"] is True
    ewma_before_second = 0.20 * 1.0 + 0.80 * (0.20 * 1.0 + 0.80 * (0.20 * 1.0 + 0.80 * (0.8 ** 8)))
    assert ewma_before_second >= config.LINK_QUALITY_RECOVER_THRESHOLD

    rec_mid = a1.get_neighbor_reachability(0)
    assert rec_mid.last_seq_num == 22
    assert rec_mid.last_msg_received_timestep == 21
    assert rec_mid.consecutive_recent_receipts == 3  # N brought 2->3; N+1 must NOT inflate 3->4
    assert rec_mid.link_quality_ewma == pytest.approx(ewma_before_second, abs=1e-9)
    assert rec_mid.state == "SUSPECT"

    a1.step_reachability_monitor(21)
    assert a1.get_neighbor_reachability(0).state == "SUSPECT"
    assert a1.get_neighbor_reachability(0).consecutive_recent_receipts == 3

    # Subsequent timestep t=22: deliver N+2=23 -> streak reaches 4, transitions to REACHABLE
    assert a1.receive_telemetry(_tel_payload(a0, 22, seq_num=23), received_timestep=22, message_id="rb-22")["accepted"] is True
    a1.step_reachability_monitor(22)
    rec_done = a1.get_neighbor_reachability(0)
    assert rec_done.state == "REACHABLE"
    assert rec_done.consecutive_recent_receipts == 4
    assert rec_done.last_state_change_timestep == 22

    # Explicit RECOVERY_STREAK=5 check starting directly at streak=3 prior to [N, N+1] same-step pair
    monkeypatch.setattr(config, "REACHABILITY_RECOVERY_STREAK", 5)
    b0 = _make_amv(0, [0.0, 0.0])
    b1 = _make_amv(1, [50.0, 0.0])
    for t in range(1, 11):
        b1.receive_telemetry(_tel_payload(b0, t), received_timestep=t, message_id=f"r5-{t}")
        b1.step_reachability_monitor(t)
    for t in range(11, 19):
        b0.generate_telemetry(t)
        b1.step_reachability_monitor(t)
    for t in (19, 20, 21):
        b1.receive_telemetry(_tel_payload(b0, t), received_timestep=t, message_id=f"r5-{t}")
        b1.step_reachability_monitor(t)
    rec_pre5 = b1.get_neighbor_reachability(0)
    assert rec_pre5.state == "SUSPECT"
    assert rec_pre5.consecutive_recent_receipts == 3
    assert rec_pre5.link_quality_ewma >= config.LINK_QUALITY_RECOVER_THRESHOLD
    assert (22 - rec_pre5.last_state_change_timestep) >= config.REACHABILITY_MIN_RESIDENCE_STEPS

    b1.receive_telemetry(_tel_payload(b0, 21, seq_num=22), received_timestep=22, message_id="r5-22a")
    b1.receive_telemetry(_tel_payload(b0, 22, seq_num=23), received_timestep=22, message_id="r5-22b")
    b1.step_reachability_monitor(22)
    rec_mid5 = b1.get_neighbor_reachability(0)
    assert rec_mid5.last_seq_num == 23
    assert rec_mid5.consecutive_recent_receipts == 4  # incremented once (3->4), NOT twice (3->5)
    assert rec_mid5.state == "SUSPECT"

    b1.receive_telemetry(_tel_payload(b0, 23, seq_num=24), received_timestep=23, message_id="r5-23")
    b1.step_reachability_monitor(23)
    assert b1.get_neighbor_reachability(0).consecutive_recent_receipts == 5
    assert b1.get_neighbor_reachability(0).state == "REACHABLE"


def test_scenario_17c_phase_aligned_non_unit_interval_i_equals_5(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_INTERVAL_STEPS", 5)
    monkeypatch.setattr(config, "PARTITION_STARTUP_GRACE_STEPS", 15)
    monkeypatch.setattr(config, "REACHABILITY_SUSPECT_STEPS", 12)
    monkeypatch.setattr(config, "REACHABILITY_UNREACHABLE_STEPS", 24)
    assert config.validate_stage2c_config() is True

    # Delay = 3 -> transmissions at t=5,10,15,20 arrive at t=8,13,18,23 (never t % 5 == 0)
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    # Initial contact at t=8
    a1.receive_telemetry(_tel_payload(a0, 5), received_timestep=8, message_id="i5-1")
    a1.step_reachability_monitor(8)
    for t in range(9, 13):
        a1.step_reachability_monitor(t)
    # Must NOT have wiped consecutive_recent_receipts at t=10!
    assert a1.get_neighbor_reachability(0).consecutive_recent_receipts == 1
    assert a1.get_neighbor_reachability(0).missed_intervals == 0

    for idx, (t_tx, t_rx) in enumerate([(10, 13), (15, 18), (20, 23)], start=2):
        a1.receive_telemetry(_tel_payload(a0, t_tx), received_timestep=t_rx, message_id=f"i5-{idx}")
        for t in range(t_rx, t_rx + 5):
            a1.step_reachability_monitor(t)
    assert a1.get_neighbor_reachability(0).consecutive_recent_receipts == 4
    assert a1.get_neighbor_reachability(0).missed_intervals == 0


# ── Scenarios 18, 19, 20: Flag Independence, Execution Order & Full Parity ───

def test_scenario_18_standalone_independence_and_bit_for_bit_parity(monkeypatch):
    import main as main_module

    # Stage 2C-1 PARTITION_AWARE_ENABLED contract MUST remain untouched
    monkeypatch.setattr(config, "PARTITION_AWARE_ENABLED", True)
    monkeypatch.setattr(config, "DECENTRALIZED_COORD_ENABLED", False)
    monkeypatch.setattr(config, "LOCAL_TASK_STATE_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    with pytest.raises(ValueError, match="PARTITION_AWARE_ENABLED=True"):
        config.validate_stage2c_config()

    monkeypatch.setattr(config, "PARTITION_AWARE_ENABLED", False)
    monkeypatch.setattr(config, "LOCAL_TASK_STATE_ENABLED", False)
    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "STRESS_SCENARIO", "none")
    monkeypatch.setattr(config, "FIXED_SEED", 42)
    monkeypatch.setattr(config, "SIMULATION_TIMESTEPS", 30)
    monkeypatch.setattr(config, "LIVE_VIZ_ENABLED", False)
    monkeypatch.setattr(config, "SAVE_PLOTS", False)
    monkeypatch.setattr(config, "TELEMETRY_LOG_PATH", None)
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)

    # Baseline: Stage 2B telemetry ON, reachability OFF
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False)
    res_off = main_module.main()
    assert all(len(a.neighbor_reachability) == 0 for a in res_off["amvs"])

    # Standalone Stage 2C-2: NEIGHBOR_REACHABILITY_ENABLED=True with DECENTRALIZED_COORD_ENABLED=False
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    call_steps = []
    orig_monitor = AMV.step_reachability_monitor

    def spied_monitor(self, current_timestep: int):
        call_steps.append((self.amv_id, int(current_timestep)))
        orig_monitor(self, current_timestep)
        assert self._rx_this_step == set()

    monkeypatch.setattr(AMV, "step_reachability_monitor", spied_monitor)
    res_on = main_module.main()

    # Exact bit-for-bit mission & comms parity
    assert res_on["tasks_completed_count"] == res_off["tasks_completed_count"]
    assert res_on["completion_timestamps"] == res_off["completion_timestamps"]
    assert res_on["telemetry_log"] == res_off["telemetry_log"]
    assert res_on["communication_metrics"] == res_off["communication_metrics"]
    assert res_on["telemetry_metrics"] == res_off["telemetry_metrics"]
    for a_off, a_on in zip(res_off["amvs"], res_on["amvs"]):
        assert a_on.fsm_transitions == a_off.fsm_transitions
        assert np.allclose(a_on.position, a_off.position)
        assert a_on.energy == pytest.approx(a_off.energy)

    # Verify monitor ran strictly once per timestep per AMV, and populated reachability passively
    steps_per_amv = {}
    for aid, t_step in call_steps:
        steps_per_amv.setdefault(aid, []).append(t_step)
    assert len(steps_per_amv) == config.N_AMVS
    for aid, ts in steps_per_amv.items():
        assert ts == list(range(1, len(ts) + 1))  # strictly once per step, monotonic
    assert any(len(a.neighbor_reachability) > 0 for a in res_on["amvs"])


def test_scenario_19_legacy_comms_mode_untouched(monkeypatch):
    import main as main_module

    monkeypatch.setattr(config, "FIXED_SEED", 42)
    monkeypatch.setattr(config, "SIMULATION_TIMESTEPS", 20)
    monkeypatch.setattr(config, "LIVE_VIZ_ENABLED", False)
    monkeypatch.setattr(config, "SAVE_PLOTS", False)
    monkeypatch.setattr(config, "TELEMETRY_LOG_PATH", None)
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", False)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", False)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False)
    res = main_module.main()
    assert all(len(a.neighbor_reachability) == 0 for a in res["amvs"])
    assert all(a.get_local_connectivity_state() == "NO_PEERS_DISCOVERED" for a in res["amvs"])


# ── Scenario 21: Zero oracle & zero sibling-AMV access enforcement ───────────

def test_scenario_21_zero_oracle_and_no_sibling_amv_access(monkeypatch):
    _enable_reachability(monkeypatch)
    a0 = _make_amv(0, [100.0, 100.0])
    a1 = _make_amv(1, [140.0, 100.0])

    # Trap comms.graph and sibling a1 attributes: a0 reachability logic must never touch either
    class _TrapOracle:
        def __getattr__(self, name):
            raise AssertionError(f"Global oracle accessed unexpectedly: {name}")

    mesh = CommsMesh({0: tuple(a0.position), 1: tuple(a1.position)}, {0: 20.0, 1: 20.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    snap = a1.generate_telemetry(1)
    assert mesh.send_message(1, 0, snap, 1, message_type="telemetry")
    envs = mesh.deliver_envelopes(2, message_types=("telemetry",)).get(0, [])
    assert len(envs) == 1

    # Poison sibling reference and mesh.graph before invoking AMV reachability methods
    monkeypatch.setattr(mesh, "graph", _TrapOracle())
    a1.neighbor_reachability = _TrapOracle()

    res = a0.receive_telemetry(envs[0].payload, received_timestep=2, message_id=envs[0].message_id)
    assert res["accepted"] is True
    a0.step_reachability_monitor(2)

    rec_copy = a0.get_neighbor_reachability(1)
    assert isinstance(rec_copy, NeighborReachabilityRecord)
    assert rec_copy.state == "REACHABLE"
    # Mutating returned clone must NOT affect AMV internal state
    rec_copy.state = "UNREACHABLE"
    rec_copy.last_seq_num = 999
    assert a0.get_neighbor_reachability(1).state == "REACHABLE"
    assert a0.get_neighbor_reachability(1).last_seq_num == 1
