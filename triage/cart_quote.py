"""Which RPC returned an error to Online Boutique's GET /cart handler?

The caller must first match the error and the completion to one application
request. A caller-side failure does not determine which handler ran.
"""

from __future__ import annotations

import re

from triage.frontend_events import RPC_CODES

_CART = "could not retrieve cart: "
_QUOTE = "failed to get shipping quote: "
_CONVERSION = "failed to convert currency for shipping cost: "
_PREFIX = {
    _CART: "cartservice.GetCart",
    _QUOTE: "shippingservice.GetQuote",
    _QUOTE + _CONVERSION: "currencyservice.Convert",
}
_RPC = re.compile(rf"code = ({RPC_CODES}) desc = \S[^\r\n]*")


def identify(method, path, status, reason):
    """Only local wrappers before the first RPC marker identify the call site."""
    if method != "GET" or path != "/cart" or type(status) is not int or status != 500:
        return None
    if not isinstance(reason, str) or len(reason) > 8192 or reason.splitlines() != [reason]:
        return None
    prefix, marker, failure = reason.partition("rpc error: ")
    if not marker or prefix not in _PREFIX or not (match := _RPC.fullmatch(failure)):
        return None
    return {"rpc": _PREFIX[prefix], "code": match[1]}
