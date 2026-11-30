"""Read and write editable TragIx PDFs and recover placements from older copies."""

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.song_placements import PAGE_HEIGHT_MM, PDF_POINTS_PER_MM, run_qpdf


LAYOUT_KEY = "tragix-layout.json"
BASE_KEY = "tragix-base.pdf"
MARKER = re.compile(rb"(?:^q\s+1 0 0 1 [-.\d]+ ([-.\d]+) cm\s+)?^/TragixSong(\d+)Line(\d+) BMC", re.M)


def qpdf_executable():
    qpdf = shutil.which("qpdf")
    if not qpdf:
        raise ValueError("Install qpdf to open or export an editable PDF.")
    return qpdf


def read_workspace(pdf):
    qpdf = qpdf_executable()
    attachments = run_qpdf([pdf, "--list-attachments"], qpdf).decode("utf-8", errors="replace")
    if not any(line.startswith(f"{LAYOUT_KEY} ->") for line in attachments.splitlines()):
        return None
    data = json.loads(run_qpdf([pdf, f"--show-attachment={LAYOUT_KEY}"], qpdf))
    if not isinstance(data, dict) or data.get("format") != 1:
        raise ValueError("Unsupported TragIx layout attachment.")
    base = run_qpdf([pdf, f"--show-attachment={BASE_KEY}"], qpdf)
    if hashlib.sha256(base).hexdigest() != data.get("base_sha256"):
        raise ValueError("The typeset PDF attachment does not match the layout.")
    return data, base


def write_workspace(pdf, target, base, data):
    qpdf = qpdf_executable()
    data = {**data, "format": 1, "base_sha256": hashlib.sha256(base.read_bytes()).hexdigest()}
    with TemporaryDirectory(dir=target.parent) as folder:
        manifest = Path(folder) / LAYOUT_KEY
        manifest.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        run_qpdf([pdf, target, "--add-attachment", manifest, "--", "--add-attachment",
                  base, f"--key={BASE_KEY}", f"--filename={BASE_KEY}", "--"], qpdf)


def recover_placements(source, songs, pages):
    pdf = json.loads(run_qpdf(["--json", "--json-key=pages", "--json-key=qpdf",
                               "--json-stream-data=inline", source], qpdf_executable()))
    objects = pdf["qpdf"][1]

    def value(ref):
        return objects[f"obj:{ref}"]["value"] if isinstance(ref, str) else ref

    def stream(ref):
        return base64.b64decode(objects[f"obj:{ref}"]["stream"]["data"])

    found = {}
    for physical, page in enumerate(pdf["pages"], 1):
        contents = [stream(ref) for ref in page["contents"]]
        for content in contents[:]:
            for name in re.findall(rb"(/TragixFrom\d+) Do", content):
                resources = value(value(page["object"])["/Resources"])
                contents.append(stream(value(resources["/XObject"])[name.decode("ascii")]))
        for content in contents:
            for dy, song, line in MARKER.findall(content):
                key = int(song), int(line)
                if key in found:
                    raise ValueError("This PDF contains duplicate tagged song lines.")
                found[key] = physical, -float(dy or 0) / PDF_POINTS_PER_MM

    if not found:
        return {}
    expected = {(i, line["number"]) for i, song in enumerate(songs[1:], 1) for line in song["lines"]}
    if expected != found.keys():
        raise ValueError("This PDF’s song lines do not match the current build.")

    page_tops = {page["physical"]: page["top"] for page in pages}
    positions = {}
    for i, song in enumerate(songs[1:], 1):
        lines = song["lines"]
        if not lines:
            continue
        locations = [found[i, line["number"]] for line in lines]
        start, offset = locations[0]
        if all(page == line["page"] and abs(dy - offset) < 0.000001
               for (page, dy), line in zip(locations, lines)):
            if offset:
                positions[song["file"]] = round(offset, 7)
            continue
        cut = sum(page == start for page, _ in locations)
        right_mm = 0
        if cut < len(lines):
            right_mm = (lines[cut]["top"] - page_tops[start + 1]) * PAGE_HEIGHT_MM + locations[cut][1]
        positions[song["file"]] = {"offset_mm": round(offset, 7), "left_lines": cut,
                                   "right_mm": round(right_mm, 7)}
    return positions


def same_printed_pdf(source, candidate):
    poppler = shutil.which("pdftoppm")
    pdfinfo = shutil.which("pdfinfo")
    if not poppler or not pdfinfo:
        raise ValueError("Install Poppler to verify PDFs exported before editable attachments were added.")

    def rendered_hash(pdf):
        digest = hashlib.sha256()
        with subprocess.Popen([poppler, "-gray", "-r", "96", str(pdf)], stdout=subprocess.PIPE) as process:
            for data in iter(lambda: process.stdout.read(1024 * 1024), b""):
                digest.update(data)
            if process.wait():
                raise ValueError(f"Could not render {pdf.name} for comparison.")
        return digest.digest()

    return (subprocess.check_output([pdfinfo, "-dests", str(source)]) ==
            subprocess.check_output([pdfinfo, "-dests", str(candidate)])
            and rendered_hash(source) == rendered_hash(candidate))
