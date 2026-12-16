"""Offline rehearsal: v0.7 archive -> current SillyTavern HTTP -> v0.7 rollback."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = "plugins/semantica-story-memory"
DB = "semantica-story-memory.sqlite3"
V07 = os.environ.get("STORY_MEMORY_V07_REF", "e807cea5fe29aabc77fab9ca8e91a2fc7632a9bc")
PY = os.environ["SEMANTICA_STORY_PYTHON"]
ENV = dict(os.environ, SEMANTICA_STORY_PYTHON=PY, STORY_MEMORY_GRAPH_BACKEND="local")
ENV.pop("SEMANTICA_STORY_DECISION_CONFIG", None)
a, b = "a" * 64, "b" * 64
main = ["group", "992", "主线"]
child = ["group", "992", "分支", "672c4905-3db4-4a38-b9d2-34a50eb8e4e5"]
fact = {"id": "turn8", "fact": "key", "kind": "establish", "text": "钟里有一把铜钥匙。",
        "knowers": ["Detective.png"], "anchor": a, "source": "第八轮"}
share = {"id": "child-only", "fact": "key", "kind": "share", "revision": "turn8",
         "knowers": ["Chief.png"], "anchor": b, "source": "分支告知"}


def cmd(*args, **kw):
    return subprocess.run(args, cwd=ROOT, env=ENV, check=True, **kw)


def worker(path, profile, op, body):
    out = cmd(PY, str(path), str(profile / DB), op, input=json.dumps(body), text=True, capture_output=True)
    result = json.loads(out.stdout.splitlines()[-1])
    assert "error" not in result, result
    return result


def backup_cli(tool, mode, archive, profile):
    cmd(PY, str(tool), mode, "--offline", "--archive", str(archive), "--profile", str(profile))


def sample(recall):
    result = {}
    for title, branch in (("main", main), ("child", child)):
        for role in ("Detective.png", "Chief.png"):
            result[(title, role)] = recall({"scope": branch, "anchors": [a, b], "viewer": role})["facts"]
    assert not result[("main", "Chief.png")]
    assert all(result[key][0]["text"] == fact["text"] for key in result if key != ("main", "Chief.png"))
    assert result[("child", "Chief.png")][0]["known_via"] == share["source"]
    return result


def current_http(work, profile):
    config = work / "config.yaml"
    config.write_text((ROOT / "default/config.yaml").read_text()
                      .replace("enableServerPlugins: false", "enableServerPlugins: true")
                      .replace("enableServerPluginsAutoUpdate: true", "enableServerPluginsAutoUpdate: false"))
    with socket.socket() as claim:
        claim.bind(("127.0.0.1", 0))
        port = claim.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    log = work / "server.log"
    with log.open("w") as stream:
        server = subprocess.Popen(["node", "server.js", "--configPath", str(config), "--dataRoot",
                                   str(profile.parent), "--port", str(port), "--browserLaunchEnabled", "false"],
                                  cwd=ROOT, env=ENV, stdout=stream, stderr=subprocess.STDOUT)
    try:
        for _ in range(90):
            try:
                response = urllib.request.urlopen(base + "/csrf-token", timeout=1)
                with response:
                    token = json.load(response)["token"]
                    cookies = "; ".join(value.split(";")[0] for value in response.headers.get_all("Set-Cookie", []))
                break
            except (OSError, KeyError):
                if server.poll() is not None:
                    raise RuntimeError("Server exited")
                time.sleep(1)
        else:
            raise RuntimeError("Server startup timed out")

        def request(body, op="preview"):
            req = urllib.request.Request(base + "/api/plugins/semantica-story-memory/" + op,
                                         json.dumps(body).encode(), {"Content-Type": "application/json",
                                         "X-CSRF-Token": token, "Cookie": cookies})
            with urllib.request.urlopen(req, timeout=15) as response:
                return json.load(response)

        result = sample(request)
        extra = {**fact, "id": "v1-only", "fact": "v1-only", "text": "仅新版归档保存的事实。", "anchor": b}
        assert request({"scope": main, "anchors": [a, b], "events": [extra]}, "append")["added"] == 1
        assert request({"scope": main, "anchors": [a, b], "viewer": "Detective.png"})["facts"][0]["id"] == "v1-only"
        return result
    except Exception:
        print(log.read_text()[-5000:], file=sys.stderr)
        raise
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def run():
    with tempfile.TemporaryDirectory(prefix="story-migration-") as folder:
        work = Path(folder)
        old = work / "v07"
        old.mkdir()
        for name in ("backup.py", "memory.py", "graph_backend.py"):
            (old / name).write_bytes(cmd("git", "show", f"{V07}:{PLUGIN}/{name}", capture_output=True).stdout)
        origin = work / "origin-v07" / "default-user"
        chats = origin / "group chats"
        chats.mkdir(parents=True)
        for branch in [main, child]:
            metadata = {"semantica-story-memory": True, "main_chat": main[2]}
            if len(branch) == 4:
                metadata["semantica-story-memory-snapshot"] = branch[3]
            (chats / f"{branch[2]}.jsonl").write_text(json.dumps({"chat_metadata": metadata}) + "\n")
        worker(old / "memory.py", origin, "append", {"scope": main, "anchors": [a], "events": [fact]})
        worker(old / "memory.py", origin, "fork", {"scope": main, "target": child, "anchors": [a]})
        worker(old / "memory.py", origin, "append", {"scope": child, "anchors": [a,b], "events": [share]})
        before = sample(lambda body: worker(old / "memory.py", origin, "preview", body))
        old_archive = work / "before-upgrade.zip"
        backup_cli(old / "backup.py", "backup", old_archive, origin)
        upgraded = work / "upgrade" / "default-user"
        upgraded.parent.mkdir()
        current_backup = ROOT / PLUGIN / "backup.py"
        backup_cli(current_backup, "restore", old_archive, upgraded)
        assert current_http(work, upgraded) == before
        current_archive = work / "after-upgrade.zip"
        backup_cli(current_backup, "backup", current_archive, upgraded)
        assert current_archive.is_file() and current_archive != old_archive
        recovered = work / "recovered" / "default-user"
        recovered.parent.mkdir()
        backup_cli(current_backup, "restore", current_archive, recovered)
        body = {"scope": main, "anchors": [a,b], "viewer": "Detective.png"}
        assert worker(ROOT / PLUGIN / "memory.py", recovered, "preview", body)["facts"][0]["id"] == "v1-only"
        reverted = work / "rollback" / "default-user"
        reverted.parent.mkdir()
        backup_cli(old / "backup.py", "restore", old_archive, reverted)
        assert sample(lambda body: worker(old / "memory.py", reverted, "preview", body)) == before
        # The old release is never exposed to the upgraded data directory or current archive.
        print("PASS: 4 v0.7-origin branch/role views matched at current HTTP and after isolated v0.7 rollback.")


if __name__ == "__main__":
    run()
