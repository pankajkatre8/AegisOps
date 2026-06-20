# AegisOps remediation policy (policy-as-code).
# Decides whether a proposed remediation may run, and whether it needs human
# approval. Evaluated by OPA; the API passes the action + safety context as input.
package aegisops.remediation

import rego.v1

# remediations AegisOps is permitted to perform at all
allowed_actions := {"restart", "scale", "rollback", "reroute"}

# --- may the action run? (the hard safety gate) ---
default allow := false

allow if {
	allowed_actions[input.action]
	input.blast_radius <= 3          # don't touch something half the system depends on
	input.twin_passed == true        # must have been proven safe in the digital twin
}

# --- does it need a human in the loop? (the autonomy gate) ---
default require_approval := true

require_approval := false if {
	allow
	input.autonomy_level >= 3        # L3+ = allowed to auto-act
	input.action_type_known == true  # only on actions with a proven track record
	input.blast_radius <= 2
}

# --- explanations when blocked ---
deny_reason contains msg if {
	not allowed_actions[input.action]
	msg := sprintf("action '%v' is not in the allowed set", [input.action])
}

deny_reason contains msg if {
	input.blast_radius > 3
	msg := sprintf("blast radius %v exceeds the limit of 3", [input.blast_radius])
}

deny_reason contains msg if {
	input.twin_passed != true
	msg := "twin dry-run did not pass — fix not proven safe"
}
