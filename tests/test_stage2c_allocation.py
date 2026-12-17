"""Stage 2C-3 tests: ERG-AA decentralized epistemic & reachability-gated task allocation
(Tests T1-T13 plus T8b atomic CBBA chunk assembly, serializer limits, and baselines)."""
import glob
import inspect
import os
import subprocess
import sys
import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from cbba import CBBAAllocator, encode_cbba_chunks, measure_cbba_wire_bits
from comms import CommsMesh, MessageEnvelope
from consensus import (
    MieleConsensus,
    compute_adaptive_settle_steps,
    compute_benefit_local,
)
from security.message_integrity import MessageIntegrityVerifier
from security.trust import TrustScoreTracker
from simulation import (
    AMV,
    Task,
    build_mission_manifest,
    derive_local_task_view,
)


def _sample_csv() -> str:
    normal_dir = os.path.join(config.DATASET_PATH, "Normal")
    csvs = sorted(glob.glob(os.path.join(normal_dir, "*.csv")))
    assert csvs, f"No sample Normal CSV found under {normal_dir}"
    return csvs[0]


def _make_amv(amv_id: int, pos, energy: float = 95.0) -> AMV:
    return AMV(amv_id, pos, energy, _sample_csv())


def _enable_full_2c3(monkeypatch, allocator_mode="auction"):
    monkeypatch.setattr(config, "ALLOCATOR_MODE", allocator_mode)
    monkeypatch.setattr(config, "LEGACY_COMMS_MODE", False)
    monkeypatch.setattr(config, "PLP_NORMALIZED_ENABLED", True)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", True)
    monkeypatch.setattr(config, "UNIFORM_RETRIES_ENABLED", True)
    monkeypatch.setattr(config, "TYPED_INBOX_ENABLED", True)
    monkeypatch.setattr(config, "MESSAGE_TTL_ENABLED", True)
    monkeypatch.setattr(config, "TELEMETRY_ENABLED", True)
    monkeypatch.setattr(config, "LOCAL_TASK_STATE_ENABLED", True)
    monkeypatch.setattr(config, "DECENTRALIZED_COORD_ENABLED", True)
    monkeypatch.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", True)
    monkeypatch.setattr(config, "REACHABILITY_COORD_ENABLED", True)


def _sign_env(sender_id: int, receiver_id: int, mtype: str, payload: dict, sent_at: int, ttl: int = 10, seq: int = 1):
    signed = dict(payload)
    signed["checksum"] = MessageIntegrityVerifier.generate_checksum(signed)
    return MessageEnvelope(
        message_id=f"test-{sender_id}-{receiver_id}-{sent_at}-{seq}",
        message_type=mtype,
        sender_id=sender_id,
        receiver_id=receiver_id,
        created_at=int(payload.get("created_at", sent_at)),
        sent_at=int(sent_at),
        delivery_at=int(sent_at),
        expires_at=int(sent_at) + int(ttl) if ttl is not None else None,
        size_bits=512,
        total_latency_ms=10.0,
        payload=signed,
        checksum=signed["checksum"],
    )


def _seed_reachable_fresh_peer(recv_amv: AMV, peer_id: int, t: int = 10, seq: int = 1, tasks_done: int = 0, fsm: str = "Assignment", fault: str = "normal", avail: float = 1.0):
    tel = {
        "type": "telemetry",
        "amv_id": int(peer_id),
        "position": [200.0, 200.0],
        "depth": 10.0,
        "velocity": [0.0, 0.0],
        "observed_speed": 0.0,
        "energy": 95.0,
        "fsm_state": fsm,
        "fault_state": fault,
        "availability": avail,
        "assigned_task_id": None,
        "task_status": None,
        "tasks_done": int(tasks_done),
        "timestamp": int(t),
        "seq_num": int(seq),
    }
    res = recv_amv.receive_telemetry(tel, received_timestep=t, message_id=f"tel-{peer_id}-{recv_amv.amv_id}-{seq}")
    assert res["accepted"] is True


# ─── T1: Allocator / Transport Separation Boundary ──────────────────────────

def test_t1_pure_allocator_signatures_and_descriptors(monkeypatch):
    _enable_full_2c3(monkeypatch)
    sig_miele = inspect.signature(MieleConsensus.step_async_for_amv)
    sig_cbba = inspect.signature(CBBAAllocator.step_async_for_amv)
    assert list(sig_miele.parameters.keys()) == ["self", "amv", "validated_msgs", "current_timestep"]
    assert list(sig_cbba.parameters.keys()) == ["self", "amv", "validated_msgs", "current_timestep"]

    tasks = [Task(i, (100.0 + 30.0 * i, 100.0), 1.0) for i in range(3)]
    manifest = build_mission_manifest(tasks)
    amv = _make_amv(0, (100.0, 100.0))
    amv.init_local_task_knowledge(manifest, n_amvs=2)
    amv.enter_assignment(reason="test", timestep=0)

    cons = MieleConsensus(n_amvs=2, n_tasks=3)
    out_miele = cons.step_async_for_amv(amv, [], 1)
    assert len(out_miele) >= 1
    assert all({"sender_id", "target_id", "message_type", "payload", "size_bits", "ttl_steps"} <= set(d.keys()) for d in out_miele)

    cbba = CBBAAllocator(n_amvs=2, n_tasks=3)
    amv_cb = _make_amv(0, (100.0, 100.0))
    amv_cb.init_local_task_knowledge(manifest, n_amvs=2)
    amv_cb.enter_assignment(reason="test", timestep=0)
    out_cbba = cbba.step_async_for_amv(amv_cb, [], 3)
    assert isinstance(out_cbba, list)


# ─── T2: Strict AMV & Allocator Isolation (Oracle Trap) ────────────────────

class _PoisonedProxy:
    def __init__(self, msg: str):
        object.__setattr__(self, "_msg", msg)

    def __getattribute__(self, name: str):
        raise AssertionError(f"Forbidden global state access ({object.__getattribute__(self, '_msg')}): .{name}")

    def __getitem__(self, key):
        raise AssertionError(f"Forbidden global indexing ({object.__getattribute__(self, '_msg')}): [{key!r}]")


def test_t2_oracle_trap_strict_isolation(monkeypatch):
    _enable_full_2c3(monkeypatch)
    tasks = [Task(0, (120.0, 100.0), 1.0), Task(1, (400.0, 400.0), 0.8)]
    manifest = build_mission_manifest(tasks)

    amv = _make_amv(0, (100.0, 100.0))
    amv.init_local_task_knowledge(manifest, n_amvs=2)
    amv.enter_assignment(reason="t2", timestep=1)
    _seed_reachable_fresh_peer(amv, peer_id=1, t=1, seq=1)

    # Plant poisoned traps where legacy paths used global state + explicit CommsMesh.graph spy
    poison_task = _PoisonedProxy("global Task")
    amv.assigned_task = poison_task
    amv._patrol_tasks = [poison_task]
    poison_comms = _PoisonedProxy("comms.graph")
    amv._comms_mesh = poison_comms

    # Spy on NetworkX Graph.neighbors / CommsMesh.algebraic_connectivity / comms.graph during allocator & AMV isolation
    import networkx as nx
    graph_reads = []
    orig_neighbors = nx.Graph.neighbors
    def _spy_neighbors(self, n):
        graph_reads.append(("neighbors", n))
        raise AssertionError(f"Forbidden comms.graph.neighbors({n}) access during isolated execution")
    monkeypatch.setattr(nx.Graph, "neighbors", _spy_neighbors)

    peer_view = amv.build_local_epistemic_peer_view(1)
    non_comp = amv.get_local_non_completed_task_views()
    assert amv.rule_engine.is_assignment_safe_local(amv, non_comp[0], peer_view, len(non_comp)) is True
    assert len(amv.rule_engine.evaluate_fleet_local(amv, peer_view)) == 2
    assert compute_benefit_local(amv, non_comp[0], non_comp, peer_view) > 0.0

    # Claim, move, arrive, dwell, complete, patrol — never touches amv.assigned_task or _patrol_tasks!
    slot = amv.commit_local_claim(0, 1.5, 2)
    assert slot.status == "claimed"
    amv.position = np.array([115.0, 100.0])
    amv.estimated_position = amv.position.copy()
    amv.move_toward_task(current_timestep=3)
    assert amv.check_task_reached(current_timestep=3) is True
    assert amv.fsm_state == config.FSM_SERVING
    for step_t in range(4, 4 + config.TASK_DWELL_TIME):
        amv.tick_serving(current_timestep=step_t)
    assert 0 in amv.tasks_completed
    amv.enter_patrol(all_tasks=[poison_task], timestep=20)
    amv._move_patrol(21)
    tel = amv.generate_telemetry(21)
    assert tel["amv_id"] == 0

    cons = MieleConsensus(n_amvs=2, n_tasks=2)
    assert isinstance(cons.step_async_for_amv(amv, [], 22), list)
    cbba = CBBAAllocator(n_amvs=2, n_tasks=2)
    assert isinstance(cbba.step_async_for_amv(amv, [], 22), list)
    assert graph_reads == []

    # Also spy at full main.main() runtime: verify neither Miele nor CBBA touches comms.graph during step_async_for_amv
    monkeypatch.setattr(nx.Graph, "neighbors", orig_neighbors)
    import main as main_mod
    active_allocator_guard = {"active": False, "violations": 0}
    orig_has_node = nx.Graph.has_node
    orig_has_edge = nx.Graph.has_edge

    def _guard_neighbors(self, n):
        if active_allocator_guard["active"]:
            active_allocator_guard["violations"] += 1
            raise AssertionError("Allocator accessed comms.graph.neighbors")
        return orig_neighbors(self, n)

    def _guard_has_edge(self, u, v):
        if active_allocator_guard["active"]:
            active_allocator_guard["violations"] += 1
            raise AssertionError("Allocator accessed comms.graph.has_edge")
        return orig_has_edge(self, u, v)

    def _guard_has_node(self, n):
        if active_allocator_guard["active"]:
            active_allocator_guard["violations"] += 1
            raise AssertionError("Allocator accessed comms.graph.has_node")
        return orig_has_node(self, n)

    monkeypatch.setattr(nx.Graph, "neighbors", _guard_neighbors)
    monkeypatch.setattr(nx.Graph, "has_edge", _guard_has_edge)
    monkeypatch.setattr(nx.Graph, "has_node", _guard_has_node)

    for cls_alloc in (MieleConsensus, CBBAAllocator):
        orig_step = cls_alloc.step_async_for_amv
        def _wrapped_step(self, amv_arg, msgs_arg, t_arg, _orig=orig_step):
            active_allocator_guard["active"] = True
            try:
                return _orig(self, amv_arg, msgs_arg, t_arg)
            finally:
                active_allocator_guard["active"] = False
        monkeypatch.setattr(cls_alloc, "step_async_for_amv", _wrapped_step)

    for alloc_mode in ("auction", "cbba"):
        with monkeypatch.context() as m:
            _enable_full_2c3(m, allocator_mode=alloc_mode)
            m.setattr(config, "SIMULATION_TIMESTEPS", 15)
            m.setattr(config, "FIXED_SEED", 123)
            m.setattr(config, "SAVE_PLOTS", False)
            m.setattr(config, "LIVE_VIZ_ENABLED", False)
            m.setattr(config, "DYNAMIC_TASK_RESPAWN", False)
            m.setattr(config, "STRESS_SCENARIO", "none")
            main_mod.main()
    assert active_allocator_guard["violations"] == 0


# ─── T3: Valid & Invalid task_event Transport Through CommsMesh ───────────

def test_t3_task_event_transport_and_validation(monkeypatch):
    _enable_full_2c3(monkeypatch)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)
    tasks = [Task(0, (100.0, 100.0), 1.0)]
    manifest = build_mission_manifest(tasks)

    amv0 = _make_amv(0, (100.0, 100.0))
    amv1 = _make_amv(1, (150.0, 100.0))
    amv0.init_local_task_knowledge(manifest, n_amvs=2)
    amv1.init_local_task_knowledge(manifest, n_amvs=2)

    comms = CommsMesh({0: (100.0, 100.0), 1: (150.0, 100.0)}, rng_seed=42)
    comms.graph[0][1]["packet_loss_prob"] = 0.0
    comms.graph[1][0]["packet_loss_prob"] = 0.0

    slot0 = amv0.commit_local_claim(0, 1.25, 1)
    desc = amv0.make_task_event_descriptor(0, slot0, 1)
    assert comms.send_message(
        0, 1, desc["payload"], 1,
        message_type=desc["message_type"], size_bits=desc["size_bits"], ttl_steps=desc["ttl_steps"],
    ) is True
    assert comms.negotiation_stats["offered"] == 0  # Decision C: task_event stays outside comms.negotiation_stats
    assert comms.messages_offered == 1

    comms.advance_queue(1)
    assert comms.deliver_envelopes(1, message_types=("task_event",), receiver_ids=[1]).get(1, []) == []  # Physical raw_steps >= 1
    comms.advance_queue(2)
    envs = comms.deliver_envelopes(2, message_types=("task_event",), receiver_ids=[1]).get(1, [])
    assert len(envs) == 1
    accepted = amv1.ingest_coord_envelopes(envs, 2)
    assert len(accepted) == 1
    changed, _ = amv1.ingest_task_event(accepted[0], 2)
    assert changed is True
    assert derive_local_task_view(amv1.local_task_table[0])[0:2] == ("claimed", 0)

    # Reject bad HMAC, expired TTL, bad schema, unknown task_id before mutating local_task_table
    bad_hmac = _sign_env(0, 1, "task_event", desc["payload"], 2, seq=10)
    bad_hmac.payload["checksum"] = "0" * 64
    expired_env = _sign_env(0, 1, "task_event", {**desc["payload"], "coord_seq": 99}, 2, ttl=1, seq=11)
    bad_tid = _sign_env(0, 1, "task_event", {**desc["payload"], "task_id": 99, "coord_seq": 99}, 2, seq=12)
    assert amv1.ingest_coord_envelopes([bad_hmac, expired_env, bad_tid], 5) == []


def test_t3b_decentralized_runtime_never_invokes_untyped_deliver_messages(monkeypatch):
    """Runtime spy verifying main.py never invokes untyped deliver_messages() in decentralized mode."""
    import main as main_mod

    untyped_calls = []
    typed_coord_calls = []
    orig_deliver_messages = CommsMesh.deliver_messages
    orig_deliver_envelopes = CommsMesh.deliver_envelopes

    def _spy_deliver_messages(self, current_timestep, message_types=None, receiver_ids=None, peek=False):
        if message_types is None:
            untyped_calls.append(int(current_timestep))
            raise AssertionError(f"Forbidden untyped comms.deliver_messages({current_timestep}) called")
        return orig_deliver_messages(self, current_timestep, message_types=message_types, receiver_ids=receiver_ids, peek=peek)

    def _spy_deliver_envelopes(self, current_timestep, message_types=None, receiver_ids=None, peek=False):
        if message_types is not None and "telemetry" not in message_types:
            typed_coord_calls.append((int(current_timestep), tuple(message_types), tuple(receiver_ids or ())))
        return orig_deliver_envelopes(self, current_timestep, message_types=message_types, receiver_ids=receiver_ids, peek=peek)

    monkeypatch.setattr(CommsMesh, "deliver_messages", _spy_deliver_messages)
    monkeypatch.setattr(CommsMesh, "deliver_envelopes", _spy_deliver_envelopes)

    for alloc_mode, tel_flag, reach_flag in [
        ("auction", True, True),
        ("cbba", True, True),
        ("auction", False, False),
    ]:
        typed_coord_calls.clear()
        with monkeypatch.context() as m:
            _enable_full_2c3(m, allocator_mode=alloc_mode)
            m.setattr(config, "TELEMETRY_ENABLED", tel_flag)
            m.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", reach_flag)
            m.setattr(config, "REACHABILITY_COORD_ENABLED", reach_flag)
            m.setattr(config, "SIMULATION_TIMESTEPS", 15)
            m.setattr(config, "FIXED_SEED", 123)
            m.setattr(config, "SAVE_PLOTS", False)
            m.setattr(config, "LIVE_VIZ_ENABLED", False)
            m.setattr(config, "DYNAMIC_TASK_RESPAWN", False)
            m.setattr(config, "STRESS_SCENARIO", "none")
            res = main_mod.main()
            assert res["log_df"] is not None
        assert untyped_calls == []
        assert len(typed_coord_calls) > 0
        expected_types = ("cbba", "task_event") if alloc_mode == "cbba" else ("auction", "outbid", "task_event")
        assert all(mt == expected_types and len(rids) == 1 for _, mt, rids in typed_coord_calls)


# ─── T4: Task-Scoped Sequences, Verified Outbid Origin, & No-Relay ─────────

def test_t4_task_scoped_sequence_tracking_and_outbid_origin(monkeypatch):
    _enable_full_2c3(monkeypatch)
    tasks = [Task(0, (100.0, 100.0), 1.0), Task(1, (300.0, 300.0), 1.0)]
    manifest = build_mission_manifest(tasks)
    amv0 = _make_amv(0, (100.0, 100.0))
    amv1 = _make_amv(1, (300.0, 300.0))
    amv0.init_local_task_knowledge(manifest, n_amvs=2)
    amv1.init_local_task_knowledge(manifest, n_amvs=2)

    # 1. Task B bid (seq=2) arrives BEFORE Task A bid (seq=1) -> BOTH accepted!
    bid_b = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 1,
        "bid_value": 1.2, "coord_seq": 2, "created_at": 1, "hop_count": 0,
    }, 1, seq=1)
    bid_a = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 0,
        "bid_value": 1.4, "coord_seq": 1, "created_at": 1, "hop_count": 0,
    }, 1, seq=2)
    assert len(amv1.ingest_coord_envelopes([bid_b, bid_a], 1)) == 2

    # 2. Task B claimed (seq=2) arrives BEFORE Task A completed (seq=1) -> completion accepted!
    slot_b = amv0.record_local_claim(1, 1.2, 2)
    desc_b = amv0.make_task_event_descriptor(1, slot_b, 2)
    desc_b["payload"]["coord_seq"] = 2
    ev_a = amv0.record_local_completion(0, 2)
    desc_a = amv0.make_task_event_descriptor(0, ev_a, 2)
    desc_a["payload"]["coord_seq"] = 1
    out_te = amv1.ingest_coord_envelopes(
        [_sign_env(0, 1, "task_event", desc_b["payload"], 2, seq=3),
         _sign_env(0, 1, "task_event", desc_a["payload"], 2, seq=4)],
        2,
    )
    assert len(out_te) == 2

    # 3. Same-task stale/equal seq rejected
    stale_a = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 0,
        "bid_value": 9.9, "coord_seq": 1, "created_at": 3, "hop_count": 0,
    }, 3, seq=5)
    assert amv1.ingest_coord_envelopes([stale_a], 3) == []

    # 4. Outbid verification: winner_id must match env.sender_id; wrong target_amv_id rejected
    amv1.commit_local_claim(1, 1.0, 4)
    bad_winner = _sign_env(0, 1, "outbid", {
        "type": "outbid", "task_id": 1, "winner_id": 2, "target_amv_id": 1,
        "bid_value": 2.0, "coord_seq": 1, "created_at": 4, "hop_count": 0,
    }, 4, seq=6)
    bad_target = _sign_env(0, 1, "outbid", {
        "type": "outbid", "task_id": 1, "winner_id": 0, "target_amv_id": 2,
        "bid_value": 2.0, "coord_seq": 2, "created_at": 4, "hop_count": 0,
    }, 4, seq=7)
    assert amv1.ingest_coord_envelopes([bad_winner, bad_target], 4) == []

    valid_outbid = _sign_env(0, 1, "outbid", {
        "type": "outbid", "task_id": 1, "winner_id": 0, "target_amv_id": 1,
        "bid_value": 2.0, "coord_seq": 3, "created_at": 4, "hop_count": 0,
    }, 4, seq=8)
    cons = MieleConsensus(n_amvs=2, n_tasks=2)
    accepted_ob = amv1.ingest_coord_envelopes([valid_outbid], 4)
    assert len(accepted_ob) == 1
    out_descs = cons.step_async_for_amv(amv1, accepted_ob, 4)
    assert amv1.local_active_tid is None  # preempted from FSM_REACHING
    assert any(d["message_type"] == "task_event" and d["payload"]["status"] == "released" for d in out_descs)

    # 5. Relayed frame rejected (hop_count > 0)
    relay = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 0,
        "bid_value": 5.0, "coord_seq": 9, "created_at": 5, "hop_count": 1,
    }, 5, seq=9)
    assert amv1.ingest_coord_envelopes([relay], 5) == []


# ─── T5: Recovery Barrier & Monotone Completion Bypass ────────────────────

def test_t5_recovery_barrier_and_completion_bypass(monkeypatch):
    _enable_full_2c3(monkeypatch)
    tasks = [Task(0, (100.0, 100.0), 1.0)]
    manifest = build_mission_manifest(tasks)
    amv1 = _make_amv(1, (100.0, 100.0))
    amv1.init_local_task_knowledge(manifest, n_amvs=2)

    # Discover peer 0 at t=1, go UNREACHABLE at t=25, recover at t=50
    _seed_reachable_fresh_peer(amv1, 0, t=1, seq=1)
    amv1.neighbor_reachability[0].state = "UNREACHABLE"
    amv1.neighbor_reachability[0].last_state_change_timestep = 25
    _seed_reachable_fresh_peer(amv1, 0, t=50, seq=2)
    assert amv1.recovery_barrier_ts[0] == 50

    pre_bid = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 0,
        "bid_value": 3.0, "coord_seq": 1, "created_at": 18, "hop_count": 0,
    }, 50, ttl=40, seq=1)
    pre_comp = _sign_env(0, 1, "task_event", {
        "type": "task_event", "amv_id": 0, "task_id": 0, "status": "completed",
        "coord_seq": 1, "created_at": 18, "hop_count": 0,
        "completion_event": {
            "event_id": "comp-0-0-18", "completed_by": 0, "completed_at": 18,
            "quality": "completed_clean", "completion_sig": None,
        },
    }, 50, ttl=40, seq=2)

    accepted = amv1.ingest_coord_envelopes([pre_bid, pre_comp], 50)
    assert len(accepted) == 1
    assert accepted[0]["type"] == "task_event" and accepted[0]["status"] == "completed"
    assert amv1.coord_diagnostics["stale_pre_recovery_drops"] == 1


# ─── T6: Epistemic Peer Model & Startup Isolation vs Confirmed Isolation ──

def test_t6_epistemic_peer_classifications_and_settle(monkeypatch):
    _enable_full_2c3(monkeypatch)
    monkeypatch.setattr(config, "TX_SERIALIZATION_DELAY_ENABLED", False)  # l_neg = 5
    tasks = [Task(0, (100.0, 100.0), 1.0)]
    manifest = build_mission_manifest(tasks)
    amv = _make_amv(0, (100.0, 100.0))
    amv.init_local_task_knowledge(manifest, n_amvs=3)

    # UNKNOWN within startup grace (t=2 <= 12) -> must NOT return 0!
    amv.step_reachability_monitor(2)
    pv = amv.build_local_epistemic_peer_view(2)
    assert amv.startup_isolated is False
    assert amv.is_locally_partitioned() is False
    assert compute_adaptive_settle_steps(amv, pv, 2) > 0

    # NO_PEERS_DISCOVERED past grace (t=15 > 12) -> startup_isolated=True, NOT partitioned, T_settle=0
    amv.step_reachability_monitor(15)
    pv = amv.build_local_epistemic_peer_view(15)
    assert amv.startup_isolated is True
    assert amv.is_locally_partitioned() is False
    assert amv.is_locally_isolated() is False
    assert compute_adaptive_settle_steps(amv, pv, 15) == 0

    # Discover peer 1 (REACHABLE + FRESH) -> T_settle > 0; peer 2 remains UNKNOWN
    _seed_reachable_fresh_peer(amv, 1, t=16, seq=1)
    amv.step_reachability_monitor(16)
    pv = amv.build_local_epistemic_peer_view(16)
    assert 2 not in pv["unreachable_peers"]
    assert 1 in pv["live_fresh_peers"]
    base_settle = compute_adaptive_settle_steps(amv, pv, 16)
    assert base_settle > 0

    # Make peer 1 STALE (age > 10) while still REACHABLE -> excluded from live_fresh_peers
    pv_stale = amv.build_local_epistemic_peer_view(30)
    assert 1 not in pv_stale["live_fresh_peers"]
    assert 1 in pv_stale["live_stale_peers"]

    # SUSPECT widens T_settle by SUSPECT bonus; ISOLATED drops T_settle -> 0
    amv.neighbor_reachability[1].state = "SUSPECT"
    amv._update_local_connectivity_state(30)
    pv_susp = amv.build_local_epistemic_peer_view(30)
    assert compute_adaptive_settle_steps(amv, pv_susp, 30) >= base_settle

    amv.neighbor_reachability[1].state = "UNREACHABLE"
    amv._update_local_connectivity_state(30)
    pv_iso = amv.build_local_epistemic_peer_view(30)
    assert amv.is_locally_isolated() is True
    assert amv.is_locally_partitioned() is True
    assert compute_adaptive_settle_steps(amv, pv_iso, 30) == 0


# ─── T7: Per-Task Independent Settling, Withdrawals & Provisional Expiry ───

def test_t7_independent_settling_withdrawals_and_expiry(monkeypatch):
    _enable_full_2c3(monkeypatch)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)
    tasks = [Task(0, (120.0, 100.0), 1.0), Task(1, (900.0, 900.0), 1.0)]
    manifest = build_mission_manifest(tasks)

    amv0 = _make_amv(0, (100.0, 100.0))
    amv1 = _make_amv(1, (850.0, 850.0))
    amv0.init_local_task_knowledge(manifest, n_amvs=2)
    amv1.init_local_task_knowledge(manifest, n_amvs=2)
    amv0.enter_assignment(reason="t7", timestep=10)
    _seed_reachable_fresh_peer(amv0, 1, t=10, seq=1)

    cons = MieleConsensus(n_amvs=2, n_tasks=2)
    out10 = cons.step_async_for_amv(amv0, [], 10)
    assert cons.provisional_target_tid[0] == 0
    assert cons.task_auction_states[0][0].last_meaningful_change_ts == 10
    assert any(d["message_type"] == "auction" and d["payload"]["action"] == "bid" for d in out10)

    # Burst on unrelated Task 1 must NOT reset Task 0's clock!
    bid_t1 = {
        "type": "auction", "action": "bid", "amv_id": 1, "task_id": 1,
        "bid_value": 2.5, "coord_seq": 1, "created_at": 10, "hop_count": 0,
    }
    cons.step_async_for_amv(amv0, [bid_t1], 11)
    assert cons.task_auction_states[0][0].last_meaningful_change_ts == 10
    assert amv0.local_active_tid == 0  # Task 0 committed after settling window!

    # Verify explicit withdraw emitted on switch A -> B when a better Task B appears
    amv_sw = _make_amv(0, (880.0, 880.0))
    amv_sw.init_local_task_knowledge(manifest, n_amvs=2)
    amv_sw.enter_assignment(reason="t7_switch", timestep=10)
    cons_sw = MieleConsensus(n_amvs=2, n_tasks=2)
    cons_sw.step_async_for_amv(amv_sw, [], 10)  # Bids Task 1 (closest at 880,880)
    assert cons_sw.provisional_target_tid[0] == 1
    amv_sw.position = np.array([120.0, 100.0])  # Teleports closer to Task 0 -> switches 1 -> 0!
    amv_sw.estimated_position = amv_sw.position.copy()
    out_sw = cons_sw.step_async_for_amv(amv_sw, [], 11)
    assert any(d["message_type"] == "auction" and d["payload"]["action"] == "withdraw" and d["payload"]["task_id"] == 1 for d in out_sw)
    assert any(d["message_type"] == "auction" and d["payload"]["action"] == "bid" and d["payload"]["task_id"] == 0 for d in out_sw)

    # Explicit withdraw ordering & stale resurrection/withdrawal rejection on amv1:
    # (a) seq=2 withdraw for T0 then delayed seq=1 bid for T0 -> stale bid rejected!
    w_t0 = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "withdraw", "amv_id": 0, "task_id": 0,
        "pre_withdraw_floor": 0.0, "coord_seq": 2, "created_at": 12, "hop_count": 0,
    }, 12, seq=1)
    old_bid_t0 = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 0,
        "bid_value": 1.0, "coord_seq": 1, "created_at": 10, "hop_count": 0,
    }, 12, seq=2)
    acc = amv1.ingest_coord_envelopes([w_t0, old_bid_t0], 12)
    assert len(acc) == 1 and acc[0]["action"] == "withdraw"

    # (b) seq=4 bid for T0 then delayed seq=3 withdraw for T0 -> stale withdraw rejected!
    new_bid_t0 = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 0,
        "bid_value": 1.5, "coord_seq": 4, "created_at": 13, "hop_count": 0,
    }, 13, seq=3)
    old_w_t0 = _sign_env(0, 1, "auction", {
        "type": "auction", "action": "withdraw", "amv_id": 0, "task_id": 0,
        "pre_withdraw_floor": 0.0, "coord_seq": 3, "created_at": 11, "hop_count": 0,
    }, 13, seq=4)
    acc_b = amv1.ingest_coord_envelopes([new_bid_t0, old_w_t0], 13)
    assert len(acc_b) == 1 and acc_b[0]["action"] == "bid"

    # (c) Dropped withdraw expires cleanly after PROVISIONAL_BID_TTL_STEPS
    amv1.enter_assignment(reason="t7_exp", timestep=13)
    new_bid = {
        "type": "auction", "action": "bid", "amv_id": 0, "task_id": 1,
        "bid_value": 2.0, "coord_seq": 5, "created_at": 13, "hop_count": 0,
    }
    cons.step_async_for_amv(amv1, [new_bid], 13)
    exp_t = int(cons.task_auction_states[1][1].candidate_expires_at)
    assert cons.task_auction_states[1][1].candidate_owner == 0
    amv1.paused_until_timestep = exp_t + 2  # Pause briefly so expiry can be observed before re-bidding
    cons.step_async_for_amv(amv1, [], exp_t + 1)
    assert cons.task_auction_states[1][1].candidate_owner is None
    assert cons.task_auction_states[1][1].candidate_price == 0.0
    # Once unpaused, AMV 1 can immediately re-bid on Task 1 from fresh floor!
    out_rebid = cons.step_async_for_amv(amv1, [], exp_t + 3)
    assert any(d["message_type"] == "auction" and d["payload"]["task_id"] == 1 for d in out_rebid)

    # (d) Provisional bid owned by AMV itself MUST emit explicit withdraw when paused/low-energy in FSM_ASSIGNMENT
    amv_p = _make_amv(0, (100.0, 100.0))
    amv_p.init_local_task_knowledge(manifest, n_amvs=2)
    amv_p.enter_assignment(reason="t7_pause_wd", timestep=10)
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", True)
    cons_p = MieleConsensus(n_amvs=2, n_tasks=2)
    cons_p.step_async_for_amv(amv_p, [], 10)
    assert cons_p.provisional_target_tid[0] == 0
    amv_p.paused_until_timestep = 15
    out_pwd = cons_p.step_async_for_amv(amv_p, [], 11)
    assert cons_p.provisional_target_tid[0] is None
    assert cons_p.task_auction_states[0][0].candidate_owner is None
    assert any(d["message_type"] == "auction" and d["payload"]["action"] == "withdraw" and d["payload"]["task_id"] == 0 for d in out_pwd)


# ─── T8 & T8b: CBBA Serializer, Direct-Only Rules, & Atomic Chunk Assembly ─

def test_t8_cbba_serializer_wire_size_and_direct_only_adoption(monkeypatch):
    # Subprocess import cbba must not pull main
    proc = subprocess.run(
        [sys.executable, "-c", "import sys, cbba; assert 'main' not in sys.modules"],
        capture_output=True, text=True, check=True,
    )
    assert proc.returncode == 0

    _enable_full_2c3(monkeypatch, allocator_mode="cbba")

    # 1. Verify nominal N=5, M=15 fits in 1152 bits as 1 packet (exact 1136 bits)
    y15 = {tid: 1.0 + 0.05 * tid for tid in range(15)}
    z15 = {tid: tid % 5 for tid in range(15)}
    s5 = {a: 10 for a in range(5)}
    chunks_nom = encode_cbba_chunks(0, y15, z15, s5, snapshot_seq=1, current_timestep=10, n_amvs=5, max_bits=config.CBBA_MSG_BITS)
    assert len(chunks_nom) == 1
    assert chunks_nom[0]["chunk_idx"] == 0 and chunks_nom[0]["num_chunks"] == 1
    assert measure_cbba_wire_bits(chunks_nom[0], n_amvs=5) == 1136 <= 1152

    # 2. Verify scaled N=10, M=30 splits cleanly into non-truncating chunks <= 1152 bits
    y30 = {tid: 1.0 + 0.01 * tid for tid in range(30)}
    z30 = {tid: tid % 10 for tid in range(30)}
    s10 = {a: 10 for a in range(10)}
    chunks_big = encode_cbba_chunks(0, y30, z30, s10, snapshot_seq=2, current_timestep=12, n_amvs=10, max_bits=1152)
    assert len(chunks_big) == 3  # 13 + 13 + 4
    assert all(measure_cbba_wire_bits(c, n_amvs=10) <= 1152 for c in chunks_big)
    assert sum(len(c["entries"]) for c in chunks_big) == 30

    # 3. Verify tighter 768-bit budget on 15 entries splits instead of truncating
    chunks_768 = encode_cbba_chunks(0, y15, z15, s5, snapshot_seq=3, current_timestep=12, n_amvs=5, max_bits=768)
    assert len(chunks_768) >= 3
    assert all(measure_cbba_wire_bits(c, n_amvs=5) <= 768 for c in chunks_768)
    assert sum(len(c["entries"]) for c in chunks_768) == 15

    # 4. Reject out-of-bounds representable limits rather than overflowing
    with pytest.raises(ValueError):
        encode_cbba_chunks(16, y15, z15, s5, 1, 10, n_amvs=5)
    with pytest.raises(ValueError):
        encode_cbba_chunks(0, {256: 1.0}, {256: 0}, s5, 1, 10, n_amvs=5)
    with pytest.raises(ValueError):
        encode_cbba_chunks(0, y15, z15, s5, 1, 10, n_amvs=5, max_bits=400)

    # 5. Direct-only CBBA adoption: accept z_k_j in {None, i, k}; reject indirect z_k_j = m
    tasks = [Task(i, (100.0 + 30.0 * i, 100.0), 1.0) for i in range(3)]
    amv0 = _make_amv(0, (100.0, 100.0))
    amv0.init_local_task_knowledge(build_mission_manifest(tasks), n_amvs=4)
    cbba = CBBAAllocator(n_amvs=4, n_tasks=3)
    msg_direct_and_indirect = {
        "type": "cbba", "amv_id": 1, "timestamp": 10, "created_at": 10,
        "coord_seq": 1, "snapshot_seq": 1,
        "y": {0: 5.0, 1: 9.0}, "z": {0: 1, 1: 2}, "s": {0: 0, 1: 10, 2: 10, 3: 0},
    }
    cbba.step_async_for_amv(amv0, [msg_direct_and_indirect], 10)
    assert cbba.z[0].get(0) == 1      # Direct k=1 accepted
    assert cbba.z[0].get(1) is None   # Indirect m=2 ignored
    assert cbba.cbba_indirect_ignored_count == 1


def test_t8b_atomic_chunk_assembly_edge_cases_and_ttl_boundary(monkeypatch):
    _enable_full_2c3(monkeypatch, allocator_mode="cbba")
    monkeypatch.setattr(config, "CBBA_MSG_BITS", 768)  # Force 3 chunks on 15 entries
    monkeypatch.setattr(config, "NEGOTIATION_DELAY_ENABLED", False)

    tasks = [Task(i, (100.0 + 20.0 * i, 100.0), 1.0) for i in range(15)]
    manifest = build_mission_manifest(tasks)
    amv1 = _make_amv(1, (100.0, 100.0))
    amv1.init_local_task_knowledge(manifest, n_amvs=5)
    cbba = CBBAAllocator(n_amvs=5, n_tasks=15)

    y15 = {tid: 2.0 + 0.01 * tid for tid in range(15)}
    z15 = {tid: 0 for tid in range(15)}
    s5 = {a: 4 for a in range(5)}

    # Seed accepted seq=4 baseline first (single-entry snapshot fits in 1 chunk at 768 bits)
    baseline_chunk = encode_cbba_chunks(0, {0: 1.5}, {0: 0}, s5, snapshot_seq=4, current_timestep=4, n_amvs=5, max_bits=768)
    assert len(baseline_chunk) == 1
    acc4 = amv1.ingest_coord_envelopes([_sign_env(0, 1, "cbba", baseline_chunk[0], 4, ttl=14, seq=1)], 4)
    cbba.step_async_for_amv(amv1, acc4, 4)
    assert amv1._last_coord_seq_rx[(0, "cbba", -1)] == 4
    assert cbba.z[1].get(0) == 0 and len(cbba.z[1]) == 1

    # 1. Missing/expired chunk on seq=5 (deliver chunk 0 & 2, drop chunk 1)
    chunks_seq5 = encode_cbba_chunks(0, y15, z15, {a: 5 for a in range(5)}, snapshot_seq=5, current_timestep=6, n_amvs=5, max_bits=768)
    assert len(chunks_seq5) == 3
    e5_0 = _sign_env(0, 1, "cbba", chunks_seq5[0], 6, ttl=14, seq=2)
    e5_2 = _sign_env(0, 1, "cbba", chunks_seq5[2], 6, ttl=14, seq=3)
    assert amv1.ingest_coord_envelopes([e5_0, e5_2], 6) == []
    # Accepted y, z, s and watermark remain untouched!
    assert amv1._last_coord_seq_rx[(0, "cbba", -1)] == 4
    assert len(amv1._pending_cbba_snapshot) == 1

    # 2. Duplicate chunk 0 ignored cleanly
    e5_0_dup = _sign_env(0, 1, "cbba", chunks_seq5[0], 7, ttl=14, seq=4)
    assert amv1.ingest_coord_envelopes([e5_0_dup], 7) == []
    assert amv1.coord_diagnostics["cbba_duplicate_chunk_ignored"] == 1

    # 3. Expire incomplete seq=5 after TTL -> prunes buffer cleanly, seq=4 preserved!
    assert amv1.ingest_coord_envelopes([], 21) == []  # 21 > expires_at (20) & > 6 + 14
    assert len(amv1._pending_cbba_snapshot) == 0
    assert amv1.coord_diagnostics["cbba_incomplete_expired_count"] == 1
    assert amv1._last_coord_seq_rx[(0, "cbba", -1)] == 4

    # 4. Out-of-order chunks (2, 0, then 1) for seq=6 -> commits only on final chunk!
    chunks_seq6 = encode_cbba_chunks(0, y15, z15, {a: 22 for a in range(5)}, snapshot_seq=6, current_timestep=22, n_amvs=5, max_bits=768)
    assert amv1.ingest_coord_envelopes([
        _sign_env(0, 1, "cbba", chunks_seq6[2], 22, ttl=14, seq=5),
        _sign_env(0, 1, "cbba", chunks_seq6[0], 22, ttl=14, seq=6),
    ], 22) == []
    assert amv1._last_coord_seq_rx[(0, "cbba", -1)] == 4  # Still unchanged!
    # Check exact TTL boundary: delivery at sent_at + ttl == 22 + 14 == 36 IS accepted!
    e6_1 = _sign_env(0, 1, "cbba", chunks_seq6[1], 22, ttl=14, seq=7)
    acc6 = amv1.ingest_coord_envelopes([e6_1], 36)
    assert len(acc6) == 1
    assert amv1._last_coord_seq_rx[(0, "cbba", -1)] == 6
    cbba.step_async_for_amv(amv1, acc6, 36)
    assert all(cbba.z[1].get(tid) == 0 for tid in range(15))

    # 5. Newer snapshot seq=8 supersedes incomplete seq=7 (and late seq=7 chunk rejected)
    chunks_seq7 = encode_cbba_chunks(0, y15, z15, s5, snapshot_seq=7, current_timestep=37, n_amvs=5, max_bits=768)
    chunks_seq8 = encode_cbba_chunks(0, {0: 9.0}, {0: 0}, s5, snapshot_seq=8, current_timestep=38, n_amvs=5, max_bits=768)
    assert amv1.ingest_coord_envelopes([_sign_env(0, 1, "cbba", chunks_seq7[0], 37, ttl=14, seq=8)], 37) == []
    acc8 = amv1.ingest_coord_envelopes([_sign_env(0, 1, "cbba", chunks_seq8[0], 38, ttl=14, seq=9)], 38)
    assert len(acc8) == 1
    assert amv1.coord_diagnostics["cbba_incomplete_superseded_count"] == 1
    assert amv1._last_coord_seq_rx[(0, "cbba", -1)] == 8
    assert amv1.ingest_coord_envelopes([_sign_env(0, 1, "cbba", chunks_seq7[1], 37, ttl=14, seq=10)], 39) == []
    assert len(amv1._pending_cbba_snapshot) <= config.N_AMVS


# ─── T9 & T10: Partition Reconnect Deconfliction & Monotone Completion ────

def test_t9_t10_partition_reconnect_deconfliction_and_monotone_completion(monkeypatch):
    _enable_full_2c3(monkeypatch)
    tasks = [Task(0, (100.0, 100.0), 1.0)]
    manifest = build_mission_manifest(tasks)
    amv0 = _make_amv(0, (100.0, 100.0))
    amv1 = _make_amv(1, (105.0, 100.0))
    amv0.init_local_task_knowledge(manifest, n_amvs=2)
    amv1.init_local_task_knowledge(manifest, n_amvs=2)

    # Both partitioned -> both claim T0 cleanly with different bids
    slot0 = amv0.commit_local_claim(0, 2.5, 5)
    slot1 = amv1.commit_local_claim(0, 1.2, 5)
    desc0 = amv0.make_task_event_descriptor(0, slot0, 10)
    desc1 = amv1.make_task_event_descriptor(0, slot1, 10)

    cons = MieleConsensus(n_amvs=2, n_tasks=1)
    # After 1-hop reconnect, deliver task_events
    acc1 = amv1.ingest_coord_envelopes([_sign_env(0, 1, "task_event", desc0["payload"], 10, seq=1)], 10)
    acc0 = amv0.ingest_coord_envelopes([_sign_env(1, 0, "task_event", desc1["payload"], 10, seq=2)], 10)
    cons.step_async_for_amv(amv0, acc0, 10)
    cons.step_async_for_amv(amv1, acc1, 10)
    assert amv0.local_active_tid == 0   # Higher bid keeps T0
    assert amv1.local_active_tid is None  # Lower bid preempted cleanly

    # T10 duplicate CompletionEvent keeps unique completion count == 1 on AMV
    ev0 = amv0.record_local_completion(0, 15)
    comp_d1 = amv0.make_task_event_descriptor(0, ev0, 15)
    comp_d2 = amv0.make_task_event_descriptor(0, ev0, 16)
    amv1.ingest_task_event(comp_d1["payload"], 15)
    amv1.ingest_task_event(comp_d2["payload"], 16)
    assert len(amv1.local_task_table[0].completions) == 1


# ─── T11: Physical Execution, FSM_SERVING Protection, & Energy Guard ──────

def test_t11_serving_protection_energy_stop_and_no_global_task_reads(monkeypatch):
    _enable_full_2c3(monkeypatch)
    tasks = [Task(0, (100.0, 100.0), 1.0)]
    manifest = build_mission_manifest(tasks)
    amv = _make_amv(1, (100.0, 100.0))
    amv.init_local_task_knowledge(manifest, n_amvs=2)
    amv.commit_local_claim(0, 1.0, 1)
    assert amv.check_task_reached(current_timestep=1) is True
    assert amv.fsm_state == config.FSM_SERVING

    # Poison global Task.status = "completed"; partitioned AMV ignores global sink!
    tasks[0].status = "completed"
    assert amv.should_reallocate() is False  # FSM_SERVING protected even if energy checked

    cons = MieleConsensus(n_amvs=2, n_tasks=1)
    outbid_msg = {
        "type": "outbid", "task_id": 0, "winner_id": 0, "target_amv_id": 1,
        "bid_value": 99.0, "coord_seq": 1, "created_at": 2, "hop_count": 0,
    }
    cons.step_async_for_amv(amv, [outbid_msg], 2)
    assert amv.fsm_state == config.FSM_SERVING and amv.local_active_tid == 0

    # Energy <= 0.0 stops movement cleanly in decentralized mode
    amv_e = _make_amv(0, (100.0, 100.0), energy=0.0)
    amv_e.init_local_task_knowledge(manifest, n_amvs=2)
    amv_e.commit_local_claim(0, 1.0, 1)
    amv_e.move_toward_task(current_timestep=2)
    assert np.allclose(amv_e.position, np.array([100.0, 100.0]))
    assert amv_e.observed_speed == 0.0


# ─── T12: Trust vs Reachability Separation ────────────────────────────────

def test_t12_trust_isolated_from_reachability_and_decentralized_release(monkeypatch):
    _enable_full_2c3(monkeypatch)
    tasks = [Task(0, (500.0, 500.0), 1.0)]
    manifest = build_mission_manifest(tasks)
    amv = _make_amv(0, (100.0, 100.0))
    amv.init_local_task_knowledge(manifest, n_amvs=2)
    amv.commit_local_claim(0, 1.0, 1)

    _seed_reachable_fresh_peer(amv, 1, t=1, seq=1)
    for ts in range(2, 26):
        amv.step_reachability_monitor(ts)
    assert amv.neighbor_reachability[1].state == "UNREACHABLE"
    assert amv.trust_score == 1.0
    assert amv.consecutive_trust_violations == 0

    # Simulate TrustScoreTracker decay release under DECENTRALIZED_COORD_ENABLED=True
    K = config.TRUST_UPDATE_INTERVAL
    amv.fsm_history = [config.FSM_REACHING] * (K + 1)
    amv.task_pos_history = [np.array([500.0, 500.0])] * (K + 1)
    traj = {0: [(100.0, 100.0)] * (K + 1)}  # zero speed -> inconsistent
    amv.consecutive_trust_violations = 2
    amv.trust_score = config.TRUST_THRESHOLD + 0.05
    amv.assigned_task = tasks[0]
    events = []
    TrustScoreTracker(2).update_trust_scores([amv], traj, K, trust_release_events=events)
    assert amv.local_active_tid is None
    assert tasks[0].status == "unassigned"  # Global Task not touched by trust release!
    assert len(events) == 1 and len(amv._pending_trust_release_descriptors) == 1


# ─── T13: Validator Representable Bounds & End-to-End Baselines (B1-B4) ───

def test_t13_validator_limits_ttl_margins_and_e2e_baselines(monkeypatch):
    # 1. Default flags disabled & validator passes
    assert config.REACHABILITY_COORD_ENABLED is False
    assert config.validate_stage2c_config() is True

    # 2. Tier B rejections when REACHABILITY_COORD_ENABLED=True
    _enable_full_2c3(monkeypatch)
    assert config.validate_stage2c_config() is True

    with monkeypatch.context() as m:
        m.setattr(config, "N_AMVS", 17)
        with pytest.raises(ValueError, match="4-bit"):
            config.validate_stage2c_config()

    with monkeypatch.context() as m:
        m.setattr(config, "N_TASKS", 257)
        with pytest.raises(ValueError, match="8-bit"):
            config.validate_stage2c_config()

    with monkeypatch.context() as m:
        m.setattr(config, "CBBA_MSG_BITS", 480)
        with pytest.raises(ValueError, match="CBBA_MSG_BITS"):
            config.validate_stage2c_config()

    with monkeypatch.context() as m:
        m.setattr(config, "COMM_JITTER_MS", 200.0)
        assert config.validate_stage2c_config() is True  # CBBA_TTL_STEPS=14 >= 11+1!
        m.setattr(config, "CBBA_TTL_STEPS", 10)
        with pytest.raises(ValueError, match="CBBA_TTL_STEPS"):
            config.validate_stage2c_config()

    with monkeypatch.context() as m:
        m.setattr(config, "ALLOCATOR_MODE", "cbba")
        m.setattr(config, "N_AMVS", 16)
        m.setattr(config, "N_TASKS", 256)
        m.setattr(config, "CBBA_MAX_BUNDLE", 16)
        m.setattr(config, "CBBA_MSG_BITS", 696)  # fixed=396+256=652 -> 1 entry/chunk -> 256 > 255 chunks
        with pytest.raises(ValueError, match="MAX_CBBA_CHUNKS"):
            config.validate_stage2c_config()

    # 3. Smoke-run baselines B1, B2, B3-Async (Auction & CBBA), B4-2C3 (Auction & CBBA)
    import main as main_mod
    for mode, flags in [
        ("B1-Legacy", {"ALLOCATOR_MODE": "auction", "LEGACY_COMMS_MODE": True, "DECENTRALIZED_COORD_ENABLED": False, "LOCAL_TASK_STATE_ENABLED": False, "REACHABILITY_COORD_ENABLED": False}),
        ("B2-Oracle", {"ALLOCATOR_MODE": "auction", "LEGACY_COMMS_MODE": False, "PLP_NORMALIZED_ENABLED": True, "NEGOTIATION_DELAY_ENABLED": True, "TX_SERIALIZATION_DELAY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_ENABLED": True, "DECENTRALIZED_COORD_ENABLED": False, "LOCAL_TASK_STATE_ENABLED": False, "REACHABILITY_COORD_ENABLED": False}),
        ("B3-Async-Auction", {"ALLOCATOR_MODE": "auction", "LEGACY_COMMS_MODE": False, "PLP_NORMALIZED_ENABLED": True, "NEGOTIATION_DELAY_ENABLED": True, "TX_SERIALIZATION_DELAY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_ENABLED": True, "LOCAL_TASK_STATE_ENABLED": True, "DECENTRALIZED_COORD_ENABLED": True, "NEIGHBOR_REACHABILITY_ENABLED": False, "REACHABILITY_COORD_ENABLED": False}),
        ("B3-Async-CBBA", {"ALLOCATOR_MODE": "cbba", "LEGACY_COMMS_MODE": False, "PLP_NORMALIZED_ENABLED": True, "NEGOTIATION_DELAY_ENABLED": True, "TX_SERIALIZATION_DELAY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_ENABLED": True, "LOCAL_TASK_STATE_ENABLED": True, "DECENTRALIZED_COORD_ENABLED": True, "NEIGHBOR_REACHABILITY_ENABLED": False, "REACHABILITY_COORD_ENABLED": False}),
        ("B4-2C3-Auction", {"ALLOCATOR_MODE": "auction", "LEGACY_COMMS_MODE": False, "PLP_NORMALIZED_ENABLED": True, "NEGOTIATION_DELAY_ENABLED": True, "TX_SERIALIZATION_DELAY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_ENABLED": True, "LOCAL_TASK_STATE_ENABLED": True, "DECENTRALIZED_COORD_ENABLED": True, "NEIGHBOR_REACHABILITY_ENABLED": True, "REACHABILITY_COORD_ENABLED": True}),
        ("B4-2C3-CBBA", {"ALLOCATOR_MODE": "cbba", "LEGACY_COMMS_MODE": False, "PLP_NORMALIZED_ENABLED": True, "NEGOTIATION_DELAY_ENABLED": True, "TX_SERIALIZATION_DELAY_ENABLED": True, "TYPED_INBOX_ENABLED": True, "TELEMETRY_ENABLED": True, "LOCAL_TASK_STATE_ENABLED": True, "DECENTRALIZED_COORD_ENABLED": True, "NEIGHBOR_REACHABILITY_ENABLED": True, "REACHABILITY_COORD_ENABLED": True}),
    ]:
        with monkeypatch.context() as m:
            m.setattr(config, "SIMULATION_TIMESTEPS", 20)
            m.setattr(config, "FIXED_SEED", 123)
            m.setattr(config, "SAVE_PLOTS", False)
            m.setattr(config, "LIVE_VIZ_ENABLED", False)
            m.setattr(config, "DYNAMIC_TASK_RESPAWN", False)
            m.setattr(config, "STRESS_SCENARIO", "none")
            for k, v in flags.items():
                m.setattr(config, k, v)
            res = main_mod.main()
            assert res["log_df"] is not None
            if flags["DECENTRALIZED_COORD_ENABLED"]:
                assert "coord_metrics" in res
                assert res["coord_metrics"]["dispatch_counters"]["tx_attempts"] >= 0
            else:
                assert "coord_metrics" not in res


def test_t10b_connected_b3_async_vs_b4_2c3_under_delay_and_loss(monkeypatch):
    """Matched-seed connected B3-Async vs B4-2C3 comparison under delayed negotiation and moderate packet loss."""
    import main as main_mod

    def _run_matched(reach_enabled: bool, seed: int, stress: str, s_start: int = 10, s_end: int = 25):
        with monkeypatch.context() as m:
            _enable_full_2c3(m, allocator_mode="auction")
            m.setattr(config, "NEIGHBOR_REACHABILITY_ENABLED", reach_enabled)
            m.setattr(config, "REACHABILITY_COORD_ENABLED", reach_enabled)
            m.setattr(config, "COMM_JITTER_MS", 150.0)
            m.setattr(config, "SIMULATION_TIMESTEPS", 80)
            m.setattr(config, "FIXED_SEED", seed)
            m.setattr(config, "SAVE_PLOTS", False)
            m.setattr(config, "LIVE_VIZ_ENABLED", False)
            m.setattr(config, "DYNAMIC_TASK_RESPAWN", False)
            m.setattr(config, "STRESS_SCENARIO", stress)
            m.setattr(config, "STRESS_START_TIMESTEP", s_start)
            m.setattr(config, "STRESS_END_TIMESTEP", s_end)
            return main_mod.main()

    # Case 1: Nominal delayed + jittered ocean packet loss (seed 42)
    res_b3_nom = _run_matched(False, seed=42, stress="none")
    res_b4_nom = _run_matched(True, seed=42, stress="none")
    cm_b3_nom = res_b3_nom["coord_metrics"]
    cm_b4_nom = res_b4_nom["coord_metrics"]
    assert res_b3_nom["tasks_completed_count"] >= 4
    assert res_b4_nom["tasks_completed_count"] >= 4
    assert cm_b4_nom["duplicate_physical_execution_count"] == 0
    assert cm_b4_nom["connected_duplicate_claim_steps"] < cm_b3_nom["connected_duplicate_claim_steps"]
    assert cm_b4_nom["unique_tasks_completed"] == res_b4_nom["tasks_completed_count"]

    # Case 2: Intermittent fade / temporary moderate loss window (seed 7, comm_blackout t=10..25)
    res_b3_fade = _run_matched(False, seed=7, stress="comm_blackout", s_start=10, s_end=25)
    res_b4_fade = _run_matched(True, seed=7, stress="comm_blackout", s_start=10, s_end=25)
    cm_b3_fade = res_b3_fade["coord_metrics"]
    cm_b4_fade = res_b4_fade["coord_metrics"]
    assert res_b4_fade["tasks_completed_count"] >= res_b3_fade["tasks_completed_count"]
    assert cm_b4_fade["duplicate_physical_execution_count"] == 0
    assert cm_b4_fade["connected_duplicate_claim_steps"] < cm_b3_fade["connected_duplicate_claim_steps"]


def test_t11b_unilateral_deadlock_recovery_and_cooldown_end_to_end(monkeypatch):
    """End-to-end 30-step unilateral DEADLOCK_TIMEOUT recovery and 10-step per-task cooldown."""
    import main as main_mod

    with monkeypatch.context() as m:
        _enable_full_2c3(m, allocator_mode="auction")
        m.setattr(config, "SIMULATION_TIMESTEPS", 75)
        m.setattr(config, "FIXED_SEED", 42)
        m.setattr(config, "SAVE_PLOTS", False)
        m.setattr(config, "LIVE_VIZ_ENABLED", False)
        m.setattr(config, "DYNAMIC_TASK_RESPAWN", False)
        m.setattr(config, "STRESS_SCENARIO", "mass_fault")
        m.setattr(config, "STRESS_START_TIMESTEP", 12)
        m.setitem(config.AVAILABILITY, "actuator_degraded_severe", 0.20)
        res = main_mod.main()

    assert res["deadlock_timeout_fires"] >= 1
    assert len(res["deadlock_log"]) == res["deadlock_timeout_fires"]
    # Unilateral recovery never decrements consensus.mt or executes global peer resets
    assert all(entry["mt_before"] == entry["mt_after"] for entry in res["deadlock_log"])

    # Verify the released task got exact RECOVERY_BACKOFF_BASE (10-step) cooldown
    amvs = res["amvs"]
    timed_out_entries = [
        entry for entry in res["deadlock_log"] if isinstance(entry.get("idled_amv"), int)
    ]
    assert timed_out_entries
    sample = timed_out_entries[0]
    aid = int(sample["idled_amv"])
    fire_t = int(sample["timestep"])
    amv = next(a for a in amvs if a.amv_id == aid)
    assert len(amv.rebid_cooldown_until) >= 1
    tid, cooldown_until = next(iter(amv.rebid_cooldown_until.items()))
    assert cooldown_until == fire_t + config.RECOVERY_BACKOFF_BASE
    assert all(tv.tid != tid for tv in amv.get_local_unassigned_task_views(current_timestep=fire_t))
    assert any(tv.tid == tid for tv in amv.get_local_unassigned_task_views(current_timestep=cooldown_until))

    # Also verify CBBA Step A purges a cooled-down task from bundles/paths/z cleanly
    cbba = CBBAAllocator(n_amvs=2, n_tasks=2)
    manifest = build_mission_manifest([Task(0, (100.0, 100.0), 1.0), Task(1, (300.0, 300.0), 1.0)])
    amv_cb = _make_amv(0, (100.0, 100.0))
    amv_cb.init_local_task_knowledge(manifest, n_amvs=2)
    cbba.bundles[0] = [0, 1]
    cbba.paths[0] = [0, 1]
    cbba.z[0] = {0: 0, 1: 0}
    cbba.y[0] = {0: 2.0, 1: 1.0}
    amv_cb.rebid_cooldown_until[0] = 60
    cbba.step_async_for_amv(amv_cb, [], 55)
    assert 0 not in cbba.bundles[0] and 0 not in cbba.paths[0]
    assert cbba.z[0].get(0) is None
