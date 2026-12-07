"""Rota çözümleme anlık görüntüsü: her rotanın örnek yolu hangi uç noktaya gidiyor (main.py bölünürken sıra korunsun)."""

from __future__ import annotations

import json
import re
import sys

from starlette.routing import Match


def snapshot(app) -> dict:
    out = {}
    routes = [r for r in app.routes if hasattr(r, "methods") and r.methods]
    for r in routes:
        path = re.sub(r"\{[^}]+\}", "1", r.path)
        for method in sorted(r.methods - {"HEAD"}):
            scope = {"type": "http", "path": path, "method": method, "root_path": ""}
            hit = next((x for x in routes if x.matches(scope)[0] == Match.FULL), None)
            out[f"{method} {path}"] = f"{hit.endpoint.__name__} {hit.path}" if hit else None
    return out


if __name__ == "__main__":
    sys.path.insert(0, "/app")
    import main
    print(json.dumps(snapshot(main.app), indent=1, sort_keys=True))
