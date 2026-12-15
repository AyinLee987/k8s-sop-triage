"""Offline review must also work on a host that has no cluster management packages."""

import subprocess
import sys
from pathlib import Path

from triage import boutique, lifecycle, remediate


def test_shared_inventory_preserves_reset_order_and_remediation_scope():
    services = (
        "adservice cartservice checkoutservice currencyservice emailservice frontend loadgenerator "
        "paymentservice productcatalogservice recommendationservice redis-cart shippingservice"
    ).split()
    ambient = ("promo-feed-sync", "uptime-checker", "catalog-crawler")
    assert lifecycle.BOUTIQUE_DEPLOYMENTS == tuple(services)
    assert lifecycle.AMBIENT_DEPLOYMENTS == ambient
    assert remediate.TARGETS == [key for key in services if key != "loadgenerator"]
    assert boutique.SERVICES == set(services) | set(ambient)


def test_offline_timeline_and_sample_checks_import_with_only_a_standard_library(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from scripts import monitor_alignment, trajectory_review, trajectory_timeline
from triage import checkout_cross, sample_match, timeline_notes
assert not ({'yaml', 'triage.lifecycle', 'triage.grader', 'triage.runner'} & sys.modules.keys())
"""
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", code, str(repo)],
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
