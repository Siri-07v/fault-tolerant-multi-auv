"""
simulation.py — AMV and Task classes for the AUV swarm simulation.
Upgraded with 6-state LFSM from Miele, Lippi & Gasparri (IEEE TASE 2025).
"""
import os
import pickle
import random
from collections import deque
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

    def __repr__(self):
        task_id = self.assigned_task.task_id if self.assigned_task else None
        return (f"AMV(id={self.amv_id}, fsm={self.fsm_state}, "
                f"pos=({self.position[0]:.0f},{self.position[1]:.0f}), "
                f"energy={self.energy:.1f}, fault={self.fault_state}, "
                f"avail={self.availability:.2f}, task={task_id})")
