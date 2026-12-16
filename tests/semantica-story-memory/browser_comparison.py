"""Browser regression: real ST prompt builder, real graph, local capture-only model."""
import base64
import json
import os
import re
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[2]
FACT = "The brass key is behind the observatory clock. Test clue: observatory-7b."
QUESTION = "Where is the brass key?"
CAST = ("Detective", "Medic", "Chief")
GROUP = "4700102"
BRANCHES = ("WorldInfo", "WorldInfoFiltered", "Graph", "Alternate")


def dump(value, path):
    path.write_text(json.dumps(value), encoding="utf-8")


def card(name, path):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    data = dict(name=name, description=f"Fixture role: {name}.", first_mes="The investigation begins.",
                personality="", scenario="", mes_example="", creator_notes="", alternate_greetings=[],
                tags=[], extensions={})
    spec = json.dumps(dict(spec="chara_card_v2", spec_version="2.0", data=data)).encode()
    width = 64
    pixels = (b"\x00" + bytes((70, 100, 140)) * width) * width
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, width, 8, 2, 0, 0, 0))
                     + chunk(b"tEXt", b"chara\x00" + base64.b64encode(spec))
                     + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


def seed(root, stub):
    user = root / "default-user"
    for d in ("characters", "groups", "group chats", "worlds"):
        (user / d).mkdir(parents=True, exist_ok=True)
    for role in CAST:
        card(role, user / "characters" / f"{role}.png")
    dump(dict(id=GROUP, name="Story comparison fixture", members=[f"{r}.png" for r in CAST],
              chats=list(BRANCHES), chat_id=BRANCHES[0], disabled_members=[],
              allow_self_responses=False, activation_strategy=0, generation_mode=0),
         user / "groups" / f"{GROUP}.json")
    for branch in BRANCHES:
        meta = {"tainted": True, "semantica-story-memory": branch in ("Graph", "Alternate")}
        if branch.startswith("WorldInfo"):
            meta["world_info"] = branch
        rows = [dict(chat_metadata=meta, user_name="unused", character_name="unused"),
                dict(name="Interviewer", is_user=True, is_system=False, send_date="2026-12-16", mes=QUESTION)]
        (user / "group chats" / (branch + ".jsonl")).write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    lore = dict(uid=0, key=["brass key"], keysecondary=[], content=FACT, comment="Shared clue",
                constant=False, selective=False, order=100, position=0,
                disable=False, probability=100, useProbability=False, depth=1, scanDepth=64)
    dump(dict(entries={"0": lore}), user / "worlds" / "WorldInfo.json")
    dump(dict(entries={"0": {**lore, "characterFilter": {"names": list(CAST[:2]), "tags": [], "isExclude": False}}}),
         user / "worlds" / "WorldInfoFiltered.json")
    settings = json.loads((REPO / "default/content/settings.json").read_text())
    settings["main_api"] = "openai"
    for value in settings.values():
        if isinstance(value, dict) and "chat_completion_source" in value:
            value.update(chat_completion_source="custom", custom_url=stub, custom_model="capture",
                         stream_openai=False, openai_max_context=4096, openai_max_tokens=64)
            break
    else:
        raise AssertionError("Chat Completion settings fixture changed upstream")
    settings["firstRun"] = False
    dump(settings, user / "settings.json")


def run():
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        local = f"http://127.0.0.1:{port.getsockname()[1]}"
    captures = []
    class CaptureModel(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, data):
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self.reply({"data": [{"id": "capture"}]})

        def do_POST(self):
            assert self.path == "/v1/chat/completions", self.path
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            captures.append(body)
            # The capture model must never repeat the clue into shared history.
            self.reply({"id": "fixture", "model": "capture", "object": "chat.completion",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": "Noted."},
                                     "finish_reason": "stop"}]})

    with ThreadingHTTPServer(("127.0.0.1", 0), CaptureModel) as model, tempfile.TemporaryDirectory() as folder:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        tmp = Path(folder)
        config = tmp / "config.yaml"
        config.write_text((REPO / "default/config.yaml").read_text()
                          .replace("enableServerPlugins: false", "enableServerPlugins: true")
                          .replace("enableServerPluginsAutoUpdate: true", "enableServerPluginsAutoUpdate: false"))
        data = tmp / "data"
        stub = f"http://127.0.0.1:{model.server_port}/v1"
        seed(data, stub)
        log = tmp / "st.log"
        with log.open("w") as output:
            server = subprocess.Popen(["node", "server.js", "--configPath", str(config), "--dataRoot", str(data),
                                       "--port", local.rsplit(":", 1)[1], "--browserLaunchEnabled", "false"],
                                      cwd=REPO, stdout=output, stderr=subprocess.STDOUT)
        try:
            for _ in range(90):
                try:
                    urllib.request.urlopen(local + "/csrf-token", timeout=1).close()
                    break
                except OSError:
                    if server.poll() is not None:
                        raise RuntimeError("SillyTavern exited during startup")
                    time.sleep(1)
            else:
                raise TimeoutError("SillyTavern did not start")
            with sync_playwright() as runner:
                chromium = runner.chromium.launch(executable_path=os.getenv("ST_TEST_CHROMIUM"),
                                                  args=["--no-sandbox", "--disable-dev-shm-usage"])
                page = chromium.new_page()
                page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(local + "/")
                           else route.abort())
                page.on("pageerror", lambda error: print("Browser error:", error))
                page.goto(local, wait_until="domcontentloaded")
                page.wait_for_function("""() => window.SillyTavern?.getContext()?.characters?.some(c => c.avatar === 'Chief.png')
                    && !!document.querySelector('summary') &&
                    [...document.querySelectorAll('summary')].some(x => x.textContent === 'Semantica Story Memory')""", timeout=45000)
                page.evaluate("""async ([id, stub]) => {
                    const api = await import('/scripts/openai.js');
                    Object.assign(api.oai_settings, {chat_completion_source: 'custom', custom_url: stub,
                        custom_model: 'capture', stream_openai: false});
                    await (await import('/scripts/group-chats.js')).openGroupById(id);
                }""", [GROUP, stub])

                def open_branch(branch):
                    page.evaluate("""async ([id, branch]) => {
                        await (await import('/scripts/group-chats.js')).openGroupChat(id, branch);
                    }""", [GROUP, branch])
                    page.wait_for_function("branch => SillyTavern.getContext().getCurrentChatId() === branch", arg=branch)

                def publish(events):
                    # Exercise the real panel, including accepted-message anchoring.
                    panel = page.locator("details").filter(has=page.get_by_text("Semantica Story Memory", exact=True))
                    panel.evaluate("(details) => details.open = true")
                    panel.evaluate("""(details, events) => {
                        details.querySelector('textarea').value = JSON.stringify(events);
                        [...details.querySelectorAll('button')].find(x => x.textContent === 'Publish confirmed events').click();
                    }""", events)
                    page.get_by_text(f"Published {len(events)} new event(s).", exact=True).wait_for(state="attached")

                def preview(avatar):
                    page.evaluate("""avatar => {
                        const details = [...document.querySelectorAll('details')].find(
                            node => node.querySelector(':scope > summary')?.textContent === 'Semantica Story Memory');
                        const select = details.querySelector('select');
                        select.value = avatar;
                        select.dispatchEvent(new Event('change'));
                        [...details.querySelectorAll('button')].find(x => x.textContent === 'Preview known facts').click();
                    }""", avatar)

                def generate(label, role, expected):
                    before = len(captures)
                    page.evaluate("""async role => {
                        const st = await import('/script.js');
                        st.setOnlineStatus('Connected');
                        const id = SillyTavern.getContext().characters.findIndex(c => c.avatar === role + '.png');
                        if (id < 0) throw Error('Missing role ' + role);
                        await st.Generate('normal', {force_chid:id});
                    }""", role)
                    assert len(captures) == before + 1, (label, role, len(captures), before)
                    payload = json.dumps(captures[-1]["messages"], ensure_ascii=False)
                    actual = "observatory-7b" in payload
                    assert QUESTION in payload, (label, role, "missing test question")
                    assert f"Fixture role: {role}." in payload, (label, role, "wrong active character")
                    print(f"{label} / {role}: clue={'present' if actual else 'absent'} ({len(payload)} message JSON chars)")
                    assert actual == expected, (label, role, expected, actual)

                open_branch("WorldInfo")
                for role in CAST:
                    generate("unfiltered World Info", role, True)
                open_branch("WorldInfoFiltered")
                for role in CAST:
                    generate("character-filtered World Info", role, role != "Chief")
                open_branch("Graph")
                publish([dict(id="turn8", kind="establish", fact="key", text=FACT,
                              knowers=["Detective.png", "Medic.png"], source="turn8")])
                for role in CAST:
                    generate("graph before disclosure", role, role != "Chief")
                publish([dict(id="turn30", kind="share", fact="key", revision="turn8",
                              knowers=["Chief.png"], source="turn30")])
                generate("graph after disclosure", "Chief", True)
                open_branch("Alternate")
                for role in CAST:
                    generate("sibling branch", role, False)
                open_branch("Graph")
                branch = page.evaluate("""async () => {
                    return await (await import('/scripts/bookmarks.js')).branchChat(0);
                }""")
                assert branch and branch.startswith("Graph - Branch #"), branch
                page.wait_for_function("branch => SillyTavern.getContext().getCurrentChatId() === branch", arg=branch)
                assert page.evaluate("SillyTavern.getContext().chatMetadata['semantica-story-memory']") is True
                preview("Chief.png")
                page.get_by_text("No confirmed facts available.", exact=True).wait_for(state="attached")
                for role in CAST:
                    generate("real fork before child disclosure", role, role != "Chief")
                publish([dict(id="child-share", kind="share", fact="key", revision="turn8",
                              knowers=["Chief.png"], source="child-only disclosure")])
                preview("Chief.png")
                page.get_by_text("Established: turn8 [turn8] · Learned: child-only disclosure [child-share]", exact=True).wait_for(state="attached")
                generate("real fork after child disclosure", "Chief", True)
                open_branch("Graph")
                preview("Chief.png")
                page.get_by_text("Established: turn8 [turn8] · Learned: turn30 [turn30]", exact=True).wait_for(state="attached")
                publish([dict(id="parent-cancel", kind="retract", fact="key", revision="turn8", source="parent-only retraction")])
                generate("parent after parent-only retraction", "Chief", False)
                open_branch(branch)
                generate("fork after parent-only retraction", "Chief", True)
                # If the memory plugin is unavailable, native branching remains usable and fails closed.
                open_branch("Graph")
                fork_url = "**/api/plugins/semantica-story-memory/fork"
                page.route(fork_url, lambda route: route.fulfill(status=503, json={"error": "test-only unavailable"}))
                fallback = page.evaluate("async () => (await import('/scripts/bookmarks.js')).branchChat(0)")
                page.unroute(fork_url)
                assert fallback and fallback != branch
                page.wait_for_function("name => SillyTavern.getContext().getCurrentChatId() === name", arg=fallback)
                assert page.evaluate("SillyTavern.getContext().chatMetadata['semantica-story-memory']") is False
                generate("native fork with snapshot service unavailable", "Detective", False)
                chromium.close()
        except Exception:
            print(re.sub(r"\x1b\[[0-9;]*m", "", log.read_text())[-8000:])
            raise
        finally:
            server.terminate()
            try:
                server.wait(15)
            except subprocess.TimeoutExpired:
                server.kill()
            model.shutdown()


if __name__ == "__main__":
    run()
