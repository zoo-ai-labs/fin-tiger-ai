"""Freeze each runtime's installed dependency closure; never combine the two applications.

Run this after intentionally resolving/upgrading dependencies in a Python 3.12 environment.
The emitted Linux lock also validates that locally installed versions satisfy every selected
requirement. Platform-specific wheels are selected by pip at install time; these locks do not
claim artifact hashes or a platform-independent wheel cache.
"""

from collections import defaultdict, deque
from importlib import metadata
from pathlib import Path
import tomllib
from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def freeze(project):
    config = tomllib.loads((ROOT / project / "pyproject.toml").read_text())
    pending = deque(Requirement(value) for value in config["project"]["dependencies"])
    selected = {}
    expanded = defaultdict(set)
    environment = {
        **default_environment(),
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": "x86_64",
        "python_version": "3.12",
    }
    while pending:
        requirement = pending.popleft()
        name = canonicalize_name(requirement.name)
        distribution = metadata.distribution(requirement.name)
        if distribution.version not in requirement.specifier:
            raise RuntimeError(f"Installed {name}=={distribution.version} violates {requirement.specifier}")
        selected[name] = distribution.version
        extras = {""} | set(requirement.extras)
        new_extras = extras - expanded[name]
        if not new_extras:
            continue
        expanded[name].update(new_extras)
        for value in distribution.requires or []:
            dependency = Requirement(value)
            if not dependency.marker or any(
                dependency.marker.evaluate({**environment, "extra": extra}) for extra in new_extras
            ):
                pending.append(dependency)
    if project == "smart_money_agent":
        forbidden = {
            name for name in selected if name == "mcp" or name == "langchain" or name.startswith("langgraph")
        }
        if forbidden:
            raise RuntimeError(
                f"Online runtime contains forbidden workflow/offline dependencies: {sorted(forbidden)}"
            )
    output = "# Python 3.12 / Linux runtime; frozen from the integration-tested environment.\n"
    output += "# Regenerate deliberately with: python scripts/lock_dependencies.py\n"
    output += "\n".join(f"{name}=={version}" for name, version in sorted(selected.items())) + "\n"
    (ROOT / project / "requirements.lock").write_text(output)
    print(f"{project}: {len(selected)} runtime dependencies")


if __name__ == "__main__":
    for application in ["data_etl", "smart_money_agent"]:
        freeze(application)
