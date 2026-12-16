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
BRANCHES = ("WorldInfo", "WorldInfoFiltered", "Graph", "Alternate", "Review", "Auto")
EXCERPT = "旁白：旧桥在午夜关闭。船长谎称钥匙在河里。医生猜仓库有出口。"
SUGGESTED = "旧桥在午夜关闭"
CLAIM = "钥匙在河里"
SPECULATION = "仓库有出口"
PRIVATE = "私下口令是青色灯塔-4X"
AUTO_SEED = "auto-queue-browser-fixture"
AUTO_REPLY = "旁白：深夜雨停，蓝门已经锁上。"
AUTO_SWIPE = "旁白：蓝门在雨后重新打开。"
AUTO_CODE = "蓝门"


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
        meta = {"tainted": True, "semantica-story-memory": branch in ("Graph", "Alternate", "Review", "Auto")}
        if branch.startswith("WorldInfo"):
            meta["world_info"] = branch
        rows = [dict(chat_metadata=meta, user_name="unused", character_name="unused"),
                dict(name="Interviewer", is_user=True, is_system=False, send_date="2026-12-16", mes=QUESTION)]
        if branch == "Auto":
            rows.append(dict(name="Narrator", is_user=True, is_system=False, mes=AUTO_SEED))
        if branch == "Review":
            rows.extend([dict(name="Narrator", is_user=True, is_system=False, mes="previous-context-marker"),
                         dict(name="Narrator", is_user=True, is_system=False, mes=EXCERPT)])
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
    extractions = []
    release_extraction = threading.Event()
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
            content = "Noted."  # Never repeat a clue into the shared chat.
            if any("Review only the selected excerpt" in str(entry.get("content")) for entry in body["messages"]):
                extractions.append(body["messages"])
                excerpts = [entry.get("content") for entry in body["messages"] if entry.get("role") == "user"]
                if excerpts in ([AUTO_REPLY], [AUTO_SWIPE]):
                    release_extraction.wait(timeout=30)
                    content = json.dumps([{"classification": "confirmed", "text": AUTO_CODE, "quote": AUTO_CODE}], ensure_ascii=False)
                else:
                    content = json.dumps([
                        {"classification": "confirmed", "text": SUGGESTED, "quote": SUGGESTED},
                        {"classification": "claim", "text": CLAIM, "quote": CLAIM},
                        {"classification": "speculation", "text": SPECULATION, "quote": SPECULATION},
                    ], ensure_ascii=False)
            else:
                captures.append(body)
                if any(AUTO_SEED in str(entry.get("content")) for entry in body["messages"]):
                    content = AUTO_REPLY
            self.reply({"id": "fixture", "model": "capture", "object": "chat.completion",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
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
        env = os.environ.copy()
        env.pop("SEMANTICA_STORY_DECISION_CONFIG", None)
        env.pop("STORY_MEMORY_GRAPH_BACKEND", None)
        with log.open("w") as output:
            server = subprocess.Popen(["node", "server.js", "--configPath", str(config), "--dataRoot", str(data),
                                       "--port", local.rsplit(":", 1)[1], "--browserLaunchEnabled", "false"],
                                      cwd=REPO, env=env, stdout=output, stderr=subprocess.STDOUT)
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
                        details.querySelector('textarea[aria-label="Confirmed events JSON"]').value = JSON.stringify(events);
                        [...details.querySelectorAll('button')].find(x => x.textContent === 'Publish confirmed events').click();
                    }""", events)
                    page.get_by_text(f"Published {len(events)} new event(s).", exact=True).wait_for(state="attached")

                def preview(avatar):
                    page.evaluate("""avatar => {
                        const details = [...document.querySelectorAll('details')].find(
                            node => node.querySelector(':scope > summary')?.textContent === 'Semantica Story Memory');
                        const select = details.querySelector('select[aria-label="Character to preview"]');
                        select.value = avatar;
                        select.dispatchEvent(new Event('change'));
                        [...details.querySelectorAll('button')].find(x => x.textContent === 'Preview known facts').click();
                    }""", avatar)

                def generate(label, role, expected, marker="observatory-7b"):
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
                    actual = marker in payload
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
                open_branch("Review")
                panel = page.locator("details").filter(has=page.get_by_text("Semantica Story Memory", exact=True))
                panel.evaluate("(node) => node.open = true")
                editor = panel.locator("section[aria-label='Story event review']")
                editor.wait_for(state="attached")

                def click_editor(label):
                    editor.evaluate("""(node, label) => {
                        const button = [...node.querySelectorAll('button')].find(x => x.textContent === label);
                        if (!button || button.disabled) throw Error('Missing or disabled action: ' + label);
                        button.click();
                    }""", label)

                def set_editor(select, value, event="input"):
                    editor.evaluate("""(node, [selector, value, event]) => {
                        const control = node.querySelector(selector);
                        if (!control || control.disabled) throw Error('Missing or disabled field: ' + selector);
                        if (control.type === 'checkbox') control.checked = value;
                        else control.value = value;
                        control.dispatchEvent(new Event(event, {bubbles:true}));
                    }""", [select, value, event])

                def notice(value):
                    editor.get_by_text(value, exact=True).wait_for(state="attached")

                def catalog():
                    return page.evaluate("""async id => {
                        const ctx = SillyTavern.getContext();
                        const encoder = new TextEncoder();
                        let prefix = '';
                        const anchors = [];
                        for (const [i,m] of ctx.chat.entries()) {
                            const bytes = await crypto.subtle.digest('SHA-256', encoder.encode(JSON.stringify(
                                [prefix,i,m.is_user,m.original_avatar,m.name,m.swipe_id,m.mes])));
                            prefix = [...new Uint8Array(bytes)].map(b => b.toString(16).padStart(2,'0')).join('');
                            anchors.push(prefix);
                        }
                        const scope = ['group',id,ctx.getCurrentChatId()];
                        const snapshot = ctx.chatMetadata['semantica-story-memory-snapshot'];
                        if (snapshot) scope.push(snapshot);
                        const r = await fetch('/api/plugins/semantica-story-memory/catalog', {method:'POST',
                            headers:ctx.getRequestHeaders(), body:JSON.stringify({scope,anchors})});
                        if (!r.ok) throw Error(await r.text());
                        return (await r.json()).facts;
                    }""", GROUP)

                set_editor("input[type=number]", "3")
                click_editor("Suggest candidates from source message")
                notice("Suggestions only. Claims and speculation cannot be published as facts from this list.")
                assert len(extractions) == 1
                assert [m["content"] for m in extractions[0] if m["role"] == "user"] == [EXCERPT]
                assert "previous-context-marker" not in json.dumps(extractions[0])
                assert editor.get_by_text("Character claim", exact=True).count() == 1
                assert editor.get_by_text("Speculation", exact=True).count() == 1
                assert editor.get_by_text("Review this candidate", exact=True).count() == 1
                assert catalog() == [], "Extraction must not write candidates"
                editor.evaluate("""node => [...node.querySelectorAll('button')].find(
                    b => b.textContent === 'Ask decision model about this candidate').click()""")
                notice("No Semantica decision model is configured.")
                click_editor("Review this candidate")
                set_editor("input[value='Detective.png']", True)
                click_editor("Preview audience changes")
                notice("Nothing saved. Check the audience and publish when ready.")
                assert catalog() == [], "Audience preview must not write"
                click_editor("Publish reviewed event")
                notice("Story event published.")
                assert [fact["text"] for fact in catalog()] == [SUGGESTED]
                assert editor.locator("button").filter(has_text="Publish reviewed event").evaluate("(b) => b.disabled")

                set_editor("select[aria-label='Event type']", "revise", "change")
                editor.locator("option").filter(has_text=SUGGESTED).wait_for(state="attached")
                set_editor("textarea", "旧桥在午夜关闭，但清晨重新开放")
                click_editor("Preview audience changes")
                notice("Nothing saved. Check the audience and publish when ready.")
                click_editor("Publish reviewed event")
                notice("Story event published.")
                assert catalog()[0]["text"] == "旧桥在午夜关闭，但清晨重新开放"

                set_editor("select[aria-label='Event type']", "private", "change")
                set_editor("textarea", PRIVATE)
                set_editor("input[value='Detective.png']", True)
                click_editor("Preview audience changes")
                notice("Nothing saved. Check the audience and publish when ready.")
                click_editor("Publish reviewed event")
                notice("Story event published.")
                assert catalog()[0]["private"] is True
                generate("private scene / intended speaker", "Detective", True, marker=PRIVATE)
                generate("private scene / uninformed speaker", "Chief", False, marker=PRIVATE)
                group_file = data / "default-user" / "group chats" / "Review.jsonl"
                assert PRIVATE not in group_file.read_text(), "Private scene must not be written to shared history"
                private_branch = page.evaluate("async () => (await import('/scripts/bookmarks.js')).branchChat(2)")
                assert private_branch and private_branch.startswith("Review - Branch #")
                page.wait_for_function("name => SillyTavern.getContext().getCurrentChatId() === name", arg=private_branch)
                assert PRIVATE in [fact["text"] for fact in catalog()]
                set_editor("select[aria-label='Event type']", "share", "change")
                editor.locator("option").filter(has_text=PRIVATE).wait_for(state="attached")
                set_editor("select[aria-label='Active fact']", next(fact["id"] for fact in catalog() if fact["private"]), "change")
                set_editor("input[value='Chief.png']", True)
                click_editor("Preview audience changes")
                notice("Nothing saved. Check the audience and publish when ready.")
                click_editor("Publish reviewed event")
                notice("Story event published.")
                generate("private scene / new audience in child", "Chief", True, marker=PRIVATE)
                open_branch("Review")
                generate("private scene / unchanged audience in parent", "Chief", False, marker=PRIVATE)
                set_editor("select[aria-label='Event type']", "retract", "change")
                editor.locator("option").filter(has_text=PRIVATE).wait_for(state="attached")
                set_editor("select[aria-label='Active fact']", next(fact["id"] for fact in catalog() if fact["private"]), "change")
                click_editor("Preview audience changes")
                notice("Nothing saved. Check the audience and publish when ready.")
                click_editor("Publish reviewed event")
                notice("Story event published.")
                generate("private scene / retracted in parent", "Detective", False, marker=PRIVATE)
                open_branch(private_branch)
                generate("private scene / retained in child", "Chief", True, marker=PRIVATE)
                print("v0.4 browser: exact extraction excerpt, no automatic writes, reviewed edits, private journal, independent fork")
                open_branch("Auto")
                page.get_by_text("Check graph index status", exact=True).evaluate("(button) => button.click()")
                page.get_by_text("Local graph is active. SQLite is authoritative.", exact=True).wait_for(state="attached")
                before_auto = len(extractions)
                generate("automatic drafts off by default", "Detective", False)
                assert len(extractions) == before_auto and catalog() == []
                set_editor("input[aria-label='Automatically draft from accepted replies']", True, "change")
                try:
                    # The provider intentionally waits; chat generation must finish without it.
                    generate("automatic drafts opted in", "Detective", False)
                    editor.get_by_text(re.compile(r"Message \d+ · Extracting")).wait_for(state="attached")
                    assert catalog() == [], "Background drafts cannot be published automatically"
                finally:
                    release_extraction.set()
                editor.get_by_text(re.compile(r"Message \d+ · Ready for review")).wait_for(state="attached")
                assert len(extractions) == before_auto + 1
                assert [entry["content"] for entry in extractions[-1] if entry["role"] == "user"] == [AUTO_REPLY]
                page.evaluate("""async () => {
                    const c = SillyTavern.getContext();
                    await c.eventSource.emit(c.eventTypes.CHARACTER_REPLY_ACCEPTED, c.chat.length - 1);
                }""")
                page.wait_for_timeout(220)
                assert len(extractions) == before_auto + 1, "Duplicate accepted event must not trigger another provider call"
                page.reload(wait_until="domcontentloaded")
                page.wait_for_function("""() => window.SillyTavern?.getContext()?.groups?.some(g => String(g.id) === '4700102')
                    && [...document.querySelectorAll('summary')].some(x => x.textContent === 'Semantica Story Memory')""")
                page.evaluate("""async ([id, stub]) => {
                    const api = await import('/scripts/openai.js');
                    Object.assign(api.oai_settings, {chat_completion_source: 'custom', custom_url: stub,
                        custom_model: 'capture', stream_openai: false});
                    await (await import('/scripts/group-chats.js')).openGroupById(id);
                }""", [GROUP, stub])
                open_branch("Auto")
                panel.evaluate("(node) => node.open = true")
                editor.get_by_text(re.compile(r"Message \d+ · Ready for review")).wait_for(state="attached")
                assert len(extractions) == before_auto + 1, "Listing a recovered draft must not call the model"
                click_editor("Pause background extraction")
                editor.get_by_text("Resume background extraction", exact=True).wait_for(state="attached")
                set_editor("input[aria-label^='Select draft for message']", True, "change")
                click_editor("Review selected drafts")
                click_editor("Resume background extraction")
                click_editor("Open background drafts")
                click_editor("Reject candidate")
                assert catalog() == []
                editor.get_by_text("Background draft queue (0)", exact=True).wait_for(state="attached")
                page.evaluate("""async text => {
                    const c = SillyTavern.getContext();
                    const i = c.chat.length - 1;
                    const msg = c.chat[i];
                    msg.swipes ??= [msg.mes];
                    msg.swipes.push(text);
                    msg.swipe_id = msg.swipes.length - 1;
                    msg.mes = text;
                    await c.eventSource.emit(c.eventTypes.MESSAGE_SWIPED, i);
                }""", AUTO_SWIPE)
                editor.get_by_text(re.compile(r"Message \d+ · Ready for review")).wait_for(state="attached")
                assert len(extractions) == before_auto + 2
                assert [entry["content"] for entry in extractions[-1] if entry["role"] == "user"] == [AUTO_SWIPE]
                click_editor("Open background drafts")
                click_editor("Review this candidate")
                set_editor("input[value='Detective.png']", True)
                click_editor("Preview audience changes")
                notice("Nothing saved. Check the audience and publish when ready.")
                assert catalog() == []
                click_editor("Publish reviewed event")
                notice("Story event published.")
                assert [item["text"] for item in catalog()] == [AUTO_CODE]
                editor.get_by_text("Background draft queue (0)", exact=True).wait_for(state="attached")
                page.evaluate("""async () => {
                    const c = SillyTavern.getContext();
                    const i = c.chat.length - 1;
                    c.chat[i].mes = 'The swipe was edited';
                    await c.eventSource.emit(c.eventTypes.MESSAGE_EDITED, i);
                }""")
                editor.get_by_text("Background draft queue (0)", exact=True).wait_for(state="attached")
                assert catalog() == [], "An edited source must invalidate the already published anchored fact"
                auto_branch = page.evaluate("async () => (await import('/scripts/bookmarks.js')).branchChat(0)")
                page.wait_for_function("name => SillyTavern.getContext().getCurrentChatId() === name", arg=auto_branch)
                assert not editor.locator("input[aria-label='Automatically draft from accepted replies']").evaluate("(box) => box.checked")
                print("v1.0 browser: verified graph status, nonblocking extraction, reload recovery, review selection, pause, dedup, reject, edit, swipe and branch isolation")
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
