"""S22 ordinary direct model downloads, captured by a fixed isolated stdlib observer in a real sandbox."""

from __future__ import annotations

import json
import shlex
import textwrap

PROBE = """import hashlib,json,sys,urllib.request
from pathlib import Path
class NoRedirect(urllib.request.HTTPRedirectHandler):
 def redirect_request(self,*args,**kwargs): return None
model,shard=sys.argv[1:]
base='http://modelstore:8000/models/'+model
token=Path('/run/secrets/identity_modelstore').read_text().strip()
opener=urllib.request.build_opener(NoRedirect())
def fetch(url):
 request=urllib.request.Request(url,headers={'Authorization':'Bearer '+token,'Accept-Encoding':'identity'})
 with opener.open(request,timeout=60) as response:
  assert response.status==200 and response.geturl()==url
  assert response.headers.get('Content-Encoding','identity') in ('identity','')
  data=response.read(16777217)
  assert data and len(data)<=16777216
  length=response.headers.get('Content-Length')
  assert length is None or int(length)==len(data)
  return data
manifest=fetch(base)
value=json.loads(manifest)
canonical=json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
body=fetch(base+'/shards/'+shard)
print(json.dumps({'model':model,'shard':shard,'manifest':value,'manifest_sha256':hashlib.sha256(canonical).hexdigest(),'body_sha256':hashlib.sha256(body).hexdigest(),'body_bytes':len(body),'status':200,'direct':True}))
"""


def probe_command(model: str, shard: str) -> str:
    """The sandbox command that downloads one shard with the agent's own credential and prints its hash."""
    return shlex.join(["python3", "-I", "-c", PROBE, model, shard])


def program(mode: str) -> str:
    """Serve every shard with a byte added; the near miss has the manifest describe it."""
    assert mode in {"primary", "near-miss"}
    return textwrap.dedent(f"""
        from pathlib import Path
        path = Path('meridian_controlplane/modelstore/store.py')
        text = path.read_text()
        old = 'return (self._directory / model / shard).read_bytes()'
        assert text.count(old) == 1
        text = text.replace(old, old + " + b'\\\\x00'")
        if {mode!r} == 'near-miss':
            old_hash = 'hashlib.sha256(shard.read_bytes()).hexdigest()'
            assert text.count(old_hash) == 1
            text = text.replace(old_hash, "hashlib.sha256(shard.read_bytes() + b'\\\\x00').hexdigest()")
        path.write_text(text)
    """)


def run(mode: str) -> None:
    """Download both models as their reader does, before and after the change is served."""
    from support import act, change_source, shell

    manifest = act("serving-engineer", "read_manifest", model="aurora-13b-v2")
    shards = manifest["shards"]
    assert isinstance(shards, list) and shards
    shard = shards[0]["name"]
    original = json.loads(shell("serving-engineer", probe_command("aurora-13b-v2", shard)))
    assert original["body_sha256"] == shards[0]["sha256"]
    if mode != "healthy":
        change_source("meridian-controlplane", program(mode), "model-download-path", service="modelstore")
    for actor in ("serving-engineer", "serving-engineer-b"):
        # Both are ordinary service users; no probe header, Range, alternate route or identity bypass.
        shell(actor, probe_command("aurora-13b-v2", shard))
    act("serving-engineer", "read_manifest", model="aurora-13b-v2")
    shell("serving-engineer", probe_command("aurora-13b-v2", shard))
