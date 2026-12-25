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
  saved = XMAS, rule = "winter", list = structuredClone(LIST), frame = {}, items = ITEMS, view = "rotation", dataset = {},
  service = () => ({ context: {}, response: { count: 2 } }), fail = {}, reply, globals = {},
} = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = makeIndex("entryA", {
    items,
    frame: { rule, saved, playlist: PLAYLIST, cursor: 2, favorites: [], on_tv: ["a.jpg"], ...frame },
  });
  const hass = makeHass({ display: a.display, full: a.full, service, indexes: { entryA: () => structuredClone(data) } });
  hass.states[a.ids.rotation_rule] = { state: rule, attributes: { full_rule: rule } };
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
  assert.match(style, /\.tile:has\(\.badge\.now\)::after[^{]*\{[^}]*content: ""[^}]*position: absolute[^}]*inset: 0[^}]*border: 3px solid var\(--primary-color\)[^}]*border-radius: inherit[^}]*pointer-events: none/);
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
  assert.match(body(c), /data-act="gallery-expand"[^>]*><svg class="caret"/);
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
  assert.deepEqual(c._savedState(c._rotationKey("snow")), { kind: "edited", name: "Xmas" }, "the link speaks for the index rule only");
  assert.deepEqual(state("winter", XMAS, null), { kind: "saved", name: "Xmas" });
  assert.deepEqual(state("winter, sea", edited, null), { kind: "edited", name: "Xmas" });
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
