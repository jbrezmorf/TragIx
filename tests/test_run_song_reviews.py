import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from scripts import run_song_reviews as review


SONG = 'nezboznej/songs/Ukazka.txt'
URL = 'https://example.org/song'
TEXT = 'N: Ukázka\nA:\nAC:\nZ:\nZC:\nE: 2025\nK:\n\n1: (G)Jden den , zůstanu.\n'


@contextmanager
def workdir(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class ReviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        context = workdir(temporary.name)
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.state = Path('.song-review')
        self.manifest = self.state / 'sources' / review.location(SONG)
        review.save(Path(SONG), TEXT.encode())
        review.save(review.SKILL, b'Offline review rules')
        review.save(Path(review.CHANGELOG), b'# Changes\n\n## Rozpracov\xc3\xa1no\n\n')
        review.git('init', '--quiet')
        review.git('add', '--all')
        review.git('-c', 'user.name=Tests', '-c', 'user.email=tests@example.org', 'commit', '-qm', 'Fixture')
        self.evidence = {'song': SONG, 'title': 'Ukázka', 'author': '', 'input_sha256': review.digest(TEXT.encode()),
                         'versions': [{'lyrics': 'Jeden den, zůstanu.'}],
                         'sources': [{'url': URL, 'status': 'ok'}]}
        review.save(self.manifest, review.json_bytes(self.evidence))
        packet = review.packet(self.manifest)
        self.result = {key: packet[key] for key in ('song', 'input_sha256', 'review_key')}
        self.result.update(edits=[], findings=[])

    def edit(self, category, old, new):
        return {'category': category, 'line': 9, 'column': TEXT.splitlines()[8].index(old) + 1,
                'old': old, 'new': new, 'reason': 'Doložená oprava.', 'urls': [URL]}

    def test_resume_and_changed_rules(self):
        self.assertEqual(len(list(review.pending(self.state, [self.manifest]))), 1)
        review.store_result(self.state, self.result)
        self.assertEqual(list(review.pending(self.state, [self.manifest])), [])
        review.save(review.SKILL, b'Updated review rules')
        self.assertEqual(len(list(review.pending(self.state, [self.manifest]))), 1)

    def test_wrong_hash_and_original_fragment(self):
        invalid = dict(self.result, input_sha256='wrong')
        with self.assertRaisesRegex(ValueError, 'input_sha256'):
            review.store_result(self.state, invalid)
        invalid = dict(self.result, edits=[dict(self.edit('typo', 'Jden', 'Jeden'), old='wrong')])
        with self.assertRaisesRegex(ValueError, 'Original fragment'):
            review.store_result(self.state, invalid)

    def test_external_reviewer_receives_one_offline_packet(self):
        worker = (
            'import json, sys; request = json.load(sys.stdin); '
            'assert request["instructions"] == "Offline review rules"; '
            'packet = request["packet"]; '
            'result = {key: packet[key] for key in ("song", "input_sha256", "review_key")}; '
            'json.dump(dict(result, edits=[], findings=[]), sys.stdout)'
        )
        item = next(review.pending(self.state, [self.manifest]))
        review.run_review(self.state, item, [sys.executable, '-c', worker])
        self.assertEqual(list(review.pending(self.state, [self.manifest])), [])

    def test_batch_uses_saved_review_id_and_repairs_unique_column(self):
        item = next(review.pending(self.state, [self.manifest]))
        typo = self.edit('typo', 'Jden', 'Jeden')
        expected_column = typo['column']
        typo['column'] += 1
        response = dict(self.result, edits=[typo])
        with patch.object(review, 'codex_review', return_value={'results': [response]}) as reviewer:
            self.assertEqual(review.review_batch(self.state, [item]), ([SONG], {}))
        packet = reviewer.call_args.args[0]['packets'][0]
        self.assertEqual(packet['review_key'], item['review_key'])
        saved = review.load(self.state / 'results' / review.location(SONG))
        self.assertEqual(saved['edits'][0]['column'], expected_column)

    def test_sequential_patches_repeat_and_overlap(self):
        from datetime import date

        self.result['edits'] = [self.edit('typo', 'Jden', 'Jeden'), self.edit('punctuation', ' ,', ','),
                                self.edit('lyrics', 'zůstanu', 'promluvím'),
                                self.edit('lyrics', 'stanu', 'pluji'),
                                dict(self.edit('chords', '(G)', '(D)'), local_key='G', source_key='G',
                                     transposition='0, bez kapodastru')]
        review.store_result(self.state, self.result)
        run_command = subprocess.run
        with patch.object(review.subprocess, 'run') as run:
            def run_local(command, **kwargs):
                if 'scripts/check_songbook.py' in command:
                    self.assertEqual(Path(command[-1]).read_text().splitlines()[-1],
                                     '1: (D)Jeden den, zůstanu.')
                    return subprocess.CompletedProcess(command, 0, stdout='', stderr='')
                return run_command(command, **kwargs)

            run.side_effect = run_local
            review.build_patches(self.state, [self.manifest], date(2026, 12, 12))
            outputs = sorted((self.state / 'changes').glob('*.patch'))
            original = [path.read_bytes() for path in outputs]
            self.assertEqual(len(original), 4)
            self.assertIn(b'Jeden', original[0])
            self.assertIn(b'den,', original[1])
            self.assertEqual(original[2], b'')
            self.assertIn(b'(D)Jeden', original[3])
            self.assertIn('Překryv návrhů', Path('song-review-log.md').read_text())
            log_before = Path('song-review-log.md').read_bytes()
            review.git('apply', '--index', str(outputs[0]))
            self.assertEqual(list(review.pending(self.state, [self.manifest])), [])
            review.build_patches(self.state, [self.manifest], date(2026, 12, 12))
            self.assertEqual([path.read_bytes() for path in outputs], original)
            self.assertEqual(Path('song-review-log.md').read_bytes(), log_before)
            counts = json.loads((self.state / 'changes/summary.json').read_bytes())
            self.assertEqual(counts, {'typo': 1, 'punctuation': 1, 'lyrics': 0, 'chords': 1})


if __name__ == '__main__':
    unittest.main()
