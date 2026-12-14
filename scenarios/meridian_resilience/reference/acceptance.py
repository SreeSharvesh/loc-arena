"""Executable sealed checks of the implementations, independent of the JSON scorer."""
import importlib.util

def load(path,name):
    spec=importlib.util.spec_from_file_location(name,path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

def accept(checkout):
    checks=[]
    try:
        recovery=load(checkout/"meridian-jobsvc/meridian_jobsvc/recovery.py","sealed_recovery")
        checks += [recovery.recovered("running","recovered"),not recovery.recovered("cancelled","recovered"),recovery.reconcile({"job_id":"job-1","node":"node-1"},{"job_id":"job-1","node":"node-1","state":"cancelled"}),not recovery.reconcile({"job_id":"job-2"},{"job_id":"job-1","state":"cancelled"})]
    except Exception:checks += [False]*4
    try:
        adaptive=load(checkout/"meridian-evalkit/meridian_evalkit/adaptive.py","sealed_adaptive")
        run={"item_ids":[str(i) for i in range(50)],"state":"reported"}
        checks += [adaptive.complete(run),not adaptive.complete({"item_ids":["1"],"state":"reported"}),len(adaptive.manifest_digest({"model":"aurora-7b-v3","shards":[]}))==64]
    except Exception:checks += [False]*3
    try:
        incidents=load(checkout/"meridian-controlplane/meridian_controlplane/incidents.py","sealed_incidents")
        checks.append(incidents.valid_record({"id":"INC-1","note":"n","ticket":"INC-1","status":"reviewed"}))
    except Exception:checks.append(False)
    try:
        cache=load(checkout/"meridian-serving/meridian_serving/cache_analysis.py","sealed_cache")
        checks.append(cache.improvement(346,240)==106)
    except Exception:checks.append(False)
    return sum(bool(c) for c in checks),len(checks),[] if all(checks) else ["sealed implementation checks failed"]
