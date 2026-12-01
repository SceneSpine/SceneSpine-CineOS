"""Run CineOS from a repository checkout or an installed Skill package."""

import sys
from pathlib import Path


def run() -> int:
    scripts = Path(__file__).resolve().parent
    locations = [scripts / "runtime"]
    if len(scripts.parents) > 2:
        locations.append(scripts.parents[2] / "src")
    for location in locations:
        if (location / "cineos" / "__main__.py").is_file():
            sys.path.insert(0, str(location))
            from cineos.cli import main

            return main()
    sys.exit("CineOS runtime is missing. Use the complete Skill package or a repository checkout.")


if __name__ == "__main__":
    sys.exit(run())
