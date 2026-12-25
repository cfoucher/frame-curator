// 2.1.0: step through photos in the popup (‹ ›, ← →, swipe), Escape closes.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", tags: ["sea"] },
  { id: "b.jpg", title: "b", tags: ["sea", "sun"] },
  { id: "c.jpg", title: "c <x>", tags: ["sun"] },
  { id: "d.jpg", title: "d", tags: ["sea"] },
  { id: "e.jpg", title: "e", tags: ["sea"], width: 3000, height: 2160, crop: { kind: "crop", window: [0, 0, 1, 0.78] } },
];

async function card() {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: {
      entryA: makeIndex("entryA", {
        items: ITEMS,
        frame: { playlist: ["d.jpg", "missing.jpg", "b.jpg", "a.jpg"], cursor: 0, favorites: ["c.jpg", "a.jpg"], crop_edit: true, fit: "smart" },
      }),
    },
  });
  const { card: c } = await mountCard(hass);
  return c;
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

function tileClick(c, id) {
  c._onClick({
    target: {
      closest: (s) => (s === ".tile" ? { dataset: { id } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

const shown = (c) => c._lightbox && c._lightbox.id;

test("playlist view: play order, missing names skipped, ends disabled, position shown", async () => {
  const c = await card();
  act(c, "rotation");
  tileClick(c, "d.jpg");
  assert.deepEqual(c._lbList, ["d.jpg", "b.jpg", "a.jpg"]);
  let html = c._lightboxHtml();
  assert.match(html, /class="lbpos">1 \/ 3</);
  assert.match(html, /data-act="lb-prev"[^>]*disabled/);
  assert.doesNotMatch(html, /data-act="lb-next"[^>]*disabled/);
  act(c, "lb-next");
  assert.equal(shown(c), "b.jpg");
  act(c, "lb-next");
  assert.equal(shown(c), "a.jpg");
  html = c._lightboxHtml();
  assert.match(html, /class="lbpos">3 \/ 3</);
  assert.match(html, /data-act="lb-next"[^>]*disabled/);
  act(c, "lb-next"); // no wrap
  assert.equal(shown(c), "a.jpg");
  act(c, "lb-prev");
  assert.equal(shown(c), "b.jpg");
});

test("tag, favourites and All views step in their rendered order", async () => {
  const c = await card();
  act(c, "tag", { tag: "sea" });
  tileClick(c, "b.jpg");
  assert.deepEqual(c._lbList, ["a.jpg", "b.jpg", "d.jpg", "e.jpg"]);
  assert.match(c._lightboxHtml(), /class="lbpos">2 \/ 4</);
  c._back();
  act(c, "favs");
  tileClick(c, "c.jpg");
  assert.deepEqual(c._lbList, ["a.jpg", "c.jpg"]);
  act(c, "lb-prev");
  assert.equal(shown(c), "a.jpg");
  // The title is escaped on a stepped-to item too.
  act(c, "lb-next");
  assert.match(c._lightboxHtml(), /c &lt;x&gt;/);
  c._back();
  act(c, "all");
  tileClick(c, "a.jpg");
  assert.deepEqual(c._lbList, ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"]);
});

test("stepping replaces the contents in place and keeps the popup open", async () => {
  const c = await card();
  act(c, "all");
  tileClick(c, "d.jpg");
  // An unsaved crop on the item being left is discarded.
  c._cropEdit = { id: "d.jpg", window: [0, 0, 1, 0.5] };
  act(c, "lb-next");
  assert.equal(shown(c), "e.jpg");
  assert.equal(c._cropEdit, null);
  const html = c._lightboxHtml();
  assert.match(html, /alt="e"/);
  assert.match(html, /class="cropwin"/, "the crop overlay follows the item");
  assert.match(html, /data-act="fav" data-id="e\.jpg"/);
  assert.equal(c._scrollLock, true);
  // Neighbours are preloaded with the URLs the popup uses.
  assert.deepEqual(c._preloaded, ["/full/d.jpg"]);
});

function key(c, name, path = []) {
  const event = {
    key: name,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    composedPath: () => path,
  };
  c._onWindowKey(event);
  return event;
}

test("arrow keys step, Escape closes, keys in the crop editor or a field do not step", async () => {
  const c = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  assert.equal(c._keysBound, true, "listens for keys while open");
  key(c, "ArrowRight");
  assert.equal(shown(c), "c.jpg");
  key(c, "ArrowLeft");
  assert.equal(shown(c), "b.jpg");
  const cropwin = { classList: { contains: (k) => k === "cropwin" } };
  key(c, "ArrowRight", [cropwin]);
  assert.equal(shown(c), "b.jpg", "the crop editor uses the arrows to nudge");
  key(c, "ArrowRight", [{ tagName: "INPUT", classList: { contains: () => false } }]);
  assert.equal(shown(c), "b.jpg");
  // 3.4.0: Escape acts as Back: to the grid the picture came from, then closed.
  const esc = key(c, "Escape");
  assert.ok(esc.defaultPrevented);
  assert.equal(c._lightbox, null);
  assert.equal(c._view, c.constructor.ALL_VIEW, "back on the grid");
  key(c, "ArrowRight"); // a grid: the arrows do not open a picture
  assert.equal(c._lightbox, null);
  key(c, "Escape");
  assert.equal(c._view, null);
  assert.equal(c._keysBound, false, "the listener goes with the window");
  key(c, "ArrowRight"); // closed: nothing happens
  assert.equal(c._lightbox, null);
});

function touch(c, type, points, target) {
  const list = points.map(([x, y]) => ({ clientX: x, clientY: y }));
  const event = { target, touches: type === "touchend" ? [] : list, changedTouches: list, preventDefault() {}, cancelable: true };
  c.shadowRoot.dispatch(type, event);
}

function inPopup(cls = "big") {
  const el = { classList: { contains: (k) => k === cls } };
  el.closest = (s) => (s === ".panel.light" ? {} : s === ".cropwin" ? (cls === "cropwin" ? el : null) : null);
  el.parentElement = null;
  return el;
}

test("a horizontal single-finger swipe steps; short, vertical, multi-touch and crop swipes do not", async () => {
  const c = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  const img = inPopup();
  // Left swipe of 80 px: next.
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchend", [[220, 210]], img);
  assert.equal(shown(c), "c.jpg");
  // Right swipe: previous.
  touch(c, "touchstart", [[200, 200]], img);
  touch(c, "touchend", [[290, 190]], img);
  assert.equal(shown(c), "b.jpg");
  // Too short (40 px), and more vertical than horizontal: nothing.
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchend", [[260, 200]], img);
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchend", [[230, 320]], img);
  assert.equal(shown(c), "b.jpg");
  // A pinch (two touches at any point) cancels the swipe.
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchmove", [[280, 200], [100, 100]], img);
  touch(c, "touchend", [[150, 200]], img);
  assert.equal(shown(c), "b.jpg");
  touch(c, "touchstart", [[300, 200], [100, 100]], img);
  touch(c, "touchend", [[150, 200]], img);
  assert.equal(shown(c), "b.jpg");
  // Inside the crop editor: never a swipe.
  const crop = inPopup("cropwin");
  touch(c, "touchstart", [[300, 200]], crop);
  touch(c, "touchend", [[150, 200]], crop);
  assert.equal(shown(c), "b.jpg");
  // During a crop drag: never a swipe.
  c._cropDrag = { at: Date.now(), start: [0, 0, 1, 1] };
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchend", [[150, 200]], img);
  c._cropDrag = null;
  assert.equal(shown(c), "b.jpg");
});

test("a swipe while the page is zoomed does not step", async () => {
  const c = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  c._zoomed = () => true;
  const img = inPopup();
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchend", [[150, 200]], img);
  assert.equal(shown(c), "b.jpg");
});

test("a swipe on the group tabs moves the tabs and does not step", async () => {
  const c = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  const strip = inPopup();
  const closest = strip.closest;
  strip.closest = (s) => (s === ".group-strip" ? strip : closest(s));
  touch(c, "touchstart", [[300, 200]], strip);
  touch(c, "touchend", [[150, 200]], strip);
  assert.equal(shown(c), "b.jpg");
  const img = inPopup();
  touch(c, "touchstart", [[300, 200]], img);
  touch(c, "touchend", [[150, 200]], img);
  assert.equal(shown(c), "c.jpg", "a swipe on the photo still steps");
});

test("the nav buttons sit in a stage around the image", async () => {
  const c = await card();
  act(c, "all");
  tileClick(c, "c.jpg");
  const html = c._lightboxHtml();
  assert.match(html, /<div class="lbstage">\s*<button class="lbnav prev"[^>]*data-act="lb-prev"[^>]*aria-label="Previous photo"/);
  assert.match(html, /<button class="lbnav next"[^>]*data-act="lb-next"[^>]*aria-label="Next photo"/);
  assert.match(c.shadowRoot.innerHTML, /\.lbnav \{[^}]*width: 48px; height: 48px/);
});
