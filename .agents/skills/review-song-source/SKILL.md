---
name: review-song-source
description: Use when asked to review one TragIx song source or a named song in a multi-song file against cached lyrics and chord charts, preserving its key and recording findings in a shared log.
---

# Review a TragIx song source

Accept a source file path and song title. Locate the song by its `N:` header. The title may be omitted when the file contains exactly one song. If a title is missing in a multi-song file or matches multiple sections, ask for the title or a line number before editing. Bound the block by the next song header or end of file, leaving any legacy song separator outside the edit. Read the repository's `AGENTS.md` and consult `doc/song_format.txt` for notation and structure. Preserve the selected block's headers, section labels, repeats, formatting, and inline chord placement except where a supported correction requires a change.

## Inputs and result

Use the per-song packet from `python3 scripts/run_song_reviews.py prepare`. For a single canonical file, use `prepare --song path/to/song.txt`. In a legacy collection, select the block as described above and use the same review rules with its supplied local evidence. Use the manifest’s stored evidence and URL metadata only during review. If the manifest lacks evidence, record the missing evidence and continue when it has been collected.

Return one JSON result per song. Copy `song`, `input_sha256`, and `review_key` from the packet. Include an `edits` array and a `findings` array, even if empty. For each edit include `category` (`typo`, `punctuation`, `lyrics`, or `chords`), a one-based `line` and `column` into the original, exact `old` and `new` fragments on that line, `reason`, and `urls` from the manifest. For chord edits and findings add `local_key`, `source_key`, and `transposition` (include capo assumptions and the interval when relevant). Findings include `line`, `category`, `reason`, and `urls`, with `old` and `new` where identifiable.

Return the smallest non-overlapping edits. Classify a spelling error with unchanged sung wording as a typo, punctuation and adjoining spaces as punctuation, other sung wording as lyrics, and chord symbols or their positions as chords. Leave uncertain edits in findings. Use short fragments for cited evidence.

Classify changes to sung endings, dialect, and rhythmic or melodic adaptations as lyrics. A common rendition can support a lyrics proposal even when the local wording may reflect a folk adaptation. Record that possibility and leave it for target-version review when the evidence is inconclusive.

## Lyrics

1. Check the title, credited writer or performer, language, adaptation, and section in the cached sources before comparing wording. Compare sung text verse by verse with inline chords removed from the comparison. Account for repeats and distinguish editorial punctuation or dialect from transcription mistakes.
2. Apply a specific correction when the most authoritative matching source supports it, such as a lyricist's publication, an authorized songbook, or a reliably heard original recording. Use the closest source that actually attests the passage and fits the version. Otherwise compare the eligible references that attest the passage. Weigh the number of unique URLs attesting each wording, the origin of the transcription, and the authority of each source. A greater number of URL occurrences adds support. State those counts when they materially affect the recommendation. Treat known copies as evidence of distribution and account for their shared provenance. Intentional alternative versions and sources without the passage are ineligible.
3. Keep the existing wording when equally authoritative sources disagree, the remaining evidence is inconclusive, or the version cannot be established. Log the uncertain correction and what would resolve it. Limit edits to local corrections supported by the evidence and use short fragments or paraphrases in the log.

## Chords

1. Establish the local key from the written harmony, using explicit key information, cadences, and the progression across sections. Map corresponding sections of online charts for the same arrangement. Determine whether each chart labels capo-relative shapes or sounding chords. Use the key that corresponds to its chord labels when calculating the transposition. Use the capo offset when checking those labels against a recording. Account for local modulations section by section.
2. Transpose the reference chords into the corresponding local key before comparing. Transpose both root and slash bass by the same interval. Keep chord quality and extensions, and distinguish bass notes from numeric modifiers such as `D(7/4)`. Normalize enharmonic spelling for comparison and write edits using TragIx conventions, including `H` for B natural, `B` for B-flat, and `"` for a sharp.
3. Compare equivalent sections by chord order and placement relative to the lyric or beat. Apply a chord correction only when a reliable matching chart or recording supports it and the section and placement are clear. Keep the local key and arrangement, including intentional simplifications. Leave questionable differences for manual review when keys, capo, or arrangement cannot be established. A progression that matches after transposition needs no edit.

In TragIx, insert an inline chord immediately before the syllable where it starts. Account for each source's presentation before inferring alignment. Horizontal spacing in reflowed text, adjacent HTML spans, and postposed chord marks may require different interpretations.

For example, an English-language chart in E-flat gives `Cm/G` at a bridge. The local song is in G, so compare against `Em/H` in TragIx notation. If the matching passage has `Em/E` and the reference confirms the bass change, edit the inline chord and log `Em/E → Em/H`.

## Verify and record

Use `scripts/run_song_reviews.py ingest` to validate and save returned results. The patch step checks original fragments, keeps the headers and surrounding layout, verifies the sequential changes and runs the songbook checker. Record every unresolved lyric correction and every applied or proposed chord correction in the shared UTF-8 `song-review-log.md`, with direct links. Chord entries include the local key, the reference key, and the capo or transposition interval when relevant. Follow the repository's Nezbožnej changelog instructions when its songbook changes.
