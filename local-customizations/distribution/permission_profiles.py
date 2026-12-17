"""Manage the native [permissions.NAME] tables used by the personal CLI."""
import argparse
import fcntl
import json
from pathlib import Path
import re
import tomllib

from common import atomic_write


BASES = ("read-only", "workspace")
BUILTINS = {":read-only", ":workspace", ":danger-full-access"}
DEFAULT = re.compile(r'''(?m)^[ \t]*(?:default_permissions|"default_permissions"|'default_permissions')[ \t]*=[ \t]*(?P<value>"(?:[^"\\\n]|\\.)*"|'[^'\n]*')''')


def quoted(text):
    return json.dumps(text, ensure_ascii=False)


def set_default(text, name):
    """Only replace a root string assignment, preserving comments and other tables."""
    expected = tomllib.loads(text)
    if "default_permissions" not in expected:
        return f"default_permissions = {quoted(name)}\n" + text
    expected["default_permissions"] = name
    for match in DEFAULT.finditer(text):
        candidate = text[:match.start("value")] + quoted(name) + text[match.end("value"):]
        try:
            if tomllib.loads(candidate) == expected:
                return candidate
        except tomllib.TOMLDecodeError:
            continue
    raise ValueError("Cannot update default_permissions without disturbing other settings.")


def definition(args):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args.name) or args.name in ("el2", "el2-control"):
        raise ValueError("Choose a name starting with a letter or digit, using letters, digits, _ and -. EL2 aliases are reserved.")
    prefix = f"permissions.{args.name}"
    profile = {"extends": ":" + args.base}
    lines = [f"[{prefix}]", f'extends = {quoted(profile["extends"])}']
    if args.description:
        if not args.description.isprintable():
            raise ValueError("The description must be a single printable line.")
        profile["description"] = args.description
        lines.append(f"description = {quoted(args.description)}")
    paths = {}
    for access in ("read", "write", "deny"):
        for value in getattr(args, access):
            if not value or not value.isprintable() or any(c in value for c in "*?[]"):
                raise ValueError("Use a literal file or directory path. Use config.toml for patterns.")
            path = str(Path(value).expanduser().resolve())
            if path in paths:
                raise ValueError(f"Duplicate filesystem rule for {path}.")
            paths[path] = access
    if paths:
        profile["filesystem"] = paths
        lines.extend(["", f"[{prefix}.filesystem]"])
        lines.extend(f'{quoted(path)} = {quoted(access)}' for path, access in paths.items())
    profile["network"] = {"enabled": args.network == "on"}
    lines.extend(["", f"[{prefix}.network]", "enabled = " + str(profile["network"]["enabled"]).lower()])
    return profile, "\n".join(lines) + "\n"


def update(text, args):
    expected = tomllib.loads(text)
    profiles = expected.get("permissions", {})
    if not isinstance(profiles, dict):
        raise ValueError("Expected a permissions table in config.toml.")
    if args.action == "create":
        expected["permissions"] = profiles
        if args.name in profiles:
            raise ValueError(f"Profile {args.name} already exists. No changes made.")
        profiles[args.name], block = definition(args)
        text += "\n\n" + block
        if not args.default and not (expected.get("default_permissions") or expected.get("sandbox_mode")):
            raise ValueError("This config has no permission default. Use --default to select the new profile or set default_permissions first.")
    elif args.name not in profiles and args.name not in BUILTINS:
        raise ValueError(f"Unknown permission profile {args.name}.")
    if args.action == "default" or args.default:
        text = set_default(text, args.name)
        expected["default_permissions"] = args.name
    if tomllib.loads(text) != expected:
        raise ValueError("Unexpected configuration change. Original settings retained.")
    return text


def main(config_path, argv):
    parser = argparse.ArgumentParser(
        prog="codex permissions",
        description="Manage named filesystem and network profiles for this CLI. Select a profile in a chat with /permissions.",
        epilog="To edit existing profiles, open the file printed by codex permissions list.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="List user profiles, the default, and the configuration path.")
    show = commands.add_parser("show", help="Print one saved definition as JSON.")
    show.add_argument("name")
    create = commands.add_parser("create", help="Add a new profile. The default base allows reads only.")
    create.add_argument("name")
    create.add_argument("--description")
    create.add_argument("--base", choices=BASES, default="read-only")
    for mode in ("read", "write", "deny"):
        create.add_argument("--" + mode, action="append", default=[], metavar="PATH",
                            help=f"Set {mode} access on this path. May be repeated.")
    create.add_argument("--network", choices=("on", "off"), default="off",
                        help="Network access for sandboxed commands (default off).")
    create.add_argument("--default", action="store_true", help="Use for new chats.")
    select = commands.add_parser("default", help="Choose the default for new chats.")
    select.add_argument("name")
    args = parser.parse_args(argv or ["list"])
    try:
        if args.action in ("list", "show"):
            config = tomllib.loads(config_path.read_text())
            profiles = config.get("permissions", {})
            if args.action == "show":
                if args.name not in profiles:
                    raise ValueError(f"Unknown user profile {args.name}.")
                print(json.dumps(profiles[args.name], indent=2, ensure_ascii=False))
                return 0
            print(config_path)
            print("Default:", config.get("default_permissions", config.get("sandbox_mode", "automatic")))
            for name, profile in sorted(profiles.items()):
                print(name, profile.get("description", profile.get("extends", "")), sep="  ")
            if not profiles:
                print("No user profiles. Run codex permissions create --help to add one.")
            return 0
        with config_path.with_name(".permission-profiles.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            original = config_path.read_bytes()
            candidate = update(original.decode(), args)
            if config_path.is_symlink() or config_path.read_bytes() != original:
                raise ValueError("Config is linked or changed during the edit. No changes made.")
            if original != candidate.encode():
                atomic_write(config_path, candidate, 0o600)
        if args.action == "default" or args.default:
            print(f"Default for new chats set to {args.name}. Running chats keep their selection.")
        else:
            print(f"Created {args.name}. Open /permissions in a new CLI session to select it.")
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
