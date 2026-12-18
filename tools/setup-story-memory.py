"""Set up an isolated local SillyTavern Story Memory instance without modifying existing profiles."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SANDBOX = ROOT / ".story-memory-local"
VENV = SANDBOX / "python"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
CONFIG = SANDBOX / "config.yaml"
DATA = SANDBOX / "data"
SEMANTICA = "semantica @ git+https://github.com/JKZhang/semantica.git@f847ce8e81813e96b15ed56e1f14fab6b52a859d"


def command(args, env=None):
    print("+", " ".join(str(arg) for arg in args), flush=True)
    return subprocess.run(args, cwd=ROOT, env=env, check=True)


def ensure_platform():
    if not (3, 11, 5) <= sys.version_info[:3] < (3, 14):
        raise ValueError("Use Python 3.11.5–3.13.")
    for executable in ("node", "npm", "git"):
        if not shutil.which(executable):
            raise ValueError(f"Install {executable} first, then rerun this command.")
    if int(subprocess.check_output(["node", "-p", "process.versions.node.split('.')[0]"], text=True)) < 20:
        raise ValueError("Use Node.js 20 or later.")


def npm():
    return "npm.cmd" if os.name == "nt" else "npm"


def ensure_config():
    # Only create our dedicated profile, never edit or overwrite SillyTavern's active default config.
    base = (ROOT / "default" / "config.yaml").read_text(encoding="utf-8")
    for old, new in (
        ("enableServerPlugins: false", "enableServerPlugins: true"),
        ("enableServerPluginsAutoUpdate: true", "enableServerPluginsAutoUpdate: false"),
        ("listen: true", "listen: false"),
    ):
        base = base.replace("\n" + old + "\n", "\n" + new + "\n")
    try:
        with CONFIG.open("x", encoding="utf-8") as file:
            file.write(base)
    except FileExistsError:
        # Check this existing isolated config before using it.
        pass


def check_config():
    if not CONFIG.is_file() or CONFIG.is_symlink():
        raise ValueError("No regular isolated config. Run --install first.")
    command(["node", "--input-type=module", "-e", """
        import fs from 'node:fs';
        import yaml from 'yaml';
        const c = yaml.parse(fs.readFileSync(process.argv[1], 'utf8'));
        if (c.listen !== false || c.enableServerPlugins !== true || c.enableServerPluginsAutoUpdate !== false) {
            throw new Error('Isolated config must enable plugins, disable auto-update, and use listen: false.');
        }
        """, str(CONFIG)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--check", action="store_true", help="check the isolated environment without changing it")
    actions.add_argument("--install", action="store_true", help="install dependencies and create an isolated local configuration")
    actions.add_argument("--start", action="store_true", help="run the installed local profile in the foreground")
    parser.add_argument("--port", type=int, default=8000, help="loopback port for --start (default 8000)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    ensure_platform()
    if SANDBOX.is_symlink() or DATA.is_symlink() or VENV.is_symlink():
        raise ValueError("The isolated setup uses its own regular local paths, not symbolic-link profiles.")
    if args.install:
        SANDBOX.mkdir(exist_ok=True)
        command([npm(), "ci"])
        if not PYTHON.is_file():
            command([sys.executable, "-m", "venv", str(VENV)])
        command([str(PYTHON), "-m", "pip", "install", "--force-reinstall", SEMANTICA])
        ensure_config()
    if not PYTHON.is_file():
        raise ValueError("No isolated Python environment. Run --install first.")
    check_config()
    command([str(PYTHON), "-c", "from semantica.context import ContextGraph; print('Semantica ContextGraph ready')"])
    if args.start:
        env = {**os.environ, "SEMANTICA_STORY_PYTHON": str(PYTHON)}
        argv = ["node", "server.js", "--configPath", str(CONFIG), "--dataRoot", str(DATA),
                "--port", str(args.port), "--browserLaunchEnabled", "false"]
        print("+", " ".join(argv), flush=True)
        os.chdir(ROOT)
        os.execvpe("node", argv, env)
    else:
        print("Ready. Run: python tools/setup-story-memory.py --start")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Story Memory setup: {exc}") from None
