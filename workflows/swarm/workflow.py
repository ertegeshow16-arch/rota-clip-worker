# Rota repo-backed review workflow (Antigravity dynamic workflow).
# Run from agy: ask it to run workflows/swarm/workflow.py with run_workflow.
# Reviewers are custom agents from .agents/agents/ and are read-only.

FINDINGS = {
    "type": "object",
    "properties": {
        "agent": {"type": "string"},
        "findings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["agent", "findings"],
}

REVIEWERS = [
    ("ecc-architect", "ECC Architect", "Review the architecture in README.md, vault/01-Architecture.md and app/*.py."),
    ("ecc-security-reviewer", "ECC Security Reviewer", "Review app/*.py for secrets, auth bypass, SSRF and injection."),
    ("karpathy-simplicity-reviewer", "Karpathy Simplicity Reviewer", "Review app/*.py for overcomplication and non-surgical design."),
    ("impeccable-finish-reviewer", "Impeccable DX Reviewer", "Review README.md, vault/ and API responses for developer-experience quality."),
]

READONLY = " Read-only: do not edit any file. Another worker may be editing app/main.py and Dockerfile; just read them. Return at most 6 findings, each with file:line."

phase("review")
results = await parallel(
    REVIEWERS,
    lambda r: agent(r[2] + READONLY, FINDINGS, role=r[1], type_name=r[0]),
)
for r in results:
    log(r["agent"] + ": " + str(len(r["findings"])) + " findings")

phase("consolidate")
merged = await agent(
    "Consolidate and verify these reviewer results against the files. Drop duplicates and unverified claims. "
    "Return the ranked findings.\n" + str(results),
    FINDINGS, role="Superpowers Review Lead", type_name="superpowers-review-lead",
)

phase("record")
out = (args or {}).get("output", "vault/04-Swarm-Review.md")
note = await agent(
    "Write the consolidated review to " + out + " as an Obsidian note with frontmatter and wikilinks to "
    "[[00-Index]], [[01-Architecture]], [[03-Decisions]]. Only write that one file.\n" + str(merged),
    {"type": "string"}, role="Obsidian Vault Scribe", type_name="obsidian-vault-scribe",
)
log(note)
