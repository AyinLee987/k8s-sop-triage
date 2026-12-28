from unittest.mock import patch

from experiments.business import cart_priority_worker as worker


def test_http_does_not_follow_cart_redirect():
    with patch("http.client.HTTPConnection") as conn:
        client = conn.return_value
        response = client.getresponse.return_value
        response.status = 302
        response.getheader.return_value = "/cart"
        response.read.return_value = b""
        result = worker.frontend_request("POST", "/cart", "visitor", "quantity=1")
        assert result == (302, "/cart", b"")
        conn.assert_called_once_with("127.0.0.1", 8080, timeout=7)
        client.request.assert_called_once_with(
            "POST",
            "/cart",
            body="quantity=1",
            headers={
                "Cookie": "shop_session-id=visitor",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        client.close.assert_called_once()


def test_schedules():
    assert [
        [
            worker.delay(group, m)
            for m in (worker.GET, worker.CART, worker.ADD, worker.REC)
        ]
        for group in worker.ORDER
    ] == [
        [0, 0, 0, 0],
        [200, 0, 0, 0],
        [0, 200, 200, 0],
        [0, 1200, 1200, 0],
        [0, 200, 200, 1000],
        [200, 0, 0, 0],
    ]
