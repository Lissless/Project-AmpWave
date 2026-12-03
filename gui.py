#!/usr/bin/env python3
"""Local web page for Project Ampwave (Option A GUI). Standard library only.

    python3 -I gui.py [--port 8765]        then open http://127.0.0.1:8765/

Serves one page and a small JSON API on the loopback address only (127.0.0.1). It does not listen on the network,
needs no packages and sends nothing off this machine. All decisions come from validate_manifest.py through
gui_api.py; this file only moves JSON between the browser and those functions.
"""
import json
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "scripts"))
import gui_api  # noqa: E402

STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
MAX_BODY = 1_000_000
MAX_MESH_BODY = 40_000_000          # a mesh file is sent as text; this is above the mesh limit (mesh_tube.MAX_FILE_BYTES)
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def make_handler(port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "Ampwave"

        def log_message(self, fmt, *args):   # quiet; errors still go to stderr via send_error
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            # blocks DNS-rebinding: the Host header must be the loopback name and port we serve
            if self.headers.get("Host", "") not in allowed_hosts:
                self._send(403, {"error": "bad Host header"})
                return False
            return True

        def do_GET(self):
            if not self._host_ok():
                return
            u = urlparse(self.path)
            if u.path in STATIC:
                name, ctype = STATIC[u.path]
                return self._send(200, (HERE / "gui" / name).read_bytes(), ctype)
            if u.path == "/api/options":
                return self._send(200, gui_api.list_options())
            if u.path == "/api/job":
                return self._send(200, gui_api.job_status(parse_qs(u.query).get("id", [""])[0]))
            if u.path == "/api/plot":
                q = parse_qs(u.query)
                svg, err = gui_api.plot_svg(q.get("job", [""])[0], q.get("run", [""])[0])
                if err:
                    return self._send(404, {"error": err})
                return self._send(200, svg.encode(), "image/svg+xml; charset=utf-8")
            if u.path == "/api/sweep_plot":
                q = parse_qs(u.query)
                svg, err = gui_api.sweep_plot_svg(q.get("job", [""])[0], q.get("i", [""])[0])
                if err:
                    return self._send(404, {"error": err})
                return self._send(200, svg.encode(), "image/svg+xml; charset=utf-8")
            if u.path == "/api/materials":
                return self._send(200, gui_api.materials_info())
            if u.path == "/api/meshes":
                return self._send(200, gui_api.meshes_info())
            if u.path == "/api/summary":
                return self._send(200, gui_api.read_summary())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok():
                return
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in allowed_hosts}:
                return self._send(403, {"error": "bad Origin"})
            if not self.headers.get("Content-Type", "").startswith("application/json"):
                return self._send(415, {"error": "JSON only"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not 0 <= n <= (MAX_MESH_BODY if urlparse(self.path).path == "/api/mesh_add" else MAX_BODY):
                return self._send(413, {"error": "body too large"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError as e:
                return self._send(400, {"error": f"bad JSON: {e}"})
            if not isinstance(body, dict):
                return self._send(400, {"error": "body must be a JSON object"})
            path = urlparse(self.path).path
            try:
                if path == "/api/preview":
                    return self._send(200, gui_api.preview(body.get("form", {})))
                if path == "/api/validate":
                    return self._send(200, gui_api.validate(body.get("manifest")))
                if path == "/api/reflect":
                    return self._send(200, gui_api.form_from_manifest(body.get("manifest")))
                if path == "/api/run":
                    return self._send(200, gui_api.start_run(body.get("manifest"),
                                                             bool(body.get("confirm_overwrite"))))
                if path == "/api/material_add":
                    return self._send(200, gui_api.material_add(body))
                if path == "/api/material_add_plate":
                    return self._send(200, gui_api.material_add_plate(body))
                if path == "/api/material_delete":
                    return self._send(200, gui_api.material_delete(body))
                if path == "/api/mesh_add":
                    return self._send(200, gui_api.mesh_add(body))
                if path == "/api/mesh_delete":
                    return self._send(200, gui_api.mesh_delete(body))
                if path == "/api/cancel":
                    return self._send(200, gui_api.cancel(str(body.get("id", ""))))
            except Exception as e:   # report, do not crash the server
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
            self._send(404, {"error": "not found"})

    return Handler


def main(argv):
    port = 8765
    if "--port" in argv:
        port = int(argv[argv.index("--port") + 1])
    def _stop(signum, frame):       # a plain "kill" should shut down as cleanly as Ctrl+C
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, _stop)
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(port))
    print(f"Project Ampwave GUI: http://127.0.0.1:{port}/   (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        gui_api.shutdown()          # do not leave a solver running unattended
        print("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
