"""
simulation.py — AMV and Task classes for the AUV swarm simulation.
Upgraded with 6-state LFSM from Miele, Lippi & Gasparri (IEEE TASE 2025).
"""
import copy
import math
import os
import pickle
import random
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Optional
import numpy as np
import pandas as pd
import torch

import config


# ─── Task ───────────────────────────────────────────────────────────────────────

class Task:
    def __init__(self, task_id, position, priority_weight, arrival_order=None):
        self.task_id = task_id
        self.position = np.array(position, dtype=np.float64)
        self.priority_weight = priority_weight
        self.status = "unassigned"        # unassigned / active / completed
        self.completion_quality = None    # "completed_clean" / "completed_degraded" / None
        self.assigned_to = None           # AMV id or None
        self.waiting_time = 0             # timesteps unserved
        self.arrival_order = arrival_order if arrival_order is not None else task_id
        self.is_dummy = False             # dummy tasks for n > m case

    def increment_waiting(self):
        """Increment waiting time if task is still unassigned."""
        if self.status == "unassigned":
            self.waiting_time += 1

    def __repr__(self):
        return (f"Task(id={self.task_id}, pos=({self.position[0]:.0f},{self.position[1]:.0f}), "
                f"prio={self.priority_weight:.2f}, status={self.status}, "
                f"wait={self.waiting_time})")


# ─── Stage 2C-1: Immutable Mission Manifest & Per-AMV Local Task Knowledge ─────

def normalize_float(val: float) -> float:
    """Validate finiteness, canonicalize -0.0/+0.0 to 0.0, and round deterministically."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Non-numeric float: {val!r}")
    f = float(val)
    if not math.isfinite(f):
        raise ValueError(f"Non-finite float rejected: {val!r}")
    if f == 0.0:
        return 0.0
    return round(f, 12)


@dataclass(frozen=True)
class TaskSpec:
    """Immutable mission task specification shared at deployment (t=0)."""

    task_id: int
    position: tuple
    priority_weight: float
    arrival_order: int

    @classmethod
    def from_task(cls, task: "Task") -> "TaskSpec":
        """Create an independent immutable TaskSpec from a Task without sharing refs."""
        pos = task.position
        return cls(
            task_id=int(task.task_id),
            position=(normalize_float(pos[0]), normalize_float(pos[1])),
            priority_weight=normalize_float(task.priority_weight),
            arrival_order=int(task.arrival_order),
        )


@dataclass(frozen=True)
class CompletionEvent:
    """Immutable task completion proof record for G-Set accumulation."""

    event_id: str
    completed_by: int
    completed_at: int
    quality: str
    completion_sig: Optional[str] = None


@dataclass
class NeighborReachabilityRecord:
    """Per-neighbor local communication observation record (Stage 2C-2)."""

    neighbor_id: int
    state: str
    first_heard_timestep: int
    last_msg_received_timestep: int
    last_telemetry_timestamp: int
    last_seq_num: int
    missed_intervals: int
    consecutive_recent_receipts: int
    last_state_change_timestep: int
    link_quality_ewma: float

    def clone(self) -> "NeighborReachabilityRecord":
        """Return an independent copy of this reachability record."""
        return NeighborReachabilityRecord(
            neighbor_id=int(self.neighbor_id),
            state=str(self.state),
            first_heard_timestep=int(self.first_heard_timestep),
            last_msg_received_timestep=int(self.last_msg_received_timestep),
            last_telemetry_timestamp=int(self.last_telemetry_timestamp),
            last_seq_num=int(self.last_seq_num),
            missed_intervals=int(self.missed_intervals),
            consecutive_recent_receipts=int(self.consecutive_recent_receipts),
            last_state_change_timestep=int(self.last_state_change_timestep),
            link_quality_ewma=float(self.link_quality_ewma),
        )


@dataclass
class OwnerSlot:
    """
    Single-writer per-(tid, amv_id) ownership/release slot.

    Field semantics:
      - claimed_at: timestep when the current ownership episode began (preserved
        across claimed -> serving -> released transitions; defaults to
        updated_at if released without a prior active slot).
      - updated_at: timestep of this specific slot state transition.
    """

    amv_id: int
    seq: int
    status: str
    bid_value: float
    claimed_at: int
    lease_expires_at: int
    serving_started_at: Optional[int] = None
    remaining_dwell_est: int = 0
    updated_at: int = 0

    def clone(self) -> "OwnerSlot":
        return OwnerSlot(
            amv_id=int(self.amv_id),
            seq=int(self.seq),
            status=str(self.status),
            bid_value=normalize_float(self.bid_value),
            claimed_at=int(self.claimed_at),
            lease_expires_at=int(self.lease_expires_at),
            serving_started_at=None if self.serving_started_at is None else int(self.serving_started_at),
            remaining_dwell_est=int(self.remaining_dwell_est),
            updated_at=int(self.updated_at),
        )


@dataclass
class TaskKnowledge:
    """Independent per-AMV belief record for a single mission task."""

    tid: int
    spec: TaskSpec
    completions: set = field(default_factory=set)
    claims_by_amv: dict = field(default_factory=dict)
    fenced_up_to_seq: dict = field(default_factory=dict)

    def clone(self) -> "TaskKnowledge":
        return TaskKnowledge(
            tid=int(self.tid),
            spec=self.spec,
            completions=set(self.completions),
            claims_by_amv={
                int(aid): (slot.clone() if slot is not None else None)
                for aid, slot in self.claims_by_amv.items()
            },
            fenced_up_to_seq={int(aid): int(seq) for aid, seq in self.fenced_up_to_seq.items()},
        )


def build_mission_manifest(tasks) -> tuple:
    """Build deterministic immutable TaskSpec tuple from real (non-dummy) Tasks."""
    real_tasks = [t for t in tasks if not getattr(t, "is_dummy", False)]
    seen_ids = set()
    for t in real_tasks:
        tid = int(t.task_id)
        if tid in seen_ids:
            raise ValueError(f"Duplicate task_id {tid!r} in mission tasks")
        seen_ids.add(tid)
    real_tasks.sort(key=lambda t: int(t.task_id))
    return tuple(TaskSpec.from_task(t) for t in real_tasks)


@dataclass
class LocalTaskView:
    """Read-only per-AMV projected view of a single task derived from TaskKnowledge."""

    tid: int
    position: tuple
    priority_weight: float
    arrival_order: int
    status: str
    assigned_to: Optional[int]
    winning_slot: Optional[OwnerSlot]
    waiting_time: int
    is_dummy: bool = False

    @property
    def task_id(self) -> int:
        return self.tid


def derive_local_task_view(tk: TaskKnowledge) -> tuple:
    """
    Deterministically project `(effective_status, effective_owner, winning_slot)`
    strictly from one AMV's local `TaskKnowledge` record:
      completed > serving > claimed > unassigned
    """
    if tk.completions:
        completer = min(
            tk.completions,
            key=lambda ev: (int(ev.completed_at), int(ev.completed_by), str(ev.event_id)),
        )
        return ("completed", int(completer.completed_by), None)

    serving_slots = [
        slot for slot in tk.claims_by_amv.values()
        if slot is not None and slot.status == "serving"
    ]
    if serving_slots:
        winner = min(
            serving_slots,
            key=lambda s: (
                int(s.serving_started_at if s.serving_started_at is not None else s.updated_at),
                int(s.remaining_dwell_est),
                int(s.amv_id),
            ),
        )
        return ("serving", int(winner.amv_id), winner)

    claimed_slots = [
        slot for slot in tk.claims_by_amv.values()
        if slot is not None and slot.status == "claimed"
    ]
    if claimed_slots:
        winner = min(
            claimed_slots,
            key=lambda s: (-float(s.bid_value), int(s.claimed_at), int(s.amv_id)),
        )
        return ("claimed", int(winner.amv_id), winner)

    return ("unassigned", None, None)


# ─── AMV ────────────────────────────────────────────────────────────────────────

class AMV:
    def __init__(self, amv_id, position, energy, replay_csv_path,
                 ocean_env=None, csv_pool=None):
        self.amv_id = amv_id
        self.position = np.array(position, dtype=np.float64)
        self.energy = float(energy)
        self.fault_state = "normal"
        self.availability = 1.0
        self.assigned_task = None  # Task object or None
        self.task_assigned_duration = 0
        self.sensor_buffer = deque(maxlen=config.WINDOW_SIZE)

        # ── FSM state (Miele et al. LFSM) ──────────────────────────────────
        self.fsm_state = config.FSM_HOMING
        self.dwell_timer = 0              # counts down in Serving state
        self.fsm_transitions = []        # list of {timestep, amv_id, old_state, new_state, trigger_reason}
        self.transition_log = []         # alias for backward compatibility
        self._current_timestep = 0
        self._global_transition_log = None

        # ── EDMC proposal ──────────────────────────────────────────────────────
        self.m_p_i = -1                   # proposal value for EDMC
        self.deadlock_ticks = 0           # ticks spent in FSM_DEADLOCK state
        self.paused_until_timestep = 0

        # Fault injection: replay sensor data from a CSV
        self._replay_data = pd.read_csv(replay_csv_path)[config.SENSOR_COLUMNS].values
        self._replay_idx = 0
        self._csv_pool = csv_pool or {}   # {fault_class: [csv_path, ...]}
        self._current_csv_class = "normal"

        # Trajectory tracking
        self.trajectory = [self.position.copy()]
        self.tasks_completed = []
        self.fault_history = []  # list of (timestep, fault_state)
        self.distance_traveled = 0.0
        self.observed_speed = config.SPEED.get(self.fault_state, 5.0)

        # Trust scoring
        self.trust_score = 1.0
        self.consecutive_trust_violations = 0
        self.declared_fault_state = "normal"

        # ── Depth & physics ─────────────────────────────────────────────────
        self.depth = random.uniform(config.DEPTH_MIN, config.DEPTH_MAX)
        self.ocean_env = ocean_env
        self._depth_phase = random.uniform(0, 2 * 3.14159)  # random phase

        # ── Dive state machine (descend / hold / ascend) ───────────────────
        self.dive_phase = 'descend'
        self.target_depth = random.uniform(config.DEPTH_MIN, config.DEPTH_MAX)
        self.depth_hold_timer = 0

        # ── DVL dead reckoning drift ───────────────────────────────────────
        self.estimated_position = self.position.copy()
        self.dvl_drift_error = np.array([0.0, 0.0])
        self.total_dvl_drift = 0.0

        # ── Neighbor telemetry (comms-received belief cache) ──────────────
        self._telemetry_seq = 0
        self.neighbor_telemetry = {}
        self._seen_telemetry_ids = set()

        # ── Stage 2C-1: Local task knowledge (independent per-AMV belief) ──
        self.task_specs = {}
        self.local_task_table = {}
        self.author_seq = {}

        # ── Stage 2C-2: Neighbor reachability & local connectivity belief ──
        self.neighbor_reachability = {}
        self._rx_this_step = set()
        self.local_connectivity_state = "NO_PEERS_DISCOVERED"
        self.startup_isolated = False

        # ── Stage 2C-3: Decentralized execution & coordination state ──────
        self.local_active_tid = None
        self.local_current_bid = 0.0
        self.local_task_waiting_time = {}
        self.rebid_cooldown_until = {}
        self.recovery_barrier_ts = {}
        self._coord_seq_tx = {}
        self._last_coord_seq_rx = {}
        self._seen_coord_message_ids = set()
        self.local_coord_inbox = []
        self._pending_cbba_snapshot = {}
        self._serving_fault_flag = False
        self._pending_exec_outbound = []
        self._pending_trust_release_descriptors = []
        self._last_completed_event = None
        self.coord_diagnostics = defaultdict(int)
        from symbolic_rules import SymbolicRuleEngine
        self.rule_engine = SymbolicRuleEngine()

    # ── Properties ──────────────────────────────────────────────────────────

    @property
    def tasks_done(self):
        return len(self.tasks_completed)

    @property
    def speed(self):
        return config.SPEED.get(self.fault_state, 5.0)

    # ── FSM transitions ─────────────────────────────────────────────────────

    def transition_to(self, new_state, reason="unspecified", timestep=None):
        """Transition to a new FSM state and log transition event."""
        old_state = self.fsm_state
        if old_state != new_state:
            t = timestep if timestep is not None else getattr(self, "_current_timestep", 0)
            self.fsm_state = new_state
            entry = {
                "timestep": int(t),
                "amv_id": int(self.amv_id),
                "old_state": str(old_state),
                "new_state": str(new_state),
                "trigger_reason": str(reason),
            }
            self.fsm_transitions.append(entry)
            self.transition_log.append(entry)
            if getattr(self, "_global_transition_log", None) is not None:
                self._global_transition_log.append(entry)

    def enter_assignment(self, reason="assignment_seeking", timestep=None):
        """Transition into Assignment state and reset EDMC if configured."""
        self.transition_to(config.FSM_ASSIGNMENT, reason=reason, timestep=timestep)
        if config.EDMC_RESET_ON_ASSIGNMENT:
            self.m_p_i = -1

    def enter_reaching(self, reason="task_assigned", timestep=None):
        """Assignment → Reaching (task has been assigned)."""
        self.transition_to(config.FSM_REACHING, reason=reason, timestep=timestep)

    def enter_serving(self, reason="task_position_reached", timestep=None):
        """Reaching → Serving (position reached, start dwell timer)."""
        self.transition_to(config.FSM_SERVING, reason=reason, timestep=timestep)
        self.dwell_timer = config.TASK_DWELL_TIME
        self._serving_fault_flag = (self.fault_state != "normal")
        if not getattr(config, "DECENTRALIZED_COORD_ENABLED", False) and self.assigned_task is not None:
            self.assigned_task._had_fault_during_serving = self._serving_fault_flag

    def enter_idle(self, reason="no_task_or_paused", timestep=None):
        """Enter Idle state (dummy task or paused by Algorithm 1)."""
        self.transition_to(config.FSM_IDLE, reason=reason, timestep=timestep)

    def enter_patrol(self, all_tasks=None, tasks=None, reason="patrol_orbit", timestep=None):
        """Enter Patrol state — move toward unassigned tasks."""
        self.transition_to(config.FSM_PATROL, reason=reason, timestep=timestep)
        if getattr(config, "DECENTRALIZED_COORD_ENABLED", False):
            self._patrol_tasks = []
            t_cur = timestep if timestep is not None else getattr(self, "_current_timestep", 0)
            unassigned = self.get_local_unassigned_task_views(current_timestep=int(t_cur))
            if unassigned:
                nearest = min(
                    unassigned,
                    key=lambda tv: np.linalg.norm(self.position - np.asarray(tv.position, dtype=np.float64)),
                )
                self.patrol_target = np.asarray(nearest.position, dtype=np.float64).copy()
            else:
                self.patrol_target = np.array([500.0, 500.0])
            return
        # Support both kwarg names for backwards compat
        task_list = all_tasks or tasks or []
        self._patrol_tasks = task_list
        if task_list:
            unassigned = [t for t in task_list
                          if hasattr(t, 'status') and t.status == 'unassigned' and not getattr(t, 'is_dummy', False)]
            if unassigned:
                nearest = min(unassigned,
                             key=lambda t: np.linalg.norm(self.position - t.position))
                self.patrol_target = nearest.position.copy()
            else:
                self.patrol_target = np.array([500.0, 500.0])
        else:
            self.patrol_target = np.array([500.0, 500.0])

    def enter_deadlock(self, reason="availability_below_threshold", timestep=None):
        """Reaching → Deadlock (fault-based local deadlock proxy)."""
        self.transition_to(config.FSM_DEADLOCK, reason=reason, timestep=timestep)


    def update_dvl_drift(self, distance_moved):
        """
        Accumulate DVL dead reckoning error proportional to distance traveled.
        Sensor failure fault multiplies drift rate.
        Surfacing resets drift via simulated GPS fix.
        """
        import math
        # Reset drift if near surface — simulated GPS fix
        if config.DVL_RESET_ON_SURFACE and self.depth < 16.0:
            if getattr(config, "GPS_SPOOF_ENABLED", False) and self.amv_id in getattr(config, "COMPROMISED_AMVS", []):
                offset = np.array(getattr(config, "GPS_SPOOF_OFFSET", (0.0, 0.0)), dtype=np.float64)
                gps_fix = self.position + offset
            else:
                offset = np.array([0.0, 0.0])
                gps_fix = self.position.copy()
                
            discrepancy = float(np.linalg.norm(gps_fix - self.estimated_position))
            if discrepancy > getattr(config, "GPS_SANITY_THRESHOLD", 30.0):
                t = len(getattr(self, "fsm_history", []))
                print(f"  [GPS SPOOF DETECTED] t={t}: AMV{self.amv_id} rejected anomalous GPS fix! Discrepancy: {discrepancy:.1f}m")
            else:
                self.dvl_drift_error = offset.copy()
                self.estimated_position = self.position + offset
            return

        # Drift rate depends on fault state
        if self.fault_state == 'sensor_failure':
            drift_rate = config.DVL_DRIFT_RATE * config.DVL_FAULT_DRIFT_MULTIPLIER
        else:
            drift_rate = config.DVL_DRIFT_RATE

        # Random walk drift
        drift_magnitude = distance_moved * drift_rate
        drift_angle = random.uniform(0, 2 * math.pi)
        new_drift = drift_magnitude * np.array([math.cos(drift_angle),
                                                 math.sin(drift_angle)])
        self.dvl_drift_error += new_drift
        self.estimated_position = self.position + self.dvl_drift_error
        self.total_dvl_drift = float(np.linalg.norm(self.dvl_drift_error))

    # ── Dive state machine ─────────────────────────────────────────────────

    def _update_dive_profile(self):
        """
        Three-phase dive state machine producing realistic descend-hold-ascend
        depth profiles.  Called once per movement timestep.
        """
        import math
        if self.dive_phase == 'descend':
            self.depth += 0.8
            if self.depth >= self.target_depth:
                self.depth = self.target_depth
                self.dive_phase = 'hold'
                self.depth_hold_timer = random.randint(30, 80)
        elif self.dive_phase == 'hold':
            self.depth += random.gauss(0, 1.5)
            self.depth_hold_timer -= 1
            if self.depth_hold_timer <= 0:
                self.dive_phase = 'ascend'
                self.target_depth = random.uniform(config.DEPTH_MIN, config.DEPTH_MAX)
        elif self.dive_phase == 'ascend':
            self.depth -= 0.8
            if self.depth <= config.DEPTH_MIN + 5:
                self.depth = config.DEPTH_MIN + 5
                self.dive_phase = 'descend'
                self.target_depth = random.uniform(config.DEPTH_MIN, config.DEPTH_MAX)

        # Clamp to valid range
        self.depth = max(config.DEPTH_MIN, min(config.DEPTH_MAX, self.depth))

        # DVL GPS reset when near surface during ascend
        if self.dive_phase == 'ascend' and self.depth < 16.0:
            if config.DVL_RESET_ON_SURFACE:
                if getattr(config, "GPS_SPOOF_ENABLED", False) and self.amv_id in getattr(config, "COMPROMISED_AMVS", []):
                    offset = np.array(getattr(config, "GPS_SPOOF_OFFSET", (0.0, 0.0)), dtype=np.float64)
                    gps_fix = self.position + offset
                else:
                    offset = np.array([0.0, 0.0])
                    gps_fix = self.position.copy()
                    
                discrepancy = float(np.linalg.norm(gps_fix - self.estimated_position))
                if discrepancy > getattr(config, "GPS_SANITY_THRESHOLD", 30.0):
                    t = len(getattr(self, "fsm_history", []))
                    print(f"  [GPS SPOOF DETECTED] t={t}: AMV{self.amv_id} rejected anomalous GPS fix! Discrepancy: {discrepancy:.1f}m")
                else:
                    self.dvl_drift_error = offset.copy()
                    self.estimated_position = self.position + offset

    # ── Sensor replay ──────────────────────────────────────────────────────

    def push_sensor_reading(self):
        """Push the next row from the replay CSV into sensor_buffer."""
        row = self._replay_data[self._replay_idx]
        self.sensor_buffer.append(row)
        self._replay_idx = (self._replay_idx + 1) % len(self._replay_data)

    # ── Availability ────────────────────────────────────────────────────────

    def compute_availability(self):
        base = config.AVAILABILITY.get(self.fault_state, 1.0)
        self.availability = base * (self.energy / 100.0)
        
        # Keep declared_fault_state updated, unless overridden by Byzantine masking
        is_byzantine_mask = (
            getattr(config, "BYZANTINE_MODE", None) == "mask_fault_state"
            and getattr(config, "COMPROMISED_AMVS", None)
            and self.amv_id in config.COMPROMISED_AMVS
        )
        if is_byzantine_mask:
            self.declared_fault_state = "normal"
        else:
            self.declared_fault_state = self.fault_state
            
        return self.availability

    # ── Fault detection ─────────────────────────────────────────────────────

    def infer_fault_window(self, classifier, scaler, device=None):
        """
        Run a single 1D-CNN forward pass on the current sensor window,
        caching both softmax probabilities and 128-dim GAP features.
        Returns (probs, features) or (None, None) if buffer < WINDOW_SIZE.
        """
        if len(self.sensor_buffer) < config.WINDOW_SIZE:
            return None, None

        if device is None:
            device = torch.device("cpu")

        window = np.array(list(self.sensor_buffer), dtype=np.float32)  # (50, 7)
        window = (window - scaler["mean"]) / scaler["std"]
        x = torch.from_numpy(window).permute(1, 0).unsqueeze(0).to(device)  # (1, 7, 50)

        classifier.eval()
        with torch.no_grad():
            logits, features = classifier(x, return_features=True)
            probs = torch.softmax(logits, dim=1).squeeze(0).detach().cpu().numpy()
            feats = features.squeeze(0).detach().cpu().numpy()

        self._last_fault_probs = probs
        self._last_fault_features = feats
        return probs, feats

    def update_fault_state(self, classifier, scaler, device=None):
        """Run single-pass classifier inference + depth-coupled fault escalation."""
        probs, feats = self.infer_fault_window(classifier, scaler, device)
        if probs is None:
            return None, None  # not enough data yet

        pred_idx = int(np.argmax(probs))
        self.fault_state = config.INDEX_TO_LABEL[pred_idx]

        # Depth-coupled fault escalation
        if self.ocean_env is not None:
            modifier = self.ocean_env.fault_modifier(self.depth, self.position[0], self.position[1])
            if (modifier > 2.0
                    and self.fault_state == "normal"
                    and random.random() < config.DEPTH_FAULT_ESCALATION_PROB):
                self.fault_state = "actuator_degraded_mild"

        # Update declared_fault_state after fault state updates
        is_byzantine_mask = (
            getattr(config, "BYZANTINE_MODE", None) == "mask_fault_state"
            and getattr(config, "COMPROMISED_AMVS", None)
            and self.amv_id in config.COMPROMISED_AMVS
        )
        if is_byzantine_mask:
            self.declared_fault_state = "normal"
        else:
            self.declared_fault_state = self.fault_state

        return probs, feats

    # ── Dynamic CSV switching (R4F4) ─────────────────────────────────────────

    def maybe_switch_csv(self, current_timestep, csv_switch_log=None):
        """
        Every 10 timesteps, decide which CSV fault class to pull from
        based on the physics fault modifier at current depth.
        """
        if current_timestep % 10 != 0:
            return
        if not self._csv_pool:
            return
        if self.ocean_env is None:
            return

        modifier = self.ocean_env.fault_modifier(self.depth, self.position[0], self.position[1])

        # Weighted class selection
        if modifier < 1.2:
            weights = {"normal": 0.90, "actuator_degraded_mild": 0.05,
                       "actuator_degraded_severe": 0.0, "sensor_failure": 0.0,
                       "load_fault": 0.05}
        elif modifier < 1.6:
            weights = {"normal": 0.50, "actuator_degraded_mild": 0.30,
                       "actuator_degraded_severe": 0.05, "sensor_failure": 0.0,
                       "load_fault": 0.15}
        else:
            weights = {"normal": 0.15, "actuator_degraded_mild": 0.30,
                       "actuator_degraded_severe": 0.30, "sensor_failure": 0.15,
                       "load_fault": 0.10}

        # Filter to classes that exist in the pool
        available = [(cls, w) for cls, w in weights.items()
                     if cls in self._csv_pool and self._csv_pool[cls]]
        if not available:
            return

        classes, probs = zip(*available)
        total = sum(probs)
        if total < 1e-8:
            return
        probs = [p / total for p in probs]

        target_class = random.choices(classes, weights=probs, k=1)[0]

        if target_class != self._current_csv_class:
            csv_path = random.choice(self._csv_pool[target_class])
            self._replay_data = pd.read_csv(csv_path)[config.SENSOR_COLUMNS].values
            self._replay_idx = 0
            old_class = self._current_csv_class
            self._current_csv_class = target_class

            if csv_switch_log is not None:
                csv_switch_log.append({
                    "timestep": current_timestep,
                    "amv_id": self.amv_id,
                    "from_class": old_class,
                    "to_class": target_class,
                    "modifier": modifier,
                })

    # ── Movement (FSM-aware) ─────────────────────────────────────────────────

    def move_toward_task(self, current_timestep=0):
        """
        Move one step toward assigned task — ONLY in Reaching state.
        Physics-aware: ocean current drag + pressure-scaled energy cost.
        Also handles Patrol state movement.
        """
        decentralized = bool(getattr(config, "DECENTRALIZED_COORD_ENABLED", False))
        if decentralized and self.energy <= 0.0:
            self.observed_speed = 0.0
            return

        # ── Homing guard — immediately transition to Assignment ─────────────
        if self.fsm_state == config.FSM_HOMING:
            self.enter_assignment()
            return

        # ── Patrol movement ─────────────────────────────────────────────────
        if self.fsm_state == config.FSM_PATROL:
            self._move_patrol(current_timestep)
            return

        if self.fsm_state != config.FSM_REACHING:
            return

        if decentralized:
            tid = self.local_active_tid
            if tid is None or tid not in self.local_task_table:
                return
            eff_st, _, _ = derive_local_task_view(self.local_task_table[tid])
            if eff_st == "completed":
                return
            target_pos = np.asarray(self.task_specs[tid].position, dtype=np.float64)
        else:
            if self.assigned_task is None or self.assigned_task.status == "completed":
                return
            target_pos = self.assigned_task.position

        direction = target_pos - self.position
        dist = np.linalg.norm(direction)
        if dist < 1e-6:
            return

        step_size = min(self.speed, dist)   # never move further than remaining distance
        move_vec = (direction / dist) * step_size

        # Ocean current drag nudges path
        if self.ocean_env is not None:
            drag = self.ocean_env.current_drag(current_timestep)
            move_vec = move_vec + drag * config.DRAG_INFLUENCE

        # After drag, re-cap total movement to prevent drag pushing past task
        total_move = np.linalg.norm(move_vec)
        if total_move > dist:
            move_vec = move_vec * (dist / total_move)

        distance_moved = float(np.linalg.norm(move_vec))
        self.observed_speed = distance_moved
        self.position += move_vec
        self.distance_traveled += distance_moved
        self.update_dvl_drift(distance_moved)

        # Non-linear battery discharge — accelerates at low energy
        discharge_multiplier = 1.0 + max(0.0, (50.0 - self.energy) / 50.0) * 0.5
        if self.ocean_env is not None:
            pressure_factor = 1.0 + self.ocean_env.pressure(self.depth) / 10.0
        else:
            pressure_factor = 1.0
        actual_cost = config.ENERGY_MOVE_COST * discharge_multiplier * pressure_factor
        self.energy = max(0.0, self.energy - actual_cost)

        # Dive state machine — realistic descend-hold-ascend cycles
        self._update_dive_profile()

        self.trajectory.append(self.position.copy())

    def _move_patrol(self, current_timestep):
        """Patrol movement: head toward patrol_target, re-target at 30m."""
        import math
        decentralized = bool(getattr(config, "DECENTRALIZED_COORD_ENABLED", False))
        if decentralized and self.energy <= 0.0:
            self.observed_speed = 0.0
            return
        patrol_speed = self.speed * config.PATROL_SPEED_FRACTION

        target = getattr(self, 'patrol_target', np.array([500.0, 500.0]))
        direction = target - self.position
        dist = np.linalg.norm(direction)

        # When within 30m of target, pick a new unassigned task
        if dist < 30.0:
            if decentralized:
                unassigned_views = self.get_local_unassigned_task_views(current_timestep=int(current_timestep))
                if unassigned_views:
                    nearest = min(
                        unassigned_views,
                        key=lambda tv: np.linalg.norm(self.position - np.asarray(tv.position, dtype=np.float64)),
                    )
                    self.patrol_target = np.asarray(nearest.position, dtype=np.float64).copy()
                    target = self.patrol_target
                    direction = target - self.position
                    dist = np.linalg.norm(direction)
                else:
                    self._patrol_angle = getattr(self, '_patrol_angle', 0.0) + 0.05
                    center = np.array([500.0, 500.0])
                    target = center + config.PATROL_RADIUS * np.array([
                        math.cos(self._patrol_angle),
                        math.sin(self._patrol_angle),
                    ])
                    direction = target - self.position
                    dist = np.linalg.norm(direction)
            else:
                tasks = getattr(self, '_patrol_tasks', [])
                unassigned = [t for t in tasks
                              if hasattr(t, 'status') and t.status == 'unassigned'
                              and not getattr(t, 'is_dummy', False)]
                if unassigned:
                    nearest = min(unassigned,
                                 key=lambda t: np.linalg.norm(self.position - t.position))
                    self.patrol_target = nearest.position.copy()
                    target = self.patrol_target
                    direction = target - self.position
                    dist = np.linalg.norm(direction)
                else:
                    # All tasks assigned — orbit center
                    self._patrol_angle = getattr(self, '_patrol_angle', 0.0) + 0.05
                    center = np.array([500.0, 500.0])
                    target = center + config.PATROL_RADIUS * np.array([
                        math.cos(self._patrol_angle),
                        math.sin(self._patrol_angle),
                    ])
                    direction = target - self.position
                    dist = np.linalg.norm(direction)

        step = 0.0
        if dist > 1e-6:
            step = min(patrol_speed, dist)
            move_vec = (direction / dist) * step
            self.position += move_vec
            self.distance_traveled += step
            self.update_dvl_drift(step)

        self.observed_speed = step

        # Non-linear battery discharge for patrol movement
        discharge_multiplier = 1.0 + max(0.0, (50.0 - self.energy) / 50.0) * 0.5
        patrol_cost = config.ENERGY_MOVE_COST * 0.3 * discharge_multiplier
        self.energy = max(0.0, self.energy - patrol_cost)

        # Dive state machine — realistic descend-hold-ascend cycles
        self._update_dive_profile()

        self.trajectory.append(self.position.copy())

    # ── Task completion (FSM-aware) ──────────────────────────────────────────

    def check_task_reached(self, current_timestep=None):
        """
        In Reaching state: check if AMV has arrived at task.
        If so, transition to Serving and start dwell timer. Returns True.
        """
        if self.fsm_state != config.FSM_REACHING:
            return False

        t = current_timestep if current_timestep is not None else getattr(self, "_current_timestep", 0)
        decentralized = bool(getattr(config, "DECENTRALIZED_COORD_ENABLED", False))

        if decentralized:
            if self.energy <= 0.0:
                return False
            tid = self.local_active_tid
            if tid is None or tid not in self.local_task_table:
                return False
            if derive_local_task_view(self.local_task_table[tid])[0] == "completed":
                return False
            target_pos = np.asarray(self.task_specs[tid].position, dtype=np.float64)
            target_id = tid
        else:
            if self.assigned_task is None or self.assigned_task.status == "completed":
                return False
            target_pos = self.assigned_task.position
            target_id = self.assigned_task.task_id

        # True arrival check — uses real position
        true_dist = np.linalg.norm(self.position - target_pos)
        arrived_reason = None
        if true_dist < config.TASK_COMPLETION_RADIUS:
            print(f"  [ARRIVED] t={t}: AMV{self.amv_id} reached T{target_id} "
                  f"true_dist={true_dist:.1f}m "
                  f"dvl_error={self.total_dvl_drift:.1f}m")
            arrived_reason = f"arrived_at_task_{target_id}"
        else:
            # Navigation: AMV thinks it has arrived via DVL estimate
            estimated_dist = np.linalg.norm(self.estimated_position - target_pos)
            if estimated_dist < config.TASK_COMPLETION_RADIUS and true_dist < config.TASK_COMPLETION_RADIUS * 3:
                print(f"  [ARRIVED-DVL] t={t}: AMV{self.amv_id} T{target_id} "
                      f"est_dist={estimated_dist:.1f}m true_dist={true_dist:.1f}m "
                      f"dvl_error={self.total_dvl_drift:.1f}m")
                arrived_reason = f"arrived_at_task_{target_id}_dvl"

        if arrived_reason is not None:
            self.enter_serving(reason=arrived_reason, timestep=t)
            if decentralized:
                slot = self.record_local_serving(target_id, t, bid_value=self.local_current_bid)
                self._pending_exec_outbound.append(self.make_task_event_descriptor(target_id, slot, t))
            return True
        return False

    def tick_serving(self, current_timestep=None):
        """
        In Serving state: decrement dwell timer.
        When timer hits 0, mark task completed and transition to Assignment.
        Returns True if task was just completed.
        """
        if self.fsm_state != config.FSM_SERVING:
            return False

        t = current_timestep if current_timestep is not None else getattr(self, "_current_timestep", 0)
        self.observed_speed = 0.0  # Stationary on-station during serving
        decentralized = bool(getattr(config, "DECENTRALIZED_COORD_ENABLED", False))

        if decentralized:
            if self.energy <= 0.0:
                return False
            if self.fault_state != "normal":
                self._serving_fault_flag = True
            self.dwell_timer -= 1
            if self.dwell_timer <= 0:
                completed_task_id = self.local_active_tid
                if completed_task_id is not None and completed_task_id in self.local_task_table:
                    quality = (
                        "completed_degraded"
                        if (self._serving_fault_flag or self.fault_state != "normal")
                        else "completed_clean"
                    )
                    self.energy = max(0.0, self.energy - config.ENERGY_TASK_COST)
                    self.tasks_completed.append(completed_task_id)
                    ev = self.record_local_completion(completed_task_id, t, quality=quality)
                    self._last_completed_event = (completed_task_id, ev)
                    self._pending_exec_outbound.append(
                        self.make_task_event_descriptor(completed_task_id, ev, t)
                    )
                    self.local_active_tid = None
                    self.local_current_bid = 0.0
                    self._serving_fault_flag = False
                    print(
                        f"  [TASK COMPLETED] t={t}: AMV{self.amv_id} completed T{completed_task_id} "
                        f"(quality={quality}, fault_state={self.fault_state})"
                    )
                reason_str = (
                    f"task_{completed_task_id}_completed"
                    if completed_task_id is not None
                    else "task_completed"
                )
                self.enter_assignment(reason=reason_str, timestep=t)
                return True
            return False

        if self.assigned_task is not None and self.fault_state != "normal":
            self.assigned_task._had_fault_during_serving = True

        self.dwell_timer -= 1
        if self.dwell_timer <= 0:
            completed_task_id = None
            if self.assigned_task is not None:
                completed_task_id = self.assigned_task.task_id
                self.assigned_task.status = "completed"
                self.assigned_task.assigned_to = self.amv_id
                if getattr(self.assigned_task, '_had_fault_during_serving', False) or self.fault_state != "normal":
                    self.assigned_task.completion_quality = "completed_degraded"
                else:
                    self.assigned_task.completion_quality = "completed_clean"
                self.energy = max(0.0, self.energy - config.ENERGY_TASK_COST)
                self.tasks_completed.append(completed_task_id)
                self.assigned_task = None
                print(f"  [TASK COMPLETED] t={t}: AMV{self.amv_id} completed T{completed_task_id} (quality={self.tasks_completed and 'evaluated'}, fault_state={self.fault_state})")
            reason_str = f"task_{completed_task_id}_completed" if completed_task_id is not None else "task_completed"
            self.enter_assignment(reason=reason_str, timestep=t)
            return True
        return False

    # ── Deadlock check (fault-based local proxy) ─────────────────────────────

    def check_local_deadlock(self, current_timestep=None):
        """
        In Reaching state: enter Deadlock if availability drops below threshold.
        This replaces the paper's connectivity-based deadlock with fault-based.
        """
        if config.ALLOCATOR_MODE == "vanilla_auction":
            return False
        if self.fsm_state != config.FSM_REACHING:
            return False
        if self.availability < config.BID_AVAILABILITY_THRESHOLD:
            t = current_timestep if current_timestep is not None else getattr(self, "_current_timestep", 0)
            self.enter_deadlock(reason="availability_below_threshold", timestep=t)
            return True
        return False


    # ── EDMC proposal computation ──────────────────────────────────────────

    def compute_proposal(self, mt):
        """
        Compute m_p_i based on current FSM state and mt.
        """
        if self.fsm_state == config.FSM_REACHING:
            self.m_p_i = mt
        elif self.fsm_state == config.FSM_DEADLOCK:
            self.m_p_i = mt - 1
        else:  # Idle, Serving, Assignment, Homing
            self.m_p_i = -1
        return self.m_p_i

    # ── Reallocation check (legacy, still used) ──────────────────────────────

    def should_reallocate(self):
        if getattr(config, "DECENTRALIZED_COORD_ENABLED", False) and self.fsm_state == config.FSM_SERVING:
            return False
        if config.ALLOCATOR_MODE in ("auction", "vanilla_auction"):
            return (
                self.energy <= 0.0
                or self.energy < config.ENERGY_REALLOC_THRESHOLD
            )
        else:
            return (
                self.fault_state in ("actuator_degraded_severe", "sensor_failure")
                or self.energy < config.ENERGY_REALLOC_THRESHOLD
            )

    # ── Decentralized Telemetry Pipeline ───────────────────────────────────

    def generate_telemetry(self, current_timestep: int) -> dict:
        """
        Generate a telemetry snapshot strictly from this AMV's own local state.
        """
        self._telemetry_seq += 1
        if getattr(config, "DECENTRALIZED_COORD_ENABLED", False):
            task_id = self.local_active_tid
            if task_id is not None and task_id in self.local_task_table:
                eff_st, _, _ = derive_local_task_view(self.local_task_table[task_id])
                task_status = eff_st
            else:
                task_status = None
        else:
            task_id = self.assigned_task.task_id if self.assigned_task is not None else None
            task_status = self.assigned_task.status if self.assigned_task is not None else None
        if len(self.trajectory) >= 2:
            vel = self.trajectory[-1] - self.trajectory[-2]
            vel_vec = [float(vel[0]), float(vel[1])]
        else:
            vel_vec = [0.0, 0.0]

        return {
            "type": "telemetry",
            "amv_id": int(self.amv_id),
            "position": [float(self.estimated_position[0]), float(self.estimated_position[1])],
            "depth": float(self.depth),
            "velocity": vel_vec,
            "observed_speed": float(getattr(self, "observed_speed", self.speed)),
            "energy": float(self.energy),
            "fsm_state": str(self.fsm_state),
            "fault_state": str(getattr(self, "declared_fault_state", self.fault_state)),
            "availability": float(getattr(self, "availability", 1.0)),
            "assigned_task_id": int(task_id) if task_id is not None else None,
            "task_status": str(task_status) if task_status is not None else None,
            "tasks_done": int(self.tasks_done),
            "timestamp": int(current_timestep),
            "seq_num": int(self._telemetry_seq),
        }

    @staticmethod
    def _is_finite_pair(val) -> bool:
        if not isinstance(val, (list, tuple)) or len(val) != 2:
            return False
        for elem in val:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)) or not math.isfinite(float(elem)):
                return False
        return True

    @classmethod
    def _validate_telemetry_payload(cls, payload) -> bool:
        if not isinstance(payload, dict) or payload.get("type") != "telemetry":
            return False
        sender_id = payload.get("amv_id")
        ts = payload.get("timestamp")
        seq = payload.get("seq_num")
        for iv, min_val in ((sender_id, None), (ts, 0), (seq, 1)):
            if isinstance(iv, bool) or not isinstance(iv, int):
                return False
            if min_val is not None and iv < min_val:
                return False
        for fk in ("depth", "energy"):
            fv = payload.get(fk)
            if isinstance(fv, bool) or not isinstance(fv, (int, float)) or not math.isfinite(float(fv)):
                return False
        if not cls._is_finite_pair(payload.get("position")) or not cls._is_finite_pair(payload.get("velocity")):
            return False
        for sk in ("fsm_state", "fault_state"):
            sv = payload.get(sk)
            if not isinstance(sv, str) or not sv.strip():
                return False
        return True

    def receive_telemetry(
        self,
        payload,
        received_timestep: int,
        message_id: str = None,
        staleness_window: int = None,
        expires_at: Optional[int] = None,
        checksum_valid: Optional[bool] = None,
    ) -> dict:
        """
        Validate and ingest a telemetry payload into this AMV's local neighbor cache.
        Handles duplicates and out-of-order messages without refreshing age/staleness.
        When NEIGHBOR_REACHABILITY_ENABLED=True, valid monotonic telemetry updates
        local link liveness strictly after envelope/integrity/TTL/dedup checks succeed.
        """
        if not self._validate_telemetry_payload(payload):
            return {"accepted": False, "reason": "invalid"}

        sender_id = payload["amv_id"]
        if sender_id == self.amv_id:
            return {"accepted": False, "reason": "self"}

        if checksum_valid is False:
            return {"accepted": False, "reason": "checksum_invalid"}
        if checksum_valid is None and "checksum" in payload:
            from security.message_integrity import MessageIntegrityVerifier
            if not MessageIntegrityVerifier.verify_checksum(payload):
                return {"accepted": False, "reason": "checksum_invalid"}
            resolved_checksum_valid = True
        else:
            resolved_checksum_valid = True if checksum_valid is None else bool(checksum_valid)

        recv_t = int(received_timestep)
        if expires_at is not None and getattr(config, "MESSAGE_TTL_ENABLED", False) and recv_t > int(expires_at):
            return {"accepted": False, "reason": "expired"}

        if message_id is not None and message_id in self._seen_telemetry_ids:
            return {"accepted": False, "reason": "duplicate"}

        msg_ts = int(payload["timestamp"])
        msg_seq = int(payload["seq_num"])
        existing = self.neighbor_telemetry.get(sender_id)
        if existing is not None:
            if msg_seq == existing["seq_num"] and msg_ts == existing["msg_timestamp"]:
                if message_id is not None:
                    self._seen_telemetry_ids.add(message_id)
                return {"accepted": False, "reason": "duplicate"}
            if msg_seq < existing["seq_num"] or (msg_seq == existing["seq_num"] and msg_ts < existing["msg_timestamp"]):
                if message_id is not None:
                    self._seen_telemetry_ids.add(message_id)
                return {"accepted": False, "reason": "out_of_order"}

        reach_enabled = bool(getattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False))
        if reach_enabled:
            reach_rec = self.neighbor_reachability.get(sender_id)
            if reach_rec is not None:
                if msg_seq == reach_rec.last_seq_num:
                    if message_id is not None:
                        self._seen_telemetry_ids.add(message_id)
                    return {"accepted": False, "reason": "duplicate"}
                if msg_seq < reach_rec.last_seq_num:
                    if message_id is not None:
                        self._seen_telemetry_ids.add(message_id)
                    return {"accepted": False, "reason": "out_of_order"}

        if message_id is not None:
            self._seen_telemetry_ids.add(message_id)

        if reach_enabled:
            self.on_valid_telemetry_liveness(
                sender_id=sender_id,
                received_timestep=recv_t,
                msg_seq=msg_seq,
                msg_ts=msg_ts,
                expires_at=expires_at,
                checksum_valid=resolved_checksum_valid,
            )

        window = int(getattr(config, "TELEMETRY_STALENESS_WINDOW", 10) if staleness_window is None else staleness_window)
        age = max(0, recv_t - msg_ts)
        if age > window:
            return {"accepted": False, "reason": "stale", "age": age, "is_stale": True}

        self.neighbor_telemetry[sender_id] = {
            "telemetry": copy.deepcopy(payload),
            "msg_timestamp": msg_ts,
            "last_received_timestep": recv_t,
            "seq_num": msg_seq,
            "last_message_id": message_id,
            "age": age,
            "receive_age": 0,
            "is_stale": False,
        }
        return {"accepted": True, "reason": "accepted", "age": age, "is_stale": False}

    # ── Stage 2C-2: Local Neighbor Reachability & Partition Inference ──────

    def on_valid_telemetry_liveness(
        self,
        sender_id: int,
        received_timestep: int,
        msg_seq: int,
        msg_ts: int,
        expires_at: Optional[int] = None,
        checksum_valid: bool = True,
    ) -> bool:
        """
        Update local neighbor reachability ONLY after validation, non-self,
        integrity, TTL, deduplication, and monotonic sequence checks pass.
        Strictly enforces sequence continuity (`msg_seq == prev_seq + 1`) for
        recovery streak growth while resetting streak to 1 on any sequence gap.
        """
        if not getattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False):
            return False
        if not checksum_valid:
            return False
        recv_t = int(received_timestep)
        if expires_at is not None and getattr(config, "MESSAGE_TTL_ENABLED", False) and recv_t > int(expires_at):
            return False
        sid = int(sender_id)
        seq = int(msg_seq)
        ts = int(msg_ts)
        if sid == self.amv_id or seq < 1:
            return False

        rec = self.neighbor_reachability.get(sid)
        if rec is None:
            self.neighbor_reachability[sid] = NeighborReachabilityRecord(
                neighbor_id=sid,
                state="REACHABLE",
                first_heard_timestep=recv_t,
                last_msg_received_timestep=recv_t,
                last_telemetry_timestamp=ts,
                last_seq_num=seq,
                missed_intervals=0,
                consecutive_recent_receipts=1,
                last_state_change_timestep=recv_t,
                link_quality_ewma=1.0,
            )
            self._rx_this_step.add(sid)
            return True

        if seq <= rec.last_seq_num:
            return False

        prev_seq = rec.last_seq_num
        rec.last_seq_num = seq
        if ts > rec.last_telemetry_timestamp:
            rec.last_telemetry_timestamp = ts
        rec.last_msg_received_timestep = recv_t
        rec.missed_intervals = 0

        is_contiguous = (seq == prev_seq + 1)
        if not is_contiguous:
            # Sequence gap: restart recovery streak from 1 even if already seen this step.
            rec.consecutive_recent_receipts = 1

        if sid not in self._rx_this_step:
            if is_contiguous:
                rec.consecutive_recent_receipts += 1
            alpha = float(getattr(config, "LINK_QUALITY_EWMA_ALPHA", 0.20))
            rec.link_quality_ewma = alpha * 1.0 + (1.0 - alpha) * rec.link_quality_ewma
            self._rx_this_step.add(sid)

        min_res = int(getattr(config, "REACHABILITY_MIN_RESIDENCE_STEPS", 3))
        rec_streak = int(getattr(config, "REACHABILITY_RECOVERY_STREAK", 4))
        q_recover = float(getattr(config, "LINK_QUALITY_RECOVER_THRESHOLD", 0.55))
        res_elapsed = recv_t - rec.last_state_change_timestep

        if rec.state == "UNREACHABLE":
            if res_elapsed >= min_res:
                if rec_streak == 1 and rec.link_quality_ewma >= q_recover:
                    rec.state = "REACHABLE"
                else:
                    rec.state = "SUSPECT"
                rec.last_state_change_timestep = recv_t
                self.recovery_barrier_ts[sid] = recv_t
                pending = self._pending_cbba_snapshot.get(sid)
                if pending is not None and int(pending["created_at"]) < recv_t:
                    del self._pending_cbba_snapshot[sid]
                    self.coord_diagnostics["cbba_incomplete_expired_count"] += 1
        elif rec.state == "SUSPECT":
            if (
                rec.consecutive_recent_receipts >= rec_streak
                and rec.link_quality_ewma >= q_recover
                and res_elapsed >= min_res
            ):
                rec.state = "REACHABLE"
                rec.last_state_change_timestep = recv_t

        return True

    def step_reachability_monitor(self, current_timestep: int):
        """
        Advance local silence timers, phase-aligned missed intervals, EWMA decay,
        uniform residence hysteresis transitions, and local connectivity state.
        Clears `_rx_this_step` strictly at the end of processing this timestep.
        """
        if not getattr(config, "NEIGHBOR_REACHABILITY_ENABLED", False):
            return
        t = int(current_timestep)
        interval = max(1, int(getattr(config, "TELEMETRY_INTERVAL_STEPS", 1)))
        alpha = float(getattr(config, "LINK_QUALITY_EWMA_ALPHA", 0.20))
        t_suspect = int(getattr(config, "REACHABILITY_SUSPECT_STEPS", 8))
        t_unreach = int(getattr(config, "REACHABILITY_UNREACHABLE_STEPS", 18))
        min_res = int(getattr(config, "REACHABILITY_MIN_RESIDENCE_STEPS", 3))

        for nid in sorted(self.neighbor_reachability.keys()):
            rec = self.neighbor_reachability[nid]
            if nid not in self._rx_this_step:
                silence_age = max(0, t - rec.last_msg_received_timestep)
                if silence_age > 0 and silence_age % interval == 0:
                    rec.missed_intervals += 1
                    rec.consecutive_recent_receipts = 0
                    rec.link_quality_ewma = (1.0 - alpha) * rec.link_quality_ewma

                res_elapsed = t - rec.last_state_change_timestep
                if rec.state == "REACHABLE":
                    if (
                        silence_age >= t_suspect
                        and rec.missed_intervals >= (t_suspect // interval)
                        and res_elapsed >= min_res
                    ):
                        rec.state = "SUSPECT"
                        rec.last_state_change_timestep = t
                elif rec.state == "SUSPECT":
                    if (
                        silence_age >= t_unreach
                        and rec.missed_intervals >= (t_unreach // interval)
                        and res_elapsed >= min_res
                    ):
                        rec.state = "UNREACHABLE"
                        rec.last_state_change_timestep = t

        self._rx_this_step.clear()
        self._update_local_connectivity_state(t)

    def _update_local_connectivity_state(self, current_timestep: int):
        """Recompute 4-state local connectivity classification from neighbor_reachability only."""
        grace = int(getattr(config, "PARTITION_STARTUP_GRACE_STEPS", 12))
        if not self.neighbor_reachability:
            self.local_connectivity_state = "NO_PEERS_DISCOVERED"
            self.startup_isolated = bool(int(current_timestep) > grace)
            return

        self.startup_isolated = False
        n_reach = sum(1 for r in self.neighbor_reachability.values() if r.state == "REACHABLE")
        n_susp = sum(1 for r in self.neighbor_reachability.values() if r.state == "SUSPECT")
        n_unreach = sum(1 for r in self.neighbor_reachability.values() if r.state == "UNREACHABLE")

        if n_reach >= 1 and n_susp == 0 and n_unreach == 0:
            self.local_connectivity_state = "CONNECTED"
        elif n_reach == 0 and n_susp == 0 and n_unreach >= 1:
            self.local_connectivity_state = "ISOLATED"
        else:
            self.local_connectivity_state = "DEGRADED"

    def get_neighbor_reachability(self, neighbor_id: int) -> Optional[NeighborReachabilityRecord]:
        """Return an independent copy of local reachability state for `neighbor_id`, or None."""
        rec = self.neighbor_reachability.get(int(neighbor_id))
        return rec.clone() if rec is not None else None

    def get_reachable_neighbors(self) -> set:
        """Return locally observed REACHABLE peer IDs."""
        return {nid for nid, r in self.neighbor_reachability.items() if r.state == "REACHABLE"}

    def get_suspect_neighbors(self) -> set:
        """Return locally observed SUSPECT peer IDs."""
        return {nid for nid, r in self.neighbor_reachability.items() if r.state == "SUSPECT"}

    def get_unreachable_neighbors(self) -> set:
        """Return locally observed UNREACHABLE peer IDs."""
        return {nid for nid, r in self.neighbor_reachability.items() if r.state == "UNREACHABLE"}

    def get_local_connectivity_state(self) -> str:
        """Return one of NO_PEERS_DISCOVERED, CONNECTED, DEGRADED, or ISOLATED."""
        return str(self.local_connectivity_state)

    def is_locally_partitioned(self) -> bool:
        """
        Return True iff at least one previously discovered peer is currently UNREACHABLE.
        Strictly a local inference from local observations, not proof of global partition.
        """
        return any(r.state == "UNREACHABLE" for r in self.neighbor_reachability.values())

    def is_locally_isolated(self) -> bool:
        """Return True iff local_connectivity_state is ISOLATED."""
        return self.local_connectivity_state == "ISOLATED"

    def refresh_telemetry_staleness(self, current_timestep: int, staleness_window: int = None):
        """Recompute age and stale status for all cached neighbors at `current_timestep`."""
        window = int(getattr(config, "TELEMETRY_STALENESS_WINDOW", 10) if staleness_window is None else staleness_window)
        for entry in self.neighbor_telemetry.values():
            age = max(0, int(current_timestep) - int(entry["msg_timestamp"]))
            recv_age = max(0, int(current_timestep) - int(entry["last_received_timestep"]))
            entry["age"] = age
            entry["receive_age"] = recv_age
            entry["is_stale"] = bool(age > window)

    def is_neighbor_telemetry_stale(
        self,
        neighbor_id: int,
        current_timestep: int = None,
        staleness_window: int = None,
    ) -> bool:
        """
        Return True if neighbor telemetry is missing or stale.
        A missing/delayed neighbor is never treated as fresh or healthy.
        """
        entry = self.neighbor_telemetry.get(neighbor_id)
        if entry is None:
            return True
        if current_timestep is not None:
            window = int(getattr(config, "TELEMETRY_STALENESS_WINDOW", 10) if staleness_window is None else staleness_window)
            age = max(0, int(current_timestep) - int(entry["msg_timestamp"]))
            entry["age"] = age
            entry["receive_age"] = max(0, int(current_timestep) - int(entry["last_received_timestep"]))
            entry["is_stale"] = bool(age > window)
        return bool(entry["is_stale"])

    def get_neighbor_telemetry(
        self,
        neighbor_id: int,
        current_timestep: int = None,
        staleness_window: int = None,
        allow_stale: bool = False,
    ):
        """
        Return cached telemetry record for `neighbor_id`, or None if missing
        (or stale when `allow_stale=False`).
        """
        stale = self.is_neighbor_telemetry_stale(
            neighbor_id,
            current_timestep=current_timestep,
            staleness_window=staleness_window,
        )
        entry = self.neighbor_telemetry.get(neighbor_id)
        if entry is None or (stale and not allow_stale):
            return None
        return entry

    # ── Stage 2C-1: Local Task Knowledge Foundation ─────────────────────────

    def init_local_task_knowledge(self, manifest, n_amvs: Optional[int] = None):
        """
        Initialize independent per-AMV local task knowledge from a mission
        manifest (sequence of TaskSpec or Task objects). Never retains mutable
        references to global Task objects or shared peer state.
        """
        peer_count = int(getattr(config, "N_AMVS", 5) if n_amvs is None else n_amvs)
        if peer_count < 1:
            raise ValueError(f"n_amvs must be >= 1, got {peer_count!r}")

        self.task_specs = {}
        self.local_task_table = {}
        self.author_seq = {}

        specs = []
        seen_ids = set()
        for item in manifest:
            if isinstance(item, TaskSpec):
                spec = item
            elif isinstance(item, Task):
                if getattr(item, "is_dummy", False):
                    continue
                spec = TaskSpec.from_task(item)
            else:
                raise TypeError(f"Manifest item must be TaskSpec or Task, got {type(item).__name__}")
            if spec.task_id in seen_ids:
                raise ValueError(f"Duplicate task_id {spec.task_id!r} in mission manifest")
            seen_ids.add(spec.task_id)
            specs.append(spec)

        specs.sort(key=lambda s: s.task_id)
        for spec in specs:
            tid = spec.task_id
            self.task_specs[tid] = spec
            self.author_seq[tid] = 0
            self.local_task_table[tid] = TaskKnowledge(
                tid=tid,
                spec=spec,
                completions=set(),
                claims_by_amv={aid: None for aid in range(peer_count)},
                fenced_up_to_seq={aid: 0 for aid in range(peer_count)},
            )
        self.local_active_tid = None
        self.local_current_bid = 0.0
        self.local_task_waiting_time = {tid: 0 for tid in self.local_task_table}
        self.rebid_cooldown_until = {}
        self.recovery_barrier_ts = {}
        self._coord_seq_tx = {}
        self._last_coord_seq_rx = {}
        self._seen_coord_message_ids = set()
        self.local_coord_inbox = []
        self._pending_cbba_snapshot = {}
        self._serving_fault_flag = False
        self._pending_exec_outbound = []
        self._pending_trust_release_descriptors = []
        self._last_completed_event = None
        self.coord_diagnostics = defaultdict(int)

    def next_task_author_seq(self, tid: int) -> int:
        """Advance and return this AMV's monotonic single-writer sequence for tid."""
        if tid not in self.local_task_table:
            raise KeyError(f"Unknown task_id {tid!r} in AMV{self.amv_id} local_task_table")
        fenced_floor = int(self.local_task_table[tid].fenced_up_to_seq.get(self.amv_id, 0))
        curr = int(self.author_seq.get(tid, 0))
        nxt = max(curr, fenced_floor) + 1
        self.author_seq[tid] = nxt
        return nxt

    def record_local_claim(
        self,
        tid: int,
        bid_value: float,
        current_timestep: int,
        lease_ttl: Optional[int] = None,
    ) -> OwnerSlot:
        """Record a local claim slot strictly inside this AMV's local_task_table."""
        tk = self.local_task_table[tid]
        ttl = int(getattr(config, "CLAIM_LEASE_TTL", 40) if lease_ttl is None else lease_ttl)
        seq = self.next_task_author_seq(tid)
        slot = OwnerSlot(
            amv_id=int(self.amv_id),
            seq=seq,
            status="claimed",
            bid_value=normalize_float(bid_value),
            claimed_at=int(current_timestep),
            lease_expires_at=int(current_timestep) + ttl,
            serving_started_at=None,
            remaining_dwell_est=0,
            updated_at=int(current_timestep),
        )
        tk.claims_by_amv[int(self.amv_id)] = slot
        return slot.clone()

    def record_local_serving(
        self,
        tid: int,
        current_timestep: int,
        bid_value: Optional[float] = None,
        dwell_time: Optional[int] = None,
    ) -> OwnerSlot:
        """Record a local serving slot strictly inside this AMV's local_task_table."""
        tk = self.local_task_table[tid]
        prev = tk.claims_by_amv.get(int(self.amv_id))
        dwell = int(getattr(config, "TASK_DWELL_TIME", 8) if dwell_time is None else dwell_time)
        hard_timeout = int(getattr(config, "SERVING_HARD_TIMEOUT", 30))
        resolved_bid = (
            normalize_float(bid_value)
            if bid_value is not None
            else (prev.bid_value if prev is not None else 0.0)
        )
        claimed_at = prev.claimed_at if (prev is not None and prev.status == "claimed") else int(current_timestep)
        seq = self.next_task_author_seq(tid)
        slot = OwnerSlot(
            amv_id=int(self.amv_id),
            seq=seq,
            status="serving",
            bid_value=resolved_bid,
            claimed_at=claimed_at,
            lease_expires_at=int(current_timestep) + hard_timeout,
            serving_started_at=int(current_timestep),
            remaining_dwell_est=dwell,
            updated_at=int(current_timestep),
        )
        tk.claims_by_amv[int(self.amv_id)] = slot
        return slot.clone()

    def record_local_release(
        self,
        tid: int,
        current_timestep: int,
        bid_value: float = 0.0,
    ) -> OwnerSlot:
        """
        Record an explicit release slot strictly inside this AMV's local_task_table.
        Preserves the prior episode's `claimed_at` when transitioning out of an
        active claim/serving slot while recording the release time in `updated_at`.
        """
        tk = self.local_task_table[tid]
        prev = tk.claims_by_amv.get(int(self.amv_id))
        claimed_at = (
            int(prev.claimed_at)
            if (prev is not None and prev.status in ("claimed", "serving"))
            else int(current_timestep)
        )
        seq = self.next_task_author_seq(tid)
        slot = OwnerSlot(
            amv_id=int(self.amv_id),
            seq=seq,
            status="released",
            bid_value=normalize_float(bid_value),
            claimed_at=claimed_at,
            lease_expires_at=int(current_timestep),
            serving_started_at=None,
            remaining_dwell_est=0,
            updated_at=int(current_timestep),
        )
        tk.claims_by_amv[int(self.amv_id)] = slot
        return slot.clone()

    def record_local_completion(
        self,
        tid: int,
        current_timestep: int,
        quality: str = "completed_clean",
        completion_sig: Optional[str] = None,
    ) -> CompletionEvent:
        """Record a completion event strictly inside this AMV's local_task_table."""
        tk = self.local_task_table[tid]
        ev = CompletionEvent(
            event_id=f"comp-{int(tid)}-{int(self.amv_id)}-{int(current_timestep)}",
            completed_by=int(self.amv_id),
            completed_at=int(current_timestep),
            quality=str(quality),
            completion_sig=completion_sig,
        )
        tk.completions.add(ev)
        return ev

    def get_local_task_knowledge(self, tid: int) -> Optional[TaskKnowledge]:
        """Return an independent copy of this AMV's local knowledge for tid."""
        tk = self.local_task_table.get(tid)
        return tk.clone() if tk is not None else None

    # ── Stage 2C-3: Epistemic Peer View, Local Projections & Coord Validation ──

    def tick_local_task_waiting(self):
        """Increment per-AMV local waiting counters for locally unassigned tasks."""
        for tid, tk in self.local_task_table.items():
            eff_st, _, _ = derive_local_task_view(tk)
            if eff_st == "unassigned":
                self.local_task_waiting_time[tid] = int(self.local_task_waiting_time.get(tid, 0)) + 1

    def get_local_task_view(self, tid: int) -> LocalTaskView:
        """Return an immutable LocalTaskView projected strictly from local_task_table."""
        tk = self.local_task_table[int(tid)]
        eff_st, eff_own, eff_slot = derive_local_task_view(tk)
        return LocalTaskView(
            tid=int(tid),
            position=tk.spec.position,
            priority_weight=float(tk.spec.priority_weight),
            arrival_order=int(tk.spec.arrival_order),
            status=str(eff_st),
            assigned_to=eff_own,
            winning_slot=eff_slot.clone() if eff_slot is not None else None,
            waiting_time=int(self.local_task_waiting_time.get(int(tid), 0)),
        )

    def get_local_unassigned_task_views(self, current_timestep: int = 0) -> list:
        """Return locally unassigned task views not currently in per-task rebid cooldown."""
        t_cur = int(current_timestep)
        out = []
        for tid in sorted(self.local_task_table.keys()):
            if int(self.rebid_cooldown_until.get(tid, -1)) > t_cur:
                continue
            tv = self.get_local_task_view(tid)
            if tv.status == "unassigned":
                out.append(tv)
        return out

    def get_local_non_completed_task_views(self) -> list:
        """Return read-only views for all locally non-completed tasks."""
        out = []
        for tid in sorted(self.local_task_table.keys()):
            tv = self.get_local_task_view(tid)
            if tv.status != "completed":
                out.append(tv)
        return out

    def get_local_remaining_task_count(self) -> int:
        """Return number of locally non-completed tasks."""
        return sum(
            1 for tk in self.local_task_table.values()
            if derive_local_task_view(tk)[0] != "completed"
        )

    def build_local_epistemic_peer_view(self, current_timestep: int) -> dict:
        """
        Synthesize strictly local peer knowledge from `neighbor_reachability`
        and `neighbor_telemetry` without accessing comms or sibling AMVs.
        """
        t_cur = int(current_timestep)
        self.refresh_telemetry_staleness(t_cur)
        staleness_window = int(getattr(config, "TELEMETRY_STALENESS_WINDOW", 10))

        live_fresh_peers = {}
        live_stale_peers = set()
        reachable_peers = set()
        suspect_peers = set()
        unreachable_peers = set()
        component_peers = set()
        active_ewmas = []

        for nid in sorted(self.neighbor_reachability.keys()):
            rec = self.neighbor_reachability[nid]
            if rec.state == "REACHABLE":
                reachable_peers.add(nid)
                component_peers.add(nid)
                active_ewmas.append(float(rec.link_quality_ewma))
                tel_entry = self.neighbor_telemetry.get(nid)
                if (
                    tel_entry is not None
                    and not bool(tel_entry.get("is_stale", True))
                    and int(tel_entry.get("age", staleness_window + 1)) <= staleness_window
                ):
                    live_fresh_peers[nid] = copy.deepcopy(tel_entry["telemetry"])
                else:
                    live_stale_peers.add(nid)
            elif rec.state == "SUSPECT":
                suspect_peers.add(nid)
                component_peers.add(nid)
                active_ewmas.append(float(rec.link_quality_ewma))
            elif rec.state == "UNREACHABLE":
                unreachable_peers.add(nid)

        min_ewma = min(active_ewmas) if active_ewmas else 1.0
        return {
            "live_fresh_peers": live_fresh_peers,
            "live_stale_peers": live_stale_peers,
            "reachable_peers": reachable_peers,
            "suspect_peers": suspect_peers,
            "unreachable_peers": unreachable_peers,
            "component_peers": component_peers,
            "min_active_ewma": float(min_ewma),
            "local_connectivity_state": str(self.local_connectivity_state),
            "is_locally_partitioned": self.is_locally_partitioned(),
            "is_locally_isolated": self.is_locally_isolated(),
            "startup_isolated": bool(self.startup_isolated),
        }

    def next_coord_seq_tx(self, msg_type: str, tid_or_minus1: int) -> int:
        """Advance and return monotonic outbound coord_seq for (msg_type, tid_or_minus1)."""
        key = (str(msg_type), int(tid_or_minus1))
        nxt = int(self._coord_seq_tx.get(key, 0)) + 1
        self._coord_seq_tx[key] = nxt
        return nxt

    def commit_local_claim(self, tid: int, bid_value: float, current_timestep: int) -> OwnerSlot:
        """Commit a local ownership claim and enter FSM_REACHING without reading shared Task."""
        tid_i = int(tid)
        if derive_local_task_view(self.local_task_table[tid_i])[0] == "completed":
            raise ValueError(f"AMV{self.amv_id} cannot claim already completed T{tid_i}")
        slot = self.record_local_claim(tid_i, bid_value, int(current_timestep))
        self.local_active_tid = tid_i
        self.local_current_bid = float(slot.bid_value)
        self.enter_reaching(reason=f"local_claim_T{tid_i}", timestep=int(current_timestep))
        return slot

    def release_current_task_local(
        self,
        current_timestep: int,
        reason: str = "released",
        set_cooldown: bool = False,
        next_fsm: Optional[str] = None,
    ) -> Optional[OwnerSlot]:
        """Release this AMV's local_active_tid cleanly inside local_task_table."""
        tid = self.local_active_tid
        if tid is None:
            return None
        t_cur = int(current_timestep)
        slot = self.record_local_release(tid, t_cur, bid_value=self.local_current_bid)
        self.local_active_tid = None
        self.local_current_bid = 0.0
        self._serving_fault_flag = False
        if set_cooldown:
            backoff = int(getattr(config, "RECOVERY_BACKOFF_BASE", 10))
            self.rebid_cooldown_until[int(tid)] = t_cur + backoff
        target_fsm = config.FSM_ASSIGNMENT if next_fsm is None else next_fsm
        if target_fsm == config.FSM_IDLE:
            self.enter_idle(reason=reason, timestep=t_cur)
        elif target_fsm == config.FSM_ASSIGNMENT:
            self.enter_assignment(reason=reason, timestep=t_cur)
        return slot

    def make_auction_descriptor(self, tid: int, bid_value: float, current_timestep: int) -> dict:
        """Build a 1-hop outbound auction bid descriptor."""
        tid_i = int(tid)
        t_cur = int(current_timestep)
        seq = self.next_coord_seq_tx("auction", tid_i)
        return {
            "sender_id": int(self.amv_id),
            "target_id": None,
            "message_type": "auction",
            "payload": {
                "type": "auction",
                "action": "bid",
                "amv_id": int(self.amv_id),
                "task_id": tid_i,
                "bid_value": normalize_float(bid_value),
                "coord_seq": int(seq),
                "created_at": t_cur,
                "hop_count": 0,
            },
            "size_bits": int(getattr(config, "AUCTION_MSG_BITS", 512)),
            "ttl_steps": int(getattr(config, "NEGOTIATION_TTL_STEPS", 10)),
        }

    def make_auction_withdraw_descriptor(
        self, tid: int, pre_withdraw_floor: float, current_timestep: int
    ) -> dict:
        """Build a 1-hop outbound auction withdraw descriptor sharing ("auction", tid) stream."""
        tid_i = int(tid)
        t_cur = int(current_timestep)
        seq = self.next_coord_seq_tx("auction", tid_i)
        return {
            "sender_id": int(self.amv_id),
            "target_id": None,
            "message_type": "auction",
            "payload": {
                "type": "auction",
                "action": "withdraw",
                "amv_id": int(self.amv_id),
                "task_id": tid_i,
                "pre_withdraw_floor": normalize_float(pre_withdraw_floor),
                "coord_seq": int(seq),
                "created_at": t_cur,
                "hop_count": 0,
            },
            "size_bits": int(getattr(config, "AUCTION_MSG_BITS", 512)),
            "ttl_steps": int(getattr(config, "NEGOTIATION_TTL_STEPS", 10)),
        }

    def make_outbid_descriptor(
        self, target_amv_id: int, tid: int, bid_value: float, current_timestep: int
    ) -> dict:
        """Build a unicast 1-hop outbound outbid descriptor (`winner_id == sender_id`)."""
        tid_i = int(tid)
        t_cur = int(current_timestep)
        seq = self.next_coord_seq_tx("outbid", tid_i)
        return {
            "sender_id": int(self.amv_id),
            "target_id": int(target_amv_id),
            "message_type": "outbid",
            "payload": {
                "type": "outbid",
                "task_id": tid_i,
                "winner_id": int(self.amv_id),
                "target_amv_id": int(target_amv_id),
                "bid_value": normalize_float(bid_value),
                "coord_seq": int(seq),
                "created_at": t_cur,
                "hop_count": 0,
                "message_priority": "critical",
            },
            "size_bits": int(getattr(config, "AUCTION_MSG_BITS", 512)),
            "ttl_steps": int(getattr(config, "NEGOTIATION_TTL_STEPS", 10)),
        }

    def make_task_event_descriptor(
        self,
        tid: int,
        slot_or_ev,
        current_timestep: int,
        release_floor_price: float = 0.0,
    ) -> dict:
        """Build a 1-hop broadcast `task_event` descriptor from an OwnerSlot or CompletionEvent."""
        tid_i = int(tid)
        t_cur = int(current_timestep)
        seq = self.next_coord_seq_tx("task_event", tid_i)
        if isinstance(slot_or_ev, CompletionEvent):
            payload = {
                "type": "task_event",
                "amv_id": int(self.amv_id),
                "task_id": tid_i,
                "status": "completed",
                "coord_seq": int(seq),
                "created_at": t_cur,
                "hop_count": 0,
                "message_priority": "critical",
                "completion_event": {
                    "event_id": str(slot_or_ev.event_id),
                    "completed_by": int(slot_or_ev.completed_by),
                    "completed_at": int(slot_or_ev.completed_at),
                    "quality": str(slot_or_ev.quality),
                    "completion_sig": slot_or_ev.completion_sig,
                },
            }
        else:
            slot = slot_or_ev
            payload = {
                "type": "task_event",
                "amv_id": int(self.amv_id),
                "task_id": tid_i,
                "status": str(slot.status),
                "coord_seq": int(seq),
                "created_at": t_cur,
                "hop_count": 0,
                "release_floor_price": normalize_float(release_floor_price),
                "slot_dict": {
                    "amv_id": int(slot.amv_id),
                    "seq": int(slot.seq),
                    "status": str(slot.status),
                    "bid_value": normalize_float(slot.bid_value),
                    "claimed_at": int(slot.claimed_at),
                    "lease_expires_at": int(slot.lease_expires_at),
                    "serving_started_at": None if slot.serving_started_at is None else int(slot.serving_started_at),
                    "remaining_dwell_est": int(slot.remaining_dwell_est),
                    "updated_at": int(slot.updated_at),
                },
            }
            if slot.status == "serving":
                payload["message_priority"] = "critical"
        return {
            "sender_id": int(self.amv_id),
            "target_id": None,
            "message_type": "task_event",
            "payload": payload,
            "size_bits": int(getattr(config, "TASK_EVENT_MSG_BITS", 512)),
            "ttl_steps": int(getattr(config, "NEGOTIATION_TTL_STEPS", 10)),
        }

    def cleanup_expired_cbba_buffers(self, current_timestep: int):
        """Purge expired, barrier-stale, or UNREACHABLE incomplete CBBA snapshot buffers."""
        t_cur = int(current_timestep)
        buf_ttl = int(getattr(config, "CBBA_CHUNK_BUFFER_TTL_STEPS", 14))
        for origin_id in list(self._pending_cbba_snapshot.keys()):
            pending = self._pending_cbba_snapshot[origin_id]
            age_expired = (t_cur - int(pending["first_rx_ts"])) > buf_ttl
            env_expired = (
                pending.get("max_expires_at") is not None
                and t_cur > int(pending["max_expires_at"])
            )
            rec = self.neighbor_reachability.get(origin_id)
            unreach = (rec is not None and rec.state == "UNREACHABLE")
            barrier_stale = int(pending["created_at"]) < int(self.recovery_barrier_ts.get(origin_id, 0))
            if age_expired or env_expired or unreach or barrier_stale:
                del self._pending_cbba_snapshot[origin_id]
                self.coord_diagnostics["cbba_incomplete_expired_count"] += 1

    @staticmethod
    def _is_non_bool_int(val) -> bool:
        return not isinstance(val, bool) and isinstance(val, int)

    def _validate_cbba_chunk_schema(self, payload: dict, origin_id: int) -> Optional[dict]:
        """Validate CBBA snapshot/chunk payload limits and return normalized entries, or None."""
        max_chunks = int(getattr(config, "MAX_CBBA_CHUNKS", 255))
        max_amv_id = int(getattr(config, "MAX_AMV_ID", 15))
        max_task_id = int(getattr(config, "MAX_TASK_ID", 255))
        if not (0 <= origin_id <= max_amv_id):
            return None

        snapshot_seq_raw = payload.get("snapshot_seq", payload.get("coord_seq"))
        chunk_idx = payload.get("chunk_idx", 0)
        num_chunks = payload.get("num_chunks", 1)
        if not (
            self._is_non_bool_int(snapshot_seq_raw)
            and self._is_non_bool_int(chunk_idx)
            and self._is_non_bool_int(num_chunks)
        ):
            return None
        if not (1 <= int(num_chunks) <= max_chunks) or not (0 <= int(chunk_idx) < int(num_chunks)):
            return None

        s_raw = payload.get("s")
        if not isinstance(s_raw, dict):
            return None
        s_norm = {}
        for k_raw, v_raw in s_raw.items():
            try:
                k_int = int(k_raw) if not isinstance(k_raw, bool) else -1
            except (TypeError, ValueError):
                return None
            if k_int < 0 or not self._is_non_bool_int(v_raw) or int(v_raw) < 0:
                return None
            s_norm[k_int] = int(v_raw)

        norm_entries = []
        if "entries" in payload:
            entries_raw = payload.get("entries")
            if not isinstance(entries_raw, (list, tuple)):
                return None
            for item in entries_raw:
                if not isinstance(item, (list, tuple)) or len(item) != 3:
                    return None
                tid_raw, bid_raw, win_raw = item
                if not self._is_non_bool_int(tid_raw):
                    return None
                tid_i = int(tid_raw)
                if not (0 <= tid_i <= max_task_id) or tid_i not in self.local_task_table:
                    return None
                try:
                    bid_f = normalize_float(bid_raw)
                except ValueError:
                    return None
                if win_raw is None:
                    win_i = None
                elif self._is_non_bool_int(win_raw) and 0 <= int(win_raw) <= max_amv_id:
                    win_i = int(win_raw)
                else:
                    return None
                norm_entries.append((tid_i, bid_f, win_i))
        else:
            y_raw = payload.get("y")
            z_raw = payload.get("z")
            if not isinstance(y_raw, dict) or not isinstance(z_raw, dict):
                return None
            for k_raw, w_raw in z_raw.items():
                try:
                    tid_i = int(k_raw) if not isinstance(k_raw, bool) else -1
                except (TypeError, ValueError):
                    return None
                if not (0 <= tid_i <= max_task_id) or tid_i not in self.local_task_table:
                    return None
                if w_raw is None:
                    continue
                if not self._is_non_bool_int(w_raw) or not (0 <= int(w_raw) <= max_amv_id):
                    return None
                b_raw = y_raw.get(str(tid_i), y_raw.get(tid_i, 0.0))
                try:
                    bid_f = normalize_float(b_raw)
                except ValueError:
                    return None
                norm_entries.append((tid_i, bid_f, int(w_raw)))

        return {
            "snapshot_seq": int(snapshot_seq_raw),
            "chunk_idx": int(chunk_idx),
            "num_chunks": int(num_chunks),
            "entries": norm_entries,
            "s": s_norm,
            "timestamp": int(payload.get("timestamp", payload["created_at"])),
        }

    def ingest_coord_envelopes(self, envelopes: list, current_timestep: int) -> list:
        """
        Execute the 6+1 step ingress pipeline (`AMV` side of Stage 2C-3):
          1. Ownership & non-self
          2. HMAC checksum & TTL expiration
          3. Envelope message_id deduplication
          4. Direct 1-hop origin identity & no-relay check (incl. verified outbid origin)
          5. Type-specific schema, per-(origin, mtype, tid) or (origin, 'cbba', -1) watermark
          6. Recovery barrier (bypassed strictly for monotone CompletionEvent)
          7. Bounded atomic CBBA chunk assembly before admitting to local_coord_inbox
        """
        from security.message_integrity import MessageIntegrityVerifier

        t_cur = int(current_timestep)
        self.cleanup_expired_cbba_buffers(t_cur)
        accepted = []

        for env in envelopes:
            payload = getattr(env, "payload", None)
            mtype = getattr(env, "message_type", None)
            sender_id = getattr(env, "sender_id", None)
            receiver_id = getattr(env, "receiver_id", None)
            msg_id = getattr(env, "message_id", None)
            expires_at = getattr(env, "expires_at", None)

            # Step 1: Ownership & Non-Self
            if (
                not self._is_non_bool_int(receiver_id)
                or int(receiver_id) != int(self.amv_id)
                or not isinstance(payload, dict)
                or mtype not in ("auction", "outbid", "task_event", "cbba")
                or payload.get("type") != mtype
                or not self._is_non_bool_int(sender_id)
                or int(sender_id) == int(self.amv_id)
                or not isinstance(msg_id, str)
                or not msg_id.strip()
            ):
                self.coord_diagnostics["invalid_ownership_drops"] += 1
                continue

            # Step 2: HMAC integrity & TTL
            if not MessageIntegrityVerifier.verify_checksum(payload):
                self.coord_diagnostics["checksum_invalid_drops"] += 1
                continue
            if getattr(config, "MESSAGE_TTL_ENABLED", False) and expires_at is not None and t_cur > int(expires_at):
                self.coord_diagnostics["expired_drops"] += 1
                continue

            # Step 3: Envelope message_id dedup
            if msg_id in self._seen_coord_message_ids:
                self.coord_diagnostics["duplicate_msg_id_drops"] += 1
                continue

            # Step 4: Direct-neighbor origin identity & no-relay
            origin_raw = payload.get("winner_id") if mtype == "outbid" else payload.get("amv_id")
            hop_raw = payload.get("hop_count", 0)
            if (
                not self._is_non_bool_int(origin_raw)
                or not self._is_non_bool_int(hop_raw)
                or int(origin_raw) != int(sender_id)
                or int(hop_raw) != 0
                or int(origin_raw) == int(self.amv_id)
            ):
                self.coord_diagnostics["relayed_not_permitted_drops"] += 1
                continue
            origin_id = int(origin_raw)

            created_raw = payload.get("created_at")
            cseq_raw = payload.get("coord_seq")
            if (
                not self._is_non_bool_int(created_raw)
                or not self._is_non_bool_int(cseq_raw)
                or int(created_raw) < 0
                or int(created_raw) > t_cur
                or int(cseq_raw) < 1
            ):
                self.coord_diagnostics["schema_invalid_drops"] += 1
                continue
            created_at = int(created_raw)
            coord_seq = int(cseq_raw)

            # Common Step 6 Recovery Barrier predicate
            barrier_enabled = (
                bool(getattr(config, "REACHABILITY_COORD_ENABLED", False))
                and bool(getattr(config, "COORD_RECOVERY_BARRIER_ENABLED", True))
            )
            rec = self.neighbor_reachability.get(origin_id)
            is_pre_barrier = (
                barrier_enabled
                and (
                    created_at < int(self.recovery_barrier_ts.get(origin_id, 0))
                    or (rec is not None and rec.state == "UNREACHABLE" and created_at < int(rec.last_state_change_timestep))
                )
            )

            # Type-specific Step 5 & 6
            if mtype == "cbba":
                parsed = self._validate_cbba_chunk_schema(payload, origin_id)
                if parsed is None or parsed["snapshot_seq"] != coord_seq:
                    self.coord_diagnostics["schema_invalid_drops"] += 1
                    continue
                snapshot_seq = parsed["snapshot_seq"]
                wm_key = (origin_id, "cbba", -1)
                if snapshot_seq <= int(self._last_coord_seq_rx.get(wm_key, 0)):
                    self.coord_diagnostics["out_of_order_coord_seq_drops"] += 1
                    continue
                if is_pre_barrier:
                    self.coord_diagnostics["stale_pre_recovery_drops"] += 1
                    continue

                self._seen_coord_message_ids.add(msg_id)
                num_chunks = parsed["num_chunks"]
                chunk_idx = parsed["chunk_idx"]

                if num_chunks == 1:
                    if origin_id in self._pending_cbba_snapshot:
                        del self._pending_cbba_snapshot[origin_id]
                        self.coord_diagnostics["cbba_incomplete_superseded_count"] += 1
                    y_full = {int(tid): float(bid) for (tid, bid, win) in parsed["entries"] if win is not None}
                    z_full = {int(tid): int(win) for (tid, bid, win) in parsed["entries"] if win is not None}
                    self._last_coord_seq_rx[wm_key] = snapshot_seq
                    assembled = {
                        "type": "cbba",
                        "amv_id": origin_id,
                        "timestamp": parsed["timestamp"],
                        "created_at": created_at,
                        "coord_seq": snapshot_seq,
                        "snapshot_seq": snapshot_seq,
                        "y": y_full,
                        "z": z_full,
                        "s": parsed["s"],
                        "hop_count": 0,
                    }
                    self.local_coord_inbox.append(assembled)
                    accepted.append(assembled)
                else:
                    pending = self._pending_cbba_snapshot.get(origin_id)
                    if pending is not None and snapshot_seq < int(pending["snapshot_seq"]):
                        self.coord_diagnostics["out_of_order_coord_seq_drops"] += 1
                        continue
                    if pending is not None and snapshot_seq > int(pending["snapshot_seq"]):
                        del self._pending_cbba_snapshot[origin_id]
                        self.coord_diagnostics["cbba_incomplete_superseded_count"] += 1
                        pending = None
                    if pending is None:
                        pending = {
                            "snapshot_seq": snapshot_seq,
                            "created_at": created_at,
                            "timestamp": parsed["timestamp"],
                            "num_chunks": num_chunks,
                            "first_rx_ts": t_cur,
                            "max_expires_at": None if expires_at is None else int(expires_at),
                            "chunks": {},
                            "s": copy.deepcopy(parsed["s"]),
                        }
                        self._pending_cbba_snapshot[origin_id] = pending
                    if num_chunks != int(pending["num_chunks"]):
                        self.coord_diagnostics["schema_invalid_drops"] += 1
                        continue
                    if chunk_idx in pending["chunks"]:
                        self.coord_diagnostics["cbba_duplicate_chunk_ignored"] += 1
                        continue
                    pending["chunks"][chunk_idx] = parsed["entries"]
                    if expires_at is not None:
                        cur_exp = pending["max_expires_at"]
                        pending["max_expires_at"] = int(expires_at) if cur_exp is None else min(int(cur_exp), int(expires_at))
                    if chunk_idx == 0:
                        pending["s"] = copy.deepcopy(parsed["s"])

                    if len(pending["chunks"]) == num_chunks and set(pending["chunks"].keys()) == set(range(num_chunks)):
                        del self._pending_cbba_snapshot[origin_id]
                        y_full = {}
                        z_full = {}
                        for idx_c in range(num_chunks):
                            for (tid, bid, win) in pending["chunks"][idx_c]:
                                if win is not None:
                                    y_full[int(tid)] = float(bid)
                                    z_full[int(tid)] = int(win)
                        self._last_coord_seq_rx[wm_key] = snapshot_seq
                        assembled = {
                            "type": "cbba",
                            "amv_id": origin_id,
                            "timestamp": int(pending["timestamp"]),
                            "created_at": int(pending["created_at"]),
                            "coord_seq": snapshot_seq,
                            "snapshot_seq": snapshot_seq,
                            "y": y_full,
                            "z": z_full,
                            "s": pending["s"],
                            "hop_count": 0,
                        }
                        self.local_coord_inbox.append(assembled)
                        accepted.append(assembled)
                continue

            # Task-scoped frames: auction, outbid, task_event
            tid_raw = payload.get("task_id")
            if not self._is_non_bool_int(tid_raw) or int(tid_raw) not in self.local_task_table:
                self.coord_diagnostics["schema_invalid_drops"] += 1
                continue
            tid = int(tid_raw)

            norm_payload = copy.deepcopy(payload)
            schema_ok = True
            if mtype == "auction":
                action = payload.get("action", "bid")
                if action == "bid":
                    try:
                        norm_payload["bid_value"] = normalize_float(payload.get("bid_value"))
                    except (TypeError, ValueError):
                        schema_ok = False
                elif action == "withdraw":
                    try:
                        norm_payload["pre_withdraw_floor"] = normalize_float(payload.get("pre_withdraw_floor", 0.0))
                    except (TypeError, ValueError):
                        schema_ok = False
                else:
                    schema_ok = False
            elif mtype == "outbid":
                target_id = payload.get("target_amv_id")
                if target_id is not None and (not self._is_non_bool_int(target_id) or int(target_id) != int(self.amv_id)):
                    schema_ok = False
                else:
                    try:
                        norm_payload["bid_value"] = normalize_float(payload.get("bid_value"))
                    except (TypeError, ValueError):
                        schema_ok = False
            elif mtype == "task_event":
                ev_status = payload.get("status")
                if ev_status == "completed":
                    comp = payload.get("completion_event")
                    if (
                        not isinstance(comp, dict)
                        or not isinstance(comp.get("event_id"), str)
                        or not comp.get("event_id", "").strip()
                        or not self._is_non_bool_int(comp.get("completed_by"))
                        or int(comp["completed_by"]) != origin_id
                        or not self._is_non_bool_int(comp.get("completed_at"))
                        or int(comp["completed_at"]) < 0
                        or not isinstance(comp.get("quality"), str)
                        or not comp["quality"].strip()
                    ):
                        schema_ok = False
                elif ev_status in ("claimed", "serving", "released"):
                    sd = payload.get("slot_dict")
                    if (
                        not isinstance(sd, dict)
                        or not self._is_non_bool_int(sd.get("amv_id"))
                        or int(sd["amv_id"]) != origin_id
                        or not self._is_non_bool_int(sd.get("seq"))
                        or int(sd["seq"]) < 1
                        or not self._is_non_bool_int(sd.get("claimed_at"))
                        or not self._is_non_bool_int(sd.get("lease_expires_at"))
                        or not self._is_non_bool_int(sd.get("updated_at"))
                    ):
                        schema_ok = False
                    else:
                        try:
                            sd_bid = normalize_float(sd.get("bid_value"))
                            norm_payload["slot_dict"]["bid_value"] = sd_bid
                            norm_payload["release_floor_price"] = normalize_float(
                                payload.get("release_floor_price", 0.0)
                            )
                        except (TypeError, ValueError):
                            schema_ok = False
                else:
                    schema_ok = False

            if not schema_ok:
                self.coord_diagnostics["schema_invalid_drops"] += 1
                continue

            wm_key = (origin_id, mtype, tid)
            if coord_seq <= int(self._last_coord_seq_rx.get(wm_key, 0)):
                self.coord_diagnostics["out_of_order_coord_seq_drops"] += 1
                continue

            monotone_completion = (mtype == "task_event" and payload.get("status") == "completed")
            if not monotone_completion and is_pre_barrier:
                self.coord_diagnostics["stale_pre_recovery_drops"] += 1
                continue

            self._seen_coord_message_ids.add(msg_id)
            self._last_coord_seq_rx[wm_key] = coord_seq
            self.local_coord_inbox.append(norm_payload)
            accepted.append(norm_payload)

        return accepted

    def drain_coord_inbox(self) -> list:
        """Drain and return all validated inbound coordination messages."""
        msgs = list(self.local_coord_inbox)
        self.local_coord_inbox.clear()
        return msgs

    def ingest_task_event(self, msg: dict, current_timestep: int) -> tuple:
        """
        Apply a validated `task_event` message strictly into `self.local_task_table`.
        Returns `(changed: bool, preemption_needed: bool)`.
        """
        tid = int(msg["task_id"])
        sender_id = int(msg["amv_id"])
        status = str(msg["status"])
        tk = self.local_task_table[tid]
        changed = False
        preemption_needed = False

        if status == "completed":
            comp = msg["completion_event"]
            ev = CompletionEvent(
                event_id=str(comp["event_id"]),
                completed_by=int(comp["completed_by"]),
                completed_at=int(comp["completed_at"]),
                quality=str(comp["quality"]),
                completion_sig=comp.get("completion_sig"),
            )
            if ev not in tk.completions:
                tk.completions.add(ev)
                changed = True
            if self.local_active_tid == tid and self.fsm_state in (config.FSM_REACHING, config.FSM_SERVING):
                preemption_needed = True
            return changed, preemption_needed

        sd = msg["slot_dict"]
        slot = OwnerSlot(
            amv_id=int(sd["amv_id"]),
            seq=int(sd["seq"]),
            status=str(status),
            bid_value=normalize_float(sd["bid_value"]),
            claimed_at=int(sd["claimed_at"]),
            lease_expires_at=int(sd["lease_expires_at"]),
            serving_started_at=(
                None if sd.get("serving_started_at") is None else int(sd["serving_started_at"])
            ),
            remaining_dwell_est=int(sd.get("remaining_dwell_est", 0)),
            updated_at=int(sd["updated_at"]),
        )
        fenced_floor = int(tk.fenced_up_to_seq.get(sender_id, 0))
        cur_slot = tk.claims_by_amv.get(sender_id)
        cur_seq = int(cur_slot.seq) if cur_slot is not None else 0
        if slot.seq > max(cur_seq, fenced_floor):
            tk.claims_by_amv[sender_id] = slot
            changed = True
            if self.local_active_tid == tid and self.fsm_state == config.FSM_REACHING:
                eff_st, eff_own, _ = derive_local_task_view(tk)
                if eff_st in ("claimed", "serving") and eff_own is not None and eff_own != int(self.amv_id):
                    preemption_needed = True

        return changed, preemption_needed

    def __repr__(self):
        if getattr(config, "DECENTRALIZED_COORD_ENABLED", False):
            task_id = self.local_active_tid
        else:
            task_id = self.assigned_task.task_id if self.assigned_task else None
        return (f"AMV(id={self.amv_id}, fsm={self.fsm_state}, "
                f"pos=({self.position[0]:.0f},{self.position[1]:.0f}), "
                f"energy={self.energy:.1f}, fault={self.fault_state}, "
                f"avail={self.availability:.2f}, task={task_id})")
