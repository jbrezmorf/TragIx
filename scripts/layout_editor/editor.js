import { assignLines, clearance, cropPaddingMm, findPlacement, offsetMm, pageHeightMm } from "./placement.js";

const get = id => document.getElementById(id);
const spreadSelect = get("spread");
const offsetInput = get("offset");
const pageView = get("pages");
const status = get("status");
const save = get("save");
const pageWidthMm = 148.5;

let state;
let positions = {};
let spreadIndex = 0;
let selectedSong;
let surfaces = new Map();
let songIds = [];
let saving = false;

function message(text, error = false) {
  status.textContent = text;
  status.classList.toggle("error", error);
}

function opening() {
  return state.pages.slice(spreadIndex * 2, spreadIndex * 2 + 2);
}

function position(song) {
  return positions[state.songs[song].file] ?? 0;
}

function changed() {
  const files = new Set([...Object.keys(positions), ...Object.keys(state.positions)]);
  return [...files].some(name => JSON.stringify(positions[name] ?? 0) !== JSON.stringify(state.positions[name] ?? 0));
}

function updateControls() {
  get("previous").disabled = spreadIndex === 0;
  get("next").disabled = spreadIndex * 2 + 2 >= state.pages.length;
  save.disabled = saving || (!state.copy_name && !changed());
  get("download").disabled = saving;
  offsetInput.disabled = saving || !selectedSong;
  get("offset-label").textContent = selectedSong ? `Offset for ${state.songs[selectedSong].title}` : "Vertical offset";
  offsetInput.value = selectedSong ? offsetMm(position(selectedSong)).toFixed(2) : "";
  get("reset-song").disabled = saving || !selectedSong || !position(selectedSong);
  get("reset").disabled = saving || !songIds.some(position);
}

function select(song) {
  selectedSong = song;
  for (const { buttons } of surfaces.values()) {
    for (const [id, button] of buttons) {
      button.classList.toggle("selected", id === song);
      button.setAttribute("aria-pressed", String(id === song));
    }
  }
  updateControls();
}

function setOffset(song, wanted, announce = false) {
  const { placement, limited } = findPlacement(song, opening(), state.songs, positions, songIds, wanted);
  const file = state.songs[song].file;
  if (!placement) delete positions[file];
  else positions[file] = placement;
  paintSong(song);
  updateControls();
  if (announce) {
    message(limited
      ? "The song has reached the available space on this spread."
      : changed() ? "Unsaved placements." : "");
  }
}

function paintSong(id) {
  const placement = position(id);
  const song = state.songs[id];
  const assigned = assignLines(song, opening(), placement);
  for (const [physical, surface] of surfaces) {
    const mask = surface.masks.get(id);
    if (mask) mask.element.hidden = !placement;
    const button = surface.buttons.get(id);
    const lines = assigned.filter(item => item.page === physical);
    button.hidden = !lines.length;
    if (!lines.length) continue;
    const slices = [];
    let start = 0;
    while (start < lines.length) {
      let end = start + 1;
      while (end < lines.length && lines[end].line.page === lines[start].line.page) end += 1;
      slices.push(getSlice(id, song.lines, lines[start], lines[end - 1]));
      start = end;
    }
    const top = slices[0].top;
    const height = slices.at(-1).bottom - top;
    button.style.top = `${top * 100}%`;
    button.style.height = `${height * 100}%`;
    button.replaceChildren(...(placement ? slices.map(slice => renderSlice(slice, surface, top, height)) : []));
  }
}

function getSlice(id, lines, first, last) {
  const source = surfaces.get(first.line.page);
  const original = source.masks.get(id);
  const before = lines[first.line.number - 2];
  const after = lines[last.line.number];
  const sourceTop = before?.page === first.line.page
    ? first.line.top - clearance(first.line.top - before.bottom) / 2 : original.top;
  const sourceBottom = after?.page === last.line.page
    ? last.line.bottom + clearance(after.top - last.line.bottom) / 2 : original.bottom;
  const top = first.top + (sourceTop - first.line.top);
  return { source, sourceTop, top, bottom: top + (sourceBottom - sourceTop) };
}

function renderSlice(slice, destination, top, songHeight) {
  const element = document.createElement("span");
  element.className = "slice";
  const height = slice.bottom - slice.top;
  element.style.top = `${(slice.top - top) / songHeight * 100}%`;
  element.style.height = `${height / songHeight * 100}%`;
  element.style.left = `${(destination.page.margin - slice.source.page.margin) / pageWidthMm * 100}%`;
  element.style.backgroundImage = `url("${slice.source.image}")`;
  element.style.backgroundSize = `100% ${100 / height}%`;
  element.style.backgroundPosition = `0 ${100 * slice.sourceTop / (1 - height)}%`;
  return element;
}

function render() {
  const book = state.book ?? "Zbožnej";
  document.title = `${book} layout editor`;
  document.documentElement.dataset.variant = state.variant ?? "zboznej";
  get("book").textContent = book;
  get("edition").textContent = state.edition;
  get("saved-pdf").hidden = Boolean(state.copy_name);
  get("download").hidden = !state.export_name || Boolean(state.copy_name);
  save.textContent = state.copy_name ? "Download PDF copy" : "Save layout";
  const spreads = state.pages.filter((_, index) => index % 2 === 0);
  spreadSelect.replaceChildren(...spreads.map((page, index) =>
    new Option(`Pages ${page.printed}–${page.printed + 1}`, index)));
  spreadSelect.value = String(spreadIndex);
  surfaces = new Map();
  songIds = [...new Set(opening().flatMap(page => page.fragments.map(part => part.song)))];
  pageView.replaceChildren(...opening().map(renderPage));
  for (const id of songIds) paintSong(id);
  select(songIds.includes(selectedSong) ? selectedSong : songIds[0]);
}

function renderPage(page, side) {
  const sheet = document.createElement("div");
  sheet.className = side === 0 ? "page" : "page right";
  const image = document.createElement("img");
  image.className = "page-image";
  image.src = `/page/${page.physical}`;
  image.alt = `${state.book ?? "Zbožnej"} printed page ${page.printed}`;
  image.addEventListener("error", () => message(`Could not display printed page ${page.printed}.`, true));
  sheet.append(image);
  const surface = { page, image: image.src, masks: new Map(), buttons: new Map() };
  surfaces.set(page.physical, surface);

  for (const [i, { song, top, bottom }] of page.fragments.entries()) {
    const padding = cropPaddingMm / pageHeightMm;
    const previous = page.fragments[i - 1];
    const next = page.fragments[i + 1];
    const cropTop = top - (previous ? clearance(top - previous.bottom) / 2 : padding);
    const cropBottom = bottom + (next ? clearance(next.top - bottom) / 2 : padding);
    const mask = document.createElement("div");
    mask.className = "vacated";
    mask.style.top = `${cropTop * 100}%`;
    mask.style.height = `${(cropBottom - cropTop) * 100}%`;
    surface.masks.set(song, { element: mask, top: cropTop, bottom: cropBottom });
    sheet.append(mask);
  }

  for (const song of songIds) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "song";
    button.setAttribute("aria-label", state.songs[song].title);
    button.addEventListener("focus", () => select(song));
    button.addEventListener("click", () => select(song));
    button.addEventListener("pointerdown", event => drag(event, song, sheet, button));
    button.addEventListener("keydown", event => {
      if (saving || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
      event.preventDefault();
      const step = event.shiftKey ? 2 : 0.5;
      setOffset(song, offsetMm(position(song)) + (event.key === "ArrowUp" ? -step : step), true);
      if (button.hidden) [...surfaces.values()].map(item => item.buttons.get(song)).find(item => !item.hidden)?.focus();
    });
    surface.buttons.set(song, button);
    sheet.append(button);
  }
  return sheet;
}

function drag(event, song, sheet, button) {
  if (saving || event.button !== 0) return;
  select(song);
  const start = offsetMm(position(song));
  const height = sheet.getBoundingClientRect().height;
  const startY = event.clientY;
  const pointer = event.pointerId;
  sheet.setPointerCapture(pointer);
  button.classList.add("dragging");

  function move(next) {
    if (next.pointerId === pointer) setOffset(song, start + (next.clientY - startY) * pageHeightMm / height);
  }

  function finish(next) {
    if (next.pointerId !== pointer) return;
    sheet.removeEventListener("pointermove", move);
    sheet.removeEventListener("pointerup", finish);
    sheet.removeEventListener("pointercancel", finish);
    button.classList.remove("dragging");
    const wanted = next.type === "pointercancel" ? start : start + (next.clientY - startY) * pageHeightMm / height;
    setOffset(song, wanted, true);
  }

  sheet.addEventListener("pointermove", move);
  sheet.addEventListener("pointerup", finish);
  sheet.addEventListener("pointercancel", finish);
}

function goTo(index) {
  spreadIndex = index;
  render();
  message(changed() ? "Unsaved placements." : "");
}

get("previous").addEventListener("click", () => goTo(spreadIndex - 1));
get("next").addEventListener("click", () => goTo(spreadIndex + 1));
get("zoom").addEventListener("click", event => {
  const fitWidth = pageView.classList.toggle("fit-width");
  event.currentTarget.textContent = fitWidth ? "Fit spread" : "Fit width";
});
spreadSelect.addEventListener("change", () => goTo(Number(spreadSelect.value)));
function applyOffsetInput() {
  if (selectedSong && offsetInput.value && offsetInput.checkValidity()) {
    setOffset(selectedSong, offsetInput.valueAsNumber, true);
  }
}
offsetInput.addEventListener("change", applyOffsetInput);
offsetInput.addEventListener("keydown", event => {
  if (event.key === "Enter") {
    event.preventDefault();
    applyOffsetInput();
  }
});
get("reset-song").addEventListener("click", () => setOffset(selectedSong, 0, true));
get("reset").addEventListener("click", () => {
  for (const song of songIds) {
    delete positions[state.songs[song].file];
    paintSong(song);
  }
  updateControls();
  message(changed() ? "Unsaved placements." : "");
});
async function saveOrDownload(download) {
  saving = true;
  updateControls();
  const snapshot = { ...positions };
  try {
    const response = await fetch(download ? "/export.pdf" : "/save", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ revision: state.revision, positions: snapshot }),
    });
    if (response.ok && download) {
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = state.export_name ?? state.copy_name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      if (state.copy_name) state.positions = snapshot;
      message("PDF copy sent to your browser’s downloads.");
      return;
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    state = result;
    message("Layout saved.");
  } catch (error) {
    message(error.message, true);
  } finally {
    saving = false;
    updateControls();
  }
}
save.addEventListener("click", () => saveOrDownload(Boolean(state.copy_name)));
get("download").addEventListener("click", () => saveOrDownload(true));
window.addEventListener("beforeunload", event => { if (state && changed()) event.preventDefault(); });

try {
  const response = await fetch("/state");
  state = await response.json();
  positions = { ...state.positions };
  render();
} catch (error) {
  message(error.message, true);
}
