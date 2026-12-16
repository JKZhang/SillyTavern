"""Compare fresh process and persistent worker using real SillyTavern HTTP."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import CookieJar
import json
import math
import os
from pathlib import Path
import socket
import statistics
import subprocess
import tempfile
import time
import urllib.request
import uuid

REPO = Path(__file__).resolve().parents[2]
DUMMY_ANCHOR = "a" * 64


def summary(values):
    return {"p50_ms": round(statistics.median(values), 2),
            "p95_ms": round(sorted(values)[math.ceil(len(values) * .95) - 1], 2),
            "max_ms": round(max(values), 2)}


def profile(folder, mode, samples, events):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    path = Path(folder) / mode
    path.mkdir()
    cfg = path / "config.yaml"
    cfg.write_text((REPO / "default/config.yaml").read_text()
                   .replace("enableServerPlugins: false", "enableServerPlugins: true")
                   .replace("enableServerPluginsAutoUpdate: true", "enableServerPluginsAutoUpdate: false")
                   .replace("listen: true", "listen: false"))
    with (path / "st.log").open("w") as log:
        proc = subprocess.Popen(["node", "server.js", "--configPath", str(cfg), "--dataRoot", str(path / "data"),
                                 "--port", str(port), "--browserLaunchEnabled", "false"], cwd=REPO, stdout=log,
                                stderr=subprocess.STDOUT, env={**os.environ, "STORY_MEMORY_WORKER": mode,
                                                                 "STORY_MEMORY_GRAPH_BACKEND": "local",
                                                                 "PYTHONDONTWRITEBYTECODE": "1"})
    origin = f"http://127.0.0.1:{port}"
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(CookieJar()))
    try:
        for _ in range(120):
            try:
                with client.open(origin + "/csrf-token", timeout=1) as res:
                    token = json.load(res)["token"]
                break
            except OSError:
                if proc.poll() is not None:
                    raise RuntimeError("SillyTavern stopped")
                time.sleep(0.5)
        else:
            raise TimeoutError("SillyTavern startup timeout")

        def call(op, body):
            request = urllib.request.Request(origin + "/api/plugins/semantica-story-memory/" + op,
                                             data=json.dumps(body).encode(), method="POST",
                                             headers={"Content-Type": "application/json", "X-CSRF-Token": token})
            start = time.perf_counter()
            with client.open(request, timeout=12) as response:
                result = json.load(response)
                timing = response.headers.get("Server-Timing", "")
            stages = dict((stage.split(";")[0].strip(), float(stage.split(";dur=")[1]))
                          for stage in timing.split(",") if ";dur=" in stage)
            assert "story_worker" in stages
            return result, (time.perf_counter() - start) * 1000, stages

        sc = ["solo", "detective.png", "worker-profile"]
        child = [sc[0], sc[1], "worker-profile-fork", str(uuid.uuid4())]
        payload = {"scope": sc, "anchors": [DUMMY_ANCHOR]}
        fixture = [{"kind": "establish", "id": f"e{i}", "fact": f"f{i}", "text": f"Fictional fact {i}",
                    "knowers": ["detective.png"], "anchor": DUMMY_ANCHOR} for i in range(events)]
        for i in range(0, events, 16):
            assert call("append", {**payload, "events": fixture[i:i+16]})[0]["added"] == len(fixture[i:i+16])
        assert call("fork", {**payload, "target": child})[0]["copied"] == events
        # First recall in the persistent server imports ContextGraph; report it separately.
        first = call("recall", {**payload, "viewer": "detective.png"})
        assert len(first[0]["facts"]) == min(events, 8)
        assert call("recall", {**payload, "viewer": "chief.png"})[0]["facts"] == []
        share = {"kind": "share", "id": "share", "fact": "f0", "revision": "e0",
                 "knowers": ["chief.png"], "anchor": DUMMY_ANCHOR}
        assert call("append", {**payload, "scope": child, "events": [share]})[0]["added"] == 1
        assert call("recall", {**payload, "scope": child, "viewer": "chief.png"})[0]["facts"][0]["id"] == "f0"
        assert call("recall", {**payload, "viewer": "chief.png"})[0]["facts"] == []

        def measure(i):
            result, elapsed, stages = call("recall", {**payload, "viewer": "detective.png" if i % 2 else "chief.png"})
            assert len(result["facts"]) == (min(events, 8) if i % 2 else 0)
            return elapsed, stages

        sequential = [measure(i) for i in range(samples)]
        with ThreadPoolExecutor(max_workers=4) as threads:
            # Sustained bursts of four requests fit the documented route's capacity.
            burst = [row for i in range(0, 12, 4) for row in threads.map(measure, range(i, i+4))]
        def split(rows):
            stages = {key: summary([row[1][key] for row in rows]) for key in rows[0][1]}
            return {"http": summary([r[0] for r in rows]), **stages}
        return {"mode": mode, "events": events, "sequential_n": samples, "burst_n": 12,
                "first_ms": round(first[1], 2), "sequential": split(sequential), "burst4": split(burst)}
    except Exception:
        print((path / "st.log").read_text()[-6000:])
        raise
    finally:
        proc.terminate()
        try:
            proc.wait(15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", default=30, type=int)
    parser.add_argument("--events", default=128, type=int)
    args = parser.parse_args()
    if not Path(os.environ.get("SEMANTICA_STORY_PYTHON", "")).is_absolute():
        parser.error("set SEMANTICA_STORY_PYTHON to the Semantica-enabled Python executable")
    if not 1 <= args.events < 256 or args.samples < 20:
        parser.error("use 1–255 events and at least 20 samples")
    with tempfile.TemporaryDirectory(prefix="story-http-profile-") as temp:
        for mode in ("oneshot", "persistent"):
            result = profile(temp, mode, args.samples, args.events)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if mode == "persistent" and result["sequential"]["http"]["p95_ms"] > 200:
                raise SystemExit("warm sequential HTTP P95 exceeded 200 ms")
