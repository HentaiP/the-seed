"""A scripted model service for the play cases of `cases.py`: an HTTP server on 127.0.0.1 (a port the system picks,
nothing reachable from elsewhere) that answers each `POST .../chat/completions` with the next reply scripted for the
response format the request names (`response_format.json_schema.name`: "turn_plan" for the planner, "turn" for the
writer). A reply is an object (sent as the JSON text of the completion's message), a string (sent as it is, for a reply
the engine must refuse or retry) or a number (an HTTP error status with no completion). It answers the same way
whichever entry point asks, main's or this tree's, so what each prints for the same replies can be compared.

    with ScriptedModel({"turn_plan": [...], "turn": [...]}) as model:
        ... --base-url model.base_url ...
    model.problems()        # a request it had no reply left for, a reply never asked for, a request it could not read
"""

from __future__ import annotations

import http.server
import json
import socketserver
import threading


class _Server(http.server.HTTPServer):
    def server_bind(self) -> None:
        """Bound to the address as it is: no lookup of its name (HTTPServer's own would ask the resolver)."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class ScriptedModel:
    def __init__(self, replies: dict[str, list]):
        self.left = {name: list(scripted) for name, scripted in replies.items()}
        self.asked: list[str] = []
        self.unexpected: list[str] = []
        model = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:       # the requests are not logged
                pass

            def do_POST(self) -> None:
                status, body = model.answer(self.path, self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = _Server(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def answer(self, path: str, raw: bytes) -> tuple[int, dict]:
        """(the status, the body) for one request: the next reply for its response format."""
        try:
            name = json.loads(raw)["response_format"]["json_schema"]["name"]
        except (ValueError, KeyError, TypeError):
            name = None
        if not path.endswith("/chat/completions") or not isinstance(name, str):
            self.unexpected.append(f"a request it could not read ({path})")
            return 404, {"error": {"message": "not a scripted request"}}
        self.asked.append(name)
        if not self.left.get(name):
            self.unexpected.append(f"a request for {name!r} after its replies ran out")
            return 500, {"error": {"message": "no reply left"}}
        reply = self.left[name].pop(0)
        if isinstance(reply, int):
            return reply, {"error": {"message": "scripted failure"}}
        content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return 200, {"choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]}

    def problems(self) -> list[str]:
        """What the model was asked otherwise than scripted: requests past its script, replies left unasked."""
        unused = [f"{len(left)} reply(s) for {name!r} never asked for" for name, left in self.left.items() if left]
        return self.unexpected + unused

    def __enter__(self) -> "ScriptedModel":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
