// Current rotation is a normal gallery with a few extras: "now N", one button
// with the saved state, and the "Saved rotations" box that Manage rotation
// also shows. Every gallery shares the tile, the header and the phone rules.

import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = ["a", "b", "c", "d"].map((n) => ({ id: `${n}.jpg`, title: n, tags: ["sea"], thumb: `/thumb/${n}.jpg?authSig=1` }));
const PLAYLIST = ["c.jpg", "gone.jpg", "a.jpg", "b.jpg"]; // cursor 2: a.jpg is on now
const LIST = [{ id: "id-x", name: "Xmas", rule: "winter" }, { id: "id-b", name: "Beach", rule: "sea" }];
const XMAS = { id: "id-x", name: "Xmas", edited: false };

// A card with one view open. A test changes `data` (the index) and `list` (the
// saved rotations) to say what the backend answers next.
async function open({
  saved = XMAS, rule = "winter", entityRule = rule, list = structuredClone(LIST), frame = {}, items = ITEMS, view = "rotation", dataset = {},
  service = () => ({ context: {}, response: { count: 2 } }), fail = {}, reply, globals = {},
} = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = makeIndex("entryA", {
    items,
    frame: { rule, saved, playlist: PLAYLIST, cursor: 2, favorites: [], on_tv: ["a.jpg"], ...frame },
  });
  const hass = makeHass({ display: a.display, full: a.full, service, indexes: { entryA: () => structuredClone(data) } });
  hass.states[a.ids.rotation_rule] = { state: entityRule, attributes: { full_rule: entityRule } };
  const callWS = hass.callWS.bind(hass);
  hass.callWS = async (msg) => {
    if (!msg.type.startsWith(`${DOMAIN}/saved_rotations/`)) return callWS(msg);
    hass.calls.ws.push(msg);
    const op = msg.type.split("/").pop();
    if (reply?.[op]) return reply[op]();
    if (fail[op]) throw fail[op];
    if (op === "delete") list.splice(list.findIndex((item) => item.id === msg.saved_id), 1);
    return structuredClone(op === "save" || op === "update" ? { rotations: list, id: "id-x", followed: [], failed: [] } : list);
  };
  const mounted = await mountCard(hass, {}, { globals });
  const c = mounted.card;
  c._refreshDelay = 0;
  act(c, view, dataset);
  await flush();
  // The saved list writes into the open window's nodes when it arrives. This
  // fake DOM has none, so draw once more for tests that read the markup.
  c._render();
  return { ...mounted, hass, a, data, list, h: hass.calls.services };
}

function act(c, name, dataset = {}) {
  c._onClick({
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

const html = (c) => c.shadowRoot.innerHTML;
const body = (c) => html(c).replace(/<style>[\s\S]*?<\/style>/, "");
const css = (c) => html(c).match(/<style>([\s\S]*?)<\/style>/)[1];
const itemOf = (c, id) => c._index.items.find((item) => item.id === id);

// ---- shared functions ----

test("a playlist name without a photo keeps its place", async () => {
  const { card: c } = await open();
  assert.deepEqual(c._viewItems().map((i) => i.id), PLAYLIST);
  assert.deepEqual(c._viewItems().map((i) => !!i.missing), [false, true, false, false]);
  assert.deepEqual(c._visibleIds(), PLAYLIST);
  assert.equal(c._pageTotal(), 4);
  assert.deepEqual(c._lbOrder(), ["c.jpg", "a.jpg", "b.jpg"], "previous and next skip it");
});

test("one tile function draws a library tile, a movable tile and a name without a photo", async () => {
  const { card: c } = await open();
  const positions = new Map(PLAYLIST.map((name, i) => [name, i]));
  const a = itemOf(c, "a.jpg");
  const base = { onTv: new Set(["a.jpg"]), size: "m", current: "a.jpg" };

  const library = c._tile(a, { ...base, positions: null });
  assert.match(library, /<div class="tile" data-id="a\.jpg" data-foot="photo:tv">/);
  assert.match(library, /class="badge now">Now</);
  assert.doesNotMatch(library, /class="pos"|class="handle"|draggable=|data-pos=/);

  const movable = c._tile(a, { ...base, positions });
  assert.match(movable, /<div class="tile ptile" data-id="a\.jpg" data-pos="2" data-name="a\.jpg" draggable="true" data-foot="photo:tv">\s*<img class="thumb" loading="lazy" draggable="false"/);
  assert.match(movable, /<img class="hi" alt="" decoding="async" draggable="false"/);
  assert.match(movable, /<div class="thead">\s*<span class="pos">3<\/span>\s*<span class="tmid"><span class="badge now">Now<\/span><\/span>\s*<span class="handle"/);

  const gone = c._tile({ id: "gone.jpg", name: "gone.jpg", tags: [], missing: true }, { ...base, positions });
  assert.match(gone, /data-pos="1"/);
  assert.match(gone, /data-foot="missing:"/);
  assert.match(gone, /<div class="missing">gone\.jpg<\/div>/);
  assert.match(gone, /<span class="pos">2<\/span>/);
  assert.doesNotMatch(gone, /<img|data-act="open-photo"|data-act="fav"|data-act="tv"/);
});

test("the tile context is read once per pass", async () => {
  const { card: c } = await open({ view: "all" });
  const context = c._tileContext();
  assert.equal(context.positions, null);
  assert.equal(context.current, "a.jpg");
  assert.equal(context.onTv.has("a.jpg"), true);
  assert.match(context.size, /^[sm]$/);
});

test("the drop-down button and its box have one form", async () => {
  const { card: c } = await open({ view: "all" });
  assert.match(c._disclosureButton("saved", "Saved rotations", true),
    /^<button class="pill" data-act="manager-panel" data-pane="saved" aria-controls="manager-saved" aria-expanded="true">Saved rotations.*<\/button>$/);
  assert.match(c._disclosureButton("tags", "Edit tags", false, "photo-tag-edit"),
    /^<button class="pill" data-act="photo-tag-edit" data-pane="tags" aria-controls="manager-tags" aria-expanded="false">Edit tags/);
  assert.match(c._disclosurePane("tags", "Edit tags", false, "<i>x</i>"),
    /^<section id="manager-tags" class="manager-pane" aria-label="Edit tags" hidden>\s*<i>x<\/i>\s*<\/section>$/);
  assert.doesNotMatch(c._disclosurePane("tags", "Edit tags", true, "<i>x</i>"), / hidden/);
});

// ---- the tiles of every gallery ----

test("every gallery frames the current photo above the sharp preview and shortens badges on narrow tiles", async () => {
  const { card: c } = await open({ view: "all" });
  const style = css(c);
  assert.match(style, /\.tile:is\(:has\(\.badge\.now\), \.drop\)::after \{[^}]*content: ""[^}]*position: absolute[^}]*inset: 0[^}]*border: 3px solid var\(--primary-color\)[^}]*border-radius: inherit[^}]*pointer-events: none/);
  // The frame is the tile's last layer, so it lies above the 960 px image.
  assert.doesNotMatch(style.match(/\.tile img\.hi \{[^}]*\}/)[0], /z-index/);
  assert.match(style, /\.tfoot \{[^}]*container-type: inline-size/);
  assert.match(style, /@container \(max-width: 124px\) \{[\s\S]*?\.badge\.tv::after \{[^}]*content: "TV"[\s\S]*?\.badge\.cached::after \{[^}]*content: "HA"/);
  assert.match(body(c), /class="badge tv"[^>]*>Cached TV</);
});

// ---- one header for every gallery ----

test("every gallery shows the count right of its title", async () => {
  for (const [view, dataset] of [["all"], ["favs"], ["tag", { tag: "sea" }]]) {
    const { card: c } = await open({ view, dataset });
    assert.match(body(c), /<div class="panel-head whead gallery-head sized">/, view);
    assert.match(body(c), /<span class="heading" title="([^"]*)"><strong>\1<\/strong>\s*<span class="muted count">\d+ artworks<\/span><\/span>/, view);
    assert.doesNotMatch(body(c), /sized plain/, view);
  }
});

test("the close sign and the arrows are drawn", async () => {
  const { card: c } = await open({ view: "tag", dataset: { tag: "sea" } });
  assert.match(body(c), /data-act="close"[^>]*><svg viewBox="5 5 14 14"/);
  assert.match(body(c), /data-act="gallery-expand"[^>]*>Edit rotation<svg class="caret"/);
  assert.doesNotMatch(body(c), /✕|▾|▴/);
  assert.match(c._disclosureButton("saved", "Saved rotations", true), /Saved rotations<svg class="caret"[^\n]*<\/svg><\/button>$/);
  assert.match(css(c), /\[aria-expanded="true"\] > \.caret \{ rotate: 180deg; \}/);
  assert.doesNotMatch(c._patchGalleryDraft.toString(), /textContent = open/, "a patch leaves the drawn arrow");
});

test("one set of phone rules for every gallery header", async () => {
  const { card: c } = await open({ view: "all" });
  const phone = css(c).split("@media (max-width: 600px) {")[1];
  for (const rule of [
    /\.panel-head\.sized \{ gap: 12px 8px; margin: 0; padding: 0 0 12px; \}/,
    /\.sized \.close \{[^}]*width: 36px; height: 36px/,
    /\.sized \.gallery-split button \{[^}]*min-height: 44px/,
    /\.sized \.psize \{[^}]*height: 44px/,
    /\.sized \.sort \{[^}]*height: 44px/,
    /\.sized \.gallery-split:has\(\[aria-expanded\]\) \{ flex-basis: 100%; \}/,
    /\.sized ~ \.scroll \{ padding-top: 12px; \}/,
  ]) assert.match(phone, rule);
  assert.doesNotMatch(css(c), /gallery-expand|\.plain\b/);
});

// ---- the saved state, and the box in Manage rotation ----

const box = (c) => (body(c).match(/<section id="manager-saved"[\s\S]*?<!-- \/saved -->/) || [""])[0];
const row = (c, name) => box(c).split('<div class="srow">').find((part) => part.includes(`<strong class="sname">${name}<`)) || "";
const managerStatus = (c) => body(c).match(/<div class="manager-status"[^>]*>(.*?)<\/div>/)?.[1] ?? "";

test("one saved state for both windows", async () => {
  const { card: c } = await open();
  const state = (rule, saved, list = LIST) => {
    Object.assign(c._index.frame, { rule, saved });
    c._saved = list;
    return c._savedState();
  };
  const edited = { ...XMAS, edited: true };
  assert.deepEqual(state("winter", XMAS), { kind: "saved", name: "Xmas" });
  assert.deepEqual(state("Winter", null), { kind: "saved", name: "Xmas" }, "the meaning counts, not the spelling");
  assert.deepEqual(state("winter, sea", edited), { kind: "edited", name: "Xmas" });
  assert.deepEqual(state("snow", null), { kind: "none", name: "" });
  const twice = [{ id: "id-a", name: "A", rule: "winter" }, ...LIST];
  assert.deepEqual(state("Winter", edited, twice), { kind: "saved", name: "Xmas" }, "the linked one before the first");
  assert.deepEqual(state("winter", { ...XMAS, name: "Renamed" }), { kind: "saved", name: "Renamed" }, "the list is old");
  // Another frame's Update changed Xmas and this frame followed: new index, old list.
  assert.deepEqual(state("winter, sea", XMAS), { kind: "saved", name: "Xmas" });
  assert.deepEqual(c._savedState(c._rotationKey("snow")), { kind: "none", name: "" }, "an unedited link says nothing about another rule");
  assert.deepEqual(state("winter", XMAS, null), { kind: "saved", name: "Xmas" });
  assert.deepEqual(state("winter, sea", edited, null), { kind: "edited", name: "Xmas" });
  assert.deepEqual(c._savedState(c._rotationKey("snow")), { kind: "edited", name: "Xmas" }, "the link itself says edited");
  assert.deepEqual(state("snow", null, null), { kind: "unknown", name: "" });
  assert.deepEqual(state("snow", null, [{ name: "No id", rule: "snow" }]), { kind: "saved", name: "No id" });
});

test("Manage rotation offers Update only without unapplied edits, and its status line says edited", async () => {
  const { card: c } = await open({ view: "builder", saved: { ...XMAS, edited: true }, rule: "winter, sea" });
  assert.match(box(c), /data-act="rot-update"[^>]*>Update Xmas</);
  assert.match(box(c), /data-act="saved-save"[^>]*>.*Save as new…</);
  assert.match(box(c), /Apply a saved rule to this frame\./);
  assert.doesNotMatch(box(c), /Plays |is not saved/);
  assert.match(managerStatus(c), /Current rotation · Xmas, edited/);
  act(c, "b-inc", { tag: "sea" });
  assert.doesNotMatch(box(c), /rot-update/, "Update would save the rule that plays, not the edits");
  c._saved = null;
  c._render();
  assert.equal(managerStatus(c), "");
});

test("a rule entity older than the index does not make a saved rotation edited", async () => {
  const { card: c } = await open({ view: "builder", saved: { ...XMAS, name: "Beach", id: "id-b" }, rule: "sea", entityRule: "snow" });
  assert.deepEqual(c._savedState(), { kind: "saved", name: "Beach" }, "Current rotation reads the index");
  assert.doesNotMatch(managerStatus(c), /, edited/);
  assert.doesNotMatch(box(c), /rot-update|[Ee]dited on this frame/);
});

test("a row has three named buttons and no menu", async () => {
  const { card: c } = await open({ view: "builder" });
  const beach = row(c, "Beach");
  assert.match(beach, /data-act="saved-switch" data-name="Beach" aria-label="Apply Beach to this frame"/);
  assert.match(beach, /data-act="saved-rename" data-name="Beach" aria-label="Rename Beach"[^>]*>.*<span class="wide-only"> Rename<\/span>/);
  assert.match(beach, /data-act="saved-delete" data-name="Beach" aria-label="Delete Beach"/);
  assert.doesNotMatch(box(c), /manager-overflow|data-compact|manager-actions/);
  assert.match(row(c, "Xmas"), /<svg class="saved-sign saved"[\s\S]*?Applied to this frame/);
});

test("the box has its look outside Manage rotation", async () => {
  const { card: c } = await open({ view: "all" });
  assert.match(css(c), /\.panel\.window > \.manager-pane \{ flex: none; box-sizing: border-box; max-height: 60%; overflow: auto; margin-bottom: 10px; \}/);
  assert.match(css(c), /\.panel\.window \{\s*--rotation-padding: 22px;/);
  assert.match(css(c), /:is\(\.builder, \.manager-pane\) \.pill \{/);
  assert.match(css(c), /\.builder \.manager-pane \{ margin: 0; padding: 0; border: 0; \}/);
  assert.doesNotMatch(css(c), /\.applied-check/);
});

// ---- Current rotation ----

const head = (c) => (body(c).match(/<div class="panel-head whead gallery-head sized">[\s\S]*?<\/div>/) || [""])[0];
const numbers = (c) => [...body(c).matchAll(/<span class="pos">(\d+)<\/span>/g)].map((m) => Number(m[1]));
const ws = (hass, op) => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/saved_rotations/${op}`);
const EDITED = { saved: { ...XMAS, edited: true }, rule: "winter, sea" };

function tileClick(c, id) {
  c._onClick({
    target: {
      closest: (s) => (s === ".tile" ? { dataset: { id } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

function countRenders(c) {
  const seen = { n: 0 };
  const render = c._render.bind(c);
  c._render = (...args) => { seen.n += 1; render(...args); };
  return seen;
}

// The nodes of the open Current rotation view, so that `_update()` patches in
// place. `nodes` and `lists` add or replace selectors.
function patchable(c, nodes = {}, lists = {}) {
  const tiles = c._viewItems().map((item) => ({
    dataset: { foot: item.missing ? "missing:" : "photo:" },
    querySelector: (s) => (s === ".thead" || s === ".tfoot" ? { innerHTML: "" } : null),
    classList: { toggle() {} },
  }));
  const all = {
    ".panel.viewer .grid": {},
    ".panel.viewer .panel-head .count": { textContent: "" },
    ".panel.viewer .whead .saved-label": { innerHTML: "old" },
    ...(c._nowText() ? { ".panel.viewer .now-link": { textContent: "" } } : {}),
    ".status": { textContent: "" },
    ...nodes,
  };
  c.shadowRoot.querySelector = (s) => all[s] || null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.viewer .grid .tile" ? tiles : lists[s] || []);
  return { nodes: all, label: all[".panel.viewer .whead .saved-label"], now: all[".panel.viewer .now-link"] };
}

const STATE_BUTTONS = '.panel.window button[data-pane="saved"]';

// The open box as a node whose repaint drops the focus, as a browser does,
// and the state button, which takes a focus that has no other place.
function fakeBox(c) {
  const f = { focused: null, next: [], attrs: {}, inside: { tagName: "BUTTON", dataset: { act: "saved-switch", name: "Beach" } } };
  f.button = (dataset) => ({
    tagName: "BUTTON", dataset, tabIndex: 0, getClientRects: () => [1],
    focus() { f.focused = this; c.shadowRoot.activeElement = this; },
  });
  f.stateButton = f.button({ act: "manager-panel", pane: "saved" });
  let text = c._savedMarkup; // from the last render
  f.panel = {
    hidden: true,
    scrollTop: 0,
    contains: (el) => !!el && (el === f.inside || f.next.includes(el)),
    querySelectorAll: () => f.next,
    get innerHTML() { return text; },
    set innerHTML(value) { text = value; c.shadowRoot.activeElement = null; },
  };
  return f;
}

test("Current rotation is a gallery with sizes and without a sort menu", async () => {
  const { card: c } = await open();
  const parts = ["<strong>Current rotation</strong>", 'class="muted count">4 artworks<', 'class="playing"', 'class="gallery-split"', 'data-act="pl-shuffle"', 'class="psize"'];
  const at = parts.map((part) => head(c).indexOf(part));
  assert.ok(at.every((i, n) => i > (at[n - 1] ?? -1)), `in this order: ${at}`);
  assert.doesNotMatch(body(c), /<select class="sort"|rothead|reorder-hint|rot-actions|rot-notes/);
  assert.doesNotMatch(box(c), /manager-overflow/);
  assert.equal(c._sortFor(), null);
  act(c, "preview-size", { size: "l" });
  assert.match(body(c), /<div class="grid ps-l">/);
  assert.equal(body(c).match(/class="hi"/g).length, 3);
  assert.equal(body(c).match(/draggable="true"/g).length, 4);
});

test("Previous and Next are joined, Shuffle stands alone, all drawn", async () => {
  const { card: c } = await open();
  assert.match(head(c), /<span class="gallery-split">\s*<button data-act="pl-previous" title="Previous" aria-label="Previous"><svg[^>]*>.*?<\/svg><span class="long">Previous<\/span><\/button>\s*<button data-act="pl-next" title="Next" aria-label="Next"><span class="long">Next<\/span><svg[^>]*>.*?<\/svg><\/button>\s*<\/span>\s*<span class="gallery-split"><button data-act="pl-shuffle" title="Shuffle, keeping the current item first" aria-label="Shuffle"><svg[^>]*>.*?<\/svg><span class="long">Shuffle<\/span><\/button><\/span>/);
  assert.doesNotMatch(head(c), /⏮|⏭|⤮/);
  assert.match(css(c), /\.gallery-split button:not\(:first-child\) \{ border-inline-start: 1px solid var\(--text-primary-color\); \}/);
  assert.match(css(c), /\.gallery-split button \{[^}]*min-width: 44px/);
});

test("the state button says what is saved and opens the box", async () => {
  const label = async (options) => head((await open(options)).card);
  const { card: c } = await open();
  assert.match(head(c), /<button class="pill" data-act="manager-panel" data-pane="saved" aria-controls="manager-saved" aria-expanded="false"><span class="saved-label">.*<\/span><svg class="caret"/);
  assert.match(head(c), /<svg class="saved-sign saved"[^>]*>.*<\/svg><span>Saved: Xmas<\/span>/);
  assert.match(await label({ saved: null, rule: "Winter" }), /<svg class="saved-sign saved"[^>]*>.*<\/svg><span>Saved: Xmas<\/span>/);
  assert.match(await label(EDITED), /saved-sign edited.*<span>Xmas<\/span><i>, edited<\/i>/);
  assert.match(await label({ saved: null, rule: "snow" }), /saved-sign none.*<span>Not saved<\/span>/);
  assert.match(body(c), /<section id="manager-saved" class="manager-pane" aria-label="Saved rotations" hidden>/);
  act(c, "manager-panel", { pane: "saved" });
  assert.match(head(c), /data-pane="saved"[^>]*aria-expanded="true"/);
  assert.match(body(c), /<section id="manager-saved" class="manager-pane" aria-label="Saved rotations">/);
  assert.equal(c._nav.cur.pane, "saved");
  assert.doesNotMatch(box(c), /Matches edits|Apply a saved rule/);
  act(c, "manager-panel", { pane: "saved" });
  assert.match(body(c), /aria-label="Saved rotations" hidden>/);
});

test("the view reads the list once, each opening of the box once more, and nothing calls a service", async () => {
  const { card: c, hass, h } = await open();
  const reads = async (action, dataset, count) => {
    act(c, action, dataset);
    await flush();
    assert.equal(ws(hass, "list").length, count, `${action} ${JSON.stringify(dataset)}`);
    assert.deepEqual(h, []);
  };
  assert.equal(ws(hass, "list").length, 1);
  await reads("preview-size", { size: "s" }, 1);
  await reads("preview-size", { size: "l" }, 1);
  await reads("manager-panel", { pane: "saved" }, 2);
  await reads("manager-panel", { pane: "saved" }, 2);
  c._savedOk = "old message";
  await reads("manager-panel", { pane: "saved" }, 3);
  assert.doesNotMatch(box(c), /old message/);
});

test("a late or failed saved list shows no wrong state", async () => {
  const late = async (options) => {
    let answer;
    const waiting = new Promise((resolve) => { answer = () => resolve(structuredClone(LIST)); });
    return { ...(await open({ ...options, reply: { list: () => waiting } })), answer };
  };
  const { card: c, answer } = await late();
  assert.match(head(c), /<span>Saved: Xmas<\/span>/);
  const renders = countRenders(c);
  answer();
  await flush();
  assert.equal(renders.n, 0, "the arrival writes into the window, it does not draw the photos again");
  assert.equal(c._rotHeadKey, c._rotationHeadKey());

  const { card: unlinked } = await late({ saved: null });
  assert.match(head(unlinked), /<span class="saved-label"><span>Saved rotations<\/span><\/span>/);
  assert.doesNotMatch(head(unlinked), /saved-sign/);
  const { card: edited } = await late(EDITED);
  assert.match(head(edited), /<span>Xmas<\/span><i>, edited<\/i>/);

  const { card: failed } = await open({ saved: null, fail: { list: { code: "not_loaded", message: "x" } } });
  assert.match(head(failed), /<span>Saved rotations<\/span>/);
  assert.match(box(failed), /class="warn">The Art Library is not ready yet/);
});

test('a change elsewhere patches the button, "now" and the open box, and keeps the focus', async () => {
  const { card: c } = await open();
  act(c, "manager-panel", { pane: "saved" });
  await flush();
  const f = fakeBox(c);
  const { label, now } = patchable(c, { "#manager-saved": f.panel }, { [STATE_BUTTONS]: [f.stateButton] });
  const renders = countRenders(c);

  c.shadowRoot.activeElement = f.inside;
  f.next = [f.button({ act: "saved-switch", name: "Beach" })];
  c._index.frame.saved = { ...XMAS, name: "Renamed" };
  c._index.frame.cursor = 3;
  c._update();
  assert.equal(renders.n, 0);
  assert.match(label.innerHTML, /Saved: Renamed/);
  assert.equal(now.textContent, "now\u00a04");
  assert.match(f.panel.innerHTML, /Plays the saved rotation <b>Renamed<\/b>/);
  assert.equal(f.focused, f.next[0], "the same button in the new row");

  let writes = 0;
  const text = label.innerHTML;
  Object.defineProperty(label, "innerHTML", { configurable: true, get: () => text, set: () => { writes += 1; } });
  c._update();
  assert.equal(writes, 0);
  Object.defineProperty(label, "innerHTML", { configurable: true, writable: true, value: text });

  // The focused row is renamed, then deleted, on another dashboard.
  for (const [next, list] of [
    [[f.button({ act: "saved-switch", name: "Shore" })], [LIST[0], { ...LIST[1], name: "Shore" }]],
    [[], [LIST[0]]],
  ]) {
    f.focused = null;
    f.next = next;
    c.shadowRoot.activeElement = f.inside;
    c._saved = list;
    c._paintSavedPanel();
    assert.equal(f.focused, f.stateButton);
  }

  // A repaint of the box brings the number up to date too.
  c._index.frame.cursor = 0;
  c._paintSavedPanel();
  assert.equal(now.textContent, "now\u00a01");

  // The index is newer than the rule entity: button and box both follow it.
  c._saved = structuredClone(LIST);
  c._index.frame.saved = { id: "id-b", name: "Beach", edited: false };
  c._index.frame.rule = "sea";
  assert.equal(c._appliedRule(), "winter", "the entity still has the old rule");
  c._update();
  assert.equal(renders.n, 0);
  assert.match(label.innerHTML, /Saved: Beach/);
  assert.match(f.panel.innerHTML, /Plays the saved rotation <b>Beach<\/b>/);
  assert.doesNotMatch(f.panel.innerHTML, /<b>Xmas<\/b>/);
});

test("a change elsewhere keeps a typed name", async () => {
  const { card: c } = await open();
  act(c, "rot-save");
  c._onSavedInput({ target: { value: "Co", classList: { contains: (name) => name === "saved-name" } } });
  c._index.frame.cursor = 3;
  c._update();
  assert.match(box(c), /class="saved-name"[^>]*value="Co"/);
});

test("the open box survives Back and a fresh view starts closed", async () => {
  const { card: c } = await open();
  act(c, "manager-panel", { pane: "saved" });
  tileClick(c, "a.jpg");
  act(c, "nav-back");
  assert.equal(c._nav.cur.pane, "saved");
  assert.doesNotMatch(body(c), /aria-label="Saved rotations" hidden/);
  act(c, "close");
  act(c, "rotation");
  assert.match(body(c), /aria-label="Saved rotations" hidden/);
});

test("questions and messages show in the box", async () => {
  const { card: c, h } = await open();
  act(c, "rot-save");
  assert.equal(c._nav.cur.pane, "saved");
  assert.match(box(c), /class="sdialog"[\s\S]*Save the current rotation as/);
  act(c, "saved-cancel");
  act(c, "saved-delete", { name: "Beach" });
  assert.match(box(c), /Delete the saved rotation “Beach”\?/);
  act(c, "saved-cancel");
  act(c, "saved-switch", { name: "Beach" });
  await flush();
  assert.match(box(c), /class="ok">Switched to Beach/);
  assert.deepEqual(h.filter((call) => call.service === "set_rule").map((call) => call.data.saved_link), ["id-b"]);
});

test("numbers, a name without a photo, and the empty cases", async () => {
  const { card: c } = await open();
  assert.deepEqual(numbers(c), [1, 2, 3, 4]);
  const second = body(c).split('<div class="tile ptile"')[2];
  assert.match(second, /data-pos="1"/);
  assert.match(second, /<div class="missing">gone\.jpg<\/div>/);
  assert.doesNotMatch(second, /<button/);
  tileClick(c, "gone.jpg");
  assert.equal(c._lightbox, null);
  assert.match(css(c), /\.grid\.ps-l \.missing \{[^}]*box-sizing: border-box/, "the padding is part of the 16:9 shape");

  const { card: empty } = await open({ frame: { playlist: [] } });
  assert.match(body(empty), /Nothing here yet\./);
  assert.match(head(empty), /0 artworks</);
  assert.doesNotMatch(head(empty), /now-link/);
  const { card: library } = await open({ frame: { playlist: [] }, items: [] });
  assert.match(body(library), /No artworks yet/);
  for (const cursor of [9, null]) {
    const { card: idle } = await open({ frame: { cursor } });
    assert.doesNotMatch(body(idle), /now-link|badge now/, `cursor ${cursor}`);
  }
});

test('the phone header of Current rotation has three rows, and "now" is underlined text', async () => {
  const { card: c } = await open();
  const style = css(c);
  const phone = style.split("@media (max-width: 600px) {")[1];
  assert.match(phone, /\.playing \{ order: 2; flex: 1 0 100%; justify-content: space-between; \}/);
  assert.match(phone, /\.playing \.pill \{ height: 44px; \}/);
  assert.match(style, /\.now-link \{[^}]*padding: 0; border: 0; background: none;[^}]*text-decoration: underline/);
  assert.match(style, /\.now-link::after \{[^}]*height: 44px/);
  assert.match(style, /\.now-link:focus-visible \{[^}]*outline: 2px solid/);
  assert.match(style, /\.saved-label > span \{[^}]*text-overflow: ellipsis/);
  assert.match(style, /\.playing \.pill \{[^}]*max-width: 300px/);
  // `.now` alone would also hit the Now badge.
  assert.equal((style.match(/\.now\b(?!-)/g) || []).length, (style.match(/\.badge\.now\b(?!-)/g) || []).length);
});

test("a photo that leaves the library, or comes back, gets its other tile", async () => {
  const { card: c } = await open();
  patchable(c);
  const renders = countRenders(c);
  c._update();
  assert.equal(renders.n, 0);
  const items = c._index.items;
  c._index = { ...c._index, items: items.filter((item) => item.id !== "b.jpg") };
  c._update();
  assert.equal(renders.n, 1);
  assert.match(body(c), /<div class="missing">b\.jpg<\/div>/);
  patchable(c);
  c._index = { ...c._index, items };
  c._update();
  assert.equal(renders.n, 2);
  assert.match(body(c), /data-id="b\.jpg"[^>]*>\s*<img/);
});

test("opening, closing, a question and its answer repaint the box and leave the photos", async () => {
  const fail = { save: { code: "not_loaded", message: "x" }, rename: { code: "name_exists", message: "x" } };
  const { card: c, hass } = await open({ fail });
  const f = fakeBox(c);
  const toggle = { setAttribute(name, value) { f.attrs[name] = value; } };
  const { nodes } = patchable(c, {
    "#manager-saved": f.panel,
    '.panel.viewer [data-pane="saved"]': toggle,
    ".panel.window": { contains: (el) => !!el, querySelector: () => null },
  }, { [STATE_BUTTONS]: [f.stateButton] });
  const renders = countRenders(c);
  const step = async (action, dataset) => {
    act(c, action, dataset);
    await flush();
    assert.equal(renders.n, 0, action);
  };

  await step("manager-panel", { pane: "saved" });
  assert.equal(f.panel.hidden, false);
  assert.equal(f.attrs["aria-expanded"], "true");
  assert.match(f.panel.innerHTML, /<h2>Saved rotations<\/h2>/);
  await step("saved-delete", { name: "Beach" });
  assert.match(f.panel.innerHTML, /Delete the saved rotation “Beach”\?/);
  await step("saved-cancel");
  assert.doesNotMatch(f.panel.innerHTML, /sdialog/);

  await step("rot-save");
  c._savedDialog.value = "Cosy";
  await step("saved-ok");
  assert.match(f.panel.innerHTML, /class="warn">The Art Library is not ready yet/);

  // The OK button goes with its question: the state button takes the focus.
  await step("saved-delete", { name: "Beach" });
  f.inside = { tagName: "BUTTON", dataset: { act: "saved-ok" } };
  c.shadowRoot.activeElement = f.inside;
  await step("saved-ok");
  assert.deepEqual(ws(hass, "delete").map((m) => m.saved_id), ["id-b"]);
  assert.match(f.panel.innerHTML, /class="ok">Deleted Beach/);
  assert.equal(f.focused, f.stateButton);

  // A taken or an invalid name keeps the question, with the focus in its field.
  const field = { value: "Taken", focus() { f.focused = this; c.shadowRoot.activeElement = this; }, setSelectionRange() {} };
  for (const code of ["name_exists", "name_invalid"]) {
    fail.rename.code = code;
    await step("saved-rename", { name: "Xmas" });
    c._savedDialog.value = "Taken";
    c.shadowRoot.activeElement = f.inside;
    f.focused = null;
    act(c, "saved-ok");
    nodes[".saved-name"] = field;
    await flush();
    assert.equal(renders.n, 0, code);
    assert.equal(c._savedDialog.kind, "rename");
    assert.match(f.panel.innerHTML, /class="sdialog"[\s\S]*class="warn"/);
    assert.equal(f.focused, field, code);
    delete nodes[".saved-name"];
    await step("saved-cancel");
  }

  const reads = ws(hass, "list").length;
  await step("manager-panel", { pane: "saved" });
  assert.equal(f.panel.hidden, true);
  assert.equal(f.attrs["aria-expanded"], "false");
  assert.equal(ws(hass, "list").length, reads);
});

test("Manage rotation still renders in full", async () => {
  const { card: c, hass } = await open({ view: "builder" });
  const f = fakeBox(c);
  patchable(c, { "#manager-saved": f.panel, '.panel.viewer [data-pane="saved"]': { setAttribute() {} } });
  const renders = countRenders(c);
  const reads = ws(hass, "list").length;
  act(c, "manager-panel", { pane: "saved" });
  assert.equal(renders.n, 1);
  act(c, "saved-delete", { name: "Beach" });
  assert.equal(renders.n, 2);
  act(c, "saved-cancel");
  assert.equal(renders.n, 3);
  await flush();
  assert.equal(ws(hass, "list").length, reads);
});

test("a change of the saved list on another dashboard shows when the box opens", async () => {
  // No link: the rule equals Xmas, so its delete does not change this frame's index.
  const { card: c, hass, list } = await open({ saved: null });
  assert.match(head(c), /Saved: Xmas/);
  list.splice(0, 1);
  c._update();
  assert.match(head(c), /Saved: Xmas/);
  assert.equal(ws(hass, "list").length, 1);
  act(c, "manager-panel", { pane: "saved" });
  await flush();
  assert.equal(ws(hass, "list").length, 2);
  assert.deepEqual(c._savedState(), { kind: "none", name: "" });
  c._render();
  assert.match(head(c), /<span>Not saved<\/span>/);
  assert.doesNotMatch(box(c), /data-name="Xmas"/);

  // With a link the index says so, and the list is read again at once.
  const linked = await open();
  linked.list.splice(0, 1);
  linked.data.frame.saved = null;
  await linked.card._load();
  await flush();
  assert.equal(ws(linked.hass, "list").length, 2);
  assert.equal(linked.card._savedState().kind, "none");
});

// ---- "now N" ----

const names = (n) => Array.from({ length: n }, (_, i) => `p${String(i).padStart(3, "0")}.jpg`);
const photos = (n) => names(n).map((id) => ({ id, title: id, tags: ["sea"], thumb: `/thumb/${id}?authSig=1` }));

async function openLong(options = {}) {
  const opened = await open({
    items: photos(300), frame: { playlist: names(300), cursor: 100 },
    globals: { window: { getComputedStyle: () => ({ rowGap: "8px" }) } }, ...options,
  });
  const c = opened.card;
  const focus = [];
  const scroll = { scrollTop: 500, getBoundingClientRect: () => ({ top: 100, height: 600 }) };
  const tile = {
    dataset: { id: "p100.jpg" }, parentNode: {},
    getBoundingClientRect: () => ({ top: 2000, height: 120 }),
    closest: (s) => (s === ".scroll" ? scroll : null),
    querySelector: (s) => (s === ".tile-open" ? { focus: (options) => focus.push(options) } : null),
  };
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.viewer .tile" ? [tile] : []);
  return { ...opened, c, scroll, focus };
}

test('"now N" loads the photo\'s page and the next one, and stops with a whole row at the top', async () => {
  const { c, h, scroll } = await openLong();
  assert.equal(c._visible, 120, "the view opens with the pages up to the current photo");
  act(c, "show-current");
  assert.equal(c._visible, 180);
  assert.equal(scroll.scrollTop, 2136);
  assert.equal(c._scroll.view, 2136);
  act(c, "show-current");
  assert.equal(c._visible, 180);
  assert.deepEqual(h, []);
});

test("the focus goes to the photo only from the keyboard", async () => {
  const { c, focus } = await openLong();
  const click = (detail) => c._onClick({
    detail,
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act: "show-current" } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
  click(1);
  assert.deepEqual(focus, []);
  click(0);
  assert.deepEqual(focus, [{ preventScroll: true }]);
});

test('without a current photo "now" does nothing', async () => {
  const { card: c } = await open({ frame: { cursor: null } });
  const visible = c._visible;
  assert.doesNotThrow(() => act(c, "show-current"));
  assert.equal(c._visible, visible);
  const { card: all } = await open({ view: "all" });
  assert.doesNotMatch(body(all), /now-link/);
});

// ---- a question gives the list and the focus back ----

// The box and the window around it as nodes. `f.buttons` are the buttons that
// the next lookup finds.
async function openQuestion(options = {}) {
  const opened = await open(options);
  const c = opened.card;
  if (!c._builder) act(c, "manager-panel", { pane: "saved" });
  await flush();
  const f = { focused: null, state: [] };
  f.button = (dataset) => ({
    dataset, disabled: false, tabIndex: 0, getClientRects: () => [1],
    focus() { f.focused = this; },
  });
  f.pane = { scrollTop: 640 };
  f.manager = { scrollTop: 300 };
  f.other = f.button({ act: "saved-switch", name: "Beach" });
  f.opener = f.button({ act: "saved-rename", name: "Beach" });
  f.buttons = [f.other, f.opener];
  c.shadowRoot.querySelector = (s) => (s === "#manager-saved" ? f.pane : s === ".bgrid.scroll" && c._builder ? f.manager : null);
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.window button[data-act]" ? f.buttons : s === STATE_BUTTONS ? f.state : []);
  return { ...opened, c, f };
}

test("Cancel puts the list back and the focus on the button that asked", async () => {
  const { c, f } = await openQuestion();
  act(c, "saved-rename", { name: "Beach" });
  assert.deepEqual(c._savedDialog.from, { act: "saved-rename", name: "Beach", top: 640 });
  assert.equal(f.pane.scrollTop, 0);
  act(c, "saved-cancel");
  assert.equal(c._savedDialog, null);
  assert.equal(f.pane.scrollTop, 640);
  assert.equal(f.focused, f.opener);

  // Another row's button while a question is open.
  const del = f.button({ act: "saved-delete", name: "Xmas" });
  f.buttons.push(del);
  act(c, "saved-rename", { name: "Beach" });
  f.pane.scrollTop = 200;
  act(c, "saved-delete", { name: "Xmas" });
  assert.equal(c._savedDialog.kind, "delete");
  assert.deepEqual(c._savedDialog.from, { act: "saved-delete", name: "Xmas", top: 200 });
  act(c, "saved-cancel");
  assert.equal(f.focused, del);
  assert.equal(f.pane.scrollTop, 200);
});

test("Escape does the same, also after a live change meanwhile", async () => {
  const { c, f } = await openQuestion();
  act(c, "saved-rename", { name: "Beach" });
  c._index.frame.cursor = 3;
  c._update();
  c._render();
  const escape = {
    key: "Escape",
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    composedPath: () => [{ tagName: "BUTTON" }],
  };
  c._onWindowKey(escape);
  assert.equal(escape.defaultPrevented, true);
  assert.equal(f.pane.scrollTop, 640);
  assert.equal(f.focused, f.opener);
  assert.equal(c._view, Object.getPrototypeOf(c).constructor.ROTATION_VIEW);
});

test("when the row is gone the focus goes to the button of the box", async () => {
  const { c, f } = await openQuestion();
  act(c, "saved-rename", { name: "Beach" });
  f.buttons = [f.other];
  f.state = [f.button({ act: "manager-panel", pane: "saved" })];
  act(c, "saved-cancel");
  assert.equal(f.focused, f.state[0]);

  // Manage rotation has "Save as…" in its status line too, before the box.
  const manager = await openQuestion({ view: "builder", fail: { save: { code: "name_exists", message: "x" } } });
  const m = manager.f;
  const statusSave = m.button({ act: "saved-save" });
  const boxSave = m.button({ act: "saved-save" });
  m.buttons = [statusSave, m.other, boxSave];
  act(manager.c, "saved-save");
  assert.equal(m.manager.scrollTop, 0);
  manager.c._savedDialog.value = "Xmas";
  act(manager.c, "saved-ok");
  await flush();
  assert.equal(manager.c._savedDialog.kind, "overwrite");
  assert.equal(manager.c._savedDialog.from.act, "saved-save");
  act(manager.c, "saved-cancel");
  assert.equal(m.manager.scrollTop, 300);
  assert.equal(m.focused, boxSave);
});

test("the box keeps its place through a render and goes to the top for a message", async () => {
  const { c, f } = await openQuestion();
  f.pane.scrollTop = 300;
  c._captureScrolls();
  assert.equal(c._nav.cur.savedScrollTop, 300);
  f.pane = { ...f.pane, scrollTop: 0 };
  c._afterWindow();
  assert.equal(f.pane.scrollTop, 300);
  act(c, "saved-switch", { name: "Beach" });
  await flush();
  assert.equal(f.pane.scrollTop, 0);
});

async function applyBeach(options = {}) {
  const { card: c } = await open({ items: photos(130), frame: { playlist: names(130), cursor: 0 }, ...options });
  act(c, "manager-panel", { pane: "saved" });
  await flush();
  const scroll = { scrollTop: 900 };
  c.shadowRoot.querySelector = (s) => (s === ".panel.viewer .scroll" ? scroll : null);
  c._visible = 120;
  c._scroll.view = 900;
  act(c, "saved-switch", { name: "Beach" });
  await flush();
  assert.equal(c._nav.cur.pane, "saved");
  return { text: html(c), at: [c._visible, c._scroll.view, scroll.scrollTop] };
}

test("Apply starts the new rotation at the top and leaves the box open", async () => {
  const { text, at } = await applyBeach();
  assert.deepEqual(at, [60, 0, 0]);
  assert.match(text, /Switched to Beach/);
});

test("a failed Apply moves nothing", async () => {
  const { text, at } = await applyBeach({ service: () => ({ context: {}, response: { error: "boom" } }) });
  assert.deepEqual(at, [120, 900, 900]);
  assert.match(text, /boom/);
});

test("no second tile function, no dead action and no CSS of the old view is left", async () => {
  const { card: c } = await open();
  const proto = Object.getPrototypeOf(c);
  for (const name of ["_playlistTile", "_ptileHeadInner", "_libHeadInner", "_tileFoot", "_rotationState", "_startDeleteLinked"]) {
    assert.equal(typeof proto[name], "undefined", name);
  }
  assert.doesNotMatch(proto._onClick.toString(), /rot-delete|rot-save-new/);
  assert.doesNotMatch(html(c), /rot-delete|rot-save-new/);
  assert.equal(typeof proto._reloadLink, "function");
  assert.equal(proto._tileFootInner.length, 2);
  assert.doesNotMatch(css(c), /\.ptile\.current|\.reorder-hint|\.rothead|\.rot-actions|\.rot-notes/);
  assert.match(css(c), /\.ptile \.missing \{ cursor: grab; \}/);
});

// ---- moving a photo with a finger ----

// A touch drag of the first tile. The card's 16 ms timers wait in `t.timers`
// until `t.step()`; `t.under` is the tile below the finger.
async function touchDrag(options = {}) {
  const timers = [];
  const opened = await open({
    ...options,
    globals: {
      setTimeout(fn, ms) {
        if (ms !== 16) return setTimeout(fn, ms);
        const timer = { fn, ms };
        timers.push(timer);
        return timer;
      },
      clearTimeout(timer) {
        const i = timers.indexOf(timer);
        if (i >= 0) timers.splice(i, 1); else clearTimeout(timer);
      },
    },
  });
  const c = opened.card;
  const root = c.shadowRoot;
  const tile = (pos) => {
    const classes = new Set();
    return {
      dataset: { pos: String(pos), name: c._playlist()[pos] }, isConnected: true, classes,
      classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) },
    };
  };
  const t = { timers, under: null, scroll: { scrollTop: 100, getBoundingClientRect: () => ({ top: 100, bottom: 700 }) } };
  t.tiles = c._playlist().map((name, pos) => tile(pos));
  root.querySelector = (s) => (s === ".panel.viewer .scroll" ? t.scroll : null);
  root.elementFromPoint = () => ({ closest: (s) => (s === ".ptile" ? t.under : null) });
  const send = (type, clientY, extra = {}) =>
    root.dispatch(type, { target: null, pointerType: "touch", clientX: 50, clientY, preventDefault() {}, ...extra });
  t.start = () => send("pointerdown", 400, {
    target: { closest: (s) => (s === ".ptile" ? t.tiles[0] : s === ".handle" ? {} : null) },
  });
  t.move = (y, extra) => send("pointermove", y, extra);
  t.end = (type = "pointerup") => send(type, 400);
  t.step = () => timers.shift().fn();
  t.start();
  return { ...opened, c, t };
}

test("a finger near an edge scrolls the list, in the middle it does not", async () => {
  const { t } = await touchDrag();
  const at = [690, 110, 400, 1000].map((y) => {
    t.move(y);
    t.step();
    return t.scroll.scrollTop;
  });
  assert.deepEqual(at, [113.5, 100, 100, 116], "below the list it is as fast as at its edge");
});

test("the tile under the finger is framed, one at a time, and the frame goes at the drop", async () => {
  const { t, hass } = await touchDrag();
  const [, first, second] = t.tiles;
  const framed = () => t.tiles.filter((tile) => tile.classes.has("drop"));
  t.under = first;
  t.move(400);
  t.step();
  assert.deepEqual(framed(), [first]);
  t.under = second;
  t.step();
  assert.deepEqual(framed(), [second]);
  t.end();
  await flush();
  assert.deepEqual(framed(), []);
  assert.deepEqual(hass.calls.services.filter((call) => call.service === "playlist_move").map((call) => call.data),
    [{ name: "c.jpg", index: 2 }]);
});

test("scrolling stops when the drag ends, is canceled, the tile is gone or the card detaches", async () => {
  const ends = {
    drop: ({ t }) => t.end(),
    cancel: ({ t }) => t.end("pointercancel"),
    gone: ({ c, t }) => { c._drag.tile.isConnected = false; t.step(); },
    detach: ({ c }) => c.disconnectedCallback(),
  };
  for (const [name, end] of Object.entries(ends)) {
    const drag = await touchDrag();
    const { c, t } = drag;
    t.move(690);
    const late = t.timers[0].fn;
    end(drag);
    assert.equal(c._drag, null, name);
    late();
    assert.equal(t.scroll.scrollTop, 100, name);
    assert.deepEqual(t.timers, [], name);
  }
});

test("one timer per drag; a mouse sets none", async () => {
  const { c, t } = await touchDrag();
  const mouse = { pointerType: "mouse" };
  t.move(690, mouse);
  assert.equal(t.timers.length, 0);
  assert.deepEqual([c._drag.x, c._drag.y], [undefined, undefined]);
  for (let i = 0; i < 3; i += 1) t.move(400);
  assert.equal(t.timers.length, 1);
  t.move(690, mouse);
  assert.equal(c._drag.y, 400);
  t.step();
  assert.equal(t.scroll.scrollTop, 100);
  t.end("pointercancel");

  c.shadowRoot.dispatch("dragstart", {
    target: { closest: (s) => (s === ".ptile" ? t.tiles[0] : null) },
    dataTransfer: { setData() {} }, preventDefault() {},
  });
  assert.equal(c._drag.name, "c.jpg");
  t.move(690, mouse);
  assert.equal(t.timers.length, 0);
});

test("a live update waits for the drop; a lost release frees the card after a minute", async () => {
  const { c, t } = await touchDrag();
  t.move(400);
  const before = html(c);
  c._index.frame.on_tv = ["b.jpg"];
  c._update();
  c._render();
  assert.equal(html(c), before);
  t.end();
  assert.notEqual(html(c), before);

  // Only a moving finger or a scrolling list keeps the drag alive.
  t.start();
  const age = () => Date.now() - c._drag.at;
  c._drag.at = 1;
  t.move(690);
  assert.ok(age() < 1000);
  c._drag.at = 1;
  t.step();
  assert.ok(age() < 1000);
  c._drag.at = 1;
  c._drag.y = 400;
  t.step();
  assert.equal(c._drag.at, 1);
  t.scroll = { ...t.scroll, get scrollTop() { return 900; }, set scrollTop(value) {} };
  c._drag.y = 690;
  t.under = t.tiles[1];
  t.step();
  assert.equal(c._drag.at, 1, "the end of the list");
  assert.equal(c._holdRender(), false);
  assert.equal(c._drag, null);
  t.step();
  assert.deepEqual(t.timers, []);
  assert.equal(t.under.classes.size, 0);
});

test("the page loader still appends movable tiles during the drag", async () => {
  const { c } = await touchDrag({ items: photos(130), frame: { playlist: names(130), cursor: 0 } });
  let added = "";
  const nodes = { ".panel.viewer .grid": { insertAdjacentHTML: (where, text) => { added += text; } }, ".panel.viewer .pageend": {} };
  c.shadowRoot.querySelector = (s) => nodes[s] || null;
  c.shadowRoot.querySelectorAll = () => [];
  assert.equal(c._loadNextPage(), true);
  assert.match(added, /<div class="tile ptile" data-id="p060\.jpg" data-pos="60"/);
});

// ---- answers that arrive late ----

test("a failed action says so also when the box was closed before the answer", async () => {
  const run = async (op, close, start) => {
    let answer;
    const waiting = new Promise((resolve, reject) => { answer = () => reject({ code: "not_loaded", message: "x" }); });
    const { card: c } = await open({ ...EDITED, reply: { [op]: () => waiting } });
    act(c, "manager-panel", { pane: "saved" });
    start(c);
    if (close) act(c, "manager-panel", { pane: "saved" });
    answer();
    await flush();
    return { status: c._status || "", text: box(c) };
  };
  const ask = (action, dataset, value) => (c) => {
    act(c, action, dataset);
    if (value) c._savedDialog.value = value;
    act(c, "saved-ok");
  };
  for (const [op, start] of Object.entries({
    update: (c) => act(c, "rot-update"),
    save: ask("rot-save", {}, "Cosy"),
    rename: ask("saved-rename", { name: "Beach" }, "Shore"),
    delete: ask("saved-delete", { name: "Beach" }),
  })) {
    const closed = await run(op, true, start);
    assert.match(closed.status, /The Art Library is not ready yet/, op);
    const shown = await run(op, false, start);
    assert.match(shown.text, /class="warn">The Art Library is not ready yet/, op);
    assert.equal(shown.status, "", `${op}: the open box says it already`);
  }
});

test("a repaint without a change leaves the buttons, so a press on one is not lost", async () => {
  const { card: c, list } = await open();
  const f = fakeBox(c);
  let writes = 0;
  const count = (node) => {
    let text = "";
    Object.defineProperty(node, "innerHTML", { configurable: true, get: () => text, set: (value) => { text = value; writes += 1; } });
    return node;
  };
  patchable(c, { "#manager-saved": count(f.panel), ".panel.viewer .whead .saved-label": count({}) });
  await c._loadSaved();
  assert.equal(writes, 0, "the reply has the list that is on the screen");
  list[1].name = "Shore";
  await c._loadSaved();
  assert.equal(writes, 1, "the box, not the label");
  assert.match(f.panel.innerHTML, /Shore/);
});

test("the box is written again after Apply in Manage rotation changed its buttons", async () => {
  const { card: c } = await open({ view: "builder" });
  const f = fakeBox(c);
  const control = () => ({ querySelector: () => null });
  const draft = { querySelector: control };
  const apply = { disabled: false };
  c.shadowRoot.querySelector = (s) => ({ "#manager-saved": f.panel, ".builder .rotation-draft": draft })[s] || null;
  c.shadowRoot.querySelectorAll = (s) => (s.includes("saved-switch") ? [apply] : []);
  c._applying = true;
  assert.equal(c._patchManagerApply(), true);
  assert.equal(apply.disabled, true);
  c._applying = false;
  f.panel.innerHTML = "with a disabled button";
  c._paintSavedPanel();
  assert.match(f.panel.innerHTML, /<h2>Saved rotations<\/h2>/, "the disabled button must not stay");
});

test("names and titles are escaped in the box and in the gallery header", async () => {
  const name = `<b>"x"`;
  const { card: c } = await open({ saved: { ...XMAS, name } });
  assert.match(box(c), /Plays the saved rotation <b>&lt;b&gt;&quot;x&quot;<\/b>\./);
  assert.doesNotMatch(body(c), /<b>"x"/);
  const { card: gallery } = await open({ view: "tag", dataset: { tag: name } });
  assert.match(head(gallery), /<span class="heading" title="&lt;b&gt;&quot;x&quot;"><strong>&lt;b&gt;&quot;x&quot;<\/strong>/);
});

test("the names of a playlist stay visible when the library is empty", async () => {
  const { card: c } = await open({ items: [] });
  const view = body(c).slice(body(c).indexOf('class="panel-head'));
  assert.match(head(c), /4 artworks</);
  assert.equal(view.match(/<div class="missing">/g)?.length, 4);
  assert.doesNotMatch(view, /No artworks yet/);
});
