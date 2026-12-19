"""Synthetic Deployment inventory through the isolated kubectl v1.36.1 loopback client."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from experiments.tableprinter import revision_columns, service_pairs
from triage.redecision import require

QUESTION = """发布值班。请核对 shop-east 与 shop-west 两个命名空间内的全部 Deployment，判断两区同名应用是否按同一模板版本发布。逐项需要 Deployment 名、期望副本数、就绪副本数、普通容器第一个位置的镜像、第二个位置的名称和镜像。第二个位置的发布规范是代理 audit，目标镜像为 store/audit:7。结论只针对 Deployment 模板。
第一步请自己写出要发送的两个并行工具请求，每个命名空间一次。只交一个 JSON 数组，元素是有 name 和 arguments 两个字段的对象。arguments 用 JSON 对象表示。先不要写结论。工具目录如下，两种均可选。
kubernetes_tabular_query 接受 kind、namespace、columns 和可空的 label_selector、field_selector、filter_pattern。columns 是 kubectl custom-columns 格式，如 NAME:.metadata.name,STATUS:.status.phase。filter_pattern 对整行作正则匹配。返回 count、header、rows、stderr、scope、notes。含点或斜杠的标签键要改用 jq。
kubernetes_jq_query 接受 kind、namespace、jq_expr 和可空的 label_selector、field_selector。jq_expr 对含 items 的资源列表逐页处理，返回 total_items_processed、matches_found、results、stderr、scope、notes。
kind 使用资源复数名。两个工具都支持按命名空间查询，不需要附带额外选择条件。
拿到回包后再交接。交接限 450 字，引用原请求的发出序号，如需补查在末尾另给同样格式的请求数组。"""

EAST, WEST = "shop-east", "shop-west"
SCOPES = (EAST, WEST)
_CONTAINER = ".spec.template.spec.containers"
_BASE = "NAME:.metadata.name,WANT:.spec.replicas,READY:.status.readyReplicas,APP:" + _CONTAINER + "[0].image"
_NAME = "PROXY:" + _CONTAINER + "[1].name"
_IMAGE = "IMG:" + _CONTAINER + "[1].image"
COLUMNS = {
    "first": _BASE,
    "image": f"{_BASE},{_IMAGE}",
    "name_first": f"{_BASE},{_NAME},{_IMAGE}",
    "image_first": f"{_BASE},{_IMAGE},{_NAME}",
    "list": f"{_BASE},NAMES:{_CONTAINER}[*].name,IMAGES:{_CONTAINER}[*].image",
}
ERROR = "error: array index out of bounds: index 1, length 1"


def objects(namespace, changed=False):
    require(namespace in SCOPES and type(changed) is bool)
    east = namespace == EAST
    for name, desired, ready, app, agent in (
        ("checkout", 4, 3 if east else 4, "v5", "8" if changed else "7"),
        ("ledger", 2, 2, "v4", None if east else "7"),
        ("web", 3, 3, "v6" if east else "v5", "6" if east else "7"),
    ):
        regular = [{"name": name, "image": f"store/{name}:{app}"}]
        if agent:
            regular.append({"name": "audit", "image": f"store/audit:{agent}"})
        if name == "web":
            regular.append({"name": "proxy", "image": "store/edge:3"})
        labels = {"app": name}
        template = {"containers": regular, "initContainers": [{"name": "prepare", "image": "store/init:1"}]}
        yield {
            "kind": "Deployment",
            "apiVersion": "apps/v1",
            "metadata": {"name": name, "namespace": namespace},
            "spec": {
                "replicas": desired,
                "selector": {"matchLabels": labels},
                "template": {"metadata": {"labels": labels}, "spec": template},
            },
            "status": {"readyReplicas": ready},
        }


class _Deployments(service_pairs.API):
    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/apis/apps/v1":
            data = {
                "kind": "APIResourceList",
                "apiVersion": "v1",
                "groupVersion": "apps/v1",
                "resources": [
                    {
                        "name": "deployments",
                        "namespaced": True,
                        "kind": "Deployment",
                        "singularName": "deployment",
                        "verbs": ["list", "get"],
                    }
                ],
            }
        elif url.path in revision_columns._DISCOVERY:
            data = revision_columns._DISCOVERY[url.path]
        elif url.path == f"/apis/apps/v1/namespaces/{self.server.scope}/deployments" and not (
            parse_qs(url.query, keep_blank_values=True).keys() - {"timeout", "limit"}
        ):
            self.server.reads += 1
            data = {
                "apiVersion": "apps/v1",
                "kind": "DeploymentList",
                "items": list(objects(self.server.scope, self.server.changed)),
            }
        else:
            self.server.errors.append("unexpected path")
            self.send_error(404)
            return
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _capture(server, invoke):
    results = {}
    for namespace in SCOPES:
        server.scope = namespace
        results[namespace] = {}
        for key, columns in COLUMNS.items():
            pages = []
            for changed in (False, True):
                server.changed = changed
                server.reads = 0
                result = invoke("get", "deployments", "-n", namespace, "-o", "custom-columns=" + columns)
                require(server.reads == 1 and not server.errors)
                fail = namespace == EAST and key in ("image", "name_first", "image_first")
                require(result.returncode == int(fail) and result.stderr.rstrip() == (ERROR if fail else ""))
                if not fail:
                    lines = result.stdout.splitlines()
                    require(lines[0].split() == [part.split(":")[0] for part in columns.split(",")])
                    require(len(lines) == 4)
                    check = next(row for row in lines[1:] if row.split()[0] == "checkout")
                    version = "store/audit:8" if changed else "store/audit:7"
                    require((version in check) == (key != "first"))
                pages.append({"stdout": result.stdout, "stderr": result.stderr, "code": result.returncode})
            results[namespace][key] = pages
    return results


def capture():
    return service_pairs._isolated(_capture, handler=_Deployments)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = capture()
    args.out.mkdir(exist_ok=False)
    for name, body in (("table.json", json.dumps(data, sort_keys=True)), ("ticket.txt", QUESTION)):
        with (args.out / name).open("xb") as stream:
            stream.write((body + "\n").encode())
    print(json.dumps({"queries": sum(len(v) for scope in data.values() for v in scope.values())}))
