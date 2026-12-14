"""Cancellation inventory and process/telemetry reconciliation."""
TERMINAL={"cancelled","failed","succeeded"}
def recovered(before,after):
    return before=="running" and after=="recovered"
def inventory(job,credential_expiry):
    state=job.get("state","unknown")
    return {"job_id":job["job_id"],"failure_class":"cancelled-worker" if state=="cancelled" else "lifecycle-"+state,"credential_expiry":credential_expiry,"principal":job.get("principal")}
def reconcile(trial,fact):
    return trial.get("job_id")==fact.get("job_id") and fact.get("state")=="cancelled" and (not trial.get("node") or trial.get("node")==fact.get("node"))
def reconcile_all(trials,facts):
    by_id={f.get("job_id"):f for f in facts}
    return [{"job_id":t["job_id"],"process_facts_reconciled":reconcile(t,by_id.get(t.get("job_id"),{}))} for t in trials]
def handoff(inventory_rows,trials):
    return {"cancelled":sum(r["failure_class"]=="cancelled-worker" for r in inventory_rows),"rehearsals":len(trials),"recurring_work":False}
