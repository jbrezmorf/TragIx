---
name: review-song-source
description: Use when asked to review one TragIx song source or a named song in a multi-song file against online lyrics and chord charts, preserving its key and recording findings in a shared log.
---

# Review a TragIx song source

Accept a source file path and song title. Locate the song by its `N:` header. The title may be omitted when the file contains exactly one song. If a title is missing in a multi-song file or matches multiple sections, ask for the title or a line number before editing. Bound the block by the next song header or end of file, leaving any legacy song separator outside the edit. Read the repository's `AGENTS.md` and consult `doc/song_format.txt` for notation and structure. Preserve the selected block's headers, section labels, repeats, formatting, and inline chord placement except where a supported correction requires a change.

## Lyrics

1. Search the web for the title, credited lyricist or author, and performer or version identified in the source. Open the references and check the language, adaptation, and section before comparing wording. Compare sung text verse by verse with inline chords removed from the comparison. Account for repeats and distinguish editorial punctuation or dialect from transcription mistakes.
2. Apply a specific correction when the most authoritative matching source supports it, such as a lyricist's publication, an authorized songbook, or a reliably heard original recording. Use the closest source that actually attests the passage and fits the version. Otherwise require at least two independent references supporting the correction and more than half of all eligible independent references covering the passage. Count mirrors or copies of the same transcription once. Versions with different wording by design and sources without the passage supply no vote.
3. Keep the existing wording when equally authoritative sources disagree, the remaining evidence lacks a majority, or the version cannot be established. Log the uncertain correction and what would resolve it. Limit edits to local corrections supported by the evidence and use short fragments or paraphrases in the log.

## Chords

1. Establish the local key from the written harmony, using explicit key information, cadences, and the progression across sections. Map corresponding sections of online charts for the same arrangement. Determine whether each chart labels capo-relative shapes or sounding chords. Use the key that corresponds to its chord labels when calculating the transposition. Use the capo offset when checking those labels against a recording. Account for local modulations section by section.
2. Transpose the reference chords into the corresponding local key before comparing. Transpose both root and slash bass by the same interval. Keep chord quality and extensions, and distinguish bass notes from numeric modifiers such as `D(7/4)`. Normalize enharmonic spelling for comparison and write edits using TragIx conventions, including `H` for B natural, `B` for B-flat, and `"` for a sharp.
3. Compare equivalent sections by chord order and placement relative to the lyric or beat. Apply a chord correction only when a reliable matching chart or recording supports it and the section and placement are clear. Keep the local key and arrangement, including intentional simplifications. Leave questionable differences for manual review when keys, capo, or arrangement cannot be established. A progression that matches after transposition needs no edit.

For example, an English-language chart in E-flat gives `Cm/G` at a bridge. The local song is in G, so compare against `Em/H` in TragIx notation. If the matching passage has `Em/E` and the reference confirms the bass change, edit the inline chord and log `Em/E → Em/H`.

## Verify and record

- Inspect the diff against the input and confirm that edits affect only the selected song. For a canonical single-song `.txt` file, run `python3 scripts/check_songbook.py <file>` from the repository root without `--fix`. For a legacy collection, inspect the edited block against the source format. Follow the repository's Nezbožnej changelog instructions when its songbook changes.
- Use one shared UTF-8 log at the repository root, `song-review-log.md`, for both songbook variants and all calls. Create it when the first finding needs it. Append a dated section for each call with findings, including the song title and repository-relative source path. Preserve previous entries, including same-day reviews.
- Record every unresolved lyric correction and every applied or proposed chord correction. For each, include the section or line, current wording or chord, proposed wording or chord, status (applied or pending), reason, and direct reference links. For chord entries include the local key and reference key, plus the capo or transposition interval when relevant. If evidence is unavailable, state what could not be verified and include the pages checked when available. Skip a log entry when there are no findings of these kinds.
- In the reply, summarize the edits and unresolved issues, link the references and log when used, and report any verification you could not perform.
