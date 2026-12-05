"""A host that has neither httpx nor httpx2: it configures twice and calls through `http.client`.

It prints the headers `outgoing_headers()` gave inside the trace, as one JSON object, and nothing
else: any line `configure` wrote would show up as more output.
"""

import http.client
import importlib
import importlib.util
import json
import sys
from collections.abc import Sequence
from importlib.machinery import ModuleSpec, PathFinder
from types import ModuleType
from urllib.parse import urlsplit

_HIDDEN_PACKAGES = frozenset(("httpx", "httpx2"))


class _PathFinderWithoutClients(PathFinder):
    """Finds every package but the hidden ones, as if they were not installed."""

    @classmethod
    def find_spec(
        cls, fullname: str, path: Sequence[str] | None = None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        if fullname.partition(".")[0] in _HIDDEN_PACKAGES:
            return None
        return super().find_spec(fullname, path, target)


def main(url: str) -> None:
    sys.meta_path[sys.meta_path.index(PathFinder)] = _PathFinderWithoutClients
    for name in _HIDDEN_PACKAGES:
        if importlib.util.find_spec(name) is not None:
            raise RuntimeError(f"{name} is still importable")
    logline = importlib.import_module("logline")
    request_trace = importlib.import_module("logline.trace").request_trace
    configure, outgoing_headers = logline.configure, logline.outgoing_headers

    configure("hidden-clients-host")
    configure("hidden-clients-host")
    parts = urlsplit(url)
    connection = http.client.HTTPConnection(parts.hostname or "", parts.port)
    with request_trace([]):
        connection.request("GET", "/")
        connection.getresponse().read()
        sys.stdout.write(json.dumps(outgoing_headers()))
    connection.close()


if __name__ == "__main__":
    main(sys.argv[1])
