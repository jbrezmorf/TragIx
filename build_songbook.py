"""
Build a songbook PDF from individual song source files.

Usage (auto-detects Docker if luatex is not available locally):

    python build_songbook.py --variant nezboznej --edition 2025
    python build_songbook.py --variant nezboznej --edition 2025 --with-cover
    python build_songbook.py --variant nezboznej --edition 2025 --duplex
    python build_songbook.py --variant nezboznej --edition 2025 --clean
    python build_songbook.py --variant nezboznej --edition 2025 --songs-only
    python build_songbook.py --all                 # build everything from current_editions.txt
"""

import argparse
import json
import locale
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from functools import cmp_to_key
from pathlib import Path

from scripts.song_placements import place_pdf, placement_path, read_geometry


# ---------------------------------------------------------------------------
# Locale
# ---------------------------------------------------------------------------

def set_czech_locale():
    system = platform.system()
    try:
        if system == "Windows":
            locale.setlocale(locale.LC_COLLATE, "cs-CZ")
        elif system in ("Linux", "Darwin"):
            locale.setlocale(locale.LC_COLLATE, "cs_CZ.UTF-8")
        else:
            raise RuntimeError(f"Unsupported platform: {system}")
    except locale.Error:
        print("Warning: Czech locale not available. Sorting may not be correct.")
        locale.setlocale(locale.LC_COLLATE, "")


def czech_compare(a, b):
    return locale.strcoll(a, b)


# ---------------------------------------------------------------------------
# Song collection
# ---------------------------------------------------------------------------

def _parse_header_field(content, field):
    """Extract a header field value from song content (e.g. 'N:', 'E:')."""
    for line in content.splitlines():
        if line.startswith(field):
            return line[len(field):].strip()
    return None


def _load_song_dir(directory):
    """Read all .txt files from a directory, return {title: content} dict."""
    pool = {}
    if not directory.exists():
        return pool
    for txt in sorted(directory.glob("*.txt")):
        content = txt.read_text(encoding="utf-8").strip()
        title = _parse_header_field(content, "N:")
        if title is None:
            continue
        pool[title] = content + "\n"
    return pool


def collect_songs(variant_dir, edition):
    """Collect songs by filename when their E: header includes the edition.

    Override files from overrides/ take precedence over songs/ when both
    exist for the same title.
    """
    songs_dir = variant_dir / "songs"
    if not songs_dir.exists():
        raise SystemExit(f"Songs directory not found: {songs_dir}")

    override_pool = _load_song_dir(variant_dir / "overrides")
    songs = {}
    matched_overrides = set()

    for txt in sorted(songs_dir.glob("*.txt")):
        content = txt.read_text(encoding="utf-8").strip()
        title = _parse_header_field(content, "N:")
        if title is None:
            continue

        editions_raw = _parse_header_field(content, "E:")
        if not editions_raw:
            continue
        editions = {e.strip() for e in editions_raw.split(",")}
        if edition not in editions:
            continue

        if title in override_pool:
            songs[txt.name] = (title, override_pool[title])
            matched_overrides.add(title)
        else:
            songs[txt.name] = (title, content + "\n")

    unmatched = [t for t in override_pool if t not in matched_overrides]
    if unmatched:
        print(f"  Note: {len(unmatched)} override(s) not in edition (ignored): {unmatched}")

    print(f"  {len(songs)} songs collected ({len(matched_overrides)} using overrides)")
    return songs


def supplement_plan(variant_dir, edition, version, songs):
    """Return the original print order and the supplements active in this build."""
    editions_dir = variant_dir / "editions"
    manifest = editions_dir / f"{edition}.toml"
    if not manifest.is_file():
        return list(songs), {}, {}

    def reject(message):
        raise SystemExit(f"{manifest}: {message}")

    with manifest.open("rb") as stream:
        settings = tomllib.load(stream)
    base = {}
    for line in (editions_dir / f"{edition}.pages").read_text(encoding="utf-8").splitlines():
        page, filename = line.split("\t", 1)
        if filename in base or filename not in songs:
            reject(f"Original song listed twice or missing from edition: {filename}")
        base[filename] = int(page)

    ordered = list(base)
    locked_pages = dict(enumerate(base.values(), 1))
    assigned = set(ordered)
    starts = {}
    last_version = settings["base_version"]
    for batch in settings.get("supplements", []):
        batch_version, names = batch["version"], batch["songs"]
        if type(batch_version) is not int or batch_version <= last_version or not names:
            reject("Each supplement needs songs and a version greater than the preceding version.")
        heading = batch.get("heading", "Dodatek")
        if not isinstance(heading, str) or not heading.strip():
            reject(f"Version {batch_version} needs a nonempty text heading.")
        pages = batch.get("pages")
        if pages is not None and len(pages) != len(names):
            reject(f"Version {batch_version} needs one page number per song.")
        last_version = batch_version
        for name in names:
            if name in assigned or name not in songs:
                reject(f"Supplement song listed twice or missing from edition: {name}")
            assigned.add(name)
        if batch_version <= int(version):
            starts[len(ordered)] = " ".join(heading.split())
            sorted_names = sorted(names, key=lambda name: locale.strxfrm(songs[name][0]))
            if pages is not None:
                pages_by_name = dict(zip(names, pages))
                locked_pages.update(enumerate(
                    (pages_by_name[name] for name in sorted_names), len(ordered) + 1,
                ))
            ordered.extend(sorted_names)

    unassigned = songs.keys() - assigned
    if unassigned:
        reject(f"Songs without a supplement: {', '.join(sorted(unassigned))}")

    return ordered, starts, locked_pages


# ---------------------------------------------------------------------------
# Build preparation
# ---------------------------------------------------------------------------

MASS_PART_NAMES = {
    "MV": "Vstup",
    "MU": "Úkon kajícnosti",
    "ME": "Zpěv před evangeliem",
    "MD": "Zpěv k přinášení darů",
    "MP": "Zpěv k přijímání",
    "MR": "Zpěv po přijímání",
    "MZ": "Závěr",
    "MO": "Mešní ordinarium",
}

VIBE_DISPLAY = {
    "PU": "PŮ",
    "ZJ": "ŽJ",
    "VA": "VÁ",
}


def _format_categories(raw):
    """Expand K: abbreviation codes into a display string.

    Mass-part codes (M-prefix) are expanded to full Czech names and
    placed first; other codes are kept as abbreviations (with proper
    diacritics via VIBE_DISPLAY).  The two groups are separated by a
    middle dot.
    """
    codes = raw.split()
    if not codes:
        return ""
    mass = [MASS_PART_NAMES[c] for c in codes if c in MASS_PART_NAMES]
    vibes = [VIBE_DISPLAY.get(c, c) for c in codes if c not in MASS_PART_NAMES]
    parts = []
    if mass:
        parts.append(", ".join(mass))
    if vibes:
        parts.append(", ".join(vibes))
    return " \u00b7 ".join(parts)


def _expand_k_field(content):
    """Replace the raw K: line in song content with the formatted version."""
    lines = content.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("K:"):
            raw = line[2:].strip()
            formatted = _format_categories(raw)
            lines[i] = f"K: {formatted}" if formatted else "K:"
            break
    return "\n".join(lines)


def prepare_build(songs, ordered, build_dir, version_string, starts, locked_pages,
                  *, with_cover=False, tag_songs=False):
    """Sort songs, write .sng files, songbook.tex, songlist.tex,
    version.tex, and a convenience songlist_titles.txt into the build dir."""
    if not locked_pages:
        ordered = sorted(ordered, key=cmp_to_key(lambda a, b: czech_compare(songs[a][0], songs[b][0])))

    songs_dir = build_dir / "songs"
    songs_dir.mkdir(parents=True, exist_ok=True)
    if tag_songs:
        (build_dir / "layout-songs.json").write_text(json.dumps([
            {"file": name, "title": songs[name][0]} for name in ordered
        ], ensure_ascii=False), encoding="utf-8")

    src_path = build_dir / "songbook.src.txt"
    songlist_titles = build_dir / "songlist_titles.txt"
    separator = "=" * 18
    entries = []

    with (
        open(src_path, "w", encoding="utf-8") as src_file,
        open(songlist_titles, "w", encoding="utf-8") as titles_file,
    ):
        for idx, name in enumerate(ordered, 1):
            title, content = songs[name]
            safe_title = re.sub(r"[^\w\-]", "_", title, flags=re.UNICODE)
            safe_title = re.sub(r"_+", "_", safe_title).strip("_")
            filename = f"{idx:03d}_{safe_title}.sng"
            (songs_dir / filename).write_text(_expand_k_field(content), encoding="utf-8")
            entries.append((songs_dir / filename).relative_to(build_dir).as_posix())
            src_file.write(content + "\n" + separator + "\n\n")
            titles_file.write(title + "\n")

    songbook_tex = build_dir / "songbook.tex"
    preamble = "\\def\\SupplementLayout{}\n" if starts else ""
    if tag_songs:
        preamble += "\\def\\SongbookSpreadLayout{}\n"
    if with_cover:
        preamble += "\\def\\SongbookWithCover{}\n"
    songbook_tex.write_text(
        preamble +
        "\\input ../head.tex\n"
        "\\input songlist.tex\n"
        "\\input ../tail.tex\n",
        encoding="utf-8",
    )

    songlist_tex = build_dir / "songlist.tex"
    tex_chars = {ord(char): rf"\char{ord(char)}\relax{{}}" for char in r"\{}#$%&_^~"}
    with open(songlist_tex, "w", encoding="utf-8") as out:
        for index, rel in enumerate(entries):
            if index in starts:
                heading = starts[index].translate(tex_chars)
                out.write(f"\\startsupplement{{{heading}}}\n")
            out.write(f"\\inputsong{{{rel}}}\n")

    version_tex = build_dir / "version.tex"
    version_tex.write_text(
        f"\\def\\SongbookVersion{{{version_string}}}\n",
        encoding="utf-8",
    )

    print(f"  Build files written to {build_dir}/")


# ---------------------------------------------------------------------------
# Compilation
# ---------------------------------------------------------------------------

def compile_pdf(build_dir, locked_pages, sort_index):
    """Lay out the songs, then render the index with links to the shipout pages."""
    cmd = ["luatex", "-fmt", "pdfcsplain", "--interaction=nonstopmode", "songbook.tex"]
    toc_path = build_dir / "songbook.toc"
    for i in (1, 2):
        label = f"pass {i}/2"
        print(f"  Compiling ({label})...")
        result = subprocess.run(cmd, cwd=build_dir, capture_output=True, text=True)
        if result.returncode != 0:
            errors = [l for l in result.stdout.splitlines() if l.startswith("!")]
            if errors:
                print(f"  TeX errors:")
                for e in errors:
                    print(f"    {e}")
            raise SystemExit(f"luatex failed on {label} (exit {result.returncode})")
        if locked_pages or sort_index:
            toc = toc_path.read_text(encoding="utf-8").splitlines()
        if locked_pages:
            for number, expected in locked_pages.items():
                if number > len(toc):
                    raise SystemExit(f"Missing published song {number} in the contents.")
                actual = toc[number - 1].rsplit("{", 1)[-1].rstrip("}")
                if actual != str(expected):
                    raise SystemExit(f"Published song moved from page {expected}: {toc[number - 1]}")
        if sort_index and i == 1:
            titles = (build_dir / "songlist_titles.txt").read_text(encoding="utf-8").splitlines()
            if len(titles) != len(toc):
                raise SystemExit("The contents do not have exactly one entry per song.")
            order = sorted(range(len(titles)), key=lambda index: locale.strxfrm(titles[index]))
            toc_path.write_text(
                "".join(f"\\setindexlink{{{index + 1}}}{toc[index]}\n" for index in order),
                encoding="utf-8",
            )

    pdf = build_dir / "songbook.pdf"
    size_kb = pdf.stat().st_size // 1024
    print(f"  Output: {pdf} ({size_kb} KB)")


def create_duplex(build_dir, variant, version_string=""):
    """Create an A5-imposed duplex PDF on A4 for print-shop delivery."""
    pdf = build_dir / f"{variant}_{version_string}.pdf"
    ps = pdf.with_suffix(".ps")
    tag = f"{variant}_{version_string}" if version_string else variant
    duplex_ps = build_dir / f"{tag}_duplex.ps"
    duplex_pdf = build_dir / f"{tag}_duplex.pdf"

    print("  Creating duplex PDF...")
    subprocess.run(["pdftops", str(pdf), str(ps)], check=True)

    pstops_expr = (
        "2:-1L(21cm,0cm)+0L(21cm,14.85cm),"
        "1L(21cm,0cm)+-0L(21cm,14.85cm)"
    )
    subprocess.run(["pstops", "-pa4", pstops_expr, str(ps), str(duplex_ps)], check=True)
    subprocess.run(["ps2pdf", "-sPAPERSIZE=a4", str(duplex_ps), str(duplex_pdf)], check=True)

    size_kb = duplex_pdf.stat().st_size // 1024
    print(f"  Output: {duplex_pdf} ({size_kb} KB)")


# ---------------------------------------------------------------------------
# Docker self-bootstrapping
# ---------------------------------------------------------------------------

def _find_docker():
    """Return the path to the docker CLI, searching PATH and well-known
    install locations (Docker Desktop on Windows often isn't on PATH in
    IDE terminals)."""
    found = shutil.which("docker")
    if found:
        return found
    if platform.system() == "Windows":
        import os
        candidate = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                                 "Docker", "Docker", "resources", "bin", "docker.exe")
        if os.path.isfile(candidate):
            return candidate
    raise SystemExit(
        "docker not found on PATH (and not in the default install location).\n"
        "Install Docker Desktop or add it to PATH."
    )


def docker_run(args):
    """Re-invoke this script inside a Docker container with the correct
    volume mount(s) so build output lands on the host filesystem."""
    docker = _find_docker()
    image = "tragix-songbook"

    print(f"[docker] Building image '{image}'...")
    subprocess.run([docker, "build", "-t", image, "."], check=True)

    cwd = Path.cwd().as_posix()
    cmd = [docker, "run", "--rm"]

    if args.all:
        for variant, _, _ in load_editions():
            cmd += ["-v", f"{cwd}/{variant}/build:/songbook/{variant}/build"]
    else:
        directory = args.layout_directory if args.layout_preview else "build"
        cmd += ["-v", f"{cwd}/{args.variant}/{directory}:/songbook/{args.variant}/{directory}"]

    cmd += [image] + sys.argv[1:]

    print(f"[docker] Running build inside container...")
    result = subprocess.run(cmd)
    raise SystemExit(result.returncode)


# ---------------------------------------------------------------------------
# CLI and main
# ---------------------------------------------------------------------------

EDITIONS_FILE = "current_editions.txt"


def load_editions():
    """Read active editions from current_editions.txt.

    Returns [(variant, edition, version), ...].
    """
    path = Path(EDITIONS_FILE)
    if not path.exists():
        raise SystemExit(f"{EDITIONS_FILE} not found.")
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 3:
            raise SystemExit(
                f"Bad line in {EDITIONS_FILE}: {line!r} "
                "(expected: variant edition version)"
            )
        entries.append(tuple(parts))
    return entries


def _lookup_version(variant, edition):
    """Find the version for a given variant+edition in the editions file."""
    for v, e, ver in load_editions():
        if v == variant and e == edition:
            return ver
    raise SystemExit(
        f"No entry for {variant} {edition} in {EDITIONS_FILE}."
    )


def parse_args():
    parser = argparse.ArgumentParser(
        description="Build a songbook PDF from song source files.",
        epilog="If luatex is not found locally, the build runs inside Docker automatically.",
    )
    parser.add_argument(
        "--variant",
        help="Variant name (nezboznej or zboznej). Required unless --all is used.",
    )
    parser.add_argument(
        "--edition",
        help="Edition year (e.g. 2025). Required unless --all is used.",
    )
    parser.add_argument(
        "--version", type=int,
        help="Build a specific version of the selected edition.",
    )
    parser.add_argument(
        "--all", action="store_true",
        help=f"Build all editions listed in {EDITIONS_FILE}.",
    )
    parser.add_argument(
        "--with-cover", action="store_true",
        help="Prepend the shared front cover and its blank reverse.",
    )
    parser.add_argument(
        "--duplex", action="store_true",
        help="Also produce an A5-on-A4 duplex PDF for print-shop delivery.",
    )
    parser.add_argument(
        "--clean", action="store_true",
        help="Only clean the build directory, then exit.",
    )
    parser.add_argument(
        "--songs-only", action="store_true",
        help="Collect and write song files but do not compile the PDF.",
    )
    parser.add_argument(
        "--layout-preview", action="store_true",
        help="Write the layout preview PDF and geometry to layout-build/.",
    )
    parser.add_argument("--layout-directory", default="layout-build", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if not args.all and (not args.variant or not args.edition):
        parser.error("--variant and --edition are required (or use --all).")
    if args.version is not None and (args.all or args.version < 0):
        parser.error("--version requires a single edition and a non-negative number.")

    if args.layout_preview and (args.all or args.variant not in {"zboznej", "nezboznej"} or args.songs_only
                                or args.clean or args.duplex):
        parser.error("--layout-preview requires a single songbook PDF build.")
    if not re.fullmatch(r"layout-build(?:-[a-z0-9_]+)?", args.layout_directory):
        parser.error("Invalid layout preview directory name.")

    return args


def build_one(variant, edition, version="0", duplex=False, clean=False, songs_only=False,
              *, with_cover=False, layout_preview=False, layout_directory="layout-build"):
    """Build a single variant+edition combination."""
    variant_dir = Path(variant)
    build_dir = variant_dir / (layout_directory if layout_preview else "build")
    version_string = f"{edition}.{version}"

    # -- Clean ---------------------------------------------------------------
    if build_dir.exists():
        print(f"Cleaning {build_dir}/...")
        shutil.rmtree(build_dir, ignore_errors=True)

    if clean:
        print("Done.")
        return

    # -- Collect songs -------------------------------------------------------
    print(f"Collecting songs for {variant} edition {edition}...")
    songs = collect_songs(variant_dir, edition)
    if not songs:
        raise SystemExit("No songs matched -- check E: headers in song files.")

    # -- Prepare build files -------------------------------------------------
    print("Preparing build files...")
    set_czech_locale()
    ordered, starts, locked_pages = supplement_plan(variant_dir, edition, version, songs)
    path = placement_path(variant_dir, edition)
    use_placements = variant == "zboznej" and not layout_preview and not songs_only and path.is_file()
    prepare_build(songs, ordered, build_dir, version_string, starts, locked_pages,
                  with_cover=with_cover, tag_songs=layout_preview or use_placements)

    if songs_only:
        print("Done (--songs-only).")
        return

    # -- Compile PDF ---------------------------------------------------------
    print("Compiling PDF...")
    compile_pdf(build_dir, locked_pages, sort_index=bool(starts))

    # -- Rename output PDF ---------------------------------------------------
    raw_pdf = build_dir / "songbook.pdf"
    final_name = f"{variant}_{version_string}.pdf"
    final_pdf = build_dir / final_name
    if use_placements:
        try:
            song_names, pages = read_geometry(build_dir)
            place_pdf(raw_pdf, final_pdf, song_names, pages, json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError) as error:
            raise SystemExit(f"{path}: {error}") from error
        raw_pdf.unlink()
    else:
        raw_pdf.rename(final_pdf)
    print(f"  Renamed to {final_pdf}")

    # -- Duplex (optional) ---------------------------------------------------
    if duplex:
        create_duplex(build_dir, variant, version_string)

    print("Done.")


def main():
    args = parse_args()
    build_options = {
        "duplex": args.duplex,
        "clean": args.clean,
        "songs_only": args.songs_only,
        "with_cover": args.with_cover,
        "layout_preview": args.layout_preview,
        "layout_directory": args.layout_directory,
    }

    if args.all:
        editions = load_editions()
        if not shutil.which("luatex") and not args.clean and not args.songs_only:
            docker_run(args)
            return
        for variant, edition, version in editions:
            print(f"\n{'='*60}")
            print(f"  Building {variant} {edition}.{version}")
            print(f"{'='*60}\n")
            build_one(variant, edition, version, **build_options)
    else:
        version = args.version if args.version is not None else _lookup_version(args.variant, args.edition)
        if not shutil.which("luatex") and not args.clean and not args.songs_only:
            docker_run(args)
            return
        build_one(args.variant, args.edition, version, **build_options)


if __name__ == "__main__":
    main()
