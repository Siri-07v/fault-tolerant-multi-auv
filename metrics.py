"""
metrics.py — 12 evaluation metrics for the AMV swarm simulation.
All functions take only logged data as inputs — no live simulation state.
"""
import numpy as np
import config


# ─── Individual metric functions ────────────────────────────────────────────────

def task_completion_rate(tasks):
    """Fraction of tasks completed out of total tasks."""
    completed = sum(1 for t in tasks if t.status == "completed")
    return completed / max(len(tasks), 1)


def mean_task_completion_time(completion_timestamps):
    """Average timesteps from task arrival (t=0) to completion."""
    if not completion_timestamps:
        return 0.0
    return float(np.mean(list(completion_timestamps.values())))


def system_throughput(tasks, total_timesteps):
    """Tasks completed per timestep."""
    completed = sum(1 for t in tasks if t.status == "completed")
    return completed / max(total_timesteps, 1)


def mean_amv_availability(availability_log):
    """Average availability across all AMVs and all timesteps."""
    all_vals = []
    for amv_id, records in availability_log.items():
        all_vals.extend([r[1] for r in records])
    return float(np.mean(all_vals)) if all_vals else 0.0


def fault_impact_score(fault_log):
    """Fraction of AMV-timesteps in a degraded fault state."""
    total = 0
    degraded = 0
    for amv_id, records in fault_log.items():
        for _, state in records:
            total += 1
            if state != "normal":
                degraded += 1
    return degraded / max(total, 1)


def deadlock_frequency(deadlock_log, total_timesteps):
    """Deadlocks per 100 timesteps."""
    return len(deadlock_log) / max(total_timesteps, 1) * 100.0


def mean_packet_loss_rate(total_sent, total_dropped):
    """Total dropped / total sent."""
    return total_dropped / max(total_sent, 1)


def energy_efficiency(energy_log, tasks_completed_count):
    """Total energy consumed / tasks completed."""
    total_consumed = 0.0
    for amv_id, records in energy_log.items():
        if len(records) >= 2:
            total_consumed += records[0][1] - records[-1][1]
    return total_consumed / max(tasks_completed_count, 1)


def auction_convergence_rate(auction_iterations_log):
    """Average iterations per auction round."""
    if not auction_iterations_log:
        return 0.0
    return float(np.mean(auction_iterations_log))


def connectivity_maintenance_rate(connectivity_log, threshold=None):
    """Fraction of timesteps with algebraic connectivity above threshold."""
    if threshold is None:
        threshold = config.EPSILON_LAMBDA
    if not connectivity_log:
        return 0.0
    above = sum(1 for c in connectivity_log if c >= threshold)
    return above / len(connectivity_log)


def physics_impact_on_faults(physics_log, fault_log):
    """
    Pearson correlation between mean AMV depth and fault escalation events.
    Positive correlation confirms depth-coupled fault model works.
    """
    # Collect mean depth per AMV
    mean_depths = []
    fault_escalations = []
    for amv_id in sorted(physics_log.keys()):
        depths = [r["depth"] for r in physics_log[amv_id]]
        mean_depths.append(float(np.mean(depths)))

        # Count fault escalation events (transitions away from normal)
        records = fault_log.get(amv_id, [])
        escalations = 0
        prev = "normal"
        for _, state in records:
            if state != "normal" and prev == "normal":
                escalations += 1
            prev = state
        fault_escalations.append(escalations)

    if len(mean_depths) < 2:
        return 0.0

    depth_array = np.array(mean_depths)
    fault_array = np.array(fault_escalations, dtype=np.float64)

    if np.std(depth_array) < 1e-6 or np.std(fault_array) < 1e-6:
        return 0.0

    corr = np.corrcoef(depth_array, fault_array)[0, 1]
    return float(corr) if not np.isnan(corr) else 0.0


def thermocline_crossing_penalty(thermocline_messages, total_sent):
    """Fraction of messages subject to thermocline packet loss penalty."""
    return thermocline_messages / max(total_sent, 1)


# ─── Formatted Report ──────────────────────────────────────────────────────────

def print_report(tasks, completion_timestamps, total_timesteps,
                 availability_log, fault_log, deadlock_log,
                 total_sent, total_dropped,
                 energy_log, tasks_completed_count,
                 auction_iterations_log, connectivity_log,
                 physics_log, thermocline_messages,
                 congestion_drops=0):
    """Print all 13 metrics in a clean aligned table."""

    metrics = [
        ("Task Completion Rate",
         f"{task_completion_rate(tasks):.2%}"),
        ("Mean Task Completion Time",
         f"{mean_task_completion_time(completion_timestamps):.1f} timesteps"),
        ("System Throughput",
         f"{system_throughput(tasks, total_timesteps):.4f} tasks/ts"),
        ("Mean AMV Availability",
         f"{mean_amv_availability(availability_log):.3f}"),
        ("Fault Impact Score",
         f"{fault_impact_score(fault_log):.2%}"),
        ("Deadlock Frequency",
         f"{deadlock_frequency(deadlock_log, total_timesteps):.2f} per 100 ts"),
        ("Mean Packet Loss Rate",
         f"{mean_packet_loss_rate(total_sent, total_dropped):.2%}"),
        ("Energy Efficiency",
         f"{energy_efficiency(energy_log, tasks_completed_count):.2f} energy/task"),
        ("Auction Convergence Rate",
         f"{auction_convergence_rate(auction_iterations_log):.2f} iters/round"),
        ("Connectivity Maintenance",
         f"{connectivity_maintenance_rate(connectivity_log):.2%}"),
        ("Physics Impact on Faults",
         f"{physics_impact_on_faults(physics_log, fault_log):+.3f} (correlation)"),
        ("Thermocline Crossing Penalty",
         f"{thermocline_crossing_penalty(thermocline_messages, total_sent):.2%}"),
        ("Congestion Drop Rate",
         f"{congestion_drops / max(total_sent, 1):.2%} ({congestion_drops} drops)"),
    ]

    width = max(len(m[0]) for m in metrics)
    print(f"\n{'='*60}")
    print("SIMULATION METRICS REPORT")
    print(f"{'='*60}")
    for name, value in metrics:
        print(f"  {name:<{width}}  │  {value}")
    print(f"{'='*60}\n")


# ─── Stage 2B: Unambiguous Communication Metrics ──────────────────────────────

def packet_delivery_ratio(messages_received: int, messages_offered: int):
    """Unique messages received into receiver inbox divided by messages offered."""
    if messages_offered <= 0:
        return None
    return float(messages_received) / float(messages_offered)


def application_consumption_ratio(messages_consumed: int, messages_received: int):
    """Messages consumed by application subsystems divided by messages received into inbox."""
    if messages_received <= 0:
        return None
    return float(messages_consumed) / float(messages_received)


def attempt_success_ratio(successful_transmissions: int, transmission_attempts: int):
    """Successful Bernoulli channel transmissions divided by total attempts (incl. retries)."""
    if transmission_attempts <= 0:
        return None
    return float(successful_transmissions) / float(transmission_attempts)


def packet_loss_breakdown(messages_offered: int, drop_reasons: dict) -> dict:
    """Separate final logical-message drops and ratios by cause over messages offered."""
    reasons = (
        "packet_loss",
        "out_of_range",
        "congestion",
        "expired",
        "checksum_invalid",
        "malformed",
    )
    counts = {r: int(drop_reasons.get(r, 0)) for r in reasons}
    total_dropped = sum(counts.values())
    if messages_offered > 0:
        ratios = {r: counts[r] / float(messages_offered) for r in reasons}
        total_ratio = total_dropped / float(messages_offered)
    else:
        ratios = {r: None for r in reasons}
        total_ratio = None
    return {
        "total_dropped": total_dropped,
        "total_loss_ratio": total_ratio,
        "counts": counts,
        "ratios": ratios,
    }


def latency_summary(samples: list) -> dict:
    """Compute count, mean, median, and p95 latency (returns None stats when empty)."""
    if not samples:
        return {"count": 0, "mean": None, "median": None, "p95": None}
    arr = np.asarray(samples, dtype=np.float64)
    return {
        "count": int(arr.size),
        "mean": float(np.mean(arr)),
        "median": float(np.median(arr)),
        "p95": float(np.percentile(arr, 95)),
    }


def queue_length_summary(queue_samples: list, max_queue: int = 0) -> dict:
    """Compute average and peak queue length from recorded queue-depth samples."""
    if not queue_samples:
        return {
            "avg_queue_length": None,
            "max_queue_length": int(max_queue),
            "samples": 0,
        }
    arr = np.asarray(queue_samples, dtype=np.float64)
    return {
        "avg_queue_length": float(np.mean(arr)),
        "max_queue_length": int(max(int(np.max(arr)), int(max_queue))),
        "samples": int(arr.size),
    }


def communication_overhead(
    transmitted_bits: int,
    received_bits: int,
    offered_bits: int = 0,
    consumed_bits: int = None,
) -> dict:
    """Express communication overhead in both bits and bytes."""
    cons_bits = int(received_bits if consumed_bits is None else consumed_bits)
    return {
        "offered_bits": int(offered_bits),
        "offered_bytes": int(offered_bits) / 8.0,
        "transmitted_bits": int(transmitted_bits),
        "transmitted_bytes": int(transmitted_bits) / 8.0,
        "received_bits": int(received_bits),
        "received_bytes": int(received_bits) / 8.0,
        "consumed_bits": cons_bits,
        "consumed_bytes": cons_bits / 8.0,
        "delivered_bits": int(received_bits),
        "delivered_bytes": int(received_bits) / 8.0,
    }


def negotiation_delivery_success(negotiation_stats: dict) -> dict:
    """
    Transport receipt and application consumption metrics for negotiation envelopes
    (`auction`, `outbid`, `edmc`, `deadlock_alert`, `cbba`, `pause_rank`).
    Does not measure protocol/consensus convergence.
    """
    offered = int(negotiation_stats.get("offered", 0))
    attempts = int(negotiation_stats.get("transmission_attempts", 0))
    succ_tx = int(negotiation_stats.get("successful_transmissions", 0))
    received = int(negotiation_stats.get("received", negotiation_stats.get("delivered", 0)))
    consumed = int(negotiation_stats.get("consumed", negotiation_stats.get("delivered", 0)))
    dropped = int(negotiation_stats.get("dropped", 0))
    pdr = packet_delivery_ratio(received, offered)
    acr = application_consumption_ratio(consumed, received)
    return {
        "offered": offered,
        "transmission_attempts": attempts,
        "successful_transmissions": succ_tx,
        "received": received,
        "consumed": consumed,
        "dropped": dropped,
        "packet_delivery_ratio": pdr,
        "application_consumption_ratio": acr,
        "delivery_ratio": pdr,
        "attempt_success_ratio": attempt_success_ratio(succ_tx, attempts),
    }


def compute_communication_report(transport_stats: dict, telemetry_metrics: dict = None) -> dict:
    """Assemble the complete Stage 2B communication metrics summary."""
    offered = int(transport_stats.get("messages_offered", transport_stats.get("total_sent", 0)))
    attempts = int(transport_stats.get("transmission_attempts", 0))
    succ_tx = int(transport_stats.get("successful_channel_transmissions", 0))
    attempt_failures = int(transport_stats.get("attempt_failures", max(0, attempts - succ_tx)))
    received = int(transport_stats.get("messages_received", transport_stats.get("messages_delivered", 0)))
    consumed = int(transport_stats.get("messages_consumed", transport_stats.get("messages_delivered", 0)))
    final_drops = int(transport_stats.get("final_message_drops", transport_stats.get("total_dropped", 0)))
    dup_suppressed = int(transport_stats.get("duplicate_attempts_suppressed", 0))
    in_transit = int(transport_stats.get("messages_in_transit", 0))
    waiting_inbox = int(transport_stats.get("messages_waiting_in_inbox", 0))
    in_transit_or_inbox = int(transport_stats.get("messages_in_transit_or_inbox", in_transit + waiting_inbox))

    tel_dict = dict(telemetry_metrics) if telemetry_metrics is not None else dict(
        transport_stats.get("telemetry_stats", {})
    )
    tel_enabled = bool(tel_dict.get("enabled", False))
    tel_stale_ratio = tel_dict.get("stale_neighbour_ratio") if tel_enabled else None
    tel_avg_age = tel_dict.get("avg_telemetry_age") if tel_enabled else None

    unreliable = {}
    if not bool(getattr(config, "NEGOTIATION_DELAY_ENABLED", False)):
        unreliable["delay_steps"] = (
            "NEGOTIATION_DELAY_ENABLED is False: negotiation envelopes schedule with 0 step delay "
            "even when physical propagation latency_ms > 0; inspect latency_ms for physical path time."
        )
    if not tel_enabled:
        unreliable["telemetry_staleness_ratio"] = (
            "TELEMETRY_ENABLED is False: telemetry staleness and age are unmeasured (reported as None)."
        )
    if offered == 0:
        unreliable["packet_delivery_ratio"] = "Zero messages offered; packet_delivery_ratio is undefined (None)."
    if received == 0:
        unreliable["application_consumption_ratio"] = (
            "Zero messages received into inbox; application_consumption_ratio is undefined (None)."
        )

    transport_identity = (offered == received + final_drops + in_transit)
    inbox_identity = (received == consumed + waiting_inbox)
    end_to_end_identity = (offered == consumed + final_drops + in_transit_or_inbox)

    return {
        "messages_offered": offered,
        "transmission_attempts": attempts,
        "attempt_failures": attempt_failures,
        "successful_channel_transmissions": succ_tx,
        "messages_received": received,
        "messages_consumed": consumed,
        "messages_delivered": received,
        "final_message_drops": final_drops,
        "duplicate_attempts_suppressed": dup_suppressed,
        "messages_in_transit": in_transit,
        "messages_waiting_in_inbox": waiting_inbox,
        "messages_in_transit_or_inbox": in_transit_or_inbox,
        "queued_remaining": in_transit_or_inbox,
        "packet_delivery_ratio": packet_delivery_ratio(received, offered),
        "application_consumption_ratio": application_consumption_ratio(consumed, received),
        "attempt_success_ratio": attempt_success_ratio(succ_tx, attempts),
        "packet_loss": packet_loss_breakdown(offered, transport_stats.get("drop_reasons", {})),
        "latency_ms": latency_summary(transport_stats.get("latency_ms_samples", [])),
        "delay_steps": latency_summary(transport_stats.get("delay_step_samples", [])),
        "queue_length": queue_length_summary(
            transport_stats.get("queue_length_samples", []),
            max_queue=int(transport_stats.get("max_queue_length", 0)),
        ),
        "overhead": communication_overhead(
            transport_stats.get("transmitted_bits", 0),
            transport_stats.get("received_bits", transport_stats.get("delivered_bits", 0)),
            transport_stats.get("offered_bits", 0),
            consumed_bits=transport_stats.get("consumed_bits"),
        ),
        "negotiation_delivery": negotiation_delivery_success(transport_stats.get("negotiation_stats", {})),
        "telemetry_staleness_ratio": tel_stale_ratio,
        "telemetry_avg_age_steps": tel_avg_age,
        "telemetry": tel_dict,
        "accounting_identities_valid": bool(transport_identity and inbox_identity and end_to_end_identity),
        "unreliable_metrics": unreliable,
    }
