#!/usr/bin/env python3
"""Collect and classify song references without a model.

Use BRAVE_SEARCH_API_KEY for discovery, or pass --search-results with a JSON
object mapping the exact search queries to arrays of URLs. The URL and query
caches make successive runs reproducible. Pass --refresh to request fresh data.
"""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
from urllib.error import URLError
from urllib.parse import urlencode, urldefrag, urlsplit
from urllib.request import Request, urlopen


VARIANTS = ("nezboznej", "zboznej")
CACHE_FORMAT = 1
SEARCH_ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
HEADERS = ("N", "A", "AC", "Z", "ZC", "E", "K")
BLOCK = re.compile(r"^(?:(?:\d+|[RMC](?:\d+)?)\s*[:.]|(?:Ref\.?|Refrén)\s*:)", re.I)
SECTION_TAG = re.compile(
    r"^(?:\[(?:verse|chorus|bridge|refrén|sloka|ref\.?)(?:\s+\d+)?\]\s*"
    r"|(?:R\d*|Ref\.?|Refrén|Chorus|Verse(?:\s+\d+)?|Sloka(?:\s+\d+)?|\d+)\s*\.?$)",
    re.I,
)
REFERENCE = re.compile(r"^=\s*(?:\d+|[RMC]\d*)\s*[.:]?\s*$", re.I)
CHORD = (
    r'[A-H][#"♯b♭]?(?:mi(?:n)?|ma[jx]?|maj|m|dim|aug|sus|add|dom|M|Δ)?'
    r'(?:[+°ø-]?\d+)*(?:[+°ø-]|sus|maj|dim|aug)?'
    r'(?:\([0-9+/#b-]+\))?(?:/[A-H][#"♯b♭]?)?X?'
)
CHORD_TOKEN = re.compile(CHORD)
INLINE_CHORD = re.compile(rf"\(\(({CHORD})\)\)|\(({CHORD})\)|\[({CHORD})\]")
SINGLE_ROOT = re.compile(r"[A-H]")
WORDS = re.compile(r"[^\W_]+")
MAX_RESPONSE = 5_000_000


def digest(value):
    return sha256(value).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    """Write cache entries and manifests atomically, including after a retry."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, encoding="utf-8", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Document(HTMLParser):
    """Keep structural breaks and annotations that HTML uses for chord charts."""

    breaks = set("address article aside blockquote div dl dd dt h1 h2 h3 h4 h5 h6 hr li main ol p pre section table td tr ul".split())
    hidden = set("footer head nav noscript script style svg template".split())
    void = set("area base br col embed hr img input link meta param source track wbr".split())
    chord_class = re.compile(r"(?:^|[\s_-])(?:chords?|akord[y]?)(?:$|[\s_-])", re.I)

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []
        self.title = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        hidden = bool(self.stack and self.stack[-1][1]) or tag in self.hidden
        inside_chord = bool(self.stack and self.stack[-1][2])
        chord = not hidden and not inside_chord and (
            tag == "sup" or bool(self.chord_class.search(attributes.get("class") or ""))
            and tag not in self.breaks
        )
        if not hidden and (tag in self.breaks or tag == "br"):
            self.parts.append("\n")
        if tag in self.void:
            return
        if chord:
            self.parts.append("[")
        self.stack.append((tag, hidden, inside_chord or chord, chord))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] != tag:
                continue
            for _, _, _, chord in reversed(self.stack[index:]):
                if chord:
                    self.parts.append("]")
            hidden = self.stack[index][1]
            del self.stack[index:]
            if not hidden and tag in self.breaks:
                self.parts.append("\n")
            break

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == "title":
            self.title.append(data)
        if self.stack and self.stack[-1][1]:
            return
        if any(tag == "pre" for tag, *_ in self.stack):
            self.parts.append(data)
        else:
            self.parts.append(re.sub(r"[\t\r\n ]+", " ", data))


@dataclass
class LyricLine:
    original: str
    text: str
    chords: bool


def lyric_line(line, local=False):
    original = line.strip()
    line = SECTION_TAG.sub("", BLOCK.sub("", original).lstrip()).lstrip()
    if local:
        line = line.split("%", 1)[0].removeprefix("+").strip()
        line = re.sub(r"\\uv\{([^{}]*)\}", r"„\1“", line)
        line = re.sub(r"\\(?:preferredsongbreak|relax)\b", "", line)
        line = re.sub(r"(?:(?:\d+\s*[×x])?/:|:/)", "", line)
    if REFERENCE.fullmatch(line):
        return LyricLine(original, "", False)
    tokens = line.split()
    if tokens and all(CHORD_TOKEN.fullmatch(token.strip("(),[]|")) for token in tokens):
        if len(tokens) > 1 or not SINGLE_ROOT.fullmatch(tokens[0]):
            return LyricLine(original, "", True)
    line, count = INLINE_CHORD.subn("", line)
    return LyricLine(original, line.strip(), bool(count))


def words(text):
    return WORDS.findall(unicodedata.normalize("NFC", text).casefold())


@dataclass
class Song:
    path: Path
    title: str
    author: str
    input_sha256: str
    sections: list

    @classmethod
    def read(cls, path):
        data = path.read_bytes()
        fields = {}
        lines = iter(data.decode("utf-8-sig").splitlines())
        for field in HEADERS:
            line = next(lines, "")
            while line and not line.strip():
                line = next(lines, "")
            actual, separator, value = line.partition(":")
            if actual != field or not separator:
                raise ValueError(f"{path}: expected {field}:")
            fields[field] = value.strip()
        sections = []
        section = []
        for line in lines:
            if BLOCK.match(line) and section:
                sections.append(tuple(section))
                section = []
            section.extend(words(lyric_line(line, local=True).text))
        if section:
            sections.append(tuple(section))
        return cls(path, fields["N"], fields["A"], digest(data), list(dict.fromkeys(sections)))

    @property
    def queries(self):
        prefix = " ".join(filter(None, (self.author, self.title)))
        return [f"{prefix} text písně", f"{prefix} akordy"]


def alignment(section, candidate, pair_positions):
    """Compare a section only near shared word pairs, tolerating reflow."""
    offsets = Counter(
        position - index
        for index, pair in enumerate(zip(section, section[1:]))
        for position in pair_positions.get(pair, ())
    )
    if not offsets and len(section) == 1:
        offsets = Counter({index: 1 for index, word in enumerate(candidate) if word == section[0]})
    best = (0, False, 0, 0)
    slack = max(2, len(section) // 5)
    for position, _ in offsets.most_common(24):
        start = max(position - slack, 0)
        end = min(position + len(section) + slack, len(candidate))
        matcher = SequenceMatcher(None, section, candidate[start:end], autojunk=False)
        blocks = matcher.get_matching_blocks()[:-1]
        if not blocks:
            continue
        first, last = blocks[0], blocks[-1]
        covered = sum(block.size for block in blocks)
        window_size = last.b + last.size - first.b
        similarity = 2 * covered / (len(section) + window_size)
        # Match the last three words, or the entire ending of a short section.
        ending = last.a + last.size == len(section) and last.size >= min(3, len(section))
        if (similarity, ending) > best[:2]:
            best = (similarity, ending, start + first.b, start + last.b + last.size - 1)
    return best


def classify(content, content_type, song):
    if content_type == "text/plain":
        lines = content.splitlines()
        page_title = ""
    else:
        document = Document()
        document.feed(content)
        lines = "".join(document.parts).splitlines()
        page_title = "".join(document.title).strip()
    parsed = [lyric_line(line) for line in lines]
    text_words = [words(line.text) for line in parsed]
    candidate = [word for line in text_words for word in line]
    word_to_line = [index for index, line in enumerate(text_words) for _ in line]
    pair_positions = defaultdict(list)
    for index, pair in enumerate(zip(candidate, candidate[1:])):
        pair_positions[pair].append(index)
    alignments = [alignment(section, candidate, pair_positions) for section in song.sections]
    credible = [match for match in alignments if match[0] >= 0.55]
    if not credible:
        return {"kind": "no_text", "completeness": "unknown", "page_title": page_title}

    start = word_to_line[min(match[2] for match in credible)]
    end = word_to_line[max(match[3] for match in credible)]
    if start and parsed[start - 1].chords and not parsed[start - 1].text:
        start -= 1
    if end + 1 < len(parsed) and parsed[end + 1].chords and not parsed[end + 1].text:
        end += 1
    selection = parsed[start:end + 1]
    expected_length = sum(map(len, song.sections))
    if sum(len(line) for line in text_words[start:end + 1]) > max(expected_length * 3, 60):
        # A collection or an unrelated page can have matches spread across content.
        return {"kind": "no_text", "completeness": "unknown", "page_title": page_title}
    has_chords = any(line.chords for line in selection)
    completeness = "unknown"
    if all(score >= 0.8 and ending for score, ending, _, _ in alignments):
        completeness = "complete"
    elif any(score >= 0.8 for score, *_ in alignments) and any(
        score < 0.55 or (score >= 0.8 and not ending)
        for score, ending, _, _ in alignments
    ):
        completeness = "partial"
    return {
        "kind": "lyrics_chords" if has_chords else "lyrics",
        "completeness": completeness,
        "coverage": [
            {"section": index, "similarity": round(score, 3), "ending": ending}
            for index, (score, ending, _, _) in enumerate(alignments, 1)
        ],
        "page_title": page_title,
        "lyrics": "\n".join(line.text for line in selection if line.text),
        "chord_lines": [
            {"lyric_line": lyric_number, "text": line.original}
            for lyric_number, line in _chart_lines(selection)
        ],
    }


def _chart_lines(selection):
    lyric_number = 1
    for line in selection:
        if line.chords:
            yield lyric_number, line
        if line.text:
            lyric_number += 1


def usable_url(url):
    try:
        split = urlsplit(url)
        return split.scheme in {"http", "https"} and split.hostname and split.username is None
    except ValueError:
        return False


def canonical_url(url):
    return urldefrag(url.strip()).url


class Network:
    def __init__(self, opener=urlopen):
        self.open = opener

    def search(self, query, token):
        url = SEARCH_ENDPOINT + "?" + urlencode({"q": query, "count": 20, "search_lang": "cs"})
        request = Request(url, headers={"Accept": "application/json", "X-Subscription-Token": token})
        with self.open(request) as response:
            payload = json.load(response)
        return [entry["url"] for entry in payload.get("web", {}).get("results", [])]

    def fetch(self, url):
        request = Request(url, headers={"User-Agent": "TragIx songbook source review/1.0"})
        with self.open(request) as response:
            content_type = response.headers.get_content_type()
            result = {"final_url": response.geturl(), "content_type": content_type}
            if content_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
                return result | {"status": "unsupported"}
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                return result | {"status": "error", "error": "response exceeds size limit"}
            charset = response.headers.get_content_charset() or "utf-8"
            try:
                content = raw.decode(charset, errors="replace")
            except LookupError:
                content = raw.decode("utf-8", errors="replace")
            return result | {"status": "ok", "content_sha256": digest(raw), "content": content}


class Harvest:
    def __init__(self, output, search_results, workers, max_urls, refresh=False, network=None):
        self.output = output
        self.search_results = search_results
        self.workers = workers
        self.max_urls = max_urls
        self.refresh = refresh
        self.network = network or Network()
        self.token = os.environ.get("BRAVE_SEARCH_API_KEY")
        self.authoritative_urls = set()
        self.stats = {"search_requests": 0, "fetch_requests": 0, "cache_hits": 0}

    def query(self, query):
        if self.search_results is not None:
            # One verbose query helps disambiguate a title identical to the keyword.
            fallback = query + " píseň"
            if query not in self.search_results and fallback not in self.search_results:
                return {"query": query, "status": "error", "error": "query missing from --search-results", "urls": []}
            entries = self.search_results.get(query, self.search_results.get(fallback))
            urls = []
            for entry in entries:
                if isinstance(entry, dict):
                    url = entry["url"]
                    if entry.get("authoritative"):
                        self.authoritative_urls.add(canonical_url(url))
                else:
                    url = entry
                urls.append(url)
            return self.query_result(query, urls)
        path = self.output / ".cache" / "queries" / f"{digest(query.encode())}.json"
        if path.exists() and not self.refresh:
            self.stats["cache_hits"] += 1
            return read_json(path)
        if not self.token:
            return {"query": query, "status": "error", "error": "set BRAVE_SEARCH_API_KEY or --search-results", "urls": []}
        self.stats["search_requests"] += 1
        try:
            result = self.query_result(query, self.network.search(query, self.token))
        except (OSError, ValueError, KeyError) as error:
            result = {"query": query, "status": "error", "error": str(error), "urls": []}
        write_json(path, result)
        return result

    @staticmethod
    def query_result(query, urls):
        urls = list(dict.fromkeys(canonical_url(url) for url in urls if usable_url(url)))
        return {"query": query, "status": "ok" if urls else "empty", "urls": urls}

    def fetch(self, url, path):
        try:
            result = self.network.fetch(url)
        except (OSError, URLError, ValueError) as error:
            result = {"status": "error", "error": str(error)}
        write_json(path, result)
        return result

    def collect(self, songs):
        unique_queries = dict.fromkeys(query for song in songs for query in song.queries)
        results = {query: self.query(query) for query in unique_queries}
        jobs = []
        for song in songs:
            queries = [results[query] for query in song.queries]
            # Interleave rankings so both text and chart queries are represented.
            urls = list(dict.fromkeys(
                urls[index]
                for index in range(max(len(item["urls"]) for item in queries))
                for item in queries
                for urls in (item["urls"],)
                if index < len(urls)
            ))[:self.max_urls]
            jobs.append((song, queries, urls))
        urls = dict.fromkeys(url for _, _, candidates in jobs for url in candidates)
        with ThreadPoolExecutor(max_workers=self.workers) as executor:
            downloads = {}
            for url in urls:
                path = self.output / ".cache" / "pages" / f"{digest(url.encode())}.json"
                if path.exists() and not self.refresh:
                    self.stats["cache_hits"] += 1
                    downloads[url] = read_json(path)
                else:
                    self.stats["fetch_requests"] += 1
                    downloads[url] = executor.submit(self.fetch, url, path)
            for song, queries, candidates in jobs:
                sources = [
                    self.source(song, queries, url, downloads[url])
                    for url in candidates
                ]
                self.write_manifest(song, queries, sources)

    def source(self, song, queries, url, download):
        if not isinstance(download, dict):
            download = download.result()
        source = {
            "url": url,
            "queries": [result["query"] for result in queries if url in result["urls"]],
            "authoritative": url in self.authoritative_urls,
            **{key: value for key, value in download.items() if key != "content"},
        }
        if download["status"] == "ok":
            source.update(classify(download["content"], download["content_type"], song))
        return source

    def write_manifest(self, song, queries, sources):
        def rank(source):
            return (not source["authoritative"], source.get("completeness") != "complete")

        sources.sort(key=rank)
        versions = {}
        for source in sources:
            lyrics = source.pop("lyrics", "")
            if not lyrics:
                continue
            normalized = " ".join(unicodedata.normalize("NFC", lyrics).split())
            fingerprint = digest(normalized.encode())
            source["version_sha256"] = fingerprint
            version = versions.setdefault(fingerprint, {
                "sha256": fingerprint, "lyrics": lyrics, "urls": [], "url_count": 0,
            })
            version["urls"].append(source["url"])
            version["url_count"] += 1
        manifest = {
            "format": CACHE_FORMAT,
            "song": song.path.as_posix(),
            "title": song.title,
            "author": song.author,
            "input_sha256": song.input_sha256,
            "queries": queries,
            "sources": sources,
            "versions": list(versions.values()),
            "complete_url_count": sum(source.get("completeness") == "complete" for source in sources),
        }
        write_json(self.output / song.path.parts[0] / (song.path.stem + ".json"), manifest)


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def song_paths(variant, selected, limit):
    variants = VARIANTS if variant == "both" else (variant,)
    if selected:
        paths = []
        for value in selected:
            path = Path(value)
            if path.parts[:2] not in [(name, "songs") for name in VARIANTS] or len(path.parts) != 3:
                raise ValueError(f"expected a canonical song path: {value}")
            if path.suffix != ".txt" or not path.is_file():
                raise ValueError(f"song does not exist: {value}")
            paths.append(path)
        return list(dict.fromkeys(paths))
    paths = [
        path for name in variants
        for path in sorted(Path(name, "songs").glob("*.txt"), key=lambda path: os.fsencode(path.name))
    ]
    return paths[:limit]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=(*VARIANTS, "both"), default="nezboznej")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--limit", type=positive_int)
    selection.add_argument("--all", action="store_true")
    selection.add_argument("--song", action="append", help="canonical song path, repeatable")
    parser.add_argument("--max-urls", type=positive_int, default=20)
    parser.add_argument("--workers", type=positive_int, default=8)
    parser.add_argument("--output", type=Path, default=Path(".song-review/sources"))
    parser.add_argument("--search-results", type=Path, help="JSON object mapping queries to candidate URLs")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    try:
        paths = song_paths(args.variant, args.song, args.limit)
        search_results = read_json(args.search_results) if args.search_results else None
        if search_results is not None and not isinstance(search_results, dict):
            raise ValueError("--search-results must contain an object keyed by search query")
        harvest = Harvest(args.output, search_results, args.workers, args.max_urls, args.refresh)
        harvest.collect([Song.read(path) for path in paths])
        print(json.dumps({"songs": len(paths), **harvest.stats}))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
