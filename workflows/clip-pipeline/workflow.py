# Rota clip pipeline - Antigravity Dynamic Workflow (run_workflow script).
# Run from Antigravity: run_workflow(ScriptPath="<repo>/workflows/clip-pipeline/workflow.py",
#                                   Args={"project_dir": "/workspace/rota-clip-worker"},
#                                   Description="Verify Rota clip worker")
# Primitives (agent, parallel, pipeline, phase, log, with_budget) are injected by run_workflow.
# This script never deploys: deployment needs Ege's explicit approval.

project_dir = args.get("project_dir", "/workspace/rota-clip-worker")
allow_deploy = bool(args.get("allow_deploy", False))

RESULT = {
    "type": "object",
    "properties": {
        "ok": {"type": "boolean"},
        "summary": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["ok", "summary", "issues"],
}

phase("verify")
checks = [
    ("syntax", f"Run: cd {project_dir} && python3 -m py_compile app/*.py && bash -n entrypoint.sh deploy/deploy_cloudrun.sh. Report failures only."),
    ("secrets", f"Scan {project_dir} for committed secrets (tokens, proxy credentials, tskey-). Do not print secret values; report file and line only."),
    ("proxy-path", f"Read {project_dir}/entrypoint.sh and {project_dir}/app/main.py. Confirm yt-dlp uses --proxy socks5://127.0.0.1:1055 when Tailscale is enabled and REQUIRE_PROXY blocks direct egress."),
]
results = await parallel(checks, lambda c: agent(f"Check: {c[0]}\n{c[1]}", RESULT, role=f"Verify {c[0]}", model="flash"))
for (name, _), r in zip(checks, results):
    log(name, "ok" if r["ok"] else "issues", r["issues"])

phase("review")
review = await agent(
    f"Review {project_dir} for Cloud Run scale-to-zero readiness, budget safety (max 2 instances, 1 vCPU, 1Gi) "
    "and Drive/GCS upload correctness. Do not modify files.",
    RESULT, role="Deployment readiness reviewer")
log("review", review["summary"])

phase("deploy-gate")
if allow_deploy:
    log("allow_deploy=true, but deployment still requires Ege's explicit approval in chat; nothing deployed.")
else:
    log("Deploy skipped (allow_deploy=false).")

print({"checks": results, "review": review, "deployed": False})
