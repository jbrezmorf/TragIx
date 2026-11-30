"""Open the songbook layout editor with python -m scripts.edit_layout."""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from build_songbook import _find_docker, load_editions
from scripts.editable_pdf import read_workspace, recover_placements, same_printed_pdf, write_workspace
from scripts.song_placements import place_pdf, placement_path, read_geometry


ROOT = Path(__file__).resolve().parents[1]
ASSETS = Path(__file__).with_name("layout_editor")
BOOK_NAMES = {"zboznej": "Zbožnej", "nezboznej": "Nezbožnej"}


class LayoutEditor:
    def __init__(self, variant, edition, version, build_dir, *, source=None, workspace=None, with_cover=False):
        self.variant = variant
        self.edition = edition
        self.version = version
        self.build_dir = build_dir
        self.path = placement_path(ROOT / variant, edition) if variant == "zboznej" and source is None else None
        stem = f"{variant}_{edition}.{version}"
        self.export_name = f"{stem}-modified.pdf"
        if source is not None and source.name.casefold() == self.export_name:
            self.export_name = f"{stem}-edited-copy.pdf"
        self.copy_name = self.export_name if self.path is None else None
        self.saved = self.saved_file()
        self.revision = 0
        poppler = shutil.which("pdftoppm")
        self.rasterizer = [poppler] if poppler else None
        self.baseline = self.build_dir / f"{variant}_{edition}.{version}.pdf"
        positions = json.loads(self.saved) if self.saved is not None else {}
        if workspace is None:
            self.build_preview(with_cover)
            songs, pages = read_geometry(self.build_dir)
            if source is not None:
                positions = recover_placements(source, songs, pages)
                candidate = self.build_dir / "import-check.pdf"
                place_pdf(self.baseline, candidate, songs, pages, positions)
                if not same_printed_pdf(source, candidate):
                    raise ValueError("The selected PDF does not match the layout built from this checkout.")
                candidate.unlink()
        else:
            data, base = workspace
            songs, pages, positions = data["songs"], data["pages"], data["positions"]
            self.baseline.write_bytes(base)

        self.pdf = self.baseline.read_bytes()
        self.state = {"edition": f"{edition}.{version}", "revision": self.revision,
                      "book": BOOK_NAMES[variant], "variant": variant, "copy_name": self.copy_name,
                      "export_name": self.export_name, "positions": positions, "songs": songs, "pages": pages}
        self.placed_pdf = source.read_bytes() if source else self.export_pdf(positions) if positions else self.pdf
        self.images = {}

    def saved_file(self):
        return self.path.read_bytes() if self.path is not None and self.path.is_file() else None

    def build_preview(self, with_cover):
        command = [sys.executable, "-X", "utf8", "build_songbook.py", "--variant", self.variant,
                   "--edition", self.edition, "--version", self.version, "--layout-preview",
                   "--layout-directory", self.build_dir.name]
        if with_cover:
            command.append("--with-cover")
        result = subprocess.run(command, cwd=ROOT,
                                capture_output=True, encoding="utf-8", errors="replace")
        if result.returncode:
            lines = result.stdout.splitlines() + result.stderr.splitlines()
            raise ValueError("\n".join(lines[-8:]))

    def export_pdf(self, positions, *, editable=False):
        with tempfile.TemporaryDirectory(dir=self.build_dir) as folder:
            target = Path(folder) / "placed.pdf"
            place_pdf(self.baseline, target, self.state["songs"], self.state["pages"], positions)
            if editable:
                result = target.with_name("editable.pdf")
                write_workspace(target, result, self.baseline, {
                    "variant": self.variant, "edition": self.edition, "version": self.version,
                    "songs": self.state["songs"], "pages": self.state["pages"], "positions": positions,
                })
                return result.read_bytes()
            return target.read_bytes()

    def image(self, physical):
        if physical not in self.images:
            if self.rasterizer is None:
                self.rasterizer = [_find_docker(), "run", "--rm", "--pull=never", "-i", "--entrypoint",
                                   "pdftoppm", "tragix-songbook"]
            page = str(physical)
            command = self.rasterizer + ["-png", "-singlefile", "-f", page, "-l", page,
                                         "-scale-to", "1100", "-"]
            result = subprocess.run(command, cwd=ROOT, input=self.pdf, capture_output=True)
            if result.returncode or not result.stdout.startswith(b"\x89PNG"):
                raise ValueError(result.stderr.decode(errors="replace") or "Could not render the PDF page.")
            self.images[physical] = result.stdout
        return self.images[physical]

    def save(self, positions):
        if self.saved != self.saved_file():
            raise ValueError("The layout file changed on disk. Restart the editor to load those edits.")
        pdf = self.export_pdf(positions)
        content = (json.dumps(positions, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as temporary:
            temporary.write(content)
        pending = Path(temporary.name)
        try:
            pending.replace(self.path)
        finally:
            pending.unlink(missing_ok=True)
        self.saved = content
        self.placed_pdf = pdf
        self.revision += 1
        self.state.update(positions=positions, revision=self.revision)


class EditorRequest(BaseHTTPRequestHandler):
    def respond(self, content, mime, status=200, *, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(content)

    def respond_json(self, data, status=200):
        self.respond(json.dumps(data).encode("utf-8"), "application/json", status)

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        editor = self.server.editor
        assets = {"/": ("index.html", "text/html"), "/editor.js": ("editor.js", "text/javascript"),
                  "/placement.js": ("placement.js", "text/javascript"), "/editor.css": ("editor.css", "text/css")}
        if path in assets:
            file, mime = assets[path]
            self.respond((ASSETS / file).read_bytes(), f"{mime}; charset=utf-8")
        elif path == "/state":
            self.respond_json(editor.state)
        elif path == "/preview.pdf":
            self.respond(editor.placed_pdf, "application/pdf")
        elif path.startswith("/page/"):
            try:
                page = int(path.removeprefix("/page/"))
                if not any(info["physical"] == page for info in editor.state["pages"]):
                    raise ValueError("Songbook page not found.")
                self.respond(editor.image(page), "image/png")
            except (ValueError, OSError, SystemExit) as error:
                self.respond_json({"error": str(error)}, 400)
        else:
            self.send_error(404)

    def do_POST(self):
        if self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        editor = self.server.editor
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 100_000:
                raise ValueError("Invalid request length.")
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict) or request.get("revision") != editor.revision:
                self.respond_json({"error": "The preview changed. Reload the editor before continuing."}, 409)
                return
            if self.path == "/export.pdf":
                pdf = editor.export_pdf(request.get("positions"), editable=True)
                self.respond(pdf, "application/pdf", filename=editor.export_name)
                return
            if self.path == "/save" and editor.path is not None:
                editor.save(request.get("positions"))
            else:
                self.send_error(404)
                return
        except (OSError, ValueError) as error:
            self.respond_json({"error": str(error)}, 400)
            return
        self.respond_json(editor.state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=BOOK_NAMES,
                        help="Open the active edition of this variant (default: zboznej).")
    parser.add_argument("--pdf", type=Path, help="Open an editable copy or a PDF matching this checkout.")
    parser.add_argument("--with-cover", action="store_true", help="Build or match an older PDF with its cover.")
    parser.add_argument("--port", type=int, default=0, help="Local port (default: an available port).")
    parser.add_argument("--no-browser", action="store_true", help="Print the URL without opening it.")
    args = parser.parse_args()
    source = None
    workspace = None
    identifiers = None
    if args.pdf is not None:
        try:
            source = args.pdf.resolve(strict=True)
            workspace = read_workspace(source)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        if workspace:
            identifiers = tuple(workspace[0].get(key) for key in ("variant", "edition", "version"))
        else:
            match = re.match(r"(nezboznej|zboznej)_(\d+)\.(\d+)(?:[- (].*)?\.pdf$", source.name, re.I)
            if match:
                identifiers = tuple(part.lower() for part in match.groups())
            elif not args.variant:
                parser.error("Specify --variant for an older PDF with a renamed filename.")

    if identifiers:
        variant, edition, version = identifiers
        if (not isinstance(variant, str) or variant not in BOOK_NAMES
                or not all(isinstance(part, str) and part.isascii() and part.isdigit() for part in (edition, version))):
            parser.error("Invalid edition in the editable PDF.")
        if args.variant and args.variant != variant:
            parser.error("--variant does not match the selected PDF.")
    else:
        variant = args.variant or "zboznej"
        active = next(((edition, version) for name, edition, version in load_editions() if name == variant), None)
        if active is None:
            parser.error(f"No active edition for {variant}.")
        edition, version = active

    name = BOOK_NAMES[variant]
    print(f"Opening {name} {edition}.{version}…" if workspace else
          f"Building {name} {edition}.{version} for layout preview…", flush=True)
    with tempfile.TemporaryDirectory(dir=ROOT / variant, prefix="layout-build-") as folder:
        try:
            editor = LayoutEditor(variant, edition, version, Path(folder), source=source,
                                  workspace=workspace, with_cover=args.with_cover)
        except (ValueError, OSError, KeyError) as error:
            parser.exit(1, f"{error}\n")
        with HTTPServer(("127.0.0.1", args.port), EditorRequest) as server:
            server.editor = editor
            url = f"http://127.0.0.1:{server.server_port}"
            print(f"{name} layout editor is ready at {url}", flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
