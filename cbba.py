"""
cbba.py — Consensus-Based Bundle Algorithm (Choi, Brunet & How 2009)
distributed task allocation baseline comparison.
"""
import math
import copy
import numpy as np
import config
from consensus import compute_benefit_local, compute_adaptive_settle_steps
from symbolic_rules import SymbolicRuleEngine


def measure_cbba_wire_bits(payload: dict, n_amvs: int | None = None) -> int:
    """
    Compute exact encoded wire size (bits) of one CBBA snapshot/chunk payload
    matching the binary field specification in STAGE_2C_3_AUDIT_AND_DESIGN.md:
      fixed_base (396) + 16 * n_amvs + 44 * entry_count
    """
    n_val = int(getattr(config, "N_AMVS", 5) if n_amvs is None else n_amvs)
    fixed_bits = int(getattr(config, "CBBA_WIRE_FIXED_BASE_BITS", 396)) + 16 * n_val
    entry_bits = int(getattr(config, "CBBA_ENTRY_BITS", 44))
    if "entries" in payload:
        n_entries = len(payload["entries"])
    else:
        n_entries = sum(1 for w in payload.get("z", {}).values() if w is not None)
    return int(fixed_bits + entry_bits * n_entries)


def encode_cbba_chunks(
    amv_id: int,
    y_vec: dict,
    z_vec: dict,
    s_vec: dict,
    snapshot_seq: int,
    current_timestep: int,
    n_amvs: int,
    max_bits: int | None = None,
) -> list:
    """
    Serialize AMV `amv_id`'s complete sparse `(y, z, s)` snapshot into one or
    more non-truncating CBBA chunk payloads within `max_bits` (`CBBA_MSG_BITS`).
    Raises `ValueError` immediately if any field limit is exceeded—never silently truncates.
    """
    from simulation import normalize_float

    max_amv_id = int(getattr(config, "MAX_AMV_ID", 15))
    max_task_id = int(getattr(config, "MAX_TASK_ID", 255))
    max_chunks = int(getattr(config, "MAX_CBBA_CHUNKS", 255))
    fixed_base = int(getattr(config, "CBBA_WIRE_FIXED_BASE_BITS", 396))
    entry_bits = int(getattr(config, "CBBA_ENTRY_BITS", 44))

    if isinstance(amv_id, bool) or not isinstance(amv_id, int) or not (0 <= amv_id <= max_amv_id):
        raise ValueError(f"AMV ID {amv_id!r} exceeds 4-bit representable limit [0, {max_amv_id}]")
    if isinstance(n_amvs, bool) or not isinstance(n_amvs, int) or not (1 <= n_amvs <= max_amv_id + 1):
        raise ValueError(f"n_amvs {n_amvs!r} exceeds 4-bit limit [1, {max_amv_id + 1}]")

    budget = int(getattr(config, "CBBA_MSG_BITS", 1152) if max_bits is None else max_bits)
    fixed_bits = fixed_base + 16 * n_amvs
    if budget < fixed_bits + entry_bits:
        raise ValueError(
            f"CBBA packet budget {budget} bits < minimum {fixed_bits + entry_bits} bits "
            f"(fixed={fixed_bits} + entry={entry_bits})"
        )

    active_entries = []
    for tid_raw in sorted(z_vec.keys(), key=lambda k: int(k)):
        winner = z_vec[tid_raw]
        if winner is None:
            continue
        tid = int(tid_raw)
        if not (0 <= tid <= max_task_id):
            raise ValueError(f"Task ID {tid} exceeds 8-bit representable limit [0, {max_task_id}]")
        win_i = int(winner)
        if not (0 <= win_i <= max_amv_id):
            raise ValueError(f"Winner AMV ID {win_i} exceeds 4-bit representable limit [0, {max_amv_id}]")
        bid_f = normalize_float(y_vec.get(tid_raw, y_vec.get(tid, 0.0)))
        active_entries.append((tid, bid_f, win_i))

    entries_per_chunk = (budget - fixed_bits) // entry_bits
    if not active_entries:
        chunk_slices = [[]]
    else:
        chunk_slices = [
            active_entries[idx:idx + entries_per_chunk]
            for idx in range(0, len(active_entries), entries_per_chunk)
        ]

    num_chunks = len(chunk_slices)
    if num_chunks > max_chunks:
        raise ValueError(
            f"CBBA complete snapshot requires {num_chunks} chunks > MAX_CBBA_CHUNKS ({max_chunks})"
        )

    s_norm = {int(m): int(s_vec.get(m, 0)) for m in range(n_amvs)}
    payloads = []
    for chunk_idx, chunk_entries in enumerate(chunk_slices):
        wire_bits = fixed_bits + entry_bits * len(chunk_entries)
        chunk_y = {str(tid): bid_f for (tid, bid_f, _) in chunk_entries}
        chunk_z = {str(tid): win_i for (tid, _, win_i) in chunk_entries}
        payload = {
            "type": "cbba",
            "amv_id": int(amv_id),
            "timestamp": int(current_timestep),
            "created_at": int(current_timestep),
            "coord_seq": int(snapshot_seq),
            "snapshot_seq": int(snapshot_seq),
            "chunk_idx": int(chunk_idx),
            "num_chunks": int(num_chunks),
            "entry_count": len(chunk_entries),
            "entries": list(chunk_entries),
            "y": chunk_y,
            "z": chunk_z,
            "s": dict(s_norm),
            "wire_bits": int(wire_bits),
            "hop_count": 0,
        }
        payloads.append(payload)

    return payloads


class CBBAAllocator:
    """
    CBBA task allocator with:
      - Bundle building phase (Phase 1)
      - Consensus/deconfliction phase (Phase 2)
      - Dynamic task lock for active reaching/serving vehicles
      - Duck-typed interface matching MieleConsensus
    """

    def __init__(self, n_amvs, n_tasks, deadlock_events=None):
        self.n_amvs = n_amvs
        self.n_tasks = n_tasks
        self.deadlock_log = deadlock_events if deadlock_events is not None else []
        self.task_completion_log = []
        self.auction_iteration_log = []
        self.reallocation_log = []
        self.mt = min(n_amvs, n_tasks)

        # CBBA state lists
        self.bundles = {i: [] for i in range(n_amvs)}
        self.paths = {i: [] for i in range(n_amvs)}
        self.y = {i: {} for i in range(n_amvs)}  # winning bid list: {amv_id: {task_id: bid}}
        self.z = {i: {} for i in range(n_amvs)}  # winning agent list: {amv_id: {task_id: winner_amv_id}}
        self.s = {i: {j: 0 for j in range(n_amvs)} for i in range(n_amvs)}  # timestamp table: {amv_id: {neighbor_id: timestep}}

        # Stage 2C-3: Decentralized async CBBA state & diagnostics
        self.provisional_target_tid = {i: None for i in range(n_amvs)}
        self.provisional_since_ts = {i: None for i in range(n_amvs)}
        self.cbba_indirect_ignored_count = 0

    def compute_cbba_benefit_local(self, amv, tk_view, local_non_completed_views, peer_view, start_pos):
        """Strictly local path-dependent benefit matching compute_benefit_local."""
        return compute_benefit_local(
            amv,
            tk_view,
            local_non_completed_views,
            peer_view=peer_view,
            start_pos=start_pos,
        )

    def compute_path_score_local(self, amv, path, views_by_tid, local_non_completed_views, peer_view):
        """Sum of marginal path-dependent task benefits using strictly local views."""
        total_score = 0.0
        pos = np.asarray(getattr(amv, "estimated_position", amv.position), dtype=np.float64).copy()
        for tid in path:
            tv = views_by_tid.get(int(tid))
            if tv is None:
                continue
            b = self.compute_cbba_benefit_local(amv, tv, local_non_completed_views, peer_view, pos)
            total_score += b
            pos = np.asarray(tv.position, dtype=np.float64).copy()
        return total_score

    # ── Path-dependent Benefit ───────────────────────────────────────────────

    def compute_cbba_benefit(self, amv, task, all_tasks, amvs, start_pos):
        """
        Calculates benefit of task path-dependently.
        Matches compute_benefit from consensus.py but takes start_pos.
        """
        from security.byzantine import ByzantineContext
        with ByzantineContext(amv, task):
            if amv.availability < config.BID_AVAILABILITY_THRESHOLD:
                return 0.0

            if task.is_dummy:
                return 0.0

            d_ij = np.linalg.norm(start_pos - task.position)
            beta_d = 1.0 / (1.0 + math.exp(config.BENEFIT_A * (d_ij - config.BENEFIT_B)))

            active_tasks = [t for t in all_tasks if not t.is_dummy and t.status != "completed"]
            waiting_times = np.array([t.waiting_time for t in active_tasks], dtype=np.float64)
            norm_tw = np.linalg.norm(waiting_times)
            beta_t = task.waiting_time / norm_tw if norm_tw > 1e-8 else 0.0

            m_active = len(active_tasks)
            if task.waiting_time > config.BENEFIT_TW:
                prio_factor = task.priority_weight if (config.COMPROMISED_AMVS or config.BYZANTINE_MODE) else 1.0
                beta_p = float(m_active - task.arrival_order + 1) * prio_factor
            else:
                beta_p = 0.0

            beta_raw = beta_d + beta_t + beta_p

            # Workload balance bonus
            if amvs is not None:
                avg_done = sum(a.tasks_done for a in amvs) / len(amvs)
                max_done = max(a.tasks_done for a in amvs) if amvs else 1

                if amv.tasks_done < avg_done:
                    balance_bonus = 1.5 * (1.0 - amv.tasks_done / max(max_done, 1))
                else:
                    balance_bonus = -0.8 * (amv.tasks_done - avg_done) / max(max_done, 1)

                beta_raw += balance_bonus

            beta_raw = max(0.0, beta_raw)
            benefit = beta_raw * amv.availability
            
            # Apply trust discounting if active and score drops below threshold
            trust_score = getattr(amv, "trust_score", 1.0)
            if trust_score < config.TRUST_THRESHOLD:
                benefit = benefit * trust_score
                
            return benefit

    def compute_path_score(self, amv, path, tasks, amvs):
        """Sum of marginal path-dependent task benefits."""
        S = 0.0
        pos = getattr(amv, 'estimated_position', amv.position).copy()
        for tid in path:
            task_obj = next((t for t in tasks if t.task_id == tid), None)
            if task_obj is None:
                continue
            b = self.compute_cbba_benefit(amv, task_obj, tasks, amvs, pos)
            S += b
            pos = task_obj.position.copy()
        return S

    # ── CBBA Round Execution ──────────────────────────────────────────────────

    def run_auction_round(self, amvs, tasks, comms_mesh, current_timestep):
        """Auction interface mapping directly to run_cbba_round."""
        self.run_cbba_round(amvs, tasks, comms_mesh, current_timestep)

    def run_cbba_round(self, amvs, tasks, comms_mesh, current_timestep):
        """
        Runs classic CBBA deconfliction (consensus) and bundle construction
        over MAX_CONSENSUS_ITERATIONS iterations.
        """
        amv_map = {a.amv_id: a for a in amvs}
        task_map = {t.task_id: t for t in tasks}

        # 1. Clean completed tasks from state (keep bundles/paths in sync)
        completed_task_ids = {t.task_id for t in tasks if t.status == "completed"}
        for i in range(self.n_amvs):
            self.bundles[i] = [tid for tid in self.bundles[i] if tid not in completed_task_ids]
            self.paths[i] = [tid for tid in self.paths[i] if tid not in completed_task_ids]
            for tid in completed_task_ids:
                self.z[i][tid] = None
                self.y[i][tid] = 0.0

        # 2. Setup active task locks
        # Any task currently assigned to a reaching/serving AMV is locked.
        for amv in amvs:
            if amv.assigned_task is not None and not amv.assigned_task.is_dummy:
                tid = amv.assigned_task.task_id
                # Enforce lock in state
                if tid not in self.bundles[amv.amv_id]:
                    self.bundles[amv.amv_id] = [tid] + [x for x in self.bundles[amv.amv_id] if x != tid]
                if tid not in self.paths[amv.amv_id]:
                    self.paths[amv.amv_id] = [tid] + [x for x in self.paths[amv.amv_id] if x != tid]
                self.z[amv.amv_id][tid] = amv.amv_id
                self.y[amv.amv_id][tid] = 1e9  # Set high bid to prevent outbidding

        # 3. Iteration loop
        iteration = 0
        for iteration in range(config.MAX_CONSENSUS_ITERATIONS):
            # Track convergence snapshot
            z_snapshot = copy.deepcopy(self.z)
            paths_snapshot = copy.deepcopy(self.paths)

            # A. Phase 2: Consensus / Deconfliction
            if getattr(config, "TYPED_INBOX_ENABLED", False):
                delivered = comms_mesh.deliver_messages(current_timestep, message_types=("cbba",))
            else:
                delivered = comms_mesh.deliver_messages(current_timestep)
            for i in range(self.n_amvs):
                payloads = delivered.get(i, [])
                for payload in payloads:
                    if payload.get("type") != "cbba":
                        continue
                    k = payload["amv_id"]
                    y_recv = payload["y"]
                    z_recv = payload["z"]
                    s_recv = payload["s"]
                    t_msg = payload["timestamp"]

                    # Update timestamps
                    for m in range(self.n_amvs):
                        if m == k:
                            self.s[i][k] = max(self.s[i][k], t_msg)
                        else:
                            self.s[i][m] = max(self.s[i][m], s_recv.get(str(m), s_recv.get(m, 0)))

                    # Update winning bids and agents
                    all_tids = set(self.y[i].keys()) | set(y_recv.keys())
                    for tid in all_tids:
                        # Convert keys to int if they came via json stringification
                        tid_key = int(tid) if isinstance(tid, str) else tid
                        
                        # Lock guard: do not release own locked task
                        amv_i = amv_map.get(i)
                        if amv_i is not None and amv_i.assigned_task is not None and not amv_i.assigned_task.is_dummy:
                            if tid_key == amv_i.assigned_task.task_id:
                                continue

                        z_i_j = self.z[i].get(tid_key, None)
                        y_i_j = self.y[i].get(tid_key, 0.0)
                        
                        z_k_j = z_recv.get(str(tid_key), z_recv.get(tid_key, None))
                        y_k_j = y_recv.get(str(tid_key), y_recv.get(tid_key, 0.0))

                        action = "leave"

                        if z_k_j == k:
                            if z_i_j == i:
                                if y_k_j > y_i_j:
                                    action = "update"
                                elif y_k_j < y_i_j:
                                    action = "leave"
                                else:
                                    action = "update" if k < i else "leave"
                            elif z_i_j == k:
                                action = "update"
                            elif z_i_j is not None and z_i_j != i and z_i_j != k:
                                m_winner = z_i_j
                                s_km = s_recv.get(str(m_winner), s_recv.get(m_winner, 0))
                                s_im = self.s[i].get(m_winner, 0)
                                if s_km >= s_im or y_k_j > y_i_j:
                                    action = "update"
                                else:
                                    action = "leave"
                            elif z_i_j is None:
                                action = "update"

                        elif z_k_j == i:
                            if z_i_j == i:
                                action = "leave"
                            elif z_i_j == k:
                                action = "reset"
                            elif z_i_j is not None and z_i_j != i and z_i_j != k:
                                m_winner = z_i_j
                                s_km = s_recv.get(str(m_winner), s_recv.get(m_winner, 0))
                                s_im = self.s[i].get(m_winner, 0)
                                if s_km >= s_im:
                                    action = "reset"
                                else:
                                    action = "leave"
                            elif z_i_j is None:
                                action = "leave"

                        elif z_k_j is not None and z_k_j != i and z_k_j != k:
                            m_winner = z_k_j
                            s_km = s_recv.get(str(m_winner), s_recv.get(m_winner, 0))
                            s_im = self.s[i].get(m_winner, 0)
                            if z_i_j == i:
                                if s_km >= s_im:
                                    if y_k_j > y_i_j:
                                        action = "update"
                                    elif y_k_j < y_i_j:
                                        action = "leave"
                                    else:
                                        action = "update" if m_winner < i else "leave"
                                else:
                                    action = "leave"
                            elif z_i_j == k:
                                if s_km >= s_im:
                                    action = "update"
                                else:
                                    action = "reset"
                            elif z_i_j == m_winner:
                                if s_km >= s_im:
                                    action = "update"
                                else:
                                    action = "leave"
                            elif z_i_j is not None and z_i_j != i and z_i_j != k and z_i_j != m_winner:
                                n_winner = z_i_j
                                s_kn = s_recv.get(str(n_winner), s_recv.get(n_winner, 0))
                                s_in = self.s[i].get(n_winner, 0)
                                if s_km >= s_im and s_kn >= s_in:
                                    if y_k_j > y_i_j:
                                        action = "update"
                                    elif y_k_j < y_i_j:
                                        action = "leave"
                                    else:
                                        action = "update" if m_winner < n_winner else "leave"
                                elif s_km >= s_im and s_kn < s_in:
                                    action = "update"
                                elif s_km < s_im and s_kn >= s_in:
                                    action = "leave"
                                elif s_km < s_im and s_kn < s_in:
                                    action = "leave"
                            elif z_i_j is None:
                                if s_km >= s_im:
                                    action = "update"
                                else:
                                    action = "leave"

                        elif z_k_j is None:
                            if z_i_j == i:
                                action = "leave"
                            elif z_i_j == k:
                                action = "update"
                            elif z_i_j is not None and z_i_j != i and z_i_j != k:
                                m_winner = z_i_j
                                s_km = s_recv.get(str(m_winner), s_recv.get(m_winner, 0))
                                s_im = self.s[i].get(m_winner, 0)
                                if s_km >= s_im:
                                    action = "update"
                                else:
                                    action = "leave"
                            elif z_i_j is None:
                                action = "leave"

                        # Apply deconfliction action
                        if action == "update":
                            self.z[i][tid_key] = z_k_j
                            self.y[i][tid_key] = y_k_j
                        elif action == "reset":
                            self.z[i][tid_key] = None
                            self.y[i][tid_key] = 0.0

                # Truncate bundle if any task was outbid/reset
                trunc_idx = None
                for idx, tid in enumerate(self.bundles[i]):
                    if self.z[i].get(tid) != i:
                        trunc_idx = idx
                        break
                if trunc_idx is not None:
                    released = self.bundles[i][trunc_idx:]
                    for tid in released:
                        if self.z[i].get(tid) == i:
                            self.z[i][tid] = None
                            self.y[i][tid] = 0.0
                    self.bundles[i] = self.bundles[i][:trunc_idx]
                    self.paths[i] = [tid for tid in self.paths[i] if tid not in released]

            # B. Phase 1: Bundle Building
            # Compute remaining tasks for symbolic rules
            unassigned_real = [tk for tk in tasks if tk.status == 'unassigned' and not tk.is_dummy]
            active_real = len([tk for tk in tasks if tk.status == 'active'])
            remaining_tasks_count = len(unassigned_real) + active_real

            rule_engine = getattr(comms_mesh, 'rule_engine', None)
            if rule_engine is None:
                rule_engine = SymbolicRuleEngine()

            for i in range(self.n_amvs):
                amv = amv_map[i]
                if amv.energy <= 0 or amv.availability < config.BID_AVAILABILITY_THRESHOLD:
                    continue

                # Lock index constraint: cannot insert before the locked active task
                has_lock = amv.assigned_task is not None and not amv.assigned_task.is_dummy
                min_insert_idx = 1 if has_lock else 0

                while len(self.bundles[i]) < config.N_TASKS:
                    best_tid = None
                    best_pos = -1
                    best_bid_val = -1.0
                    best_path = []

                    # Current path score
                    s_curr = self.compute_path_score(amv, self.paths[i], tasks, amvs)

                    for task in tasks:
                        if task.is_dummy or task.status == "completed":
                            continue
                        if task.task_id in self.bundles[i]:
                            continue

                        # Check safety gate
                        if not rule_engine.is_assignment_safe(amv, task, amvs, remaining_tasks_count):
                            continue

                        # Find best insertion position in path
                        best_ins_pos = -1
                        max_ins_score = -1.0
                        best_ins_path = []

                        # Try all positions from min_insert_idx to end
                        path_len = len(self.paths[i])
                        for pos_idx in range(min_insert_idx, path_len + 1):
                            cand_path = self.paths[i][:pos_idx] + [task.task_id] + self.paths[i][pos_idx:]
                            score = self.compute_path_score(amv, cand_path, tasks, amvs)
                            if score > max_ins_score:
                                max_ins_score = score
                                best_ins_pos = pos_idx
                                best_ins_path = cand_path

                        marginal_gain = max_ins_score - s_curr
                        local_winning_bid = self.y[i].get(task.task_id, 0.0)

                        if marginal_gain > local_winning_bid + 1e-6:
                            if marginal_gain > best_bid_val:
                                best_bid_val = marginal_gain
                                best_tid = task.task_id
                                best_pos = best_ins_pos
                                best_path = best_ins_path

                    if best_tid is not None:
                        self.bundles[i].append(best_tid)
                        self.paths[i] = best_path
                        self.y[i][best_tid] = best_bid_val
                        self.z[i][best_tid] = i
                    else:
                        break

            # C. Broadcast States
            for i in range(self.n_amvs):
                payload = {
                    "type": "cbba",
                    "amv_id": i,
                    "y": self.y[i].copy(),
                    "z": self.z[i].copy(),
                    "s": self.s[i].copy(),
                    "timestamp": current_timestep,
                }
                for neighbor_id in comms_mesh.graph.neighbors(i):
                    comms_mesh.send_message(i, neighbor_id, payload, current_timestep)

            # Check convergence
            converged = True
            for i in range(self.n_amvs):
                if self.z[i] != z_snapshot[i] or self.paths[i] != paths_snapshot[i]:
                    converged = False
                    break
            if converged:
                break

        # Log iteration count
        self.auction_iteration_log.append(iteration + 1)

        # 4. Enforce assignments back to AMVs and Tasks
        for i in range(self.n_amvs):
            amv = amv_map[i]
            path_i = self.paths[i]
            if path_i:
                target_tid = path_i[0]
                task = task_map.get(target_tid)
                if task is not None:
                    # Update assignment
                    if amv.assigned_task is None:
                        task.status = "active"
                        task.assigned_to = i
                        amv.assigned_task = task
                        if amv.fsm_state in (config.FSM_ASSIGNMENT, config.FSM_IDLE, config.FSM_PATROL):
                            amv.enter_reaching()
                    elif amv.assigned_task.task_id != target_tid:
                        # Release old task
                        old_task = amv.assigned_task
                        if old_task.status == "active":
                            old_task.status = "unassigned"
                            old_task.assigned_to = None
                        task.status = "active"
                        task.assigned_to = i
                        amv.assigned_task = task
                        if amv.fsm_state in (config.FSM_ASSIGNMENT, config.FSM_IDLE, config.FSM_PATROL):
                            amv.enter_reaching()
            else:
                if amv.assigned_task is not None:
                    old_task = amv.assigned_task
                    if old_task.status == "active":
                        old_task.status = "unassigned"
                        old_task.assigned_to = None
                    amv.assigned_task = None
                if amv.fsm_state == config.FSM_ASSIGNMENT:
                    amv.enter_idle()

    # ── Task completion handler ──────────────────────────────────────────────

    def handle_task_completion(self, amvs, tasks, comms_mesh, current_timestep,
                                completed_task_id, completing_amv_id):
        """Remove completed task from state and re-trigger CBBA allocation."""
        m = len([t for t in tasks if t.status != "completed" and not t.is_dummy])
        n = len(amvs)
        self.mt = min(self.mt + 1, m, n)

        self.task_completion_log.append({
            "timestep": current_timestep,
            "task_id": completed_task_id,
            "amv_id": completing_amv_id,
        })

        # Wake Idle AMVs back to Assignment
        for amv in amvs:
            if amv.fsm_state == config.FSM_IDLE:
                amv.enter_assignment()

        # Remove completed task from this AMV's bundle & path
        if completed_task_id in self.bundles[completing_amv_id]:
            self.bundles[completing_amv_id].remove(completed_task_id)
        if completed_task_id in self.paths[completing_amv_id]:
            self.paths[completing_amv_id].remove(completed_task_id)
        self.z[completing_amv_id][completed_task_id] = completing_amv_id
        self.y[completing_amv_id][completed_task_id] = 0.0

        # Run CBBA round
        self.run_cbba_round(amvs, tasks, comms_mesh, current_timestep)

        # Force reaching for assigned AMVs still in Assignment
        for amv in amvs:
            if (amv.assigned_task is not None
                    and not amv.assigned_task.is_dummy
                    and amv.fsm_state == config.FSM_ASSIGNMENT):
                amv.enter_reaching()

    # ── Reallocation (fault/energy) ─────────────────────────────────────────

    def trigger_reallocation(self, amv, tasks, current_timestep, reason="fault"):
        """Release AMV's current task, log event, clear bundle and path."""
        released_task = amv.assigned_task
        if released_task is not None and not released_task.is_dummy:
            released_task.status = "unassigned"
            released_task.assigned_to = None

            self.reallocation_log.append({
                "timestep": current_timestep,
                "amv_id": amv.amv_id,
                "reason": reason,
                "task_id": released_task.task_id,
            })

            # Clear state for this AMV
            amv_id = amv.amv_id
            for tid in list(self.bundles[amv_id]):
                if self.z[amv_id].get(tid) == amv_id:
                    self.z[amv_id][tid] = None
                    self.y[amv_id][tid] = 0.0
            self.bundles[amv_id] = []
            self.paths[amv_id] = []

        amv.assigned_task = None
        amv.enter_assignment()
        return released_task

    # ── Total benefit tracking ──────────────────────────────────────────────

    def compute_total_benefit(self, amvs, tasks):
        """Sum of β_ij_effective for all active (AMV, task) pairs."""
        total = 0.0
        from consensus import compute_benefit
        for amv in amvs:
            if (amv.assigned_task is not None
                    and not amv.assigned_task.is_dummy
                    and amv.assigned_task.status != "completed"):
                total += compute_benefit(amv, amv.assigned_task, tasks, amvs=amvs)
        return total

    # ── Stage 2C-3: Decentralized Epistemic & Reachability-Gated CBBA Step ──

    def step_async_for_amv(self, amv, validated_msgs: list, current_timestep: int) -> list:
        """
        Pure local per-AMV asynchronous CBBA step (`Stage 2C-3`).
        Accepts strictly `(amv, validated_msgs, current_timestep)` and returns
        outbound descriptor dicts without touching `comms_mesh`, global `tasks`,
        or sibling AMV objects.
        """
        from simulation import derive_local_task_view

        i = int(amv.amv_id)
        t_cur = int(current_timestep)
        outbound = []

        if i not in self.bundles:
            self.bundles[i] = []
        if i not in self.paths:
            self.paths[i] = []
        if i not in self.y:
            self.y[i] = {}
        if i not in self.z:
            self.z[i] = {}
        if i not in self.s:
            self.s[i] = {j: 0 for j in range(self.n_amvs)}

        old_y = copy.deepcopy(self.y[i])
        old_z = copy.deepcopy(self.z[i])
        old_bundle = list(self.bundles[i])

        peer_view = (
            amv.build_local_epistemic_peer_view(t_cur)
            if getattr(config, "REACHABILITY_COORD_ENABLED", False)
            else {
                "live_fresh_peers": {},
                "live_stale_peers": set(),
                "reachable_peers": set(),
                "suspect_peers": set(),
                "unreachable_peers": set(),
                "component_peers": set(),
                "min_active_ewma": 1.0,
                "local_connectivity_state": "CONNECTED",
                "is_locally_partitioned": False,
                "is_locally_isolated": False,
                "startup_isolated": False,
            }
        )

        # Step A: Clean expired CBBA chunk buffers, completed tasks, cooldown/released tasks, and lock active task
        if hasattr(amv, "cleanup_expired_cbba_buffers"):
            amv.cleanup_expired_cbba_buffers(t_cur)
        completed_tids = {
            int(tid) for tid, tk in amv.local_task_table.items()
            if derive_local_task_view(tk)[0] == "completed"
        }
        self.bundles[i] = [tid for tid in self.bundles[i] if tid not in completed_tids]
        self.paths[i] = [tid for tid in self.paths[i] if tid not in completed_tids]
        for tid in completed_tids:
            self.z[i][tid] = None
            self.y[i][tid] = 0.0

        # Purge uncommitted/released bundle items if task is in rebid cooldown or AMV became ineligible
        cannot_bid = (
            getattr(amv, "paused_until_timestep", 0) > t_cur
            or amv.energy <= config.ENERGY_REALLOC_THRESHOLD
            or amv.availability < config.BID_AVAILABILITY_THRESHOLD
        )
        for idx, b_tid in enumerate(list(self.bundles[i])):
            if int(b_tid) == amv.local_active_tid:
                continue
            if int(amv.rebid_cooldown_until.get(int(b_tid), -1)) > t_cur or (
                amv.local_active_tid is None and cannot_bid
            ):
                released_tail = self.bundles[i][idx:]
                for rt in released_tail:
                    if self.z[i].get(rt) == i:
                        self.z[i][rt] = None
                        self.y[i][rt] = 0.0
                self.bundles[i] = self.bundles[i][:idx]
                self.paths[i] = [rt for rt in self.paths[i] if rt not in released_tail]
                break

        if amv.local_active_tid is not None:
            active_tid = int(amv.local_active_tid)
            if active_tid in completed_tids:
                amv.release_current_task_local(
                    t_cur,
                    reason=f"aborted_already_completed_T{active_tid}",
                    next_fsm=config.FSM_ASSIGNMENT,
                )
            else:
                if active_tid not in self.bundles[i]:
                    self.bundles[i] = [active_tid] + [x for x in self.bundles[i] if x != active_tid]
                if active_tid not in self.paths[i]:
                    self.paths[i] = [active_tid] + [x for x in self.paths[i] if x != active_tid]
                self.z[i][active_tid] = i
                if amv.fsm_state == config.FSM_SERVING:
                    self.y[i][active_tid] = max(float(self.y[i].get(active_tid, 0.0)), 1e9)
                else:
                    self.y[i][active_tid] = max(float(self.y[i].get(active_tid, 0.0)), float(amv.local_current_bid))

        # Step B: Ingest direct task_events first, then directly verifiable 1-hop CBBA snapshots
        for msg in validated_msgs:
            if msg.get("type") != "task_event":
                continue
            tid = int(msg["task_id"])
            changed, preemption_needed = amv.ingest_task_event(msg, t_cur)
            ev_status = str(msg["status"])
            ev_owner = int(msg["amv_id"])

            if ev_status == "completed":
                if tid in self.bundles[i]:
                    self.bundles[i].remove(tid)
                if tid in self.paths[i]:
                    self.paths[i].remove(tid)
                self.z[i][tid] = None
                self.y[i][tid] = 0.0
            elif ev_status == "serving" and ev_owner != i:
                if not (amv.local_active_tid == tid and amv.fsm_state == config.FSM_SERVING):
                    self.z[i][tid] = ev_owner
                    self.y[i][tid] = max(float(self.y[i].get(tid, 0.0)), 1e9)
            elif ev_status == "released" and changed:
                eff_st, _, _ = derive_local_task_view(amv.local_task_table[tid])
                if eff_st == "unassigned" and self.z[i].get(tid) == ev_owner:
                    self.z[i][tid] = None
                    self.y[i][tid] = 0.0
            elif ev_status == "claimed" and changed:
                eff_st, eff_own, eff_slot = derive_local_task_view(amv.local_task_table[tid])
                if eff_st in ("claimed", "serving") and eff_own is not None:
                    self.z[i][tid] = int(eff_own)
                    self.y[i][tid] = max(float(self.y[i].get(tid, 0.0)), float(eff_slot.bid_value))

            if preemption_needed:
                if amv.fsm_state == config.FSM_REACHING:
                    lost_tid = amv.local_active_tid
                    rel_slot = amv.release_current_task_local(
                        t_cur,
                        reason=f"cbba_preempted_by_task_event_{ev_status}_AMV{ev_owner}",
                        next_fsm=config.FSM_ASSIGNMENT,
                    )
                    if lost_tid in self.bundles[i]:
                        idx_cut = self.bundles[i].index(lost_tid)
                        released = self.bundles[i][idx_cut:]
                        for rt in released:
                            if self.z[i].get(rt) == i:
                                self.z[i][rt] = None
                                self.y[i][rt] = 0.0
                        self.bundles[i] = self.bundles[i][:idx_cut]
                        self.paths[i] = [rt for rt in self.paths[i] if rt not in released]
                    if rel_slot is not None:
                        outbound.append(amv.make_task_event_descriptor(lost_tid, rel_slot, t_cur))
                elif amv.fsm_state == config.FSM_SERVING and ev_status == "completed":
                    lost_tid = amv.local_active_tid
                    amv.release_current_task_local(
                        t_cur,
                        reason=f"aborted_already_completed_T{lost_tid}",
                        next_fsm=config.FSM_ASSIGNMENT,
                    )

        for msg in validated_msgs:
            if msg.get("type") != "cbba":
                continue
            k = int(msg["amv_id"])
            t_msg = int(msg.get("timestamp", msg.get("created_at", t_cur)))
            self.s[i][k] = max(int(self.s[i].get(k, 0)), t_msg)

            y_recv = msg.get("y", {})
            z_recv = msg.get("z", {})
            all_tids = set(int(tid) for tid in self.z[i].keys()) | set(int(tid) for tid in z_recv.keys())
            for tid_key in sorted(all_tids):
                if tid_key not in amv.local_task_table:
                    continue
                if derive_local_task_view(amv.local_task_table[tid_key])[0] == "completed":
                    self.z[i][tid_key] = None
                    self.y[i][tid_key] = 0.0
                    continue
                # Protect active FSM_SERVING lock unconditionally
                if amv.local_active_tid == tid_key and amv.fsm_state == config.FSM_SERVING:
                    continue

                z_i_j = self.z[i].get(tid_key, None)
                y_i_j = float(self.y[i].get(tid_key, 0.0))

                z_k_j = z_recv.get(tid_key, z_recv.get(str(tid_key), None))
                y_k_j = float(y_recv.get(tid_key, y_recv.get(str(tid_key), 0.0))) if z_k_j is not None else 0.0

                # Stage 2C-3 direct-only verification rule: reject indirect third-party z_k_j = m
                if z_k_j not in (None, i, k):
                    self.cbba_indirect_ignored_count += 1
                    continue

                action = "leave"
                if z_k_j == k:
                    if z_i_j == i:
                        if y_k_j > y_i_j + 1e-12 or (abs(y_k_j - y_i_j) <= 1e-12 and k < i):
                            action = "update"
                    elif z_i_j in (None, k):
                        action = "update"
                elif z_k_j == i:
                    if z_i_j == k:
                        action = "reset"
                elif z_k_j is None:
                    if z_i_j == k:
                        action = "update"

                if action == "update":
                    self.z[i][tid_key] = z_k_j
                    self.y[i][tid_key] = y_k_j if z_k_j is not None else 0.0
                elif action == "reset":
                    self.z[i][tid_key] = None
                    self.y[i][tid_key] = 0.0

        # Truncate own bundle if any bundled task was outbid or reset
        trunc_idx = None
        for idx, tid in enumerate(self.bundles[i]):
            if self.z[i].get(tid) != i:
                trunc_idx = idx
                break
        if trunc_idx is not None:
            released = self.bundles[i][trunc_idx:]
            for tid in released:
                if self.z[i].get(tid) == i:
                    self.z[i][tid] = None
                    self.y[i][tid] = 0.0
            self.bundles[i] = self.bundles[i][:trunc_idx]
            self.paths[i] = [tid for tid in self.paths[i] if tid not in released]
            if amv.local_active_tid in released and amv.fsm_state == config.FSM_REACHING:
                lost_tid = amv.local_active_tid
                rel_slot = amv.release_current_task_local(
                    t_cur, reason=f"cbba_bundle_truncated_T{lost_tid}", next_fsm=config.FSM_ASSIGNMENT
                )
                if rel_slot is not None:
                    outbound.append(amv.make_task_event_descriptor(lost_tid, rel_slot, t_cur))

        # Local task slot preemption check
        if amv.local_active_tid is not None and amv.fsm_state == config.FSM_REACHING:
            eff_st, eff_own, _ = derive_local_task_view(amv.local_task_table[amv.local_active_tid])
            if eff_st in ("claimed", "serving") and eff_own is not None and eff_own != i:
                lost_tid = amv.local_active_tid
                rel_slot = amv.release_current_task_local(
                    t_cur, reason=f"cbba_slot_preempted_by_AMV{eff_own}", next_fsm=config.FSM_ASSIGNMENT
                )
                if rel_slot is not None:
                    outbound.append(amv.make_task_event_descriptor(lost_tid, rel_slot, t_cur))

        # Wake Idle/Patrol -> Assignment if healthy & local candidates exist
        candidates = amv.get_local_unassigned_task_views(current_timestep=t_cur)
        if getattr(amv, "paused_until_timestep", 0) <= t_cur:
            if amv.local_active_tid is None and amv.fsm_state in (config.FSM_IDLE, config.FSM_PATROL):
                if (
                    candidates
                    and amv.energy > config.ENERGY_REALLOC_THRESHOLD
                    and amv.availability >= config.BID_AVAILABILITY_THRESHOLD
                ):
                    amv.enter_assignment(reason="cbba_async_seek", timestep=t_cur)

        # Step C: Phase 1 local bundle construction up to CBBA_MAX_BUNDLE
        non_completed = amv.get_local_non_completed_task_views()
        views_by_tid = {tv.tid: tv for tv in non_completed}
        remaining_count = len(non_completed)
        max_bundle = min(int(getattr(config, "CBBA_MAX_BUNDLE", 5)), int(len(amv.local_task_table)))

        if (
            getattr(amv, "paused_until_timestep", 0) <= t_cur
            and amv.energy > config.ENERGY_REALLOC_THRESHOLD
            and amv.availability >= config.BID_AVAILABILITY_THRESHOLD
            and amv.fsm_state in (config.FSM_ASSIGNMENT, config.FSM_REACHING)
        ):
            has_lock = amv.local_active_tid is not None
            min_insert_idx = 1 if has_lock else 0
            eligible_candidates = [tv for tv in candidates if tv.tid not in self.bundles[i]]
            while len(self.bundles[i]) < max_bundle:
                best_tid = None
                best_bid_val = -1.0
                best_path = []
                s_curr = self.compute_path_score_local(amv, self.paths[i], views_by_tid, non_completed, peer_view)

                for tv in eligible_candidates:
                    if tv.tid in self.bundles[i]:
                        continue
                    if not amv.rule_engine.is_assignment_safe_local(amv, tv, peer_view, remaining_count):
                        continue
                    max_ins_score = -1.0
                    best_ins_path = []
                    path_len = len(self.paths[i])
                    start_pos_idx = min(min_insert_idx, path_len)
                    for pos_idx in range(start_pos_idx, path_len + 1):
                        cand_path = self.paths[i][:pos_idx] + [tv.tid] + self.paths[i][pos_idx:]
                        sc = self.compute_path_score_local(amv, cand_path, views_by_tid, non_completed, peer_view)
                        if sc > max_ins_score:
                            max_ins_score = sc
                            best_ins_path = cand_path
                    marginal_gain = max_ins_score - s_curr
                    local_win_bid = float(self.y[i].get(tv.tid, 0.0))
                    if marginal_gain > local_win_bid + 1e-6:
                        if marginal_gain > best_bid_val + 1e-12 or (
                            abs(marginal_gain - best_bid_val) <= 1e-12 and (best_tid is None or tv.tid < best_tid)
                        ):
                            best_bid_val = marginal_gain
                            best_tid = tv.tid
                            best_path = best_ins_path

                if best_tid is not None:
                    self.bundles[i].append(best_tid)
                    self.paths[i] = best_path
                    self.y[i][best_tid] = best_bid_val
                    self.z[i][best_tid] = i
                else:
                    break

        # Settle target paths[i][0] inside FSM_ASSIGNMENT before committing
        if amv.fsm_state == config.FSM_ASSIGNMENT and amv.local_active_tid is None:
            if getattr(amv, "paused_until_timestep", 0) <= t_cur and amv.energy > config.ENERGY_REALLOC_THRESHOLD:
                if self.paths[i]:
                    target_tid = int(self.paths[i][0])
                    if (
                        target_tid in amv.local_task_table
                        and derive_local_task_view(amv.local_task_table[target_tid])[0] == "unassigned"
                        and int(amv.rebid_cooldown_until.get(target_tid, -1)) <= t_cur
                    ):
                        if self.provisional_target_tid.get(i) != target_tid or self.provisional_since_ts.get(i) is None:
                            self.provisional_target_tid[i] = target_tid
                            self.provisional_since_ts[i] = t_cur
                        t_settle = compute_adaptive_settle_steps(amv, peer_view, t_cur)
                        if (t_cur - int(self.provisional_since_ts[i])) >= t_settle:
                            bid_commit = float(self.y[i].get(target_tid, 0.0))
                            slot = amv.commit_local_claim(target_tid, bid_commit, t_cur)
                            self.provisional_target_tid[i] = None
                            self.provisional_since_ts[i] = None
                            outbound.append(amv.make_task_event_descriptor(target_tid, slot, t_cur))
                    else:
                        self.provisional_target_tid[i] = None
                        self.provisional_since_ts[i] = None
                else:
                    self.provisional_target_tid[i] = None
                    self.provisional_since_ts[i] = None
                    amv.enter_idle(reason="no_eligible_cbba_tasks", timestep=t_cur)
        else:
            self.provisional_target_tid[i] = None
            self.provisional_since_ts[i] = None

        # Step D: Throttled complete-snapshot Phase 3 broadcast (non-truncating chunked fallback)
        mutated = (self.y[i] != old_y) or (self.z[i] != old_z) or (self.bundles[i] != old_bundle)
        conn_state = amv.get_local_connectivity_state() if getattr(config, "REACHABILITY_COORD_ENABLED", False) else "CONNECTED"
        permit_zero_settle = bool(amv.is_locally_isolated()) or (
            conn_state == "NO_PEERS_DISCOVERED" and bool(getattr(amv, "startup_isolated", False))
        )
        keepalive_int = max(1, int(getattr(config, "CBBA_KEEPALIVE_INTERVAL", 3)))
        keepalive_due = (t_cur % keepalive_int == 0)

        if (mutated or keepalive_due) and not permit_zero_settle:
            snapshot_seq = amv.next_coord_seq_tx("cbba", -1)
            self.s[i][i] = t_cur
            chunks = encode_cbba_chunks(
                amv_id=i,
                y_vec=self.y[i],
                z_vec=self.z[i],
                s_vec=self.s[i],
                snapshot_seq=snapshot_seq,
                current_timestep=t_cur,
                n_amvs=self.n_amvs,
                max_bits=int(getattr(config, "CBBA_MSG_BITS", 1152)),
            )
            cbba_ttl = int(getattr(config, "CBBA_TTL_STEPS", 14))
            for cp in chunks:
                outbound.append({
                    "sender_id": i,
                    "target_id": None,
                    "message_type": "cbba",
                    "payload": cp,
                    "size_bits": int(cp["wire_bits"]),
                    "ttl_steps": cbba_ttl,
                })

        return outbound
