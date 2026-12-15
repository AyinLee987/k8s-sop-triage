"""All user-traffic series, including the error subtraction, share a cohort."""
import re
from pathlib import Path

import yaml

from triage.remediate import AMBIENT_SESSIONS, PROBE_SESSION_PREFIX


def test_every_user_series_excludes_probe_and_crawler():
    config = Path(__file__).resolve().parents[1] / "monitoring/loki-rules-boutique.yaml"
    data = yaml.safe_load(config.read_text(encoding="utf8"))["data"]["boutique-user-side.yaml"]
    rules = yaml.safe_load(data)["groups"][0]["rules"]
    streams = [line for rule in rules for line in rule["expr"].splitlines() if '{namespace=' in line]
    assert len(streams) == 5
    for stream in streams:
        regex = re.search(r' \| session !~ "([^"]+)"', stream).group(1)
        assert stream.index("| json") < stream.index("| session")
        for session in [*AMBIENT_SESSIONS, PROBE_SESSION_PREFIX + "2345-4678-89ab-000000000001"]:
            assert re.fullmatch(regex, session)
        for session in ["", "00000000-0000-4000-8000-00000000a003", "abc" + PROBE_SESSION_PREFIX]:
            assert not re.fullmatch(regex, session)
