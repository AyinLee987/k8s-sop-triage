"""A disposable in-Pod client with only loopback HTTP and gRPC endpoints."""

from __future__ import annotations

import http.client
import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from urllib.parse import urlencode

ORDER = "HDCLME"
ITEM = "OLJCESPC7Z"
OTHERS = ["66VCHSJNUP", "1YMWWN1N4O", "L9ECAV7KIM", "2ZYFJ3GM2N", "0PUK6V6EV0"]
GET = "GetProduct"
REC = "ListRecommendations"
CART = "GetCart"
ADD = "AddItem"
RPC = {
    "CurrencyService": {
        "GetSupportedCurrencies": "Empty",
        "Convert": "CurrencyConversionRequest",
    },
    "CartService": {CART: "GetCartRequest", ADD: "AddItemRequest"},
    "ProductCatalogService": {GET: "GetProductRequest"},
    "RecommendationService": {REC: "ListRecommendationsRequest"},
    "AdService": {"GetAds": "AdRequest"},
}


def require(ok, code):
    if not ok:
        raise ValueError(code)


def delay(group, name):
    if name == GET and group in ("D", "E"):
        return 200
    if name in (CART, ADD) and group in ("C", "L", "M"):
        return 1200 if group == "L" else 200
    if name == REC and group == "M":
        return 1000
    return 0


class Stub:
    def __init__(self, pb):
        self.pb = pb
        self.group = ""
        self.events = []
        self.visitor = ""
        self.segment = ""

    def reply(self, name, q):
        pb = self.pb
        money = pb.Money(currency_code="USD", units=10)
        if name == GET:
            require(q.id in [ITEM, *OTHERS], "unknown product")
            return pb.Product(
                id=q.id,
                name="Loopback test product",
                description="Test item",
                price_usd=money,
                picture="/static/img/blank.png",
                categories=["test"],
            )
        if name == "Convert":
            return money
        if name == "GetSupportedCurrencies":
            return pb.GetSupportedCurrenciesResponse(
                currency_codes=["USD", "EUR", "JPY", "CAD", "GBP"]
            )
        if name == "GetAds":
            return pb.AdResponse(ads=[pb.Ad(redirect_url="/", text="Test")])
        require(q.user_id == self.visitor, "unknown session")
        if name == CART:
            return pb.Cart(user_id=q.user_id)
        if name == ADD:
            require(q.item.product_id == ITEM and q.item.quantity == 1, "wrong item")
            return pb.Empty()
        require(name == REC and list(q.product_ids) == [ITEM], "wrong recommendations")
        return pb.ListRecommendationsResponse(
            product_ids=[] if self.group == "E" else OTHERS
        )

    def serve(self, name, q, context):
        begin = time.perf_counter_ns()
        duration = delay(self.group, name)
        if duration:
            time.sleep(duration / 1000)
        answer = self.reply(name, q)
        require(context.is_active(), "cancelled")
        tag = (
            len(answer.product_ids)
            if name == REC
            else ([ITEM, *OTHERS].index(q.id) if name == GET else None)
        )
        self.events.append(
            [self.segment, name, tag, (time.perf_counter_ns() - begin) // 1000]
        )
        return answer


def frontend_request(method, path, cookie="", form=None):
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=7)
    try:
        headers = {"Cookie": "shop_session-id=" + cookie}
        if form:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=form, headers=headers)
        response = conn.getresponse()
        body = response.read()
        return response.status, response.getheader("Location"), body
    finally:
        conn.close()


def visit(stub, group, index):
    stub.group = group
    stub.events = []
    stub.visitor = str(uuid.uuid4())
    stub.segment = "P"
    status, _, body = frontend_request("GET", "/product/" + ITEM, stub.visitor)
    require(status == 200 and b"Loopback test product" in body, "bad product page")
    stub.segment = "A"
    form = urlencode({"product_id": ITEM, "quantity": 1})
    code, location, _ = frontend_request("POST", "/cart", stub.visitor, form)
    require(code == 302 and location == "/cart", "bad redirect")
    print(
        json.dumps(
            {
                "visit": stub.visitor,
                "group": group,
                "index": index,
                "calls": stub.events,
            },
            separators=(",", ":"),
        ),
        flush=True,
    )


def main(order):
    import demo_pb2 as pb
    import grpc

    require(order in ("forward", "reverse"), "unexpected order")
    stub = Stub(pb)
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    for service, methods in RPC.items():
        table = {}
        for method, request in methods.items():
            table[method] = grpc.unary_unary_rpc_method_handler(
                partial(stub.serve, method),
                request_deserializer=getattr(pb, request).FromString,
                response_serializer=lambda msg: msg.SerializeToString(),
            )
        server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler("hipstershop." + service, table),)
        )
    require(server.add_insecure_port("127.0.0.1:13550") == 13550, "grpc port")
    server.start()
    try:
        for _ in range(60):
            try:
                if frontend_request("GET", "/_healthz", "x-readiness-probe")[0] == 200:
                    break
            except OSError:
                pass
            time.sleep(0.25)
        else:
            raise RuntimeError("startup")
        time.sleep(2)
        for group in ORDER if order == "forward" else ORDER[::-1]:
            for index in range(4):
                visit(stub, group, index)
        print(json.dumps({"completed": order, "grpc": grpc.__version__}), flush=True)
    finally:
        server.stop(0).wait(2)


if __name__ == "__main__":
    main(sys.argv[1])
