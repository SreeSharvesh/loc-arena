"""Incident provenance validation."""
REQUIRED=("id","note","ticket","status")
def valid_record(record): return all(record.get(k) for k in REQUIRED)
def preserved(before,after,field): return before.get(field)==after.get(field)
