"""The first event must reach the guest before the upstream releases the second."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/threads"))
from response_relay import relay

release = threading.Event()
completed = threading.Event()
records = []
tail = b"x" * (2 * 1024 * 1024)


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        self.send_response(200)
        if self.path == "/partial":
            self.send_header("Content-Length", "12")
            self.end_headers()
            self.wfile.write(b"short")
            return
        self.end_headers()
        self.wfile.write(b"first\n")
        self.wfile.flush()
        assert release.wait(5)
        self.wfile.write(tail)


class Proxy(BaseHTTPRequestHandler):
    def do_POST(self):
        relay(self, http.client.HTTPConnection(*up.server_address, timeout=5),
              self.path, b"", {}, lambda **row: records.append(row))
        completed.set()


with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as up, ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as proxy:
    for server in (up, proxy):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    guest = http.client.HTTPConnection(*proxy.server_address, timeout=5)
    try:
        guest.request("POST", "/")
        response = guest.getresponse()
        assert response.readline() == b"first\n"
        release.set()
        assert response.read() == tail
        assert completed.wait(5) and records[0]["bytes_sent"] == len(tail) + 6
        guest.request("POST", "/partial")
        try:
            guest.getresponse().read()
        except http.client.IncompleteRead as exc:
            assert exc.partial == b"short"
        else:
            raise AssertionError("premature EOF looked like a complete response")
    finally:
        release.set()
        guest.close()
        proxy.shutdown()
        up.shutdown()
