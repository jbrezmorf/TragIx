#!/usr/bin/env python3
"""Generate plan.md for the canonical songs and optionally execute it."""

import argparse
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "plan.md"
SKILL = ".agents/skills/review-song-source/SKILL.md"
VARIANTS = ("nezboznej", "zboznej")
TASK = re.compile(r"^- \[([ x])\] (`[^\n]+` — .+?)((?: — (?:Reviewed|Evidence limited): .+)?)$")
HEADER = """# Song source review plan

Review all canonical `.txt` sources in both songbooks, across all editions.
The paths below are the review targets. Titles are taken from the `N:` headers.

For each row, use the [review-song-source skill]({skill}) with the file
and title. Compare lyrics against opened online references and transpose
matching chord charts to the local key. Apply only supported corrections,
verify the song and follow the Nezbožnej changelog instructions. Append
uncertain lyric findings and chord fixes to `song-review-log.md`.

Check off a row after the actual source search and comparison attempt.
Record a short result and direct source links in that row. Mark limited
evidence explicitly. Leave rows pending if the review could not run.

Run or resume with `python3 scripts/plan_song_reviews.py --run`.
"""


def inventory():
    sections = {}
    for variant in VARIANTS:
        rows = []
        for path in sorted((ROOT / variant / "songs").glob("*.txt")):
            titles = [
                line[2:].strip()
                for line in path.read_text(encoding="utf-8-sig").splitlines()
                if line.startswith("N:")
            ]
            if not titles or not all(titles) or len(titles) != len(set(titles)):
                raise ValueError(f"{path.relative_to(ROOT)} has missing or ambiguous song titles")
            rows.extend(f"`{path.relative_to(ROOT).as_posix()}` — {title}" for title in titles)
        sections[variant] = rows
    return sections


def create_plan(sections):
    text = HEADER.format(skill=SKILL)
    for variant, rows in sections.items():
        text += f"\n## {variant} ({len(rows)})\n\n"
        text += "".join(f"- [ ] {row}\n" for row in rows)
    # Resume existing plans without clearing review results.
    if not PLAN.exists():
        PLAN.write_text(text, encoding="utf-8")


def pending_tasks(sections):
    expected = [row for rows in sections.values() for row in rows]
    tasks = [
        match.groups()
        for line in PLAN.read_text(encoding="utf-8").splitlines()
        if (match := TASK.fullmatch(line))
    ]
    if [row for _, row, _ in tasks] != expected:
        raise ValueError("plan.md rows do not match the canonical song inventory")
    if any((status == "x") != bool(result) for status, _, result in tasks):
        raise ValueError("Each checked plan.md row must have a review result")
    return [row for status, row, _ in tasks if status == " "]


def run_reviews(sections, batch_size):
    pending = pending_tasks(sections)
    total = sum(map(len, sections.values()))
    retries = 0
    while pending:
        batch = pending[:batch_size]
        prompt = (
            f"Execute the assigned rows from the repository's plan.md. Read AGENTS.md "
            f"and use the $review-song-source skill at {SKILL} for EACH row below. "
            "Use live web searches and open matching references for lyrics and chords. "
            "Work through every assigned row, one at a time. Follow the skill's edit, "
            "verification, changelog, and shared log rules. Only modify the assigned "
            "song sources, song-review-log.md, the applicable changelog, and the assigned "
            "plan.md rows. After each actual review attempt, change its row to [x], "
            "preserve the path and title verbatim, and append ' — Reviewed: ' or "
            "' — Evidence limited: ' plus a brief result and direct Markdown source links. "
            "Leave a row unchecked if web access itself fails. Omit extended lyric quotes. "
            "Do not touch other plan rows or start other sessions.\n\n"
            + "\n".join(f"- {row}" for row in batch)
        )
        print(f"{total - len(pending)}/{total} reviewed. Starting {len(batch)} songs.", flush=True)
        try:
            subprocess.run(
                ["codex", "exec", "--ephemeral", "--sandbox", "workspace-write", "--color", "never",
                 "-c", 'web_search="live"', prompt],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                timeout=60 * 25,
                check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            print(f"Review batch ended early: {error}", file=sys.stderr, flush=True)

        updated = pending_tasks(sections)
        if set(pending).difference(updated).difference(batch) or set(updated).difference(pending):
            raise ValueError("A review batch changed progress outside its assigned rows")
        if updated == pending:
            retries += 1
            if retries == 2:
                raise RuntimeError("Two review attempts made no progress. Pending rows remain in plan.md.")
        else:
            retries = 0
        pending = updated

    print(f"{total}/{total} reviews recorded in plan.md.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="execute and resume pending reviews")
    parser.add_argument("--batch-size", type=int, default=8, help="songs per Codex session")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be at least one")
    try:
        sections = inventory()
        create_plan(sections)
        if args.run:
            run_reviews(sections, args.batch_size)
        else:
            pending = pending_tasks(sections)
            print(f"{len(pending)} pending reviews in {PLAN.relative_to(ROOT)}.")
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
