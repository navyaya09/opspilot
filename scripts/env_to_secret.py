#!/usr/bin/env python3
"""Build a Kubernetes Secret manifest from selected keys of a .env file, for `kubectl apply -f -`.

    python3 scripts/env_to_secret.py .env opspilot-agent-env opspilot KEY1 KEY2 ... | kubectl apply -f -

Values are never printed: the manifest goes to stdout only when stdout is a pipe, and the summary
on stderr lists key names only. Surrounding quotes are stripped (kubectl's --from-env-file would
keep them as part of the value).
"""

import json
import re
import sys
from pathlib import Path

LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env(path: Path) -> dict[str, str]:
    values = {}
    for raw in path.read_text().splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        match = LINE.match(raw)
        if not match:
            continue
        key, value = match.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        elif " #" in value:  # inline comment after an unquoted value
            value = value.split(" #", 1)[0].rstrip()
        values[key] = value
    return values


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        print(__doc__, file=sys.stderr)
        return 2
    env_file, name, namespace, *allowed = argv
    if sys.stdout.isatty():
        print("refusing to print a Secret to the terminal; pipe it into `kubectl apply -f -`", file=sys.stderr)
        return 1
    path = Path(env_file)
    if not path.is_file():
        print(f"{env_file} not found", file=sys.stderr)
        return 1

    values = {k: v for k, v in parse_env(path).items() if k in allowed and v}
    manifest = {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {"app.kubernetes.io/part-of": "opspilot"},
        },
        "stringData": values,
    }
    json.dump(manifest, sys.stdout)
    print(f"secret {name}: keys {', '.join(sorted(values)) or '(none)'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
