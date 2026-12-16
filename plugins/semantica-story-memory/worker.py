"""Line-delimited worker protocol; only the Node plugin is its caller."""
import json
import os
import sys
from time import perf_counter

os.environ["STORY_MEMORY_NEBULA_PERSISTENT_PROCESS"] = "1"

protocol = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
# Keep incidental native-library prints off the worker protocol, too.
os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
from memory import dispatch


def serve():
    for raw in sys.stdin.buffer:
        start = perf_counter()
        try:
            # The Node side also checks the byte length before enqueuing.
            if len(raw) > 190_000:
                return
            call = json.loads(raw)
            try:
                result = dispatch(call["db"], call["operation"], call["body"])
            except ValueError as exc:
                result = {"error": str(exc)}
            envelope = {"id": call["id"], "result": result,
                        "dispatchMs": (perf_counter() - start) * 1000}
            encoded = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
            response_limit = 1_048_576 if call["operation"] == "drafts" else 36_000
            if len(encoded) > response_limit:
                # Restart instead of truncating a JSON response.
                return
            protocol.write(encoded + b"\n")
            protocol.flush()
        except Exception:
            # Do not return tracebacks or leak local paths/credentials to a browser.
            # The transaction context has already rolled back on failure.
            return


if __name__ == "__main__":
    serve()
