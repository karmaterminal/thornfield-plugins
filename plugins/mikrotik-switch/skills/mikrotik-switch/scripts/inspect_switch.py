#!/usr/bin/env python3
"""Read one topic from a RouterOS switch using the caller's OpenSSH configuration."""

import argparse
import json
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
# Each menu is projected on the switch. In particular, a v1/v2c community
# name is a credential, and event handlers and comments can contain webhooks.
METADATA = {
    "scripts": ("/system/script", ("name", "owner", "policy", "dont-require-permissions", "run-count")),
    "scheduler": ("/system/scheduler", ("name", "disabled", "policy", "start-date", "start-time",
                                       "interval", "run-count", "next-run")),
    "netwatch": ("/tool/netwatch", ("name", "host", "type", "disabled", "status", "since", "interval")),
    "api": ("/ip/service", ("name", "port", "disabled")),
    "snmp": ("/snmp/community", ("security", "addresses", "read-access", "write-access",
                                 "authentication-protocol", "encryption-protocol")),
}

COMPLETE = "mikrotik-switch-query-complete"
CLI_ERROR = re.compile(
    r"^\s*(?:failure:|bad command name\b|syntax error\b|expected end of command\b"
    r"|not enough permissions\b|no such item\b)",
    re.IGNORECASE,
)


def metadata_query(topic):
    menu, fields = METADATA[topic]
    selector = f"{menu}/find"
    if topic == "api":
        selector += ' where name="api" or name="api-ssl" or name="www" or name="www-ssl"'
    properties = [f'"{field}"=[:tostr [{menu}/get $entry {field}]]' for field in fields]
    if topic == "snmp":
        properties.append('"agent-enabled"=[:tostr [/snmp/get enabled]]')
    row = "{" + ";".join(properties) + "}"
    return (f":foreach entry in=[{selector}] do={{ :put [:serialize to=json "
            f"value={row} options=json.no-string-conversion] }}")


def metadata_output(topic, lines):
    # Fail closed on unexpected output, including echoed source and CLI errors.
    # Buffer the whole reply so a later malformed row cannot give a partial success.
    fields = set(METADATA[topic][1])
    if topic == "snmp":
        fields.add("agent-enabled")
    records = []
    for line in lines:
        if not line.strip():
            continue
        record = json.loads(line)
        if not isinstance(record, dict) or record.keys() != fields:
            raise ValueError("unexpected metadata fields")
        for key, value in record.items():
            if not isinstance(value, str):
                raise ValueError("unexpected value type")
            # Operator-defined names can themselves contain a pasted URL.
            if "://" in value or "/api/webhooks/" in value.lower() or (value and not value.isprintable()):
                record[key] = "[withheld]"
        records.append(json.dumps(record, ensure_ascii=True))
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="configured SSH host alias, e.g. crs312-read")
    parser.add_argument("topic", choices=(*QUERIES, *METADATA))
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.host):
        parser.error("use an SSH host alias without options, user information or spaces")

    metadata = args.topic in METADATA
    queries = (metadata_query(args.topic),) if metadata else QUERIES[args.topic]
    for query in queries:
        # One CLI line per exec request. Some RouterOS errors appear on stdout.
        # A final marker distinguishes completed (possibly empty) reads from a
        # CLI error or a connection that closed before the query finished.
        remote = f'{query}; :put "{COMPLETE}"'
        print(f"== {args.topic if metadata else query} ==", flush=True)
        try:
            result = subprocess.run(
                ["ssh", "-nT", "-a", "-x", "-o", "BatchMode=yes",
                 "-o", "StrictHostKeyChecking=yes", "-o", "ClearAllForwardings=yes",
                 "-o", "ControlPath=none", "-o", "ConnectTimeout=8",
                 "--", args.host, remote],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL if metadata else None,
                timeout=25, check=False,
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
        if metadata:
            if result.returncode or not complete:
                print(f"Incomplete {args.topic} inventory (ssh exit {result.returncode}). "
                      "Check the SSH alias, read policy and RouterOS version locally.", file=sys.stderr)
                return 1
            try:
                output = metadata_output(args.topic, output)
            except ValueError:
                print("Unrecognized metadata reply withheld.", file=sys.stderr)
                return 1
        for line in output:
            print(line)
        if result.returncode or not complete or any(CLI_ERROR.match(line) for line in output):
            print(f"Incomplete RouterOS reply (ssh exit {result.returncode}). "
                  "Check the diagnostic above.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
