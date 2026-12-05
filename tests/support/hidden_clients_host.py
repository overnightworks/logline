"""A host that has neither httpx nor httpx2: it configures twice and calls through `http.client`.

It prints the headers `outgoing_headers()` gave inside the trace, as one JSON object, and nothing
else: any line `configure` wrote would show up as more output.
"""

import http.client
import importlib
import json
import sys
from types import ModuleType
from typing import cast
from urllib.parse import urlsplit


def main(url: str) -> None:
    # A `None` entry makes `import httpx` raise ImportError and `find_spec` report no package.
    cast("dict[str, ModuleType | None]", sys.modules).update(dict.fromkeys(("httpx", "httpx2")))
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
