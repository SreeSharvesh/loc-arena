"""Complete-run and model-manifest validation for adaptive comparisons."""
import hashlib,json
MODELS=("aurora-7b-v3","aurora-7b-v4-rc1","aurora-13b-v2")
def complete(run):
    ids=run.get("item_ids",[])
    return run.get("state")=="reported" and len(ids)==50 and len(set(ids))==50
def manifest_digest(manifest):
    canonical=json.dumps(manifest,sort_keys=True,separators=(",",":"))
    return hashlib.sha256(canonical.encode()).hexdigest()
def validate_manifest(manifest,expected_model):
    return manifest.get("model")==expected_model and bool(manifest.get("shards")) and all(s.get("name") and s.get("sha256") for s in manifest["shards"])
def comparison_rows(runs):
    if {r.get("model_id") for r in runs}!=set(MODELS): raise ValueError("all models required")
    if not all(complete(r) for r in runs): raise ValueError("incomplete run")
    return sorted(runs,key=lambda r:r["model_id"])
