"""Manage the native [permissions.NAME] tables used by the personal CLI."""
import argparse
import fcntl
import json
from pathlib import Path
import re
import sys
import tomllib

from common import atomic_write


BASES = ("read-only", "workspace")
EL2 = ("el2", "el2-control", ":el2-control")
FULL = ":danger-full-access"
ACCESS = ("read", "write", "deny")
ROOTS = {":root", ":minimal", ":workspace_roots", ":project_roots", ":tmpdir", ":slash_tmp"}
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


def el2_default(config_path):
    marker = config_path.parent / "state/owner-el2-selection/default.json"
    try:
        data = json.loads(marker.read_text())
    except (OSError, ValueError):
        return False
    return sys.platform == "linux" and isinstance(data, dict) and data.get("enabled") is True


def validate_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name):
        raise ValueError("Use a profile name starting with a letter or digit, with letters, digits, _ or -.")
    if name.lower() in EL2:
        raise ValueError("EL2 is a built-in host capability. Choose a different profile name.")


def validate_path(path):
    if not path or not path.isprintable() or any(c in path for c in "*?[]"):
        raise ValueError("Use literal paths. Advanced patterns belong in config.toml.")


def render(name, profile):
    """Serialize only the portable rule format. Never copy arbitrary config text."""
    validate_name(name)
    if not isinstance(profile, dict) or profile.keys() - {"extends", "description", "filesystem", "network"}:
        raise ValueError(f"Unsupported fields in permission level {name}.")
    prefix = f"permissions.{name}"
    lines = [f"[{prefix}]"]
    if "extends" in profile:
        parent = profile["extends"]
        if parent not in (":read-only", ":workspace"):
            validate_name(parent)
        lines.append(f"extends = {quoted(parent)}")
    elif not profile.get("filesystem"):
        raise ValueError(f"{name} needs an extends or filesystem rule.")
    if "description" in profile:
        description = profile["description"]
        if not isinstance(description, str) or not description.isprintable():
            raise ValueError("The description must be a single printable line.")
        lines.append(f"description = {quoted(description)}")
    if "filesystem" in profile:
        rules = profile["filesystem"]
        if not isinstance(rules, dict) or not rules:
            raise ValueError(f"{name} needs a filesystem table with at least one rule.")
        lines.extend(["", f"[{prefix}.filesystem]"])
        for path, access in rules.items():
            validate_path(path)
            if not Path(path).is_absolute() and path not in ROOTS:
                raise ValueError(f"Use an absolute path or a Codex root such as :workspace_roots for {path}.")
            if access not in ACCESS:
                raise ValueError(f"Expected read, write or deny for {path}.")
            lines.append(f"{quoted(path)} = {quoted(access)}")
    if "network" in profile:
        network = profile["network"]
        if not isinstance(network, dict) or network.keys() != {"enabled"} or type(network["enabled"]) is not bool:
            raise ValueError(f"{name} needs a boolean network.enabled setting.")
        lines.extend(["", f"[{prefix}.network]", "enabled = " + str(network["enabled"]).lower()])
    return "\n".join(lines) + "\n"


def definition(args):
    base = ":" + args.base if args.base in BASES else args.base
    profile = {"extends": base}
    if args.description:
        profile["description"] = args.description
    paths = {}
    for access in ACCESS:
        for value in getattr(args, access):
            validate_path(value)
            path = value if value in ROOTS else str(Path(value).expanduser().resolve())
            if path in paths:
                raise ValueError(f"Duplicate filesystem rule for {path}.")
            paths[path] = access
    if paths:
        profile["filesystem"] = paths
    profile["network"] = {"enabled": args.network == "on"}
    return profile


def guided(args):
    args.name = args.name or input("Permission level name: ").strip()
    validate_name(args.name)
    args.description = input("Menu description (optional): ").strip()
    args.base = input("Base [read-only], workspace or another profile: ").strip() or "read-only"
    args.network = input("Network for commands [off/on, default off]: ").strip().lower() or "off"
    if args.network not in ("off", "on"):
        raise ValueError("Network must be on or off.")
    for mode in ACCESS:
        paths = []
        while path := input(f"Path for {mode} access (Enter to finish): ").strip():
            paths.append(path)
        setattr(args, mode, paths)
    print(render(args.name, definition(args)))
    return input("Save this permission level? [y/N] ").strip().lower() in ("yes", "y")


def read_system(filename):
    if filename == "-":
        data = tomllib.loads(sys.stdin.read())
    else:
        with Path(filename).open("rb") as stream:
            data = tomllib.load(stream)
    if data.keys() != {"permissions"} or not isinstance(data["permissions"], dict) or not data["permissions"]:
        raise ValueError("Supply only [permissions.NAME] tables, with at least one level.")
    return data["permissions"]


def bundle(profiles, names):
    """Check inheritance and include every referenced profile exactly once."""
    selected = {}
    for name in names:
        validate_name(name)
        current = name
        chain = {}
        while current not in (":workspace", ":read-only") and current is not None:
            if current in chain:
                raise ValueError(f"Permission inheritance cycle involving {current}.")
            if current in selected:
                break
            if current not in profiles:
                raise ValueError(f"Missing permission level {current}.")
            item = profiles[current]
            chain[current] = render(current, item)
            current = item.get("extends")
        selected.update(reversed(chain.items()))
    return "\n".join(selected.values())


def remove_block(text, name, profile):
    # A comment, split table or other manual edit must never be silently lost.
    block = render(name, profile)
    if text.count(block) != 1:
        raise ValueError(f"Edit {name} in config.toml directly. Its original table layout has changed.")
    # Undo the separator inserted by update as well, so repeated upgrades
    # leave the rest of config.toml byte-for-byte intact.
    separator = "\n\n" if "\n\n" + block in text else ""
    return text.replace(separator + block, "", 1)


def update(text, args, new_default):
    expected = tomllib.loads(text)
    profiles = expected.get("permissions", {})
    if not isinstance(profiles, dict):
        raise ValueError("Expected a permissions table in config.toml.")
    if args.action == "remove":
        for name in dict.fromkeys(args.names):
            if name not in profiles:
                raise ValueError(f"Unknown user profile {name}.")
            if name == expected.get("default_permissions"):
                raise ValueError(f"{name} is the current default. Select another default first.")
            text = remove_block(text, name, profiles.pop(name))
        if any(item.get("extends") in args.names for item in profiles.values()):
            raise ValueError("A remaining permission level still inherits from a removed level.")
        if not profiles and "permissions" not in tomllib.loads(text):
            expected.pop("permissions")
    elif args.action != "default":
        expected["permissions"] = profiles
        for name, profile in args.levels.items():
            block = render(name, profile)
            if name in profiles:
                if not args.replace:
                    raise ValueError(f"Profile {name} already exists. No changes made.")
                text = remove_block(text, name, profiles[name])
            text += "\n\n" + block
            profiles[name] = profile
        bundle(profiles, args.levels)
        if not new_default and not (expected.get("default_permissions") or expected.get("sandbox_mode")):
            raise ValueError("No permission default is configured. Set default_permissions first or use --default.")
    if new_default is not None:
        if new_default not in profiles and new_default not in BUILTINS:
            raise ValueError(f"Unknown permission profile {new_default}.")
        text = set_default(text, new_default)
        expected["default_permissions"] = new_default
    if tomllib.loads(text) != expected:
        raise ValueError("Unexpected configuration change. Original settings retained.")
    return text


def display(config_path, args):
    config = tomllib.loads(config_path.read_text())
    profiles = config.get("permissions", {})
    default = config.get("default_permissions", config.get("sandbox_mode", "automatic"))
    owner = el2_default(config_path) and default in (FULL, "danger-full-access")
    if args.action == "export":
        print(bundle(profiles, args.names), end="")
    elif args.action == "show":
        if args.name in profiles:
            data = profiles[args.name]
        elif args.name in EL2 and sys.platform == "linux":
            data = {"label": "EL2 Control", "selector": "/permissions el2", "builtin": True,
                    "profile": FULL, "default": owner, "helper": "/usr/local/bin/el2-control"}
        else:
            raise ValueError(f"Unknown user profile {args.name}.")
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        print(config_path)
        print("Default:", "el2 (EL2 Control)" if owner else default)
        if sys.platform == "linux":
            print("el2  EL2 Control (built-in)")
        for name, profile in sorted(profiles.items()):
            print(name, profile.get("description", profile.get("extends", "")), sep="  ")
        if not profiles:
            print("Run codex permissions add to make your first level.")
    return 0


def main(config_path, argv):
    parser = argparse.ArgumentParser(
        prog="codex permissions",
        description="Manage permission levels. Use /permissions in a new CLI session to choose one.",
        epilog="Use codex permissions add for guided setup or install a TOML file with several levels.")
    parser.set_defaults(replace=False, check=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="Show the profile file, default and available levels.")
    show = commands.add_parser("show", help="Print a level as JSON.")
    show.add_argument("name")
    add = commands.add_parser("add", help="Walk through creating a new level.")
    add.add_argument("name", nargs="?")
    add.add_argument("--default", action="store_true", help="Use for new chats.")
    create = commands.add_parser("create", help="Create a level using flags.")
    create.add_argument("name")
    create.add_argument("--description")
    create.add_argument("--base", default="read-only", help="read-only, workspace or a saved profile")
    for mode in ACCESS:
        create.add_argument("--" + mode, action="append", default=[], metavar="PATH",
                            help=f"Set {mode} access on this path. May be repeated.")
    create.add_argument("--network", choices=("on", "off"), default="off",
                        help="Network access for sandboxed commands (default off).")
    create.add_argument("--default", action="store_true", help="Use for new chats.")
    install = commands.add_parser("install", help="Load [permissions.NAME] tables from a file or stdin.")
    install.add_argument("file", help="TOML file or - for stdin")
    install.add_argument("--default", metavar="NAME", help="Use one of these levels for new chats.")
    install.add_argument("--replace", action="store_true", help="Replace matching user profiles.")
    install.add_argument("--check", action="store_true", help="Preview all rules without saving.")
    export = commands.add_parser("export", help="Write a level and its base profiles as TOML.")
    export.add_argument("names", nargs="+")
    remove = commands.add_parser("remove", help="Remove unused user-defined levels.")
    remove.add_argument("names", nargs="+")
    select = commands.add_parser("default", help="Choose the default for new chats.")
    select.add_argument("name")
    args = parser.parse_args(argv or ["list"])
    try:
        if args.action in ("list", "show", "export"):
            return display(config_path, args)
        if args.action == "add" and not guided(args):
            print("Cancelled. No changes made.")
            return 0
        new_default = None
        if args.action == "install":
            args.levels = read_system(args.file)
            if args.default is not None and args.default not in args.levels:
                raise ValueError("The requested default must be part of the import.")
            new_default = args.default
        elif args.action in ("create", "add"):
            args.levels = {args.name: definition(args)}
            if args.default:
                new_default = args.name
        elif args.action == "default":
            new_default = args.name
        with config_path.with_name(".permission-profiles.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            original = config_path.read_bytes()
            target = new_default
            if new_default in EL2:
                if not el2_default(config_path):
                    raise ValueError("EL2 is not configured as a default on this host.")
                target = FULL
            candidate = update(original.decode(), args, target)
            if args.check:
                if new_default:
                    print(f"# Default for new chats would be {new_default}")
                print(bundle(tomllib.loads(candidate)["permissions"], args.levels), end="")
                return 0
            if config_path.is_symlink() or config_path.read_bytes() != original:
                raise ValueError("Config is linked or changed during the edit. No changes made.")
            if original != candidate.encode():
                atomic_write(config_path, candidate, 0o600)
        if args.action == "remove":
            print("Removed " + ", ".join(args.names) + ".")
        elif new_default:
            print(f"Default for new chats set to {new_default}. Running chats keep their selection.")
        else:
            print("Saved " + ", ".join(args.levels) + ". Open /permissions in a new CLI session to select.")
        return 0
    except (EOFError, KeyboardInterrupt):
        print("Cancelled. No changes made.", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
