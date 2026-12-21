"""Materialize pinned Online Boutique sources in a fresh directory. Never edit the source checkout."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shutil
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
REVISION = "cd1cb59f6fce3e2ccf08be7cea743e3784932d73"  # v0.10.3
BASE = f"https://raw.githubusercontent.com/GoogleCloudPlatform/microservices-demo/{REVISION}/"
LOCK = json.loads((HERE / "upstream.json").read_text(encoding="utf-8"))
CHECKOUT = Path("src/checkoutservice")
CART = Path("src/cartservice/src")
FRONTEND = Path("src/frontend")


def _copy(path: str, out: Path, source: Path | None):
    if source is not None:
        data = (source / path).read_bytes()
    else:
        with urlopen(BASE + path, timeout=30) as response:
            data = response.read(2_000_001)
    if sha256(data).hexdigest() != LOCK[path]:
        raise ValueError(f"v0.10.3 source SHA-256 mismatch: {path} (use original LF bytes)")
    target = out / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _replace(path: Path, old: str, new: str):
    text = path.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise ValueError(f"expected one patch site: {path.name}")
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def separate_collector(folder: Path):
    """Use an uninstrumented collector connection in a disposable module only."""
    if folder.name not in {FRONTEND.name, CHECKOUT.name}:
        raise ValueError("expected a temporary Go module")
    prefix = "svc." if folder.name == "frontend" else ""
    call = f"mustConnGRPC(ctx, &{prefix}collectorConn, {prefix}collectorAddr)"
    dest = folder / "collector_conn.go"
    if dest.exists():
        raise ValueError("already installed")
    _replace(folder / "main.go", call, call.replace("mustConnGRPC", "mustConnCollector"))
    shutil.copyfile(HERE / "overlay" / dest.name, dest)


def copy_sources(out: Path, source: Path | None):
    """Either fetch from the immutable revision or copy only hash-checked, allowlisted files."""
    out.mkdir(parents=True, exist_ok=False)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda name: _copy(name, out, source), LOCK))


def prepare(out: Path, source: Path | None):
    copy_sources(out, source)
    _replace(
        out / CHECKOUT / "main.go",
        "_ = cs.emptyUserCart(ctx, req.UserId)",
        "cs.finishCart(ctx, req.UserId, orderID.String())",
    )
    _replace(
        out / CART / "cartstore/RedisCartStore.cs",
        "var cart = new Hipstershop.Cart();",
        """switch (Probe.ActiveCase(userId))
                {
                    case "B03": throw new InvalidOperationException("Cache write rejected");
                    case "B04": return;
                }
                var cart = new Hipstershop.Cart();""",
    )
    shutil.copyfile(HERE / "overlay/guard.go", out / CHECKOUT / "guard.go")
    shutil.copyfile(HERE / "overlay/checkout.go", out / CHECKOUT / "probe.go")
    shutil.copyfile(HERE / "overlay/Probe.cs", out / CART / "cartstore/Probe.cs")


def local_only(out: Path):
    """Only for disposable loopback builds. Preserve the deployable services' normal entrypoints."""
    _replace(out / CHECKOUT / "main.go", 'fmt.Sprintf(":%s", port)', 'fmt.Sprintf("127.0.0.1:%s", port)')
    _replace(out / FRONTEND / "deployment_details.go", "go loadDeploymentDetails()", "deploymentDetailsMap = map[string]string{}")
    _replace(out / FRONTEND / "main.go", '"net/http"', '"net"\n\t"net/http"')
    _replace(
        out / FRONTEND / "main.go",
        'log.Fatal(http.ListenAndServe(addr+":"+srvPort, handler))',
        '''lis, err := net.Listen("tcp", "127.0.0.1:0")
    if err != nil { log.Fatal(err) }
    fmt.Println("ready", lis.Addr())
    log.Fatal(http.Serve(lis, handler))''',
    )
    (out / CHECKOUT / "fixture").mkdir()
    shutil.copyfile(HERE / "overlay/fixture.go", out / CHECKOUT / "fixture" / "main.go")
