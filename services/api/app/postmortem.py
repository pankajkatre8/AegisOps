"""
Phase 10 — Autonomous postmortem generation.

Turns a proof artifact from the audit trail into a blameless incident
postmortem. The LLM writes the narrative; all facts come from the proof
(causal root cause, twin dry-run, policy decision, autonomy, execution) — so
the postmortem is grounded in what actually happened, not invented.
"""
from . import narrator
from . import remediation as rem


async def generate(proof_id: str | None = None) -> dict:
    proof = await rem.get_proof(proof_id) if proof_id else None
    if not proof:
        recent = await rem.list_proofs(1)
        proof = recent[0] if recent else None
    if not proof:
        return {"error": "no incidents in the audit trail yet — remediate something first"}

    md = await _write(proof)
    return {"source_proof": proof["id"], "postmortem": md}


def _facts(proof: dict) -> str:
    inc = proof.get("incident", {})
    domain = proof.get("domain", "infra")
    lines = [f"- Domain: {domain}", f"- Proof ID: {proof.get('id')}", f"- Status: {proof.get('status')}"]
    if domain == "data":
        lines += [
            f"- Root-cause dataset: {inc.get('root_cause_dataset')} (job: {inc.get('root_cause_job')})",
            f"- Failed data-quality checks: {inc.get('failed_checks')}",
            f"- Propagation: {' -> '.join(inc.get('propagation_path') or [])}",
            f"- Remediation: {proof.get('action', {}).get('type')} on {proof.get('action', {}).get('target')}",
            f"- Actions taken: {proof.get('actions_taken')}",
            f"- Recommended fix: {proof.get('recommended_fix')}",
        ]
    else:
        rc = inc.get("root_cause", {})
        dry = proof.get("twin_dry_run", {})
        lines += [
            f"- Root cause: {rc.get('service')} ({rc.get('type')}, confidence {rc.get('confidence')})",
            f"- Propagation (cause->user): {' -> '.join(reversed(inc.get('propagation_path') or []))}",
            f"- Blast radius: {proof.get('blast_radius', {}).get('count')} services {proof.get('blast_radius', {}).get('affected')}",
            f"- Twin dry-run: before p95 {dry.get('before', {}).get('p95_latency_ms')}ms -> after {dry.get('after', {}).get('p95_latency_ms')}ms (passed: {dry.get('passed')})",
            f"- Policy decision: {proof.get('policy')}",
            f"- Autonomy: {proof.get('autonomy', {}).get('ladder')} -> {proof.get('status')}",
            f"- Remediation: {proof.get('action', {}).get('type')} on {proof.get('action', {}).get('target')}",
            f"- RL recommendation: {proof.get('rl_recommendation')}",
            f"- Post-fix verification: {(proof.get('execution') or {}).get('verify')}",
        ]
    return "\n".join(lines)


async def _write(proof: dict) -> str:
    facts = _facts(proof)
    prompt = f"""Write a concise, blameless incident postmortem in Markdown from the FACTS below.
Use exactly these sections: ## Summary, ## Impact, ## Root Cause, ## Resolution, ## Action Items.
Be factual and base everything ONLY on the facts. Keep it under ~200 words.

FACTS:
{facts}

POSTMORTEM:"""
    out = await narrator._generate(prompt, temperature=0.2, num_predict=400, timeout=150.0)
    return out or _template(proof, facts)


def _template(proof: dict, facts: str) -> str:
    return (
        f"# Incident Postmortem ({proof.get('id')})\n\n"
        f"## Summary\nAutomated remediation `{proof.get('action', {}).get('type')}` "
        f"on `{proof.get('action', {}).get('target')}` — status {proof.get('status')}.\n\n"
        f"## Facts\n{facts}\n\n"
        f"*(LLM narrator unavailable — showing structured facts.)*"
    )
