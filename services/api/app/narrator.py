"""
Phase 3 — LLM layer (Ollama, local & free).

Two distinct roles, kept deliberately separate:

  narrate(verdict)      -> the LLM EXPLAINS the causal engine's verdict in
                           plain English. It does NOT decide the cause.

  naive_llm_rca(...)    -> the LLM DECIDES the root cause straight from raw
                           metrics, with no causal engine. This is the
                           baseline the causal engine is benchmarked against;
                           it is intentionally given inclusive latencies (the
                           same misleading view a naive tool would have).
"""
import os
import json

import httpx

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://host.docker.internal:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2:1b")


async def _generate(prompt: str, temperature: float = 0.1, num_predict: int = 160,
                    timeout: float = 120.0) -> str | None:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(
                f"{OLLAMA_HOST}/api/generate",
                json={
                    "model": OLLAMA_MODEL,
                    "prompt": prompt,
                    "stream": False,
                    "keep_alive": "10m",   # keep model resident between calls
                    "options": {"temperature": temperature, "num_predict": num_predict},
                },
            )
            r.raise_for_status()
            return r.json().get("response", "").strip()
    except Exception:
        return None


async def warmup() -> bool:
    """Load the model into memory so the first real call isn't a cold start."""
    return await _generate("ok", num_predict=1) is not None


async def narrate(verdict: dict) -> str:
    """Explain the causal engine's verdict. Falls back to a template if Ollama is down."""
    rc = verdict.get("root_cause")
    if not verdict.get("incident") or not rc:
        return "No active incident: all services are healthy."

    template = (
        f"Root cause: {rc['service']} ({rc['type']}, confidence {rc['confidence']}). "
        f"Propagation: {' -> '.join(verdict.get('propagation_path') or [rc['service']])}."
    )

    prompt = f"""You are AegisOps' incident narrator. A causal-analysis engine has ALREADY
determined the root cause below. Your ONLY job is to explain its verdict to an on-call
engineer in 2-3 clear sentences. Do NOT change or second-guess the verdict.

VERDICT (authoritative):
- Root cause service: {rc['service']}
- Failure type: {rc['type']}
- Confidence: {rc['confidence']}
- Evidence: self_latency={rc['self_latency_ms']}ms, error_rate={rc['error_rate']}
- Propagation path (cause -> symptom): {' -> '.join(reversed(verdict.get('propagation_path') or [rc['service']]))}
- Other affected services (symptoms, NOT the cause): {[s for s in rc.get('explains', []) if s != rc['service']]}

Explain why {rc['service']} is the root cause and how its failure surfaced to the user."""

    out = await _generate(prompt)
    return out or template


async def naive_llm_rca(nodes: list[dict], edges: list[dict]) -> dict:
    """Baseline: LLM picks the root cause from raw metrics, no causal engine."""
    health = {
        n["id"]: {
            "error_rate": n["error_rate"],
            "avg_latency_ms": n["avg_latency_ms"],  # inclusive — the misleading view
        }
        for n in nodes
    }
    callgraph = [f"{e['source']} -> {e['target']}" for e in edges]
    prompt = f"""You are an SRE doing root-cause analysis. Given these service health metrics
and the call graph, identify the SINGLE service that is the root cause of the incident.
Reply with ONLY the service name, nothing else.

Health metrics: {json.dumps(health)}
Call graph (caller -> callee): {callgraph}

Root cause service:"""

    out = await _generate(prompt, temperature=0.0, num_predict=20)
    if not out:
        return {"service": None, "raw": None}
    # extract a known service name from the reply
    picked = next((nid for nid in health if nid.lower() in out.lower()), None)
    return {"service": picked, "raw": out}
