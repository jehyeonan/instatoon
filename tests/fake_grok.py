"""테스트용 가짜 Grok API 서버. 요청을 기록하고 정해진 응답을 돌려준다."""
import base64
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image


def png_b64(size, color=(250, 250, 250)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class FakeGrok(object):
    """with FakeGrok() as g: ... g.base_url 로 Client 를 만든다.

    image_sizes: 이미지 요청마다 차례로 돌려줄 크기(마지막 값을 계속 쓴다).
    fail_first: 처음 몇 번의 요청에 돌려줄 HTTP 상태 코드 목록(예: [429]).
    answers: /responses 요청마다 차례로 돌려줄 답 텍스트.
    """

    def __init__(self, image_sizes=((1086, 1448),), fail_first=(), answers=('{"issues": []}',)):
        self.image_sizes = list(image_sizes)
        self.fail_first = list(fail_first)
        self.answers = list(answers)
        self.requests = []
        self.lock = threading.Lock()

    def __enter__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
                status, payload = fake.respond(self.path, body, dict(self.headers))
                data = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = "http://127.0.0.1:%d/v1" % self.server.server_address[1]
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def respond(self, path, body, headers):
        with self.lock:
            self.requests.append({"path": path, "body": body, "headers": headers})
            if self.fail_first:
                return self.fail_first.pop(0), {"error": {"message": "temporary failure"}}
            if path.endswith("/images/generations") or path.endswith("/images/edits"):
                size = self.image_sizes.pop(0) if len(self.image_sizes) > 1 else self.image_sizes[0]
                return 200, {"model": body.get("model"), "data": [{"b64_json": png_b64(size), "generation_id": "gen-%d" % len(self.requests)}]}
            if path.endswith("/responses"):
                text = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
                return 200, {"model": body.get("model"), "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}]}
            if path.endswith("/models") or path.endswith("-models"):
                return 200, {"data": [{"id": "grok-imagine-image-2.0"}, {"id": "grok-4.7"}]}
            return 404, {"error": {"message": "unknown path %s" % path}}
