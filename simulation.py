"""
simulation.py — AMV and Task classes for the AUV swarm simulation.
Upgraded with 6-state LFSM from Miele, Lippi & Gasparri (IEEE TASE 2025).
"""
import copy
import math
import os
import pickle
import random
from collections import deque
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
        if self.assigned_task is not None:
            self.assigned_task._had_fault_during_serving = (self.fault_state != "normal")

    def enter_idle(self, reason="no_task_or_paused", timestep=None):
        """Enter Idle state (dummy task or paused by Algorithm 1)."""
        self.transition_to(config.FSM_IDLE, reason=reason, timestep=timestep)

    def enter_patrol(self, all_tasks=None, tasks=None, reason="patrol_orbit", timestep=None):
        """Enter Patrol state — move toward unassigned tasks."""
        self.transition_to(config.FSM_PATROL, reason=reason, timestep=timestep)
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

        if self.assigned_task is None or self.assigned_task.status == "completed":
            return

        direction = self.assigned_task.position - self.position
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
        patrol_speed = self.speed * config.PATROL_SPEED_FRACTION

        target = getattr(self, 'patrol_target', np.array([500.0, 500.0]))
        direction = target - self.position
        dist = np.linalg.norm(direction)

        # When within 30m of target, pick a new unassigned task
        if dist < 30.0:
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
        if self.assigned_task is None or self.assigned_task.status == "completed":
            return False

        t = current_timestep if current_timestep is not None else getattr(self, "_current_timestep", 0)

        # True arrival check — uses real position
        true_dist = np.linalg.norm(self.position - self.assigned_task.position)
        if true_dist < config.TASK_COMPLETION_RADIUS:
            print(f"  [ARRIVED] t={t}: AMV{self.amv_id} reached T{self.assigned_task.task_id} "
                  f"true_dist={true_dist:.1f}m "
                  f"dvl_error={self.total_dvl_drift:.1f}m")
            self.enter_serving(reason=f"arrived_at_task_{self.assigned_task.task_id}", timestep=t)
            return True

        # Navigation: AMV thinks it has arrived via DVL estimate
        estimated_dist = np.linalg.norm(self.estimated_position - self.assigned_task.position)
        if estimated_dist < config.TASK_COMPLETION_RADIUS and true_dist < config.TASK_COMPLETION_RADIUS * 3:
            print(f"  [ARRIVED-DVL] t={t}: AMV{self.amv_id} T{self.assigned_task.task_id} "
                  f"est_dist={estimated_dist:.1f}m true_dist={true_dist:.1f}m "
                  f"dvl_error={self.total_dvl_drift:.1f}m")
            self.enter_serving(reason=f"arrived_at_task_{self.assigned_task.task_id}_dvl", timestep=t)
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

    def __repr__(self):
        task_id = self.assigned_task.task_id if self.assigned_task else None
        return (f"AMV(id={self.amv_id}, fsm={self.fsm_state}, "
                f"pos=({self.position[0]:.0f},{self.position[1]:.0f}), "
                f"energy={self.energy:.1f}, fault={self.fault_state}, "
                f"avail={self.availability:.2f}, task={task_id})")
