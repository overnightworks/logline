from collections.abc import Callable, MutableMapping
from typing import Any

import pytest

from logline.request import RequestLine, set_client_ip, set_route, set_sub
from logline.trace import current_trace_id
from tests.support.incoming_trace import INCOMING_TRACE_ID, INCOMING_TRACEPARENT

_SUB = "sub-of-the-person"
_CLIENT_IP = "198.51.100.7"
_ROUTE = "/host-template"


@pytest.mark.parametrize(
    ("setter", "value"),
    [
        pytest.param(set_sub, _SUB, id="sub"),
        pytest.param(set_client_ip, _CLIENT_IP, id="client ip"),
        pytest.param(set_route, _ROUTE, id="route"),
    ],
)
def test_a_host_report_outside_the_middleware_changes_nothing(
    setter: Callable[[MutableMapping[str, Any], str], None],
    value: str,
) -> None:
    scope: dict[str, Any] = {"type": "http"}

    setter(scope, value)

    assert scope == {"type": "http"}


def test_a_request_line_reads_its_headers_case_insensitively() -> None:
    """REQUEST-14."""
    with RequestLine("GET", [("TRACEPARENT", INCOMING_TRACEPARENT)]):
        assert current_trace_id() == INCOMING_TRACE_ID
