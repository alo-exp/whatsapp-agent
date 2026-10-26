"""Render a reviewable macOS LaunchAgent dictionary without installing it."""
import argparse
from pathlib import Path
import plistlib
import re
import sys

from agent_config import ConfigError, load_config


def _absolute(value):
    if not isinstance(value, (str, Path)) or not str(value).strip() or any(c in str(value) for c in ("\0", "\n", "\r")):
        raise ValueError("LaunchAgent path invalid.")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("LaunchAgent paths must be absolute.")
    return str(path)


def render_launchagent(*, label, python, runtime, config, working_directory, store):
    """Return a plist-ready dictionary. This function performs no installation."""
    if not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", label):
        raise ValueError("LaunchAgent label invalid.")
    python, runtime, config = (_absolute(value) for value in (python, runtime, config))
    if any(not Path(value).name for value in (python, runtime, config)):
        raise ValueError("LaunchAgent file paths must include a filename.")
    working_directory, store = (_absolute(value) for value in (working_directory, store))
    return dict(Label=label, ProgramArguments=[python, runtime, "--config", config],
                WorkingDirectory=working_directory, RunAtLoad=True,
                KeepAlive={"SuccessfulExit": False}, ThrottleInterval=60, ExitTimeOut=35,
                AbandonProcessGroup=False, ProcessType="Standard", Umask=0o077,
                StandardOutPath=str(Path(store) / "supervisor-launchd.stdout.private.log"),
                StandardErrorPath=str(Path(store) / "supervisor-launchd.stderr.private.log"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args(argv)
    try:
        config = _absolute(args.config)
        settings = load_config(config)
        result = render_launchagent(label=args.label, python=args.python, runtime=args.runtime,
                                    config=config, working_directory=settings.store, store=settings.store)
    except (ConfigError, ValueError):
        print("LaunchAgent configuration unavailable or invalid.", file=sys.stderr)
        return 2
    sys.stdout.write(plistlib.dumps(result, sort_keys=False).decode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
