#!/usr/bin/env python3
"""Copy selected keys of .env into SSM Parameter Store as SecureStrings, for the agent on AWS.

    python3 scripts/env_to_ssm.py .env /opspilot/agent ap-south-1 KEY1 KEY2 ...

Each value reaches the AWS CLI through --cli-input-json in a private temporary file (mode 0600,
deleted right after the call), so it never appears in a process list, in shell history or in
output; only key names are printed. Parameters under the path that
are no longer set in .env are deleted, so the node's Secret mirrors .env. The node's IAM role can
read /opspilot/agent/* and deploy-remote.sh turns it into the opspilot-agent-env Secret.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from env_to_secret import parse_env  # noqa: E402  (same .env parsing as the kind Secret)


def aws(region: str, *args: str) -> str:
    result = subprocess.run(["aws", "--region", region, *args, "--output", "json"], capture_output=True, text=True)
    if result.returncode != 0:
        # The CLI's error names the parameter and the problem, never the value.
        raise SystemExit(f"aws {args[0]} {args[1]} failed: {result.stderr.strip()}")
    return result.stdout


def main(argv: list[str]) -> int:
    if len(argv) < 4:
        print(__doc__, file=sys.stderr)
        return 2
    env_file, prefix, region, *allowed = argv
    prefix = "/" + prefix.strip("/")
    path = Path(env_file)
    if not path.is_file():
        print(f"{env_file} not found", file=sys.stderr)
        return 1

    values = {k: v for k, v in parse_env(path).items() if k in allowed and v}
    for key, value in sorted(values.items()):
        request = {"Name": f"{prefix}/{key}", "Value": value, "Type": "SecureString", "Overwrite": True}
        with tempfile.TemporaryDirectory() as tmp:  # created with mode 0700
            request_file = os.path.join(tmp, "request.json")
            fd = os.open(request_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(request, f)
            aws(region, "ssm", "put-parameter", "--cli-input-json", f"file://{request_file}")

    existing = json.loads(aws(region, "ssm", "get-parameters-by-path", "--path", f"{prefix}/", "--recursive",
                              "--query", "Parameters[].Name"))
    stale = sorted(name for name in existing or [] if name.rsplit("/", 1)[1] not in values)
    for name in stale:
        aws(region, "ssm", "delete-parameter", "--name", name)

    print(f"{prefix}: stored {', '.join(sorted(values)) or '(none)'}"
          + (f"; removed {', '.join(n.rsplit('/', 1)[1] for n in stale)}" if stale else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
