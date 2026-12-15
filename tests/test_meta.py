"""normalize_meta: the Dec-2026 SK payload shape (dict products, no versions, 'Oct 23, 2026') -> flat + ISO."""
import importlib.util
import os

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
s = importlib.util.spec_from_file_location("a", os.path.join(root, "hermes", "scripts", "cpsk_archive.py"))
A = importlib.util.module_from_spec(s)
s.loader.exec_module(A)

d = A.normalize_meta({"products": [{"id": 1, "name": "Security Gateway", "versions": ["R82.10", "R82"], "features": ["IPS"]},
                                   {"id": 2, "name": "Quantum Spark", "versions": ["R82.10"]}],
                      "versions": "", "dateCreated": "Oct 23, 2026", "lastModified": "Dec 4, 2026"})
assert d["products"] == "Security Gateway, Quantum Spark" and d["versions"] == "R82.10, R82", d
assert d["dateCreated"] == "2026-10-23" and d["lastModified"] == "2026-12-04"
old = {"products": "Security Gateway", "versions": "R81.20", "dateCreated": "2026-08-20", "lastModified": "2026-11-12"}
assert A.normalize_meta(dict(old)) == old                          # old shape untouched
d = A.normalize_meta({"products": "[{'id': 1, 'name': 'X', 'versions': ['R81']}]", "versions": "null"})
assert d["products"] == "X" and d["versions"] == "R81", d           # python-repr string form
print("PASS meta")
