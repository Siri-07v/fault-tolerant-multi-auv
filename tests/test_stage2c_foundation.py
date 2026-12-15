"""Stage 2C-1 tests: opt-in configuration flags, dependency validation, local task
knowledge schema, per-AMV state isolation, deterministic initialization, and
legacy mode parity."""
import glob
import math
import os
import random
import sys
import numpy as np
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
from simulation import (
    AMV,
    CompletionEvent,
    OwnerSlot,
    Task,
    TaskKnowledge,
    TaskSpec,
    build_mission_manifest,
    normalize_float,
)


def _sample_csv() -> str:
    normal_dir = os.path.join(config.DATASET_PATH, "Normal")
    csvs = sorted(glob.glob(os.path.join(normal_dir, "*.csv")))
    assert csvs, f"No sample Normal CSV found under {normal_dir}"
    return csvs[0]


def _make_amv(amv_id: int, pos, energy: float = 95.0) -> AMV:
    return AMV(amv_id, pos, energy, _sample_csv())


def test_stage2c_flags_default_disabled_and_stage2b_preserved():
    assert config.DECENTRALIZED_COORD_ENABLED is False
    assert config.LOCAL_TASK_STATE_ENABLED is False
    assert config.PARTITION_AWARE_ENABLED is False
    assert config.STATE_SYNC_ENABLED is False

    # Existing Stage 2B & SmartCom defaults untouched
    assert config.LEGACY_COMMS_MODE is True
    assert config.PLP_NORMALIZED_ENABLED is False
    assert config.NEGOTIATION_DELAY_ENABLED is False
    assert config.TX_SERIALIZATION_DELAY_ENABLED is False
    assert config.UNIFORM_RETRIES_ENABLED is False
    assert config.TYPED_INBOX_ENABLED is False
    assert config.MESSAGE_TTL_ENABLED is False
    assert config.TELEMETRY_ENABLED is False
    assert config.USE_TAAS_MODEL is False
    assert config.validate_stage2c_config() is True


@pytest.mark.parametrize(
    "attr,bad_value",
    [
        ("DECENTRALIZED_COORD_ENABLED", "true"),
        ("LOCAL_TASK_STATE_ENABLED", 1),
        ("PARTITION_AWARE_ENABLED", None),
        ("STATE_SYNC_ENABLED", "no"),
        ("CLAIM_LEASE_TTL", 0),
        ("CLAIM_LEASE_TTL", True),
        ("LEASE_RENEWAL_INTERVAL", config.CLAIM_LEASE_TTL),
        ("LEASE_RENEWAL_INTERVAL", config.CLAIM_LEASE_TTL + 5),
        ("SERVING_HARD_TIMEOUT", config.TASK_DWELL_TIME),
        ("RECOVERY_BACKOFF_MAX", config.RECOVERY_BACKOFF_BASE - 1),
        ("DEADLOCK_MIN_PROGRESS_M", 0.0),
        ("STATE_SYNC_MAX_BITS", 256),
    ],
)
def test_validate_stage2c_config_rejects_invalid_values(monkeypatch, attr, bad_value):
    monkeypatch.setattr(config, attr, bad_value)
    with pytest.raises(ValueError):
        config.validate_stage2c_config()


@pytest.mark.parametrize(
    "overrides",
    [
        # DECENTRALIZED_COORD_ENABLED requires LOCAL_TASK_STATE_ENABLED
        {"DECENTRALIZED_COORD_ENABLED": True, "LOCAL_TASK_STATE_ENABLED": False},
        # PARTITION_AWARE_ENABLED missing each prerequisite one by one
        {
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": False,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": False,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": False,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": False,
        },
        # STATE_SYNC_ENABLED missing PARTITION_AWARE_ENABLED or any of its prerequisites
        {
            "STATE_SYNC_ENABLED": True,
            "PARTITION_AWARE_ENABLED": False,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "STATE_SYNC_ENABLED": True,
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": False,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "STATE_SYNC_ENABLED": True,
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": False,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "STATE_SYNC_ENABLED": True,
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": False,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "STATE_SYNC_ENABLED": True,
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": False,
        },
    ],
)
def test_validate_stage2c_config_rejects_invalid_flag_combinations(monkeypatch, overrides):
    for key, val in overrides.items():
        monkeypatch.setattr(config, key, val)
    with pytest.raises(ValueError):
        config.validate_stage2c_config()


@pytest.mark.parametrize(
    "overrides",
    [
        {},  # legacy defaults
        {"LOCAL_TASK_STATE_ENABLED": True},
        {"DECENTRALIZED_COORD_ENABLED": True, "LOCAL_TASK_STATE_ENABLED": True},
        {
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
        {
            "STATE_SYNC_ENABLED": True,
            "PARTITION_AWARE_ENABLED": True,
            "DECENTRALIZED_COORD_ENABLED": True,
            "LOCAL_TASK_STATE_ENABLED": True,
            "TELEMETRY_ENABLED": True,
            "TYPED_INBOX_ENABLED": True,
        },
    ],
)
def test_validate_stage2c_config_accepts_valid_flag_combinations(monkeypatch, overrides):
    for key, val in overrides.items():
        monkeypatch.setattr(config, key, val)
    assert config.validate_stage2c_config() is True


def test_normalize_float_canonical_and_rejects_non_finite():
    assert normalize_float(-0.0) == 0.0
    assert math.copysign(1.0, normalize_float(-0.0)) == 1.0
    assert normalize_float(0.0) == 0.0
    assert normalize_float(0.123456789012345) == 0.123456789012

    for bad in (float("nan"), float("inf"), float("-inf"), True, "1.0"):
        with pytest.raises(ValueError):
            normalize_float(bad)


def test_manifest_and_task_spec_decoupled_from_mutable_tasks():
    t0 = Task(0, [100.0, 200.0], priority_weight=1.2, arrival_order=0)
    t1 = Task(1, [300.0, 400.0], priority_weight=0.8, arrival_order=1)
    dummy = Task(1000, [-1.0, -1.0], priority_weight=0.0, arrival_order=9999)
    dummy.is_dummy = True

    manifest = build_mission_manifest([t1, dummy, t0])
    assert len(manifest) == 2
    assert [s.task_id for s in manifest] == [0, 1]
    assert isinstance(manifest[0], TaskSpec)
    assert manifest[0].position == (100.0, 200.0)

    # Mutate original Task objects: TaskSpec remains completely unaffected
    t0.position[0] = 999.0
    t0.status = "completed"
    t0.assigned_to = 3
    t0.priority_weight = 99.0

    assert manifest[0].position == (100.0, 200.0)
    assert manifest[0].priority_weight == 1.2
    with pytest.raises(Exception):
        manifest[0].priority_weight = 5.0


def test_duplicate_task_ids_rejected():
    t0 = Task(0, [100.0, 200.0], priority_weight=1.0)
    t0_dup = Task(0, [300.0, 400.0], priority_weight=1.5)
    with pytest.raises(ValueError, match="Duplicate task_id"):
        build_mission_manifest([t0, t0_dup])

    amv = _make_amv(0, [10.0, 10.0])
    spec0 = TaskSpec.from_task(t0)
    spec0_dup = TaskSpec.from_task(t0_dup)
    with pytest.raises(ValueError, match="Duplicate task_id"):
        amv.init_local_task_knowledge([spec0, spec0_dup], n_amvs=2)


def test_per_amv_local_task_knowledge_isolation_and_determinism():
    tasks = [
        Task(0, [100.0, 100.0], priority_weight=1.0),
        Task(1, [250.0, 350.0], priority_weight=1.3),
    ]
    manifest = build_mission_manifest(tasks)

    a0 = _make_amv(0, [10.0, 10.0])
    a1 = _make_amv(1, [20.0, 20.0])

    rng_before = random.getstate()
    np_rng_before = np.random.get_state()
    a0.init_local_task_knowledge(manifest, n_amvs=2)
    a1.init_local_task_knowledge(manifest, n_amvs=2)
    assert random.getstate() == rng_before
    assert np.array_equal(np.random.get_state()[1], np_rng_before[1])

    # Distinct containers per AMV
    assert a0.local_task_table == a1.local_task_table
    assert a0.local_task_table is not a1.local_task_table
    assert a0.local_task_table[0] is not a1.local_task_table[0]
    assert a0.local_task_table[0].claims_by_amv is not a1.local_task_table[0].claims_by_amv
    assert a0.local_task_table[0].completions is not a1.local_task_table[0].completions
    assert a0.local_task_table[0].fenced_up_to_seq is not a1.local_task_table[0].fenced_up_to_seq

    # Mutate AMV 0 local knowledge for task 0
    claim_slot = a0.record_local_claim(0, bid_value=0.75, current_timestep=5)
    assert isinstance(claim_slot, OwnerSlot)
    assert claim_slot.seq == 1
    assert claim_slot.status == "claimed"
    assert a0.local_task_table[0].claims_by_amv[0].seq == 1

    # AMV 1 and global Task object must remain untouched
    assert a1.local_task_table[0].claims_by_amv[0] is None
    assert a1.local_task_table[0].claims_by_amv[1] is None
    assert a1.author_seq[0] == 0
    assert tasks[0].status == "unassigned"
    assert tasks[0].assigned_to is None

    # Mutate further through serving, completion, and fencing on AMV 0
    srv_slot = a0.record_local_serving(0, current_timestep=12)
    assert srv_slot.seq == 2
    assert srv_slot.status == "serving"
    assert srv_slot.claimed_at == 5
    comp_ev = a0.record_local_completion(0, current_timestep=20, quality="completed_clean")
    assert isinstance(comp_ev, CompletionEvent)
    assert comp_ev in a0.local_task_table[0].completions
    a0.local_task_table[1].fenced_up_to_seq[1] = 3

    assert a1.local_task_table[0].completions == set()
    assert a1.local_task_table[1].fenced_up_to_seq[1] == 0
    assert tasks[0].status == "unassigned"

    # Snapshot returned by getter must also be isolated from internal state
    snap = a0.get_local_task_knowledge(0)
    assert isinstance(snap, TaskKnowledge)
    snap.completions.clear()
    snap.claims_by_amv[0].bid_value = 999.0
    assert len(a0.local_task_table[0].completions) == 1
    assert a0.local_task_table[0].claims_by_amv[0].bid_value == 0.75


def test_record_local_release_and_claimed_at_semantics():
    tasks = [
        Task(0, [100.0, 100.0], priority_weight=1.0),
        Task(1, [200.0, 200.0], priority_weight=1.0),
    ]
    manifest = build_mission_manifest(tasks)
    a0 = _make_amv(0, [10.0, 10.0])
    a1 = _make_amv(1, [20.0, 20.0])
    a0.init_local_task_knowledge(manifest, n_amvs=2)
    a1.init_local_task_knowledge(manifest, n_amvs=2)

    # Claim at t=5 -> release at t=14: seq increments 1 -> 2, claimed_at preserved, updated_at=14
    claim_slot = a0.record_local_claim(0, bid_value=0.65, current_timestep=5)
    assert claim_slot.seq == 1
    rel_slot = a0.record_local_release(0, current_timestep=14)
    assert rel_slot.seq == 2
    assert rel_slot.status == "released"
    assert rel_slot.claimed_at == 5
    assert rel_slot.updated_at == 14
    assert a0.author_seq[0] == 2
    assert a0.local_task_table[0].claims_by_amv[0].status == "released"

    # Release without prior active slot sets claimed_at == updated_at
    rel_cold = a0.record_local_release(1, current_timestep=18)
    assert rel_cold.seq == 1
    assert rel_cold.status == "released"
    assert rel_cold.claimed_at == 18
    assert rel_cold.updated_at == 18

    # AMV 1 and global Task objects remain untouched
    assert a1.local_task_table[0].claims_by_amv[0] is None
    assert a1.local_task_table[1].claims_by_amv[0] is None
    assert a1.author_seq[0] == 0
    assert tasks[0].status == "unassigned"
    assert tasks[0].assigned_to is None


def test_legacy_mode_parity_and_opt_in_local_task_init(monkeypatch):
    import main as main_module

    monkeypatch.setattr(config, "ALLOCATOR_MODE", "auction")
    monkeypatch.setattr(config, "STRESS_SCENARIO", "none")
    monkeypatch.setattr(config, "FIXED_SEED", 42)
    monkeypatch.setattr(config, "SIMULATION_TIMESTEPS", 40)
    monkeypatch.setattr(config, "LIVE_VIZ_ENABLED", False)
    monkeypatch.setattr(config, "SAVE_PLOTS", False)
    monkeypatch.setattr(config, "TELEMETRY_LOG_PATH", None)

    # 1. Legacy mode (all Stage 2C flags False)
    monkeypatch.setattr(config, "DECENTRALIZED_COORD_ENABLED", False)
    monkeypatch.setattr(config, "LOCAL_TASK_STATE_ENABLED", False)
    monkeypatch.setattr(config, "PARTITION_AWARE_ENABLED", False)
    monkeypatch.setattr(config, "STATE_SYNC_ENABLED", False)
    res_legacy = main_module.main()

    assert all(len(a.local_task_table) == 0 for a in res_legacy["amvs"])

    # 2. Stage 2C-1 local task state enabled (no algorithm change -> full deterministic parity)
    monkeypatch.setattr(config, "LOCAL_TASK_STATE_ENABLED", True)
    res_2c1 = main_module.main()

    # Completion counts and timestamps
    assert res_2c1["tasks_completed_count"] == res_legacy["tasks_completed_count"]
    assert res_2c1["completion_timestamps"] == res_legacy["completion_timestamps"]

    # Final task status, ownership, quality, and waiting times
    legacy_tasks = [(t.task_id, t.status, t.assigned_to, t.completion_quality, t.waiting_time) for t in res_legacy["tasks"]]
    s2c1_tasks = [(t.task_id, t.status, t.assigned_to, t.completion_quality, t.waiting_time) for t in res_2c1["tasks"]]
    assert s2c1_tasks == legacy_tasks

    # Per-AMV final assignments, positions, energy, FSM state, and FSM transition histories
    for a_leg, a_2c1 in zip(res_legacy["amvs"], res_2c1["amvs"]):
        assert a_leg.amv_id == a_2c1.amv_id
        leg_tid = a_leg.assigned_task.task_id if a_leg.assigned_task is not None else None
        s2c1_tid = a_2c1.assigned_task.task_id if a_2c1.assigned_task is not None else None
        assert s2c1_tid == leg_tid
        assert np.allclose(a_2c1.position, a_leg.position)
        assert a_2c1.energy == pytest.approx(a_leg.energy)
        assert a_2c1.fsm_state == a_leg.fsm_state
        assert a_2c1.fsm_transitions == a_leg.fsm_transitions
        assert a_2c1.tasks_completed == a_leg.tasks_completed

    # Energy, availability, fault, deadlock, and telemetry logs
    assert dict(res_2c1["energy_log"]) == dict(res_legacy["energy_log"])
    assert dict(res_2c1["availability_log"]) == dict(res_legacy["availability_log"])
    assert dict(res_2c1["fault_log"]) == dict(res_legacy["fault_log"])
    assert res_2c1["deadlock_log"] == res_legacy["deadlock_log"]
    assert res_2c1["deadlock_timeout_fires"] == res_legacy["deadlock_timeout_fires"]
    assert res_2c1["telemetry_log"] == res_legacy["telemetry_log"]

    # Task delays & stall counters
    assert res_2c1["mean_task_delay"] == pytest.approx(res_legacy["mean_task_delay"])
    assert res_2c1["max_task_delay"] == pytest.approx(res_legacy["max_task_delay"])
    assert res_2c1["never_completed_tasks"] == res_legacy["never_completed_tasks"]
    assert res_2c1["stalled_amv_timesteps"] == res_legacy["stalled_amv_timesteps"]

    # Communication metrics (sent, offered, received, consumed, dropped, drop_reasons)
    assert res_2c1["total_sent"] == res_legacy["total_sent"]
    assert res_2c1["total_dropped"] == res_legacy["total_dropped"]
    assert res_2c1["communication_metrics"] == res_legacy["communication_metrics"]
    assert res_2c1["telemetry_metrics"] == res_legacy["telemetry_metrics"]

    # Verify independent local_task_table populated on every AMV in 2C-1 run
    for a in res_2c1["amvs"]:
        assert len(a.local_task_table) == config.N_TASKS
        for tid in range(config.N_TASKS):
            assert a.local_task_table[tid].spec.task_id == tid
            assert a.local_task_table[tid].completions == set()
    amvs_2c1 = res_2c1["amvs"]
    assert amvs_2c1[0].local_task_table[0] is not amvs_2c1[1].local_task_table[0]
    assert amvs_2c1[0].local_task_table[0].claims_by_amv is not amvs_2c1[1].local_task_table[0].claims_by_amv
