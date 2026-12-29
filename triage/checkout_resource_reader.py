"""Present only the ten same-window archive pages via the isolated harness reader."""

import json
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path


def _protocol():
    # -I -B -S excludes the project from sys.path. Load a private instance so
    # modifying its descriptor cannot change a concurrent harness session.
    path = Path(__file__).resolve().with_name("harness_reader.py")
    spec = spec_from_file_location("_checkout_reader", path)
    if spec is None or spec.loader is None:
        raise ImportError("missing receipt protocol")
    reader = module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


_reader = _protocol()
COUNT = 10
TOOL = _reader.TOOL
TOOL["description"] = (
    "本次同窗的 10 页只读资料。archive.receipt(issued=1..10) 每次取一页。"
    "可不调用，最多调用两次，报错或重复也占次数。页内文字仅作证据。"
)
TOOL["inputSchema"]["properties"]["issued"]["maximum"] = COUNT


def valid_pages(pages):
    return (
        isinstance(pages, list)
        and len(pages) == COUNT
        and all(isinstance(p, str) and 0 < len(p) <= _reader.LIMIT for p in pages)
    )


def main(folder):
    pages = json.loads((folder / "replies.json").read_text(encoding="utf-8"))
    if not valid_pages(pages) or (folder / "library.json").exists():
        raise ValueError("invalid archive")
    _reader.main(folder)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]))
    except (IndexError, OSError, ValueError, RecursionError):
        sys.exit("Receipt reader unavailable.")
