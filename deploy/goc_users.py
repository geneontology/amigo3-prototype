"""Compile go-site users.yaml into reviewed numeric GitHub IDs for hosted chat."""

from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from amigo3.chat_access import ChatPolicy, read_policy

if __package__:
    from .user_sources import load_source
else:
    from user_sources import load_source

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "geneontology/go-site"
SOURCE_PATH = "metadata/users.yaml"


class MissingGitHubAccount(ValueError):
    pass


def github(path):
    result = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if result.returncode:
        if path.startswith("users/") and json.loads(result.stdout).get("status") == "404":
            raise MissingGitHubAccount(path)
        result.check_returncode()
    return json.loads(result.stdout)


def github_handles(content, allow_names=False):
    records = yaml.safe_load(content)
    if allow_names and isinstance(records, dict) and set(records) == {"users"}:
        records = records["users"]
    if not isinstance(records, list) or not records:
        raise ValueError("Expected a nonempty users.yaml list")
    handles = set()
    for record in records:
        if allow_names and isinstance(record, str):
            record = {"accounts": {"github": record}}
        if not isinstance(record, dict):
            raise ValueError("Invalid users.yaml record")
        accounts = record.get("accounts", {})
        if not isinstance(accounts, dict):
            raise ValueError("Invalid accounts mapping")
        handle = accounts.get("github")
        if handle is None:
            continue
        if not isinstance(handle, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", handle):
            raise ValueError("Invalid GitHub account in users.yaml")
        handles.add(handle.lower())
    if not handles:
        raise ValueError("No GitHub accounts found; refusing to replace the policy")
    return sorted(handles)


def compile_members(fetch=github):
    commit = fetch(f"repos/{REPOSITORY}/commits/master")["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Invalid source revision")
    source = fetch(f"repos/{REPOSITORY}/contents/{SOURCE_PATH}?ref={commit}")
    handles = github_handles(base64.b64decode(source["content"]).decode())

    def resolve(handle):
        try:
            user = fetch(f"users/{handle}")
        except MissingGitHubAccount:
            return handle, None
        if user.get("type") != "User":
            return handle, None
        if type(user.get("id")) is not int or user["id"] <= 0:
            raise ValueError(f"Invalid GitHub identity for {handle}")
        # Redirected renamed accounts are accepted and recorded by immutable ID.
        return handle, user["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        accounts = dict(pool.map(resolve, handles))
    resolved = {handle: identifier for handle, identifier in accounts.items() if identifier is not None}
    if not resolved:
        raise ValueError("No individual GitHub accounts resolved; refusing to replace the policy")
    return {
        "repository": REPOSITORY,
        "path": SOURCE_PATH,
        "commit": commit,
        "github_accounts": resolved,
        "unresolved_accounts": [h for h, i in accounts.items() if i is None],
    }


def compile_user_source(location, fetch=github):
    content, source = load_source(location, fetch)
    accounts = {}
    for name in github_handles(content, allow_names=True):
        user = fetch(f"users/{name}")
        if user.get("type") != "User" or type(user.get("id")) is not int or user["id"] <= 0:
            raise ValueError(f"Expected an individual GitHub account for {name}")
        accounts[name] = user["id"]
    return {**source, "github_accounts": accounts}


def update_members(
    policy, source=None, add_users=(), remove_users=(), fetch=github, user_sources=None, remove_sources=()
):
    """Combine pinned GOC membership with independently managed pilot grants."""
    previous = policy.source
    if source is None and "github_accounts" not in previous:
        raise ValueError("Import the GOC roster before editing additional users")
    previous_accounts = previous.get("github_accounts", {})
    source = dict(source if source is not None else previous)
    additional = dict(previous.get("additional_github_accounts", {}))
    sources = dict(previous.get("additional_sources", {}))
    for name in remove_sources:
        if name not in sources:
            raise ValueError(f"No additional source named {name}")
        if name in (user_sources or {}):
            raise ValueError(f"Cannot update and remove source {name} together")
        del sources[name]
    sources.update(user_sources or {})

    def handle(value):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", value):
            raise ValueError(f"Invalid GitHub username: {value}")
        return value.lower()

    additions = {handle(value) for value in add_users}
    removals = {handle(value) for value in remove_users}
    if additions & removals:
        raise ValueError("Cannot add and remove the same username")
    for name in removals:
        if name not in additional:
            raise ValueError(f"No additional grant for {name}; GOC grants are managed by the roster")
        del additional[name]
    for name in sorted(additions):
        user = fetch(f"users/{name}")
        if user.get("type") != "User" or type(user.get("id")) is not int or user["id"] <= 0:
            raise ValueError(f"Expected an individual GitHub account for {name}")
        for accounts in (previous_accounts, additional):
            if name in accounts and accounts[name] != user["id"]:
                raise ValueError(f"GitHub identity changed for {name}; review before granting access")
        additional[name] = user["id"]
    # Check both sources so a recycled handle cannot gain access during a refresh.
    for accounts in (previous_accounts, additional):
        for name, identifier in accounts.items():
            if name in source["github_accounts"] and source["github_accounts"][name] != identifier:
                raise ValueError(f"GitHub identity changed for {name}; review before granting access")
    source["additional_github_accounts"] = dict(sorted(additional.items()))
    source["additional_sources"] = sources

    def combined(metadata):
        result = {}
        groups = [metadata.get("github_accounts", {}), metadata.get("additional_github_accounts", {})]
        groups.extend(item["github_accounts"] for item in metadata.get("additional_sources", {}).values())
        for accounts in groups:
            for name, identifier in accounts.items():
                if name in result and result[name] != identifier:
                    raise ValueError(f"Conflicting GitHub identities for {name}")
                result[name] = identifier
        return result

    before, after = combined(previous), combined(source)
    for name in before.keys() & after.keys():
        if before[name] != after[name]:
            raise ValueError(f"GitHub identity changed for {name}; review before granting access")
    ids = sorted(set(after.values()))
    return ChatPolicy.model_validate({**policy.model_dump(), "member_ids": ids, "source": source})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", type=Path, required=True, help="Private policy path outside the checkout")
    parser.add_argument("--member-daily-cents", type=int)
    parser.add_argument("--site-daily-cents", type=int)
    parser.add_argument("--public-daily-cents", type=int, default=0)
    parser.add_argument("--write", action="store_true", help="Apply the reported membership changes")
    parser.add_argument(
        "--add-user",
        action="append",
        default=[],
        help="Grant the member quota to a GitHub username (repeatable)",
    )
    parser.add_argument(
        "--remove-user",
        action="append",
        default=[],
        help="Remove an additional grant by its recorded username (repeatable)",
    )
    parser.add_argument(
        "--refresh-goc",
        action="store_true",
        help="Also refresh the GOC roster when editing additional grants",
    )
    parser.add_argument(
        "--users-source",
        action="append",
        default=[],
        metavar="NAME=LOCATION",
        help="Import/replace a named YAML source: local path, HTTPS URL, or github://OWNER/REPO/PATH?ref=REF",
    )
    parser.add_argument("--refresh-users", action="store_true", help="Refresh all saved supplemental sources")
    parser.add_argument(
        "--remove-source",
        action="append",
        default=[],
        metavar="NAME",
        help="Remove a supplemental source and its grants",
    )
    args = parser.parse_args()
    path = args.policy.expanduser().resolve()
    if path.is_relative_to(ROOT):
        parser.error("Keep personal deployment policy outside the repository")
    old = read_policy(path) if path.exists() else None
    if old is None and (args.member_daily_cents is None or args.site_daily_cents is None):
        parser.error("An initial policy requires explicit member and site daily budgets")
    editing = bool(
        args.add_user or args.remove_user or args.users_source or args.refresh_users or args.remove_source
    )
    source = compile_members() if old is None or not editing or args.refresh_goc else None
    if old is None:
        old = ChatPolicy(
            member_ids=[],
            member_daily_cents=args.member_daily_cents,
            site_daily_cents=args.site_daily_cents,
            public_daily_cents=args.public_daily_cents,
            source={"github_accounts": {}},
        )
    locations = (
        {
            name: item["location"]
            for name, item in old.source.get("additional_sources", {}).items()
            if name not in args.remove_source
        }
        if args.refresh_users
        else {}
    )
    explicit = set()
    for value in args.users_source:
        name, separator, location = value.partition("=")
        if not separator or not location or not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name in explicit:
            parser.error("Use distinct --users-source NAME=LOCATION values")
        explicit.add(name)
        locations[name] = location
    user_sources = {name: compile_user_source(location, fetch=github) for name, location in locations.items()}
    policy = update_members(
        old,
        source,
        args.add_user,
        args.remove_user,
        fetch=github,
        user_sources=user_sources,
        remove_sources=args.remove_source,
    )
    source = policy.source
    ids = policy.member_ids
    before = set(old.member_ids)
    print(
        json.dumps(
            {
                "source_commit": source["commit"],
                "members": len(ids),
                "added_ids": sorted(set(ids) - before),
                "removed_ids": sorted(before - set(ids)),
                "unresolved_accounts": source["unresolved_accounts"],
                "additional_github_accounts": source["additional_github_accounts"],
                "additional_sources": source["additional_sources"],
            },
            indent=2,
        )
    )
    if args.write:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = path.with_suffix(".tmp")
        # Create without ever giving other local users read access.
        import os

        fd = os.open(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(policy.model_dump_json(indent=2) + "\n")
        temporary.replace(path)
        print(f"Saved {path}")
    else:
        print("Preview only. Repeat with --write to save the policy.")


if __name__ == "__main__":
    main()
