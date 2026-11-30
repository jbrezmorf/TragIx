"""Place pre-typeset song fragments without changing their PDF text or neighbors."""

import base64
import json
import re
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory


PAGE_HEIGHT_MM = 210
PDF_POINTS_PER_MM = 72 / 25.4
FRAGMENT = re.compile(rb"^/TragixSong(\d+)Line(\d+) BMC\s*?\n.*?^EMC % TragixSongEnd[^\r\n]*", re.M | re.S)


def read_geometry(build_dir):
    songs = json.loads((build_dir / "layout-songs.json").read_text(encoding="utf-8"))
    songs = [None, *songs]
    for song in songs[1:]:
        song["lines"] = []
    pages = []
    for line in (build_dir / "layout-pages.tsv").read_text(encoding="ascii").splitlines():
        kind, *fields = line.split("\t")
        if kind == "page":
            physical, printed = map(int, fields[:2])
            top, bottom, margin = map(float, fields[2:5])
            pages.append({"physical": physical, "printed": printed, "top": top,
                          "bottom": bottom, "margin": margin, "heading": fields[5] == "1",
                          "fragments": []})
        else:
            song, number = map(int, fields[:2])
            top, bottom = map(float, fields[2:])
            page = pages[-1]
            parts = page["fragments"]
            if not parts or parts[-1]["song"] != song:
                parts.append({"song": song, "top": top, "bottom": bottom})
            parts[-1]["bottom"] = bottom
            songs[song]["lines"].append({"number": number, "page": page["physical"],
                                         "top": top, "bottom": bottom})

    for song in songs[1:]:
        lines = song["lines"]
        if not lines:
            continue
        previous = lines[0]
        origin = previous["top"]
        for line in lines:
            if line["page"] != previous["page"]:
                # The original gutter discards its line spacing. Use 1 mm if these lines reunite.
                origin = line["top"] - previous["bottom"] + origin - 1 / PAGE_HEIGHT_MM
            line["logical"] = line["top"] - origin
            previous = line
    return songs, pages


def placement_path(variant, edition):
    return variant / "editions" / f"{edition}.placements.json"


def is_distance(value):
    return type(value) in (int, float) and -PAGE_HEIGHT_MM <= value <= PAGE_HEIGHT_MM


def assign_lines(song, placement, pages):
    lines = song["lines"]
    if is_distance(placement):
        return [(line["page"], line["top"] + placement / PAGE_HEIGHT_MM) for line in lines]
    if (not isinstance(placement, dict) or placement.keys() != {"offset_mm", "left_lines", "right_mm"}
            or not is_distance(placement["offset_mm"]) or not is_distance(placement["right_mm"])
            or type(placement["left_lines"]) is not int or not 1 <= placement["left_lines"] <= len(lines)):
        raise ValueError(f"Invalid placement for {song['title']}.")

    left = lines[0]["page"]
    right = left + 1
    if pages[left]["printed"] % 2 != 1 or right not in pages:
        raise ValueError(f"{song['title']} needs to start on the left to move across the gutter.")
    cut = placement["left_lines"]
    if cut < len(lines) and pages[right]["heading"]:
        raise ValueError("A song cannot continue past a supplement heading.")
    left_y = lines[0]["top"] + placement["offset_mm"] / PAGE_HEIGHT_MM
    assigned = [(left, left_y + line["logical"]) for line in lines[:cut]]
    if cut < len(lines):
        right_y = pages[right]["top"] + placement["right_mm"] / PAGE_HEIGHT_MM
        assigned.extend((right, right_y + (line["logical"] - lines[cut]["logical"])) for line in lines[cut:])
    return assigned


def plan_placements(positions, songs, pages):
    if not isinstance(positions, dict):
        raise ValueError("Expected offsets in millimeters keyed by song filename.")
    ids = {song["file"]: i for i, song in enumerate(songs[1:], 1)}
    settings = {}
    by_page = {p["physical"]: p for p in pages}
    for name, placement in positions.items():
        if name not in ids or not songs[ids[name]]["lines"]:
            raise ValueError(f"Invalid placement for {name}.")
        if placement != 0 or not is_distance(placement):
            settings[ids[name]] = placement

    tolerance = 0.00001
    boxes = defaultdict(dict)
    edits = defaultdict(dict)
    for song_id, placement in settings.items():
        song = songs[song_id]
        assigned = assign_lines(song, placement, by_page)
        for line, (target_page, y) in zip(song["lines"], assigned, strict=True):
            height = line["bottom"] - line["top"]
            bounds = boxes[target_page].setdefault(song_id, [y, y + height])
            bounds[0] = min(bounds[0], y)
            bounds[1] = max(bounds[1], y + height)
            source_page = line["page"]
            if source_page != target_page or abs(y - line["top"]) > 1e-9:
                dx = (by_page[target_page]["margin"] - by_page[source_page]["margin"]) * PDF_POINTS_PER_MM
                dy = (line["top"] - y) * PAGE_HEIGHT_MM * PDF_POINTS_PER_MM
                edits[source_page][song_id, line["number"]] = target_page, dx, dy

    last_song = 0
    for page in pages:
        physical = page["physical"]
        placed = boxes[physical]
        for fragment in page["fragments"]:
            if fragment["song"] not in settings:
                placed[fragment["song"]] = [fragment["top"], fragment["bottom"]]
        previous = None
        for song, (top, bottom) in sorted(placed.items()):
            moved = song in settings
            if song < last_song and (moved or last_song in settings):
                raise ValueError(f"A move would put songs out of order on printed page {page['printed']}.")
            if moved and (top < page["top"] - tolerance or bottom > page["bottom"] + tolerance):
                raise ValueError(f"{songs[song]['title']} would go outside printed page {page['printed']}.")
            if previous and (moved or previous[1]) and top < previous[0] - tolerance:
                raise ValueError(f"Songs would overlap on printed page {page['printed']}.")
            previous = bottom, moved
            last_song = song
    return edits


def run_qpdf(command, qpdf):
    result = subprocess.run([qpdf, *map(str, command)], capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "qpdf could not update the PDF.")
    return result.stdout


def place_pdf(source, target, songs, pages, positions):
    edits = plan_placements(positions, songs, pages)
    if not edits:
        shutil.copyfile(source, target)
        return
    qpdf = shutil.which("qpdf")
    if not qpdf:
        raise ValueError("Install qpdf to export fixed song placements on this machine.")

    document = json.loads(run_qpdf([
        "--json", "--json-stream-data=inline", "--json-key=pages", "--json-key=qpdf", source,
    ], qpdf))
    objects = document["qpdf"][1]
    updates, streams = {}, {}
    arrivals = defaultdict(lambda: defaultdict(list))
    for physical, expected in edits.items():
        found = set()

        def translate(match):
            key = int(match[1]), int(match[2])
            if key not in expected:
                return match[0]
            found.add(key)
            destination, dx, dy = expected[key]
            placed = f"q\n1 0 0 1 {dx:.8f} {dy:.8f} cm\n".encode("ascii") + match[0] + b"\nQ\n"
            if destination != physical:
                arrivals[destination][physical].append(placed)
                return b""
            return placed

        for ref in document["pages"][physical - 1]["contents"]:
            key = f"obj:{ref}"
            stream = objects[key]["stream"]
            data = base64.b64decode(stream["data"])
            moved = FRAGMENT.sub(translate, data)
            if moved != data:
                streams[key] = moved
        if found != expected.keys():
            raise ValueError(f"Could not find every song line on PDF page {physical}.")

    def resolve(value):
        return objects[f"obj:{value}"]["value"] if isinstance(value, str) else value

    def page_attribute(physical, name):
        page = resolve(document["pages"][physical - 1]["object"])
        while name not in page:
            page = resolve(page["/Parent"])
        return page[name]

    next_object = document["qpdf"][0]["maxobjectid"] + 1
    for physical, groups in arrivals.items():
        page = document["pages"][physical - 1]
        page_dict = {**resolve(page["object"])}
        resources = {**resolve(page_attribute(physical, "/Resources"))}
        xobjects = {**resolve(resources.get("/XObject", {}))}
        content_ref = f"obj:{page['contents'][-1]}"
        content = streams.get(content_ref, base64.b64decode(objects[content_ref]["stream"]["data"]))
        for from_page, commands in groups.items():
            name = f"/TragixFrom{from_page}"
            ref = f"{next_object} 0 R"
            next_object += 1
            # A Form retains exactly the source fonts and other resources, even when page names collide.
            box = resolve(page_attribute(from_page, "/MediaBox"))
            xobjects[name] = ref
            form = {"/Type": "/XObject", "/Subtype": "/Form", "/BBox": box,
                    "/Resources": page_attribute(from_page, "/Resources")}
            updates[f"obj:{ref}"] = make_stream(form, b"".join(commands))
            content += f"\nq\n{name} Do\nQ\n".encode("ascii")
        streams[content_ref] = content
        resources["/XObject"] = xobjects
        page_dict["/Resources"] = resources
        updates[f"obj:{page['object']}"] = {"value": page_dict}

    for key, data in streams.items():
        updates[key] = make_stream(objects[key]["stream"]["dict"], data)

    with TemporaryDirectory(dir=Path(target).parent) as folder:
        patch = Path(folder) / "placements.json"
        patch.write_text(json.dumps({"qpdf": [{"jsonversion": 2}, updates]}), encoding="ascii")
        run_qpdf([source, target, f"--update-from-json={patch}"], qpdf)


def make_stream(dictionary, data):
    return {"stream": {"dict": dictionary, "data": base64.b64encode(data).decode("ascii")}}
