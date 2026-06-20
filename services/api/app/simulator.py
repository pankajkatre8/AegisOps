"""
Phase 6 — Twin simulator.

A fast, analytical model of how the service chain responds to a (fault, action)
pair. It exists because training an RL agent against the *real* digital twin
would take hours (each episode spins containers); the simulator runs thousands
of chaos episodes in milliseconds. The learned policy is then validated against
the real twin (sim-to-real).

It encodes the "physics" the agent must discover on its own: which remediation
fixes which fault, how reliably, and at what disruption cost. A full restart
always works but is the most disruptive; targeted actions are cheaper but only
fix specific faults.
"""
FAULT_TYPES = ["latency", "error", "leak", "crash"]
ACTIONS = ["restart", "scale", "rollback", "reroute", "noop"]

# P(recovered | action, fault) — the ground truth the agent never sees directly.
_SUCCESS = {
    "restart":  {"latency": 0.97, "error": 0.97, "leak": 0.97, "crash": 0.97},  # universal, reliable
    "scale":    {"latency": 0.95, "error": 0.05, "leak": 0.05, "crash": 0.05},  # only relieves latency
    "rollback": {"latency": 0.10, "error": 0.95, "leak": 0.10, "crash": 0.10},  # fixes bad-deploy errors
    "reroute":  {"latency": 0.60, "error": 0.40, "leak": 0.05, "crash": 0.75},  # failover
    "noop":     {"latency": 0.02, "error": 0.02, "leak": 0.02, "crash": 0.02},
}

# disruption cost of each action (restart = blunt + costly; targeted = cheap).
_COST = {"restart": 0.5, "scale": 0.1, "rollback": 0.15, "reroute": 0.2, "noop": 0.0}


def random_incident(rng) -> str:
    return rng.choice(FAULT_TYPES)


def step(fault_type: str, action: str, rng) -> dict:
    """Apply `action` to a `fault_type` incident; return outcome + reward.

    reward = (+1 recovered / -1 not) - disruption cost. So the agent is pushed
    to heal AND to minimise disruption — i.e. prefer the cheapest fix that works.
    """
    p = _SUCCESS[action][fault_type]
    recovered = rng.random() < p
    reward = (1.0 if recovered else -1.0) - _COST[action]
    return {"recovered": recovered, "reward": round(reward, 3)}
