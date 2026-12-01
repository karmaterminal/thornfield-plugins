#!/usr/bin/env python3
"""Read one topic from a RouterOS switch using the caller's OpenSSH configuration."""

import argparse
import re
import subprocess
import sys

QUERIES = {
    "identity": ("/system identity print", "/system resource print"),
    "ports": ("/interface ethernet print detail without-paging",),
    "links": ("/interface ethernet monitor [find] once",),
    "counters": ("/interface ethernet print stats without-paging",),
    "bridge": (
        "/interface bridge print detail without-paging",
        "/interface bridge port print without-paging",
        "/interface bridge port print detail without-paging",
    ),
    "vlans": ("/interface bridge vlan print detail without-paging",),
    "bonding": ("/interface bonding print detail without-paging",),
    "health": ("/system health print without-paging",),
}
COMPLETE = "mikrotik-switch-query-complete"
CLI_ERROR = re.compile(
    r"^\s*(?:failure:|bad command name\b|syntax error\b|expected end of command\b"
    r"|not enough permissions\b|no such item\b)",
    re.IGNORECASE,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="configured SSH host alias, e.g. crs312-read")
    parser.add_argument("topic", choices=QUERIES)
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.host):
        parser.error("use an SSH host alias without options, user information or spaces")

    for query in QUERIES[args.topic]:
        # One CLI line per exec request. Some RouterOS errors appear on stdout.
        # A final marker distinguishes completed (possibly empty) reads from a
        # CLI error or a connection that closed before the query finished.
        remote = f'{query}; :put "{COMPLETE}"'
        print(f"== {query} ==", flush=True)
        try:
            result = subprocess.run(
                ["ssh", "-nT", "-a", "-x", "-o", "BatchMode=yes",
                 "-o", "StrictHostKeyChecking=yes", "-o", "ClearAllForwardings=yes",
                 "-o", "ControlPath=none", "-o", "ConnectTimeout=8",
                 "--", args.host, remote],
                stdout=subprocess.PIPE, timeout=25, check=False,
                encoding="utf-8", errors="replace",
            )
        except subprocess.TimeoutExpired:
            print("SSH timed out. This topic is incomplete.", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"Unable to run OpenSSH: {exc}", file=sys.stderr)
            return 1
        lines = result.stdout.rstrip().splitlines()
        complete = bool(lines and lines[-1].strip() == COMPLETE)
        output = lines[:-1] if complete else lines
        for line in output:
            print(line)
        if result.returncode or not complete or any(CLI_ERROR.match(line) for line in output):
            print(f"Incomplete RouterOS reply (ssh exit {result.returncode}). "
                  "Check the diagnostic above.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
