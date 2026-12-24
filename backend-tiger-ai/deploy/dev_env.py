"""Generate local-development credentials once, without printing secrets or overwriting files."""

import argparse
import json
import os
from pathlib import Path
import secrets


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".env"))
    args = parser.parse_args()
    fields = {"SM_DB_ADMIN_PASSWORD": secrets.token_urlsafe(32)}
    for group in ["reader", "etl", "session", "eval"]:
        fields["SM_" + group.upper() + "_PASSWORD"] = secrets.token_urlsafe(32)
    fields["AGENT_API_KEYS"] = json.dumps({"dev-" + secrets.token_urlsafe(32): "demo"}, separators=(",", ":"))
    fields["AGENT_READY_KEY"] = secrets.token_urlsafe(32)
    fields["SM_DB_PORT"] = "54329"
    # Exclusive creation keeps an existing deployment's credentials intact.
    fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as out:
        out.write("# Generated development credentials. Never commit this file.\n")
        for key, value in fields.items():
            out.write(f"{key}={value}\n")
    print(f"Created {args.output}; credentials were not printed.")


if __name__ == "__main__":
    main()
