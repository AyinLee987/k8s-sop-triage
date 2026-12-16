"""Own temporary side workloads in an isolated Boutique test namespace.

The permanent V4 background deployments and release sidecars are unrelated.
Never remove a resource just because it appeared in a requested noise list.
"""

import random
import re
from dataclasses import dataclass, field

import yaml

VERSION_FIELD = "boutique_noise_version"
VERSION = "owned-v1"
SHARED = "configmap/ops-scripts"
_CONFIG = "ops-scripts.yaml"
WORKLOADS = {
    "failing_job": ("stats-report-job.yaml", "job/stats-report"),
    "old_oomkill": ("log-shipper.yaml", "deployment/log-shipper"),
}
_UID = ["-o", "jsonpath={.metadata.uid}", "--allow-missing-template-keys=false"]


def choose(mode, sid, repeat, catalog, *, boutique):
    """Keep lab sampling order and seeds. Boutique draws only independent workloads."""
    if mode in ("", "none"):
        return []
    population = [n["id"] for n in catalog if not boutique or n["id"] in WORKLOADS]
    if not population or len(population) != len(set(population)):
        raise ValueError("empty or repeated noise candidate")
    if mode == "random":
        rng = random.Random(f"{sid}#{repeat}")
        return sorted(rng.sample(population, rng.randint(1, len(population))))
    names = mode.split(",")
    if len(set(names)) != len(names) or not set(names) <= set(population):
        raise ValueError("unsupported or repeated noise for this application")
    return names


class NoiseError(RuntimeError):
    """A requested fixture is incompatible or cannot be safely attributed."""


def _manifest(repo, filename, resource):
    path = repo / "scenarios" / "noise" / filename
    if path.resolve(strict=True) != path or not path.is_file():
        raise NoiseError("expected an unlinked noise manifest")
    data = yaml.safe_load(path.read_bytes())
    meta = data["metadata"]
    if f"{data['kind'].lower()}/{meta['name']}" != resource or "namespace" in meta or "generateName" in meta:
        raise NoiseError("unexpected noise manifest identity")
    return str(path)


def _steps(repo, noises):
    seen = set()
    actions = []
    for noise in noises:
        name = noise["id"]
        if name in seen or name not in WORKLOADS:
            raise NoiseError("unsupported or repeated Boutique noise")
        seen.add(name)
        filename, target = WORKLOADS[name]
        steps = noise["apply"]
        if not isinstance(steps, list) or len(steps) < 3:
            raise NoiseError("missing noise setup")
        for step, (file, resource) in zip(steps[:2], ((_CONFIG, SHARED), (filename, target)), strict=True):
            expected = ["-n", "{ns}", "apply", "-f", "{repo}/scenarios/noise/" + file]
            if step != {"kubectl": expected}:
                raise NoiseError("unexpected noise setup")
            if resource != SHARED or len(seen) == 1:
                actions.append((name, resource, _manifest(repo, file, resource)))
        for step in steps[2:]:
            if set(step) != {"kubectl"} or step["kubectl"][:3] != ["-n", "{ns}", "wait"]:
                raise NoiseError("unexpected noise readiness check")
            actions.append((name, None, step))
    return actions


def _uid(run, resource):
    reply = run(["-n", "boutique", "get", resource, "--ignore-not-found", *_UID], 30)
    if not reply.ok:
        raise NoiseError(f"cannot verify {resource}")
    return reply.stdout.strip()


@dataclass
class Scope:
    actions: list
    owned: dict = field(default_factory=dict)

    @classmethod
    def prepare(cls, repo, noises, run):
        try:
            actions = _steps(repo, noises)
        except (AttributeError, KeyError, TypeError, ValueError, OSError, yaml.YAMLError) as exc:
            raise NoiseError("cannot verify Boutique noise definitions") from exc
        for _, resource, _ in actions:
            if resource and _uid(run, resource):
                raise NoiseError(f"refusing to replace existing {resource}")
        return cls(actions)

    def start(self, run, step, log):
        for name, resource, action in self.actions:
            phase = f"noise:{name}"
            if not resource:
                step(action, log, phase)
                continue
            # Create refuses a name collision after preflight. An ambiguous reply
            # never authorizes deleting an object by its name alone.
            self.owned[resource] = (name, None)
            response = run(["-n", "boutique", "create", "-f", action, *_UID], 150)
            uid = response.stdout.strip()
            ok = response.ok and bool(re.fullmatch(r"[A-Za-z0-9._-]{1,128}", uid))
            log.add(phase, ok, f"create {resource}")
            if not ok:
                raise NoiseError(f"cannot confirm creation of {resource}, inspect before retrying")
            self.owned[resource] = (name, uid)

    def close(self, run, log):
        """Continue other removals on error. Keep the config when a dependent could remain."""
        errors = []
        for resource, (name, uid) in reversed(list(self.owned.items())):
            phase = f"noise_remove:{name}"
            try:
                if resource == SHARED and errors:
                    raise NoiseError(f"kept {resource} after failed workload cleanup")
                live = _uid(run, resource)
                if live and uid is None:
                    raise NoiseError(f"cannot attribute {resource} after an incomplete create")
                if live and live != uid:
                    raise NoiseError(f"refusing to remove replaced {resource}")
                if live:
                    response = run(
                        [
                            "-n",
                            "boutique",
                            "delete",
                            resource,
                            "--ignore-not-found",
                            "--wait=true",
                            "--timeout=60s",
                        ],
                        90,
                    )
                    if not response.ok or _uid(run, resource):
                        raise NoiseError(f"cannot confirm removal of {resource}")
            except (NoiseError, OSError) as exc:
                issue = str(exc) if isinstance(exc, NoiseError) else f"cannot inspect or remove {resource}"
                errors.append(issue)
                log.add(phase, False, issue)
            else:
                del self.owned[resource]
                log.add(phase, True, f"absent {resource}")
        return errors
