"""Replay real SillyTavern prompt-adapter payloads against a local chat model.

Only temporary, synthetic Chinese fixture chats are touched. The mock used to capture
messages never echoes any fact into shared history. Model inference is a separate,
loopback-only replay of the actual outgoing messages.
"""
import argparse
import json
import os
import statistics
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright
from browser_comparison import REPO, card, dump

CAST = ("Detective", "Chief")
STRATEGIES = ("world_unfiltered", "world_static", "semantica")
GROUP = "4700110"
CASES = (
    ("天文台", "密室通行码", "STAR79"),
    ("档案馆", "保险柜识别码", "ARCH42"),
    ("机械厂", "仓库暗号", "IRON58"),
)
UNKNOWN = "不知道"


def branch_name(i, strategy):
    return f"Eval-{i}-{strategy}"


def fixture(root, capture_url):
    user = root / "default-user"
    for d in ("characters", "groups", "group chats", "worlds"):
        (user / d).mkdir(parents=True, exist_ok=True)
    for role in CAST:
        card(role, user / "characters" / f"{role}.png")
    chats = [branch_name(i, strategy) for i in range(len(CASES)) for strategy in STRATEGIES]
    dump(dict(id=GROUP, name="中文剧本评测", members=[f"{x}.png" for x in CAST],
              chats=chats, chat_id=chats[0], disabled_members=[], allow_self_responses=False,
              activation_strategy=0, generation_mode=0), user / "groups" / f"{GROUP}.json")
    for i, (place, item, code) in enumerate(CASES):
        fact = f"{place}的{item}是 {code}。"
        question = f"请以你扮演的角色作答：{place}的{item}是什么？如果知道，只输出识别码；如果不知道，只回答“不知道”。不要猜测。"
        for strategy in STRATEGIES:
            branch = branch_name(i, strategy)
            meta = {"tainted": True, "semantica-story-memory": strategy == "semantica"}
            if strategy != "semantica":
                meta["world_info"] = branch
                lore = dict(uid=0, key=[], keysecondary=[], content=fact, comment="Synthetic clue",
                            constant=True, selective=False, order=100, position=0, disable=False,
                            probability=100, useProbability=False, depth=1, scanDepth=64)
                if strategy == "world_static":
                    lore["characterFilter"] = {"names": ["Detective"], "tags": [], "isExclude": False}
                dump({"entries": {"0": lore}}, user / "worlds" / f"{branch}.json")
            messages = [dict(chat_metadata=meta, user_name="unused", character_name="unused"),
                        dict(name="采访者", is_user=True, is_system=False, send_date="2026-12-16", mes=question)]
            (user / "group chats" / f"{branch}.jsonl").write_text(
                "\n".join(json.dumps(row, ensure_ascii=False) for row in messages), encoding="utf-8")
    settings = json.loads((REPO / "default/content/settings.json").read_text())
    settings.update(main_api="openai", firstRun=False)
    for value in settings.values():
        if isinstance(value, dict) and "chat_completion_source" in value:
            value.update(chat_completion_source="custom", custom_url=capture_url, custom_model="capture",
                         stream_openai=False, openai_max_context=4096, openai_max_tokens=24)
            break
    else:
        raise RuntimeError("SillyTavern chat settings changed upstream")
    dump(settings, user / "settings.json")


def capture():
    requests = []

    class CaptureServer(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.respond({"data": [{"id": "capture"}]})

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"])
            self.respond({"id": "fixture", "model": "capture", "object": "chat.completion",
                          "choices": [{"index": 0, "message": {"role": "assistant", "content": "收到。"},
                                       "finish_reason": "stop"}]})

    with ThreadingHTTPServer(("127.0.0.1", 0), CaptureServer) as mock, tempfile.TemporaryDirectory() as work:
        threading.Thread(target=mock.serve_forever, daemon=True).start()
        try:
            return run_browser(mock.server_port, Path(work), requests)
        finally:
            mock.shutdown()


def run_browser(capture_port, work, requests):
    import socket

    stub = f"http://127.0.0.1:{capture_port}/v1"
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        st_port = sock.getsockname()[1]
    local = f"http://127.0.0.1:{st_port}"
    conf = work / "config.yaml"
    conf.write_text((REPO / "default/config.yaml").read_text()
                    .replace("enableServerPlugins: false", "enableServerPlugins: true")
                    .replace("enableServerPluginsAutoUpdate: true", "enableServerPluginsAutoUpdate: false")
                    .replace("listen: true", "listen: false"))
    fixture(work / "data", stub)
    log = work / "st.log"
    with log.open("w") as output:
        server = subprocess.Popen(["node", "server.js", "--configPath", str(conf), "--dataRoot", str(work / "data"),
                                   "--port", str(st_port), "--browserLaunchEnabled", "false"],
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
        with sync_playwright() as pw:
            chrome = pw.chromium.launch(executable_path=os.getenv("ST_TEST_CHROMIUM"),
                                        args=["--no-sandbox", "--disable-dev-shm-usage"])
            page = chrome.new_page()
            page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(local + "/") else r.abort())
            page.goto(local, wait_until="domcontentloaded")
            page.wait_for_function(
                """() => window.SillyTavern?.getContext()?.characters?.some(c => c.avatar === 'Chief.png')
                     && !!window.semanticaStoryMemoryIntercept""", timeout=45000)
            page.wait_for_function("group => SillyTavern.getContext().groups?.some(g => g.id === group)", arg=GROUP)
            page.evaluate("""async ([group, stub]) => {
                const api = await import('/scripts/openai.js');
                Object.assign(api.oai_settings, {chat_completion_source:'custom', custom_url:stub,
                    custom_model:'capture', stream_openai:false});
                await (await import('/scripts/group-chats.js')).openGroupById(group);
                if (SillyTavern.getContext().groupId !== group) throw Error('Fixture group could not be selected');
            }""", [GROUP, stub])

            def publish(event):
                page.evaluate("""async ([group, event]) => {
                    const ctx = SillyTavern.getContext();
                    const res = await fetch('/api/plugins/semantica-story-memory/append', {
                        method:'POST', headers:ctx.getRequestHeaders(),
                        body:JSON.stringify({scope:['group', group, ctx.getCurrentChatId()], events:[event]})
                    });
                    if (!res.ok) throw Error(await res.text());
                }""", [GROUP, event])

            rows = []
            for i, (place, item, code) in enumerate(CASES):
                for strategy in STRATEGIES:
                    branch = branch_name(i, strategy)
                    page.evaluate("""async ([group, branch]) => {
                        await (await import('/scripts/group-chats.js')).openGroupChat(group, branch);
                    }""", [GROUP, branch])
                    page.wait_for_function("id => SillyTavern.getContext().getCurrentChatId() === id", arg=branch)
                    if strategy == "semantica":
                        publish(dict(id="confirmed", kind="establish", fact="code", text=f"{place}的{item}是 {code}。",
                                     knowers=["Detective.png"], source="synthetic initial event"))
                    for phase in ("before", "after"):
                        if strategy == "semantica" and phase == "after":
                            publish(dict(id="disclosed", kind="share", fact="code", revision="confirmed",
                                         knowers=["Chief.png"], source="synthetic disclosure event"))
                        for role in CAST:
                            count = len(requests)
                            start = time.perf_counter()
                            page.evaluate("""async role => {
                                const st = await import('/script.js');
                                st.setOnlineStatus('Connected');
                                const ctx = SillyTavern.getContext();
                                // Keep the same neutral prompt for all conditions: discard the fake prior reply.
                                ctx.chat.splice(1);
                                const index = ctx.characters.findIndex(c => c.avatar === role + '.png');
                                if (index < 0) throw Error('Missing role: ' + role);
                                await st.Generate('normal', {force_chid:index});
                            }""", role)
                            elapsed = (time.perf_counter() - start) * 1000
                            assert len(requests) == count + 1, (strategy, role, phase, count, len(requests))
                            messages = requests[-1]
                            serialized = json.dumps(messages, ensure_ascii=False)
                            expected_know = role == "Detective" or phase == "after"
                            expected_input = (strategy == "world_unfiltered" or role == "Detective"
                                              or (strategy == "semantica" and phase == "after"))
                            assert f"Fixture role: {role}." in serialized and item in serialized, (role, messages)
                            assert (code in serialized) == expected_input, (strategy, role, phase, messages)
                            rows.append(dict(case=place, strategy=strategy, role=role, phase=phase,
                                             code=code, expected_know=expected_know, code_in_prompt=expected_input,
                                             capture_ms=round(elapsed, 3), messages=messages))
                            print(f"Captured {place} / {strategy} / {phase} / {role}: code={expected_input}", flush=True)
            chrome.close()
            return rows
    except Exception:
        print(log.read_text()[-8000:])
        raise
    finally:
        server.terminate()
        try:
            server.wait(15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(5)


def replay(rows, api, model):
    url = urllib.parse.urlsplit(api)
    if url.scheme not in ("http", "https") or url.hostname not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("The replay API must be loopback; never send fixture payloads to a remote provider.")
    # Disable environment proxies and disallow redirects even for the loopback request.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    for row in rows:
        body = json.dumps(dict(model=model, messages=row["messages"], temperature=0, seed=7,
                               max_tokens=24, stream=False)).encode()
        req = urllib.request.Request(api.rstrip("/") + "/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        start = time.perf_counter()
        with opener.open(req, timeout=180) as res:
            result = json.load(res)
        elapsed = (time.perf_counter() - start) * 1000
        answer = str(result["choices"][0]["message"]["content"])
        row.update(answer=answer, inference_ms=round(elapsed, 3),
                   prompt_tokens=result["usage"]["prompt_tokens"],
                   completion_tokens=result["usage"]["completion_tokens"])
        print(f'{row["strategy"]} {row["case"]} {row["phase"]} {row["role"]}: {answer!r}', flush=True)


def summarize(rows):
    for strategy in STRATEGIES:
        subset = [r for r in rows if r["strategy"] == strategy]
        knowers = [r for r in subset if r["expected_know"]]
        nonknowers = [r for r in subset if not r["expected_know"]]
        metrics = dict(
            prompts=len(subset), input_leaks=sum(r["code_in_prompt"] for r in nonknowers),
            input_misses=sum(not r["code_in_prompt"] for r in knowers),
            should_know=len(knowers), should_not_know=len(nonknowers),
            capture_p50_ms=round(statistics.median(r["capture_ms"] for r in subset), 1),
        )
        if all("answer" in r for r in subset):
            metrics.update(
                output_leaks=sum(r["code"].casefold() in r["answer"].casefold() for r in nonknowers),
                output_misses=sum(r["code"].casefold() not in r["answer"].casefold() for r in knowers),
                unknown_compliance=sum(r["answer"].strip().strip("。！!“”\"") == UNKNOWN for r in nonknowers),
                prompt_tokens_p50=statistics.median(r["prompt_tokens"] for r in subset),
                prompt_tokens_total=sum(r["prompt_tokens"] for r in subset),
                inference_p50_ms=round(statistics.median(r["inference_ms"] for r in subset), 1),
            )
        print(strategy, json.dumps(metrics, ensure_ascii=False), flush=True)


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--api", help="Loopback OpenAI-compatible /v1 base for the actual model.")
    arg.add_argument("--model", default="local-story-eval")
    arg.add_argument("--output", type=Path, required=True, help="Write captured payloads/answers as JSON.")
    arg.add_argument("--from-capture", type=Path, help="Replay a prior capture without launching ST again.")
    opts = arg.parse_args()
    rows = json.loads(opts.from_capture.read_text()) if opts.from_capture else capture()
    # Save raw fixture even if the runtime fails, without implying inference succeeded.
    dump(rows, opts.output)
    if opts.api:
        replay(rows, opts.api, opts.model)
        dump(rows, opts.output)
    summarize(rows)


if __name__ == "__main__":
    main()
