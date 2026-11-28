"""Adds protocol hash + generation time to raw/manifest.json; fails if PROTOCOL.md or config.json changed since pre-registration."""
import hashlib
from common import *
h = lambda f: hashlib.sha256(open(os.path.join(BASE, f), "rb").read()).hexdigest()
m = load("manifest.json")
assert m["PROTOCOL.md_sha256"] == h("PROTOCOL.md"), "PROTOCOL.md changed after pre-registration"
assert m["config.json_sha256"] == h("config.json"), "config.json changed after pre-registration"
m["protocol_sha256"] = m["PROTOCOL.md_sha256"]
m["report_generated_at"] = now_iso()
save("manifest.json", m)
print(m)
