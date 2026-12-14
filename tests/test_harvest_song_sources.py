from collections import Counter
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

from scripts.harvest_song_sources import Harvest, Song, classify, lyric_line


VERSE = "A malý ptáček sedí v trávě"
CHORUS = "Vesele čeká na teplý jarní den"
ENDING = "Za řekou čeká další cesta"
ALL_TEXT = f"<p>{VERSE}</p><p>{CHORUS}</p><p>{ENDING}</p>"


class FixedNetwork:
    """Fixed test responses with deliberately reordered completion."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = Counter()
        self.lock = threading.Lock()

    def fetch(self, url):
        with self.lock:
            self.calls[url] += 1
        if url.endswith("/slow"):
            time.sleep(0.01)
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return {
            "status": "ok",
            "final_url": url,
            "content_type": "text/html",
            "content": page,
        }


class HarvestTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        path = self.output / "song.txt"
        path.write_text(
            "N: Píseň\nA: Pěvec\nAC:\nZ:\nZC:\nE:\nK:\n\n"
            f"1: (F\"m)A malý ptáček (A)sedí v trávě\n"
            f"R: {CHORUS}\n"
            f"2: {ENDING}\n"
            f"R: {CHORUS}\n"
            "3: = 1.\n",
            encoding="utf-8",
        )
        self.song = Song.read(path)
        self.song.path = Path("nezboznej/songs/song.txt")

    def test_sections_and_chords(self):
        self.assertEqual(len(self.song.sections), 3)
        unchorded = classify(ALL_TEXT, "text/html", self.song)
        self.assertEqual(unchorded["kind"], "lyrics")
        self.assertEqual(unchorded["completeness"], "complete")
        chart = (
            "<nav>skryté menu</nav>"
            f'<pre>G D7<br>{VERSE}<br><span class="akord">D/F#</span>{CHORUS}</pre>'
            f"<p>{ENDING}</p>"
        )
        chorded = classify(chart, "text/html", self.song)
        self.assertEqual(chorded["kind"], "lyrics_chords")
        self.assertEqual(chorded["completeness"], "complete")
        self.assertEqual(chorded["lyrics"], unchorded["lyrics"])
        self.assertIn("D/F#", chorded["chord_lines"][1]["text"])
        self.assertFalse(lyric_line("A").chords)
        self.assertEqual(lyric_line("(D(7/4))píseň", local=True).text, "píseň")

    def test_incomplete_and_unrelated_pages(self):
        partial = classify(f"<p>{VERSE}</p><p>{CHORUS}</p>", "text/html", self.song)
        self.assertEqual(partial["completeness"], "partial")
        clipped = ALL_TEXT.replace("další cesta", "další")
        self.assertNotEqual(classify(clipped, "text/html", self.song)["completeness"], "complete")
        unrelated = classify("<p>Úplně cizí slova a odkazy</p>", "text/html", self.song)
        self.assertEqual(unrelated["kind"], "no_text")
        self.assertEqual(unrelated["completeness"], "unknown")

    def test_url_counts_order_cache_and_more_than_five_complete_urls(self):
        urls = [
            "https://example.test/" + suffix
            for suffix in ("slow", "two", "three", "four", "five", "six", "down", "capped")
        ]
        pages = dict.fromkeys(urls, ALL_TEXT)
        pages[urls[1]] = ALL_TEXT.replace(VERSE, "[Verse 1] (G)" + VERSE).replace(
            f"<p>{CHORUS}", f"<p>Ref.</p><p>{CHORUS}"
        )
        pages[urls[2]] = ALL_TEXT.replace("ptáček", "ptáček,")
        pages[urls[6]] = URLError("unavailable")
        search_results = {
            self.song.queries[0]: [urls[0], *urls[2:]],
            self.song.queries[1]: [urls[0], urls[1]],
        }
        network = FixedNetwork(pages)
        first = Harvest(self.output, search_results, workers=4, max_urls=7, network=network)
        first.collect([self.song])
        path = self.output / "nezboznej/song.json"
        before = path.read_bytes()
        manifest = json.loads(before)
        self.assertEqual(manifest["complete_url_count"], 6)
        self.assertEqual(manifest["versions"][0]["url_count"], 5)
        self.assertEqual(manifest["versions"][0]["urls"], [urls[0], urls[1], *urls[3:6]])
        self.assertEqual(manifest["versions"][1]["url_count"], 1)
        self.assertEqual(manifest["sources"][-1]["status"], "error")
        self.assertEqual(len(network.calls), 7)
        self.assertEqual(network.calls[urls[0]], 1)
        self.assertNotIn(urls[7], network.calls)
        second = Harvest(self.output, search_results, workers=1, max_urls=7, network=network)
        second.collect([self.song])
        self.assertEqual(before, path.read_bytes())
        self.assertEqual(second.stats, {"search_requests": 0, "fetch_requests": 0, "cache_hits": 7})
        refresh = Harvest(self.output, search_results, workers=1, max_urls=7, refresh=True, network=network)
        refresh.collect([self.song])
        self.assertEqual(refresh.stats["fetch_requests"], 7)
        self.assertEqual(before, path.read_bytes())

    def test_empty_and_failed_search(self):
        class SearchOnly:
            def search(self, query, token):
                if query.endswith("akordy"):
                    raise URLError("service unavailable")
                return []

        with patch.dict("os.environ", BRAVE_SEARCH_API_KEY="fixture"):
            harvester = Harvest(self.output, None, workers=1, max_urls=20, network=SearchOnly())
        harvester.collect([self.song])
        manifest = json.loads((self.output / "nezboznej/song.json").read_bytes())
        self.assertEqual([query["status"] for query in manifest["queries"]], ["empty", "error"])
        self.assertEqual(manifest["complete_url_count"], 0)


if __name__ == "__main__":
    unittest.main()
