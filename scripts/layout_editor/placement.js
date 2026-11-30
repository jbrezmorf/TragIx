export const pageHeightMm = 210;
export const cropPaddingMm = 0.65;

export function clearance(gap) {
  return Math.min(2 * cropPaddingMm / pageHeightMm, Math.max(0, gap));
}

export function offsetMm(placement) {
  return typeof placement === "number" ? placement : placement.offset_mm;
}

export function assignLines(song, pages, placement) {
  const lines = song.lines;
  if (typeof placement === "number") {
    return lines.map(line => ({ line, page: line.page, top: line.top + placement / pageHeightMm }));
  }
  const cut = placement.left_lines;
  const leftY = lines[0].top + placement.offset_mm / pageHeightMm;
  const rightY = pages[1].top + placement.right_mm / pageHeightMm;
  return lines.map((line, i) => i < cut
    ? { line, page: pages[0].physical, top: leftY + line.logical }
    : { line, page: pages[1].physical, top: rightY + (line.logical - lines[cut].logical) });
}

function availableSpace(pages, songs, positions, ids, selected) {
  const space = pages.map(page => ({ top: page.top, bottom: page.bottom, followed: false }));
  for (const id of ids) {
    if (id === selected) continue;
    const other = songs[id];
    const assigned = assignLines(other, pages, positions[other.file] ?? 0);
    for (const [i, page] of pages.entries()) {
      const lines = assigned.filter(line => line.page === page.physical);
      if (!lines.length) continue;
      const current = page.fragments.find(fragment => fragment.song === selected);
      const baseline = page.fragments.find(fragment => fragment.song === id);
      const pad = 2 * cropPaddingMm / pageHeightMm;
      if (id < selected) {
        const last = lines.at(-1);
        const gap = current && baseline ? clearance(current.top - baseline.bottom) : pad;
        space[i].top = Math.max(space[i].top, last.top + (last.line.bottom - last.line.top) + gap);
      } else {
        const gap = current && baseline ? clearance(baseline.top - current.bottom) : pad;
        space[i].bottom = Math.min(space[i].bottom, lines[0].top - gap);
        space[i].followed = true;
      }
    }
  }
  return space;
}

export function findPlacement(songId, pages, songs, positions, ids, wanted) {
  const song = songs[songId];
  const old = positions[song.file] ?? 0;
  const space = availableSpace(pages, songs, positions, ids, songId);
  const leftPage = pages[0].physical;
  const origCut = song.lines.filter(line => line.page === leftPage).length;
  const tolerance = 0.000001;

  function fits(placement) {
    return assignLines(song, pages, placement).every(({ line, page, top }) => {
      const area = space[page === leftPage ? 0 : 1];
      return top >= area.top - tolerance && top + (line.bottom - line.top) <= area.bottom + tolerance;
    });
  }

  function attempt(delta) {
    if (!delta || !origCut || pages.length < 2) return fits(delta) ? delta : null;
    const lines = song.lines;
    const start = lines[0].top + delta / pageHeightMm;
    if (start < space[0].top - tolerance) return null;
    let cut = 0;
    for (const line of lines) {
      if (start + line.logical + (line.bottom - line.top) > space[0].bottom + tolerance) break;
      cut += 1;
    }
    if (delta > 0) cut = Math.min(cut, origCut);
    if (!cut || (space[0].followed && cut < lines.length)) return null;
    if (cut === lines.length && origCut === lines.length) return fits(delta) ? delta : null;

    let rightMm = 0;
    if (cut < lines.length) {
      if (pages[1].heading) return null;
      const maxTop = space[1].bottom - (lines.at(-1).logical - lines[cut].logical)
        - (lines.at(-1).bottom - lines.at(-1).top);
      if (maxTop < space[1].top - tolerance) return null;
      const oldTop = cut === origCut ? lines[cut].top + delta / pageHeightMm : space[1].top;
      const top = Math.max(space[1].top, Math.min(maxTop, oldTop));
      rightMm = (top - pages[1].top) * pageHeightMm;
    }
    const placement = { offset_mm: delta, left_lines: cut, right_mm: rightMm };
    return fits(placement) ? placement : null;
  }

  const delta = Math.round(wanted * 100) / 100;
  const direct = attempt(delta);
  if (direct !== null) return { placement: direct, limited: false };

  // Stop at the last placement that fits, including on fast pointer moves.
  let valid = Math.round(offsetMm(old) * 100);
  let invalid = Math.round(delta * 100);
  let closest = old;
  while (Math.abs(valid - invalid) > 1) {
    const middle = Math.round((valid + invalid) / 2);
    const placement = attempt(middle / 100);
    if (placement !== null) {
      valid = middle;
      closest = placement;
    } else {
      invalid = middle;
    }
  }
  return { placement: closest, limited: true };
}
