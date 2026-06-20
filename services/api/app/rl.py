"""
Phase 6 — Reinforcement-learning remediation policy.

A contextual multi-armed bandit (epsilon-greedy, one-step Q-learning):
  state  = incident/fault type
  action = remediation
  reward = from the simulator (heal minus disruption)

Trained via "chaos-as-curriculum": each episode injects a random fault and the
agent picks a remediation, learning from the reward — no human labels. The
learned Q-table is persisted to Redis and consulted by the remediation engine.
"""
import os
import json
import random

import redis.asyncio as aioredis

from . import simulator as sim

_r = aioredis.from_url(os.getenv("REDIS_URL", "redis://redis:6379/0"), decode_responses=True)
QKEY = "aegisops:rl:qtable"

ALPHA = 0.2       # learning rate
EPSILON = 0.05    # exploration (optimistic init below does most of the exploring)
INIT_Q = 1.5      # optimistic initialization: above any real reward, so every
                  # action is tried before the agent commits — escapes the
                  # "just always restart" local optimum.


def _empty_q() -> dict:
    return {ft: {a: INIT_Q for a in sim.ACTIONS} for ft in sim.FAULT_TYPES}


def _greedy(row: dict) -> str:
    return max(row, key=row.get)


def _confidence(row: dict) -> float:
    # map best Q (~[-1.5, 1.0]) to a 0..1 confidence
    return round(max(0.0, min(1.0, (max(row.values()) + 1.0) / 2.0)), 3)


def train_sync(episodes: int = 2000, seed: int = 0) -> tuple[dict, list]:
    """Run chaos episodes against the simulator; return (q_table, learning_curve)."""
    rng = random.Random(seed)
    q = _empty_q()
    curve = []
    rew_win, rec_win = [], []
    sample_every = max(1, episodes // 20)

    for ep in range(episodes):
        state = sim.random_incident(rng)
        action = rng.choice(sim.ACTIONS) if rng.random() < EPSILON else _greedy(q[state])
        out = sim.step(state, action, rng)
        q[state][action] += ALPHA * (out["reward"] - q[state][action])

        rew_win.append(out["reward"])
        rec_win.append(1 if out["recovered"] else 0)
        if len(rew_win) > 100:
            rew_win.pop(0); rec_win.pop(0)
        if ep % sample_every == 0:
            curve.append({
                "episode": ep,
                "avg_reward": round(sum(rew_win) / len(rew_win), 3),
                "success_rate": round(sum(rec_win) / len(rec_win), 3),
            })
    return q, curve


def eval_policy(q: dict | None, episodes: int = 1000, seed: int = 999,
                fixed_action: str | None = None) -> dict:
    """Greedy-evaluate a policy (or a fixed action, e.g. always-restart baseline)."""
    rng = random.Random(seed)
    rew = rec = 0
    for _ in range(episodes):
        ft = sim.random_incident(rng)
        action = fixed_action or _greedy(q[ft])
        out = sim.step(ft, action, rng)
        rew += out["reward"]
        rec += 1 if out["recovered"] else 0
    return {"avg_reward": round(rew / episodes, 3), "success_rate": round(rec / episodes, 3)}


def policy_from_q(q: dict) -> dict:
    return {
        ft: {
            "best_action": _greedy(row),
            "confidence": _confidence(row),
            "q": {a: round(v, 3) for a, v in row.items()},
        }
        for ft, row in q.items()
    }


async def save_q(q: dict) -> None:
    await _r.set(QKEY, json.dumps(q))


async def load_q() -> dict | None:
    raw = await _r.get(QKEY)
    return json.loads(raw) if raw else None


async def best_action(fault_type: str) -> dict | None:
    q = await load_q()
    if not q or fault_type not in q:
        return None
    row = q[fault_type]
    return {"action": _greedy(row), "confidence": _confidence(row)}
