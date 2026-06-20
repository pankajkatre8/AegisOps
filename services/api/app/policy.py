"""Phase 5 — Open Policy Agent (OPA) client. Policy-as-code decisions."""
import os

import httpx

OPA_URL = os.getenv("OPA_URL", "http://opa:8181")


async def evaluate(input_doc: dict) -> dict:
    """Return the remediation policy decision {allow, require_approval, deny_reason}."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            r = await c.post(
                f"{OPA_URL}/v1/data/aegisops/remediation",
                json={"input": input_doc},
            )
            r.raise_for_status()
            result = r.json().get("result", {})
    except Exception as e:
        # fail closed: if the policy engine is unreachable, do not allow autonomy
        return {"allow": False, "require_approval": True,
                "deny_reason": [f"policy engine unreachable: {e}"]}
    result.setdefault("allow", False)
    result.setdefault("require_approval", True)
    result.setdefault("deny_reason", [])
    return result
