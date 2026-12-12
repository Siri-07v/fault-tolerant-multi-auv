"""Step 2B-3 tests: decentralized telemetry generation, CommsMesh transport,
receiver-side caches with staleness/out-of-order/duplicate guards, typed
non-destructive delivery, telemetry metrics, and SmartCom compatibility."""
import copy
import glob
import os
import random
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from comms import CommsMesh
from simulation import AMV, Task


def _sample_csv() -> str:
    normal_dir = os.path.join(config.DATASET_PATH, "Normal")
    csvs = sorted(glob.glob(os.path.join(normal_dir, "*.csv")))
    assert csvs, f"No sample Normal CSV found under {normal_dir}"
    return csvs[0]


def _make_amv(amv_id: int, pos, energy: float = 95.0, depth: float = 20.0) -> AMV:
    amv = AMV(amv_id, pos, energy, _sample_csv())
    amv.depth = float(depth)
    return amv


def test_telemetry_generation_and_comms_reception(monkeypatch):
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "COMM_JITTER_MS", 0.0)

    a0 = _make_amv(0, [100.0, 100.0], energy=88.5, depth=25.0)
    a1 = _make_amv(1, [140.0, 100.0], energy=92.0, depth=25.0)
    task = Task(7, [200.0, 200.0], priority_weight=1.1)
    a0.assigned_task = task
    a0.enter_reaching(reason="assigned", timestep=2)
    a0.move_toward_task(current_timestep=2)

    mesh = CommsMesh({0: tuple(a0.position), 1: tuple(a1.position)}, {0: a0.depth, 1: a1.depth}, rng_seed=1)
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    snap = a0.generate_telemetry(current_timestep=3)
    snap_copy = copy.deepcopy(snap)
    assert snap["type"] == "telemetry"
    assert snap["amv_id"] == 0
    assert snap["timestamp"] == 3
    assert snap["seq_num"] == 1
    assert snap["assigned_task_id"] == 7
    assert snap["fsm_state"] == config.FSM_REACHING
    assert len(snap["position"]) == 2 and len(snap["velocity"]) == 2

    # Zero packet loss -> queued with ~40m / 1500m/s = 26.7ms -> 1 step delay (delivery_at = 4)
    assert mesh.send_message(0, 1, snap, current_timestep=3, message_type="telemetry") is True
    assert snap == snap_copy  # send_message did not mutate caller snapshot
    assert mesh.deliver_envelopes(3, message_types=("telemetry",)) == {}
    assert a1.is_neighbor_telemetry_stale(0, current_timestep=3) is True

    delivered = mesh.deliver_envelopes(4, message_types=("telemetry",))
    assert len(delivered.get(1, [])) == 1
    env = delivered[1][0]
    res = a1.receive_telemetry(env.payload, received_timestep=4, message_id=env.message_id)
    assert res["accepted"] is True
    assert res["age"] == 1
    assert res["is_stale"] is False

    entry = a1.get_neighbor_telemetry(0, current_timestep=4)
    assert entry is not None
    assert entry["seq_num"] == 1
    assert entry["msg_timestamp"] == 3
    assert entry["last_received_timestep"] == 4
    assert entry["telemetry"]["assigned_task_id"] == 7

    metrics = mesh.get_telemetry_metrics()
    assert metrics["tx_attempts"] == 1
    assert metrics["queued"] == 1
    assert metrics["delivered"] == 1
    assert metrics["queued_bits"] == config.TELEMETRY_MSG_BITS
    assert metrics["delivered_bits"] == config.TELEMETRY_MSG_BITS


def test_telemetry_packet_loss_and_out_of_range(monkeypatch):
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)

    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    a2 = _make_amv(2, [5000.0, 0.0])

    mesh = CommsMesh(
        {0: tuple(a0.position), 1: tuple(a1.position), 2: tuple(a2.position)},
        {0: 10.0, 1: 10.0, 2: 10.0},
    )
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 1.0  # force probabilistic packet loss

    snap = a0.generate_telemetry(1)
    assert mesh.send_message(0, 1, snap, current_timestep=1, message_type="telemetry") is False
    assert mesh.send_message(0, 2, snap, current_timestep=1, message_type="telemetry") is False

    assert a1.get_neighbor_telemetry(0, current_timestep=1) is None
    assert a1.is_neighbor_telemetry_stale(0, current_timestep=1) is True
    assert a2.get_neighbor_telemetry(0, current_timestep=1) is None

    tm = mesh.get_telemetry_metrics()
    assert tm["tx_attempts"] == 2
    assert tm["queued"] == 0
    assert tm["delivered"] == 0
    assert tm["packet_loss_drops"] == 1
    assert tm["out_of_range_drops"] == 1


def test_delayed_and_stale_neighbor_detection(monkeypatch):
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 1200.0)
    monkeypatch.setattr(config, "TELEMETRY_MSG_BITS", 600)
    monkeypatch.setattr(config, "COMM_PROCESSING_DELAY_MS", 0.0)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)
    monkeypatch.setattr(config, "TELEMETRY_STALENESS_WINDOW", 4)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", False)

    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [150.0, 0.0])
    # prop = 100ms, ser = 600/1200*1000 = 500ms -> 600ms -> 6 steps delay
    mesh = CommsMesh({0: (0.0, 0.0), 1: (150.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    snap = a0.generate_telemetry(current_timestep=10)
    assert mesh.send_message(0, 1, snap, current_timestep=10, size_bits=600, message_type="telemetry")
    # Delayed telemetry arrives at t=16, already 6 steps old > staleness_window=4:
    # must be rejected without caching or setting a fresh receive timestamp
    assert mesh.deliver_envelopes(15, message_types=("telemetry",)) == {}
    envs = mesh.deliver_envelopes(16, message_types=("telemetry",))[1]
    res = a1.receive_telemetry(envs[0].payload, received_timestep=16, message_id=envs[0].message_id)
    assert res == {"accepted": False, "reason": "stale", "age": 6, "is_stale": True}
    assert a1.get_neighbor_telemetry(0, current_timestep=16) is None
    assert a1.is_neighbor_telemetry_stale(0, current_timestep=16) is True

    # Fresh packet arriving within window ages out cleanly when updates stop
    snap2 = a0.generate_telemetry(current_timestep=20)
    res_fresh = a1.receive_telemetry(snap2, received_timestep=21, message_id="fresh-msg")
    assert res_fresh["accepted"] is True
    assert a1.neighbor_telemetry[0]["last_received_timestep"] == 21
    assert a1.get_neighbor_telemetry(0, current_timestep=22) is not None
    assert a1.is_neighbor_telemetry_stale(0, current_timestep=24) is False
    assert a1.is_neighbor_telemetry_stale(0, current_timestep=25) is True
    assert a1.get_neighbor_telemetry(0, current_timestep=25) is None
    assert a1.get_neighbor_telemetry(0, current_timestep=25, allow_stale=True)["is_stale"] is True

    # A subsequent delayed/stale packet must NOT refresh last_received_timestep on cached entry
    snap3 = a0.generate_telemetry(current_timestep=21)
    res_late = a1.receive_telemetry(snap3, received_timestep=26, message_id="late-stale-msg")
    assert res_late == {"accepted": False, "reason": "stale", "age": 5, "is_stale": True}
    assert a1.neighbor_telemetry[0]["last_received_timestep"] == 21
    assert a1.neighbor_telemetry[0]["seq_num"] == 2


def test_out_of_order_duplicate_and_invalid_handling():
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [10.0, 0.0])

    s1 = a0.generate_telemetry(current_timestep=2)
    s2 = a0.generate_telemetry(current_timestep=5)

    # Newer seq arrives first
    r2 = a1.receive_telemetry(s2, received_timestep=6, message_id="m2", staleness_window=5)
    assert r2["accepted"] is True
    assert a1.neighbor_telemetry[0]["seq_num"] == 2

    # Out-of-order older packet must NOT overwrite cache
    r1 = a1.receive_telemetry(s1, received_timestep=7, message_id="m1", staleness_window=5)
    assert r1 == {"accepted": False, "reason": "out_of_order"}
    assert a1.neighbor_telemetry[0]["seq_num"] == 2
    assert a1.neighbor_telemetry[0]["last_received_timestep"] == 6

    # Duplicate packet must NOT refresh last_received_timestep or age
    r_dup_id = a1.receive_telemetry(s2, received_timestep=20, message_id="m2", staleness_window=5)
    r_dup_seq = a1.receive_telemetry(copy.deepcopy(s2), received_timestep=20, message_id="m2-retransmit", staleness_window=5)
    assert r_dup_id == {"accepted": False, "reason": "duplicate"}
    assert r_dup_seq == {"accepted": False, "reason": "duplicate"}
    assert a1.neighbor_telemetry[0]["last_received_timestep"] == 6
    assert a1.is_neighbor_telemetry_stale(0, current_timestep=20, staleness_window=5) is True

    # Invalid/malformed payloads rejected safely
    assert a1.receive_telemetry({"type": "telemetry", "amv_id": 0}, received_timestep=20) == {
        "accepted": False,
        "reason": "invalid",
    }
    assert a1.receive_telemetry(s2, received_timestep=20) == {"accepted": False, "reason": "duplicate"}


def test_corrupted_and_ttl_expired_telemetry_metrics(monkeypatch):
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "ACOUSTIC_BITRATE_BPS", 1000.0)
    monkeypatch.setattr(config, "TIMESTEP_DURATION_MS", 100)

    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [200.0, 0.0])

    # Tampered checksum dropped at CommsMesh verification
    monkeypatch.setattr(config, "SPOOF_MESSAGES", ["telemetry"])
    monkeypatch.setattr(config, "SPOOF_MODE", "bypass_checksum")
    mesh_hmac = CommsMesh({0: (0.0, 0.0), 1: (200.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh_hmac.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    snap = a0.generate_telemetry(1)
    assert mesh_hmac.send_message(0, 1, snap, current_timestep=1, size_bits=100, ttl_steps=20, message_type="telemetry")
    # Spoof bypass happens without altering sender!=1? Test bypass with valid envelope corrupted before delivery
    mesh_hmac._message_queue[0].payload["energy"] = 1.0  # corrupt telemetry after HMAC signing
    assert mesh_hmac.deliver_envelopes(10, message_types=("telemetry",)) == {}
    assert mesh_hmac.get_telemetry_metrics()["checksum_invalid_drops"] == 1
    assert mesh_hmac.get_telemetry_metrics()["expired_or_invalid_drops"] == 1

    # Expired TTL dropped on arrival when delivery exceeds expires_at
    monkeypatch.setattr(config, "SPOOF_MESSAGES", [])
    monkeypatch.setattr(config, "SPOOF_MODE", None)
    mesh_ttl = CommsMesh({0: (0.0, 0.0), 1: (200.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh_ttl.graph.edges[0, 1]["packet_loss_prob"] = 0.0
    snap2 = a0.generate_telemetry(1)
    assert mesh_ttl.send_message(0, 1, snap2, current_timestep=1, size_bits=500, ttl_steps=2, message_type="telemetry")
    # delivery_at >= 7 > expires_at = 3 -> dropped as expired
    assert mesh_ttl.deliver_envelopes(10, message_types=("telemetry",)) == {}
    assert mesh_ttl.get_telemetry_metrics()["expired_drops"] == 1
    assert mesh_ttl.get_telemetry_metrics()["expired_or_invalid_drops"] == 1


def test_independent_caches_and_typed_non_destructive_consumers(monkeypatch):
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)

    # 3 AMVs: 0 connected to 1 only; 2 is out of range
    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    a2 = _make_amv(2, [2000.0, 0.0])

    mesh = CommsMesh(
        {0: (0.0, 0.0), 1: (50.0, 0.0), 2: (2000.0, 0.0)},
        {0: 10.0, 1: 10.0, 2: 10.0},
    )
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    # Queue telemetry (d=50m -> 1 step delay) AND zero-delay control msgs at t=2
    snap0 = a0.generate_telemetry(2)
    assert mesh.send_message(0, 1, snap0, current_timestep=2, message_type="telemetry")
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.6}, current_timestep=3)
    assert mesh.send_message(0, 1, {"type": "edmc", "mb_prev": 4}, current_timestep=3)
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0, "y": {}, "z": {}, "s": {}, "timestamp": 3}, current_timestep=3)
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 2, "winner_id": 0}, current_timestep=2)

    # Consume ONLY telemetry at t=3: other types remain buffered!
    tel_msgs = mesh.deliver_messages(3, message_types=("telemetry",))
    assert len(tel_msgs.get(1, [])) == 1
    assert mesh.get_ready_inbox_counts() == {"auction": 1, "edmc": 1, "cbba": 1, "outbid": 1}

    a1.receive_telemetry(tel_msgs[1][0], received_timestep=3)
    assert a1.get_neighbor_telemetry(0, current_timestep=3) is not None
    assert a2.get_neighbor_telemetry(0, current_timestep=3) is None
    assert a2.is_neighbor_telemetry_stale(0, current_timestep=3) is True

    # Consumer 2 polls outbid; auction/edmc/cbba stay intact
    outbid_msgs = mesh.deliver_messages(3, message_types=("outbid",))
    assert len(outbid_msgs.get(1, [])) == 1
    assert mesh.get_ready_inbox_counts() == {"auction": 1, "edmc": 1, "cbba": 1}

    # Consumer 3 polls auction; edmc & cbba stay intact
    auc_msgs = mesh.deliver_messages(3, message_types=("auction",))
    assert len(auc_msgs.get(1, [])) == 1
    assert mesh.get_ready_inbox_counts() == {"edmc": 1, "cbba": 1}


def test_untyped_consumer_does_not_drop_telemetry_messages(monkeypatch):
    import main as main_module

    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)

    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    # Queue telemetry at t=2 (delivers at t=3) alongside untyped control traffic at t=3
    snap = a0.generate_telemetry(current_timestep=2)
    assert mesh.send_message(0, 1, snap, current_timestep=2, message_type="telemetry") is True
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 4, "bid_value": 0.75}, current_timestep=3) is True
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0, "y": {}, "z": {}, "s": {}, "timestamp": 3}, current_timestep=3) is True

    # 1. Existing untyped consumer (message_types=None, matching consensus.py / cbba.py) runs FIRST at t=3
    untyped_delivered = mesh.deliver_messages(3)
    assert len(untyped_delivered.get(1, [])) == 2
    assert {m["type"] for m in untyped_delivered[1]} == {"auction", "cbba"}

    # Telemetry MUST still be intact in CommsMesh._ready_inbox
    assert mesh.get_ready_inbox_counts() == {"telemetry": 1}

    # 2. Dedicated telemetry ingestion runs afterwards and recovers the intact message
    counters = {"duplicates": 0, "out_of_order": 0, "invalid": 0, "stale_rejected": 0}
    main_module._ingest_telemetry_for_step(mesh, [a0, a1], {0: a0, 1: a1}, timestep=3, counters=counters)

    assert mesh.get_ready_inbox_counts() == {}
    cached = a1.get_neighbor_telemetry(0, current_timestep=3)
    assert cached is not None
    assert cached["seq_num"] == 1
    assert cached["msg_timestamp"] == 2
    assert mesh.get_telemetry_metrics()["delivered"] == 1

    # 3. Calling telemetry ingestion a second time in the same timestep does NOT double-process
    main_module._ingest_telemetry_for_step(mesh, [a0, a1], {0: a0, 1: a1}, timestep=3, counters=counters)
    assert counters == {"duplicates": 0, "out_of_order": 0, "invalid": 0, "stale_rejected": 0}
    assert mesh.get_telemetry_metrics()["delivered"] == 1


@pytest.mark.parametrize(
    "consumer_order",
    [
        ("auction", "edmc", "cbba", "alerts", "telemetry"),
        ("cbba", "telemetry", "auction", "alerts", "edmc"),
        ("alerts", "telemetry", "edmc", "cbba", "auction"),
    ],
)
def test_all_subsystems_no_cross_consumption_across_orders(monkeypatch, consumer_order):
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 20)

    a0 = _make_amv(0, [0.0, 0.0])
    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    # Send 50m-delayed messages at t=4 (delivery_at=5) and zero-delay negotiation messages at t=5
    snap = a0.generate_telemetry(current_timestep=4)
    assert mesh.send_message(0, 1, snap, current_timestep=4, message_type="telemetry")
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 10, "winner_id": 0}, current_timestep=4)
    assert mesh.send_message(0, 1, {"type": "deadlock_alert", "mt_before": 5}, current_timestep=4)
    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 11, "bid_value": 0.9}, current_timestep=5)
    assert mesh.send_message(0, 1, {"type": "edmc", "mb_prev": 3}, current_timestep=5)
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0, "y": {}, "z": {}, "s": {}, "timestamp": 5}, current_timestep=5)

    # Promote all 6 messages into _ready_inbox at t=5 without removing any
    assert mesh.deliver_envelopes(5, message_types=(), peek=True) == {}
    assert mesh.get_ready_inbox_counts() == {
        "telemetry": 1,
        "outbid": 1,
        "deadlock_alert": 1,
        "auction": 1,
        "edmc": 1,
        "cbba": 1,
    }

    expected_types = {
        "auction": {"auction"},
        "edmc": {"edmc"},
        "cbba": {"cbba"},
        "alerts": {"outbid", "deadlock_alert"},
        "telemetry": {"telemetry"},
    }

    remaining = dict(mesh.get_ready_inbox_counts())
    for consumer in consumer_order:
        req = tuple(expected_types[consumer])
        msgs = mesh.deliver_messages(5, message_types=req).get(1, [])
        got_types = {m["type"] for m in msgs}
        assert got_types == expected_types[consumer]
        assert len(msgs) == len(expected_types[consumer])
        # Second poll returns empty (delivered strictly once)
        assert mesh.deliver_messages(5, message_types=req) == {}
        for tname in expected_types[consumer]:
            remaining.pop(tname, None)
        assert mesh.get_ready_inbox_counts() == remaining

    assert mesh.get_ready_inbox_counts() == {}


def test_real_consensus_and_cbba_consumers_preserve_other_types(monkeypatch):
    from consensus import MieleConsensus
    from cbba import CBBAAllocator

    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "MAX_MESSAGES_PER_LINK", 20)

    a0 = _make_amv(0, [0.0, 0.0])
    a1 = _make_amv(1, [50.0, 0.0])
    a0.enter_assignment(timestep=0)
    a1.enter_assignment(timestep=0)
    tasks = [Task(0, [100.0, 0.0], priority_weight=1.0), Task(1, [0.0, 100.0], priority_weight=0.8)]

    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    # Pre-load telemetry (t=4->t=5) and outbid/deadlock_alert (t=4->t=5) plus CBBA & EDMC at t=5
    snap = a0.generate_telemetry(current_timestep=4)
    assert mesh.send_message(0, 1, snap, current_timestep=4, message_type="telemetry")
    assert mesh.send_message(0, 1, {"type": "outbid", "task_id": 0, "winner_id": 0}, current_timestep=4)
    assert mesh.send_message(0, 1, {"type": "deadlock_alert", "mt_before": 2}, current_timestep=4)
    assert mesh.send_message(0, 1, {"type": "edmc", "amv_id": 0, "mb_prev": 1}, current_timestep=5)
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0, "y": {}, "z": {}, "s": {}, "timestamp": 5}, current_timestep=5)

    # 1. MieleConsensus.run_auction_round consumes only "auction"
    cons = MieleConsensus(n_amvs=2, n_tasks=2)
    cons.run_auction_round([a0, a1], tasks, mesh, current_timestep=5)
    counts_after_auction = mesh.get_ready_inbox_counts()
    assert counts_after_auction.get("telemetry") == 1
    assert counts_after_auction.get("outbid") == 1
    assert counts_after_auction.get("deadlock_alert") == 1
    assert counts_after_auction.get("edmc") == 1
    assert counts_after_auction.get("cbba") == 1

    # 2. MieleConsensus.run_edmc consumes only "edmc"
    cons.run_edmc([a0, a1], mesh, current_timestep=5)
    counts_after_edmc = mesh.get_ready_inbox_counts()
    assert counts_after_edmc.get("telemetry") == 1
    assert counts_after_edmc.get("outbid") == 1
    assert counts_after_edmc.get("deadlock_alert") == 1
    assert counts_after_edmc.get("cbba") == 1
    assert "edmc" not in counts_after_edmc

    # 3. CBBAAllocator.run_cbba_round consumes only "cbba"
    cbba = CBBAAllocator(n_amvs=2, n_tasks=2)
    cbba.run_cbba_round([a0, a1], tasks, mesh, current_timestep=5)
    counts_after_cbba = mesh.get_ready_inbox_counts()
    assert counts_after_cbba.get("telemetry") == 1
    assert counts_after_cbba.get("outbid") == 1
    assert counts_after_cbba.get("deadlock_alert") == 1
    assert "cbba" not in counts_after_cbba

    # 4. Alerts & telemetry remain intact for their dedicated consumers (leaving CBBA's
    # end-of-round broadcast safely buffered in _ready_inbox until next CBBA poll)
    alerts = mesh.deliver_messages(5, message_types=("outbid", "deadlock_alert"))
    assert {m["type"] for m in alerts[1]} == {"outbid", "deadlock_alert"}
    tel = mesh.deliver_envelopes(5, message_types=("telemetry",))
    assert len(tel[1]) == 1
    assert a1.receive_telemetry(tel[1][0].payload, received_timestep=5, message_id=tel[1][0].message_id)["accepted"] is True
    assert set(mesh.get_ready_inbox_counts().keys()) <= {"cbba"}
    if mesh.get_ready_inbox_counts():
        mesh.deliver_messages(5, message_types=("cbba",))
    assert mesh.get_ready_inbox_counts() == {}


def test_legacy_typed_inbox_disabled_preserves_untyped_drain(monkeypatch):
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", False)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", False)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)

    mesh = CommsMesh({0: (0.0, 0.0), 1: (50.0, 0.0)}, {0: 10.0, 1: 10.0})
    mesh.graph.edges[0, 1]["packet_loss_prob"] = 0.0

    assert mesh.send_message(0, 1, {"type": "auction", "task_id": 1, "bid_value": 0.5}, current_timestep=2)
    assert mesh.send_message(0, 1, {"type": "edmc", "mb_prev": 1}, current_timestep=2)
    assert mesh.send_message(0, 1, {"type": "cbba", "amv_id": 0, "y": {}, "z": {}, "s": {}, "timestamp": 2}, current_timestep=2)

    # Untyped drain returns all non-telemetry messages identically to SmartCom baseline
    drained = mesh.deliver_messages(2)
    assert {m["type"] for m in drained[1]} == {"auction", "edmc", "cbba"}
    assert mesh.get_ready_inbox_counts() == {}


def test_main_simulation_telemetry_enabled_and_legacy_regression(monkeypatch):
    import main as main_module

    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "STRESS_SCENARIO", "none")
    monkeypatch.setattr(config, "FIXED_SEED", 42)
    monkeypatch.setattr(config, "SIMULATION_TIMESTEPS", 25)
    monkeypatch.setattr(config, "LIVE_VIZ_ENABLED", False)
    monkeypatch.setattr(config, "SAVE_PLOTS", False)
    monkeypatch.setattr(config, "TELEMETRY_LOG_PATH", None)

    # 1. Enabled telemetry + typed inbox run
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_INTERVAL_STEPS", 1)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    res_tel = main_module.main()
    tm = res_tel["telemetry_metrics"]
    assert tm["enabled"] is True
    assert tm["generated"] > 0
    assert tm["tx_attempts"] > 0
    assert tm["delivered"] > 0
    assert tm["queued_bits"] > 0
    assert 0.0 <= tm["stale_neighbour_ratio"] <= 1.0
    assert tm["avg_telemetry_age"] >= 0.0

    # At least some AMVs received neighbor telemetry strictly through CommsMesh
    total_cached = sum(len(a.neighbor_telemetry) for a in res_tel["amvs"])
    assert total_cached > 0

    # 2. SmartCom default (flags False) parity check
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", False)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", False)
    res_legacy = main_module.main()
    assert res_legacy["telemetry_metrics"]["enabled"] is False
    assert res_legacy["telemetry_metrics"]["generated"] == 0
    assert res_legacy["telemetry_metrics"]["tx_attempts"] == 0
    assert all(len(a.neighbor_telemetry) == 0 for a in res_legacy["amvs"])
