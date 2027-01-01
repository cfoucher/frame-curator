// 3.4.0: one window for every view (grids, a picture, the builder), with a
// view history: Back and Forward like a browser, × clears it, Escape and the
// browser's back button act as Back, a dashboard tap starts a fresh history.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, loadCard, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", tags: ["sea"] },
  { id: "b.jpg", title: "b", tags: ["sea", "winter"] },
  { id: "c.jpg", title: "c", tags: ["winter"] },
  { id: "d.jpg", title: "d", tags: ["sea"] },
];

function hassWith(items = ITEMS, frame = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  return makeHass({
    display: a.display,
    full: a.full,
    indexes: { entryA: makeIndex("entryA", { items, frame: { playlist: ["c.jpg", "a.jpg"], cursor: 0, favorites: [], ...frame } }) },
  });
}

async function card(options = {}) {
  const mounted = await mountCard(hassWith(options.items), {}, options.load || {});
  return mounted;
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

// The new group button stands in the open editor: open it first.
function addTag(c) {
  if (!c._galleryExpanded()) act(c, "gallery-expand");
  act(c, "gallery-add");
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

function key(c, name) {
  const event = {
    key: name,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    composedPath: () => [],
  };
  c._onWindowKey(event);
  return event;
}

// The current view in short: "grid:all", "grid:fav", "grid:rotation" (the
// built-in views), "grid:<tag>", "picture:b.jpg", "builder", or null.
const builtIn = (c, view) => ({
  [c.constructor.ALL_VIEW]: "all",
  [c.constructor.FAV_VIEW]: "fav",
  [c.constructor.ROTATION_VIEW]: "rotation",
})[view];
const where = (c) => {
  const cur = c._nav.cur;
  if (!cur) return null;
  if (cur.kind === "grid") return `grid:${builtIn(c, cur.view) || cur.view}`;
  if (cur.kind === "picture") return `picture:${cur.id}`;
  return cur.kind;
};

const navButton = (html, name) => (html.match(new RegExp(`<button[^>]*data-act="${name}"[^>]*>`)) || [""])[0];

function plainWindow() {
  return {
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); },
  };
}

// Another card's fire-dom-event request, as HA delivers it.
async function request(win, spec) {
  for (const fn of [...(win.listeners["ll-custom"] || [])]) fn({ type: "ll-custom", detail: { action: "fire-dom-event", frame_curator: spec } });
  await flush();
}

const backButton = (c) => navButton(c.shadowRoot.innerHTML, "nav-back");

test("past the history limit the mark moves to the new first view, and the arrow still closes", async () => {
  const win = plainWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  const deeper = (from, to) => { for (let i = from; i < to; i += 1) act(c, "open-tag", { tag: i % 2 ? "sea" : "winter" }); };
  const marks = () => c._nav.back.map((entry) => entry.external === true);
  await request(win, { open: "a.jpg" });
  const root = c._nav.cur;
  deeper(0, 50);
  assert.equal(c._nav.back.length, 50);
  assert.equal(c._nav.back[0], root);
  deeper(50, 51); // the 51st step drops the root
  assert.equal(c._nav.back.length, 50);
  assert.equal(c._nav.back.includes(root), false);
  assert.deepEqual(marks(), [true, ...Array(49).fill(false)], "the mark moves to the new bottom entry");
  deeper(51, 52); // and moves again on the next drop
  assert.deepEqual(marks(), [true, ...Array(49).fill(false)]);
  assert.equal("external" in c._nav.cur, false);
  assert.match(backButton(c), /title="Back" aria-label="Back"/);
  for (let i = 0; i < 50; i += 1) act(c, "nav-back");
  assert.deepEqual(c._nav.back, []);
  assert.equal(where(c), "grid:sea");
  assert.equal(c._nav.cur.external, true);
  assert.doesNotMatch(backButton(c), /disabled/);
  assert.match(backButton(c), /title="Close this window" aria-label="Close this window"/);
  act(c, "nav-back");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: null }, "the arrow still closes the window");
  // An ordinary window past the limit gains no mark.
  act(c, "all");
  deeper(0, 52);
  assert.equal(c._nav.back.some((entry) => "external" in entry), false);
  for (let i = 0; i < 50; i += 1) act(c, "nav-back");
  assert.match(backButton(c), /disabled/);
});

test("tags literally named all and fav open their own grids, not All or Favorites", async () => {
  const items = [
    { id: "a.jpg", title: "a", tags: ["all"] },
    { id: "b.jpg", title: "b", tags: ["fav"] },
    { id: "c.jpg", title: "c", tags: ["sea"] },
  ];
  const { card: c } = await mountCard(hassWith(items, { favorites: ["c.jpg"] }));
  const ids = () => c._viewItems().map((i) => i.id).sort();
  act(c, "tag", { tag: "all" });
  assert.equal(c._view, "all");
  assert.deepEqual(ids(), ["a.jpg"], "the tag all: only its pictures");
  assert.doesNotMatch(c.shadowRoot.innerHTML, /class="chip active" data-act="all"/, "the All chip is not lit");
  act(c, "open-tag", { tag: "fav" });
  assert.equal(c._view, "fav");
  assert.deepEqual(ids(), ["b.jpg"], "the tag fav: only its pictures, not the favourites");
  // The built-in views are still themselves.
  act(c, "all");
  assert.notEqual(c._view, "all");
  assert.deepEqual(ids(), ["a.jpg", "b.jpg", "c.jpg"]);
  assert.match(c.shadowRoot.innerHTML, /class="chip active" data-act="all"/);
  act(c, "favs");
  assert.notEqual(c._view, "fav");
  assert.deepEqual(ids(), ["c.jpg"]);
  // Back returns to the tag grid, still the tag.
  act(c, "close");
  act(c, "tag", { tag: "fav" });
  tileClick(c, "b.jpg");
  act(c, "nav-back");
  assert.deepEqual(ids(), ["b.jpg"]);
});

test("Back and Forward walk the history in order; the buttons are disabled at the ends", async () => {
  const { card: c } = await card();
  act(c, "all");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: { kind: "grid", view: c.constructor.ALL_VIEW, visible: 60, scrollTop: 0 } });
  let html = c.shadowRoot.innerHTML;
  assert.match(navButton(html, "nav-back"), /disabled/);
  assert.match(navButton(html, "nav-fwd"), /disabled/);

  tileClick(c, "b.jpg");
  assert.equal(where(c), "picture:b.jpg");
  assert.deepEqual(c._nav.cur, { kind: "picture", id: "b.jpg", list: ["a.jpg", "b.jpg", "c.jpg", "d.jpg"] });
  act(c, "open-tag", { tag: "winter" });
  assert.equal(where(c), "grid:winter");
  html = c.shadowRoot.innerHTML;
  assert.doesNotMatch(navButton(html, "nav-back"), /disabled/);
  assert.match(navButton(html, "nav-fwd"), /disabled/);

  act(c, "nav-back");
  assert.equal(where(c), "picture:b.jpg");
  assert.equal(c._lightbox.id, "b.jpg");
  html = c.shadowRoot.innerHTML;
  assert.doesNotMatch(navButton(html, "nav-back"), /disabled/);
  assert.doesNotMatch(navButton(html, "nav-fwd"), /disabled/);
  act(c, "nav-back");
  assert.equal(where(c), "grid:all");
  assert.equal(c._lightbox, null);
  assert.equal(c._view, c.constructor.ALL_VIEW);
  assert.match(navButton(c.shadowRoot.innerHTML, "nav-back"), /disabled/);
  act(c, "nav-back"); // nowhere to go: stays
  assert.equal(where(c), "grid:all");

  act(c, "nav-fwd");
  assert.equal(where(c), "picture:b.jpg");
  act(c, "nav-fwd");
  assert.equal(where(c), "grid:winter");
  assert.equal(c._view, "winter");
  assert.match(navButton(c.shadowRoot.innerHTML, "nav-fwd"), /disabled/);
  act(c, "nav-fwd"); // nowhere to go: stays
  assert.equal(where(c), "grid:winter");
  assert.equal(c._nav.back.length, 2);
});

test("opening a new view after going back drops the forward history", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  act(c, "open-tag", { tag: "sea" });
  act(c, "nav-back");
  act(c, "nav-back");
  assert.equal(c._nav.fwd.length, 2);
  tileClick(c, "d.jpg");
  assert.equal(where(c), "picture:d.jpg");
  assert.deepEqual(c._nav.fwd, []);
  assert.match(navButton(c.shadowRoot.innerHTML, "nav-fwd"), /disabled/);
  act(c, "nav-back");
  assert.equal(where(c), "grid:all");
});

function library(count) {
  const items = [];
  for (let i = 0; i < count; i += 1) {
    const at = new Date(Date.UTC(2026, 0, 1) - i * 60000).toISOString();
    items.push({ id: `img${String(i).padStart(4, "0")}.jpg`, title: `img${i}`, tags: ["land"], processed_at: at });
  }
  return items;
}

const tiles = (html) => (html.match(/<div class="tile[ "]/g) || []).length;

test("Back restores a grid's scroll position and loaded count", async () => {
  const { card: c } = await card({ items: library(300) });
  // The grid's live DOM: its scroll box, grid and end line.
  const dom = {
    scroll: { scrollTop: 0 },
    grid: { insertAdjacentHTML() {} },
    end: { innerHTML: "" },
  };
  const map = { ".panel.viewer .scroll": dom.scroll, ".panel.viewer .grid": dom.grid, ".panel.viewer .pageend": dom.end };
  c.shadowRoot.querySelector = (s) => map[s] || null;
  act(c, "all");
  act(c, "more");
  act(c, "more");
  assert.equal(c._visible, 180);
  dom.scroll.scrollTop = 2400; // the user scrolled deep
  tileClick(c, "img0150.jpg");
  assert.deepEqual(c._nav.back, [{ kind: "grid", view: c.constructor.ALL_VIEW, visible: 180, scrollTop: 2400 }]);
  dom.scroll.scrollTop = 0; // the picture view replaced the grid
  act(c, "nav-back");
  assert.equal(where(c), "grid:all");
  assert.equal(c._visible, 180, "the loaded count is back");
  assert.equal(tiles(c.shadowRoot.innerHTML), 180, "every loaded tile is rendered again");
  assert.equal(dom.scroll.scrollTop, 2400, "the scroll position is back");
  // Forward and Back again keep it.
  act(c, "nav-fwd");
  dom.scroll.scrollTop = 0;
  act(c, "nav-back");
  assert.equal(dom.scroll.scrollTop, 2400);
});

test("stepping past the loaded pages raises the grid's loaded count for Back", async () => {
  const { card: c } = await card({ items: library(300) });
  act(c, "all");
  tileClick(c, "img0059.jpg");
  act(c, "lb-next");
  assert.equal(c._lightbox.id, "img0060.jpg");
  assert.equal(c._nav.back[0].visible, 120);
  act(c, "nav-back");
  assert.equal(c._visible, 120);
  assert.equal(tiles(c.shadowRoot.innerHTML), 120);
});

test("arrows, keys and swipes in a picture move within the list without adding history", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "a.jpg");
  act(c, "lb-next");
  key(c, "ArrowRight");
  const img = { classList: { contains: (k) => k === "big" }, parentElement: null };
  img.closest = (s) => (s === ".panel.light" ? {} : null);
  c.shadowRoot.dispatch("touchstart", { target: img, touches: [{ clientX: 300, clientY: 200 }], changedTouches: [] });
  c.shadowRoot.dispatch("touchend", { target: img, touches: [], changedTouches: [{ clientX: 200, clientY: 200 }] });
  assert.equal(where(c), "picture:d.jpg");
  assert.equal(c._nav.back.length, 1);
  assert.deepEqual(c._nav.fwd, []);
  act(c, "nav-back");
  assert.equal(where(c), "grid:all");
});

test("× closes the window and clears both histories", async () => {
  const { card: c, env } = await card();
  const html = env.document.documentElement;
  act(c, "all");
  tileClick(c, "b.jpg");
  act(c, "open-tag", { tag: "sea" });
  act(c, "nav-back");
  assert.equal(html.style.overflow, "hidden");
  act(c, "close");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: null });
  assert.equal(c._view, null);
  assert.equal(c._lightbox, null);
  assert.equal(c._builder, false);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /class="overlay/);
  assert.notEqual(html.style.overflow, "hidden");
  // The next view starts a fresh history.
  act(c, "favs");
  assert.deepEqual(c._nav.back, []);
});

test("Escape acts as Back, and closes from the first view", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  assert.equal(c._keysBound, true);
  const esc = key(c, "Escape");
  assert.ok(esc.defaultPrevented);
  assert.equal(where(c), "grid:all");
  assert.equal(c._nav.fwd.length, 1, "Forward can return to the picture");
  key(c, "Escape");
  assert.equal(c._nav.cur, null);
  assert.equal(c._keysBound, false, "the listener goes with the window");
});

function historyWindow() {
  const win = {
    listeners: {},
    stack: [null],
    index: 0,
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); },
  };
  win.history = {
    get state() { return win.stack[win.index]; },
    pushState(state) {
      win.stack = win.stack.slice(0, win.index + 1);
      win.stack.push(state);
      win.index += 1;
    },
    back() {
      if (win.index === 0) return;
      win.index -= 1;
      win.pendingPop = true;
    },
  };
  win.history.forward = () => {
    if (win.index >= win.stack.length - 1) return;
    win.index += 1;
    win.pendingPop = true;
  };
  // The browser's back button: one entry back, then popstate.
  win.pressBack = () => {
    win.history.back();
    win.deliver();
  };
  win.pressForward = () => {
    win.history.forward();
    win.deliver();
  };
  win.deliver = () => {
    if (!win.pendingPop) return;
    win.pendingPop = false;
    for (const fn of [...(win.listeners.popstate || [])]) fn({ type: "popstate", state: win.history.state });
  };
  return win;
}

test("a window the card opened itself keeps Back disabled at its first view", async () => {
  for (const [name, dataset] of [["all"], ["tag", { tag: "sea" }], ["builder"]]) {
    const { card: c } = await card();
    act(c, name, dataset);
    const root = c._nav.cur;
    assert.equal("external" in root, false);
    assert.match(backButton(c), /disabled/);
    assert.match(backButton(c), /title="Back" aria-label="Back"/);
    act(c, "nav-back");
    assert.equal(c._nav.cur, root, "the arrow does not close an ordinary window");
    act(c, "close");
  }
});

test("a requested window leaves no mark on the next window", async () => {
  const win = plainWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  await request(win, { open: "a.jpg" });
  assert.equal(c._nav.cur.external, true);
  act(c, "close");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: null });
  act(c, "tag", { tag: "sea" });
  assert.equal("external" in c._nav.cur, false);
  assert.match(backButton(c), /disabled/);
  act(c, "close");
  // The card's own control while a requested window is open: a fresh, ordinary root.
  await request(win, { manage: true });
  assert.equal(c._nav.cur.external, true);
  act(c, "all");
  assert.deepEqual(c._nav.back, []);
  assert.equal("external" in c._nav.cur, false);
  assert.match(backButton(c), /disabled/);
  // A second request over a deeper requested window: a fresh, marked root.
  await request(win, { open: "a.jpg" });
  act(c, "open-tag", { tag: "sea" });
  await request(win, { open: "c.jpg" });
  assert.deepEqual([c._nav.back, c._nav.fwd], [[], []]);
  assert.equal(c._nav.cur.external, true);
  assert.equal(where(c), "picture:c.jpg");
});

test("Escape and × behave the same in a requested window", async () => {
  const win = plainWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  await request(win, { open: "a.jpg" });
  act(c, "open-tag", { tag: "sea" });
  key(c, "Escape");
  assert.equal(where(c), "picture:a.jpg");
  key(c, "Escape");
  assert.equal(c._nav.cur, null, "Escape closes from the first view, as before");
  await request(win, { open: "a.jpg" });
  act(c, "open-tag", { tag: "sea" });
  act(c, "close");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: null });
});

test("closing a requested window from the arrow gives its one history entry back", async () => {
  const win = historyWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  await request(win, { open: "a.jpg" });
  assert.equal(win.index, 1);
  assert.equal(win.stack.length, 2);
  act(c, "nav-back");
  assert.equal(c._nav.cur, null);
  assert.equal(win.index, 0, "one step back, not two");
  assert.equal(c._histGuard, false);
  win.deliver();
  assert.equal(c._nav.cur, null);
  assert.equal(win.index, 0);
  // The browser's own Back: a step inside the window, then a close.
  await request(win, { open: "a.jpg" });
  act(c, "open-tag", { tag: "sea" });
  win.pressBack();
  assert.equal(where(c), "picture:a.jpg");
  assert.ok(win.history.state && win.history.state.frameCurator);
  assert.match(backButton(c), /aria-label="Close this window"/);
  win.pressBack();
  assert.equal(c._nav.cur, null);
  assert.equal(win.index, 0);
  // Two quick clicks one step above the root.
  await request(win, { open: "a.jpg" });
  act(c, "open-tag", { tag: "sea" });
  act(c, "nav-back");
  act(c, "nav-back");
  assert.equal(c._nav.cur, null);
  win.deliver();
  assert.equal(win.index, 0);
});

test("a requested window survives the card being moved, and still closes from the arrow", async () => {
  const win = plainWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  await request(win, { open: "a.jpg" });
  c.disconnectedCallback();
  c.connectedCallback();
  await flush();
  assert.equal(c._nav.cur.external, true);
  assert.match(backButton(c), /aria-label="Close this window"/);
  act(c, "nav-back");
  assert.equal(c._nav.cur, null);
});

test("with the tag picker open at a requested Manage Rotation, the arrow closes the whole window", async () => {
  const win = historyWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  const openPicker = () => {
    act(c, "manager-pick", { sign: "inc" });
    assert.equal(c._nav.cur.pick, "inc");
  };
  const onlyThePickerClosed = (how) => {
    assert.equal(where(c), "builder", `${how}: the window stays`);
    assert.equal("pick" in c._nav.cur, false, `${how}: the picker closes`);
    assert.equal(c._nav.cur.external, true, `${how}: the mark stays`);
  };
  await request(win, { manage: true });
  assert.deepEqual(c._nav.back, []);
  openPicker();
  key(c, "Escape");
  onlyThePickerClosed("Escape");
  openPicker();
  win.pressBack();
  onlyThePickerClosed("the browser's Back");
  assert.equal(win.index, 1, "one history entry of ours is on top again");
  // The arrow, like ×, closes the whole window.
  openPicker();
  assert.match(backButton(c), /title="Close this window" aria-label="Close this window"/);
  act(c, "nav-back");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: null });
  win.deliver();
  assert.equal(win.index, 0);
  await request(win, { manage: true });
  openPicker();
  act(c, "close");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: null });
});

test("the browser's back button acts as Back; closing gives its history entry back", async () => {
  const win = historyWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  assert.equal(win.stack.length, 2, "one history entry while the window is open");
  tileClick(c, "b.jpg");
  assert.equal(win.stack.length, 2, "not one per view");
  win.pressBack();
  assert.equal(where(c), "grid:all");
  assert.ok(win.history.state && win.history.state.frameCurator, "a new entry catches the next back");
  win.pressBack();
  assert.equal(c._nav.cur, null, "back from the first view closes");
  assert.equal(win.index, 0);
  // × takes the entry back off the history; its popstate changes nothing.
  act(c, "favs");
  assert.equal(win.index, 1);
  act(c, "close");
  assert.equal(win.index, 0);
  win.deliver();
  assert.equal(c._nav.cur, null);
});

// Review fix: Escape inside a field belongs to the field.
function keyFrom(c, name, path) {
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

test("Escape in a field (input, select, textarea, contenteditable) does not navigate; outside a field it is Back", async () => {
  const { card: c } = await card();
  act(c, "builder");
  const fields = [
    { tagName: "INPUT", classList: { contains: () => false } },
    { tagName: "SELECT", classList: { contains: () => false } },
    { tagName: "TEXTAREA", classList: { contains: () => false } },
    { tagName: "DIV", isContentEditable: true, classList: { contains: () => false } },
  ];
  for (const field of fields) {
    const event = keyFrom(c, "Escape", [field, { tagName: "DIV" }]);
    assert.equal(event.defaultPrevented, false, `${field.tagName}: the field handles it`);
    assert.equal(where(c), "builder", `${field.tagName}: still open`);
  }
  const outside = keyFrom(c, "Escape", [{ tagName: "BUTTON", classList: { contains: () => false } }]);
  assert.ok(outside.defaultPrevented);
  assert.equal(c._nav.cur, null, "Escape outside a field: Back (closes from the first view)");
  // From a picture over a grid, Escape outside a field goes back to the grid.
  act(c, "all");
  tileClick(c, "b.jpg");
  keyFrom(c, "Escape", [{ tagName: "INPUT", classList: { contains: () => false } }]);
  assert.equal(where(c), "picture:b.jpg");
  keyFrom(c, "Escape", []);
  assert.equal(where(c), "grid:all");
});

test("removing the card with the window open takes its history entry off", async () => {
  const win = historyWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  assert.equal(win.index, 1);
  c.disconnectedCallback();
  assert.equal(win.index, 0, "the next browser Back is not swallowed");
  win.deliver();
  // Not ours on top (the dashboard navigated first): left alone.
  c.connectedCallback();
  assert.equal(win.index, 1, "reattached with the window open: the entry is back");
  win.history.pushState({ other: true });
  c.disconnectedCallback();
  assert.equal(win.index, 2, "someone else's entry on top is never popped");
  // A frame reset with the window open.
  const second = await card({ load: { globals: { window: historyWindow() } } });
  const w2 = second.env.window;
  act(second.card, "favs");
  assert.equal(w2.index, 1);
  second.card._resetFrame();
  assert.equal(w2.index, 0);
});

test("reattached by the browser's Back onto our own entry: no second entry, so the next Back is not swallowed", async () => {
  const win = historyWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  assert.equal(win.index, 1);
  // The dashboard navigates away (its own entry on top), removing the card.
  win.history.pushState({ other: true });
  c.disconnectedCallback();
  assert.equal(win.index, 2, "someone else's entry is left alone");
  // The browser's Back returns to the dashboard: our entry is on top again.
  win.pressBack();
  assert.equal(win.index, 1);
  c.connectedCallback();
  assert.equal(win.index, 1, "our entry is already on top: none pushed");
  assert.equal(win.stack.length, 3);
  assert.equal(c._histGuard, true);
  // The next Back acts as Back (closes from the first view).
  win.pressBack();
  assert.equal(c._nav.cur, null, "the next Back is not swallowed");
  assert.equal(win.index, 0);
});

test("open, ×, the browser's Forward, open: our entry is reused, so one Back closes", async () => {
  const win = historyWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  act(c, "close");
  win.deliver(); // the close's back() lands
  assert.equal(win.index, 0);
  win.pressForward(); // onto our old entry, with the window closed
  assert.equal(win.index, 1);
  assert.equal(c._nav.cur, null, "Forward alone does not open the window");
  act(c, "favs");
  assert.equal(win.stack.length, 2, `no second entry: ${JSON.stringify(win.stack)}`);
  assert.equal(win.index, 1);
  assert.equal(c._histGuard, true);
  win.pressBack();
  assert.equal(c._nav.cur, null, "one Back closes from the first view");
  assert.equal(win.index, 0);
});

test("one place adopts our history entry: _syncHistory (no separate _adoptHistory)", () => {
  const { Card } = loadCard();
  assert.equal(typeof Card.prototype._adoptHistory, "undefined");
});

// A browser whose back() traverses later (a queued task), relative to the
// entry current at that time, then fires popstate.
function asyncHistoryWindow() {
  const win = historyWindow();
  win.history.back = () => {
    setTimeout(() => {
      if (win.index === 0) return;
      win.index -= 1;
      for (const fn of [...(win.listeners.popstate || [])]) fn({ type: "popstate", state: win.history.state });
    }, 0);
  };
  return win;
}

test("× then an immediate reopen: the close's late history.back does not close the new window", async () => {
  const win = asyncHistoryWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "favs");
  act(c, "close");
  act(c, "all"); // same tick: before the close's traversal ran
  await flush();
  assert.equal(where(c), "grid:all", "the new window stays open");
  assert.ok(win.history.state && win.history.state.frameCurator, "one of our entries is on top");
  // The browser's back button still acts as Back (closes from the first view),
  // and the history ends where it started.
  win.history.back();
  await flush();
  assert.equal(c._nav.cur, null);
  assert.equal(win.index, 0);
});

test("a same-tick detach and reattach (HA moving the card) keeps the window open, and Back still works", async () => {
  const win = asyncHistoryWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  assert.equal(win.index, 1);
  c.disconnectedCallback(); // queues history.back(): our entry is on top
  c.connectedCallback(); // same tick: the back has not run yet
  await flush();
  assert.equal(where(c), "grid:all", "the window stays open");
  assert.equal(c._histGuard, true);
  assert.ok(win.history.state && win.history.state.frameCurator, "one of our entries is on top");
  assert.equal(c._backPending, false, "the queued back has run");
  // A genuine Back acts as Back (closes from the first view) and leaves the
  // history where it started.
  win.history.back();
  await flush();
  assert.equal(c._nav.cur, null);
  assert.equal(win.index, 0);
});

test("a queued back that runs while the card is detached clears the pending flag", async () => {
  const win = asyncHistoryWindow();
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  c.disconnectedCallback();
  assert.equal(c._backPending, true);
  await flush();
  assert.equal(win.index, 0);
  assert.equal(c._backPending, false);
  // Reattached later: our entry is not on top, so a new one goes up.
  c.connectedCallback();
  assert.equal(win.index, 1);
  assert.equal(c._histGuard, true);
});

test("a dashboard tap starts a fresh history", async () => {
  const win = {
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); },
  };
  const { card: c } = await card({ load: { globals: { window: win } } });
  act(c, "all");
  tileClick(c, "b.jpg");
  act(c, "open-tag", { tag: "sea" });
  act(c, "nav-back");
  for (const fn of win.listeners["ll-custom"]) fn({ type: "ll-custom", detail: { action: "fire-dom-event", frame_curator: { open: "a.jpg" } } });
  await flush();
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: { kind: "picture", id: "a.jpg", list: ["c.jpg", "a.jpg"], external: true } });
  const back = navButton(c.shadowRoot.innerHTML, "nav-back");
  assert.doesNotMatch(back, /disabled/);
  assert.match(back, /aria-label="Close this window"/);
});

test("a picture's tag pill text opens that tag's grid; its + and − still edit the group", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  const html = c._lightboxHtml();
  assert.match(html, /data-library-tag="winter">\s*<button class="bt" data-act="open-tag" data-tag="winter"><span class="tag-name">winter<\/span>[\s\S]*?<button class="b [^"]*" data-act="b-inc" data-tag="winter"/);
  act(c, "open-tag", { tag: "winter" });
  assert.deepEqual(c._nav.cur, { kind: "grid", view: "winter", visible: 60, scrollTop: 0 });
  assert.equal(c._view, "winter");
  assert.deepEqual(c._viewItems().map((i) => i.id), ["b.jpg", "c.jpg"]);
  assert.equal(where({ _nav: { cur: c._nav.back[1] } }), "picture:b.jpg");
});

test("the builder opens through the history", async () => {
  const { card: c } = await card();
  act(c, "builder");
  assert.deepEqual(c._nav, { back: [], fwd: [], cur: { kind: "builder", scrollTop: 0 } });
  assert.equal(c._builder, true);
  assert.match(c.shadowRoot.innerHTML, /<div class="panel window builder"[^>]*>/);
  act(c, "close");
  assert.equal(c._builder, false);
});

test("Back to the manager restores its group, search, pane and scroll after a photo selected another group", async () => {
  const { card: c } = await mountCard(hassWith(ITEMS, { rule: "sea, winter" }));
  act(c, "builder");
  act(c, "manager-panel", { pane: "playback" });
  act(c, "g-select", { i: "1" });
  const savedScroll = 140;
  const list = { scrollTop: savedScroll };
  c.shadowRoot.querySelector = (selector) => selector === ".bgrid.scroll" && c._builder ? list : null;
  c.shadowRoot.dispatch("input", {
    target: { value: "sea", classList: { contains: (name) => name === "manager-search" } },
  });
  const draft = "sea, winter";
  act(c, "open-tag", { tag: "sea" });
  tileClick(c, "a.jpg");
  assert.equal(c._group, 0, "opening the sea photo selects the first matching group");
  const roundTrip = (group) => {
    act(c, "nav-back");
    list.scrollTop = 0;
    act(c, "nav-back");
    assert.equal(c._nav.cur.kind, "builder");
    assert.equal(c._draftText(), draft);
    assert.equal(c._scroll.builder, savedScroll);
    assert.equal(list.scrollTop, savedScroll);
    assert.equal(c._group, group);
    assert.match(c.shadowRoot.innerHTML, /class="manager-search"[^>]*value="sea"/);
    assert.match(c.shadowRoot.innerHTML, /data-pane="playback"[^>]*aria-expanded="true"/);
    act(c, "nav-fwd");
    act(c, "nav-fwd");
    assert.equal(where(c), "picture:a.jpg");
    assert.equal(c._group, group);
  };
  roundTrip(1);
  act(c, "g-select", { i: "1" });
  roundTrip(1);
});

test("Discard all edits in the manager and gallery resets edits from both views", async () => {
  const hass = hassWith(ITEMS, { rule: "winter" });
  const { card: c } = await mountCard(hass);
  act(c, "builder");
  act(c, "b-inc", { tag: "sea" });
  act(c, "open-tag", { tag: "sea" });
  addTag(c);
  assert.equal(c._draftText(), "winter+sea, sea");
  assert.match(c.shadowRoot.innerHTML, /data-act="discard-draft">Discard all edits/);
  act(c, "nav-back");
  assert.match(c.shadowRoot.innerHTML, /data-act="discard-draft">Discard all edits/);
  act(c, "discard-draft");
  assert.equal(c._draftText(), "winter");
  act(c, "b-inc", { tag: "sea" });
  act(c, "nav-fwd");
  act(c, "discard-draft");
  act(c, "nav-back");
  assert.equal(c._draftText(), "winter");
  assert.deepEqual(hass.calls.services, []);
});

test("two-way photo history restores the manager list and long rule preview independently", async () => {
  const rule = ["sea", ...Array.from({ length: 30 }, (_, i) => `+#${(0xa0000000 + i).toString(16)}`)].join(", ");
  const { card: c } = await mountCard(hassWith(ITEMS, { rule }));
  act(c, "builder");
  act(c, "manager-summary");   // the scroll of the rule text is kept only while the line is open
  const list = { scrollTop: 95 };
  const preview = { scrollTop: 160 };
  c.shadowRoot.querySelector = (selector) => c._builder
    ? { ".bgrid.scroll": list, ".builder .rule-text": preview }[selector] || null
    : null;
  act(c, "open-tag", { tag: "sea" });
  tileClick(c, "a.jpg");
  for (let i = 0; i < 2; i++) {
    act(c, "nav-back");
    list.scrollTop = preview.scrollTop = 0;
    act(c, "nav-back");
    assert.equal(where(c), "builder");
    assert.equal(c._draftText(), rule);
    assert.equal(list.scrollTop, 95);
    assert.equal(preview.scrollTop, 160);
    act(c, "nav-fwd");
    act(c, "nav-fwd");
    assert.equal(where(c), "picture:a.jpg");
  }
});

test("the saved list refresh after Back updates its panel without remounting the window", async () => {
  const hass = hassWith();
  const initialCall = hass.callWS.bind(hass);
  let saved = [{ name: "First", rule: "sea" }];
  hass.callWS = async (request) => request.type === "frame_curator/saved_rotations/list" ? saved : initialCall(request);
  const { card: c } = await mountCard(hass);
  act(c, "builder");
  await flush();
  act(c, "manager-panel", { pane: "saved" });
  const before = c.shadowRoot.innerHTML;
  const list = { innerHTML: "", querySelector: () => null, contains: () => false };
  const window = { innerHTML: "", className: "panel window builder", setAttribute() {}, querySelector: () => null };
  const queries = { ".panel.window": window, "#manager-saved": list };
  c.shadowRoot.querySelector = (selector) => queries[selector] || null;
  act(c, "open-tag", { tag: "sea" });
  saved = [{ name: "Updated elsewhere", rule: "winter" }];
  act(c, "nav-back");
  await flush();
  assert.equal(c.shadowRoot.innerHTML, before, "the whole window was not replaced");
  assert.match(list.innerHTML, /Updated elsewhere/);
});

test("Escape acts as Back when a saved dialog is in a collapsed panel", async () => {
  const { card: c } = await card();
  act(c, "all");
  act(c, "builder");
  act(c, "manager-panel", { pane: "saved" });
  act(c, "saved-save");
  assert.ok(c._savedDialog);
  act(c, "manager-panel", { pane: "playback" });
  const escape = {
    key: "Escape",
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    composedPath: () => [{ tagName: "BUTTON" }],
  };
  c.shadowRoot.dispatch("keydown", escape);
  c._onWindowKey(escape);
  assert.equal(where(c), "grid:all");
});

test("one window: the same element is repainted in place between views, at one size", async () => {
  const { card: c } = await card();
  act(c, "all");
  const full = c.shadowRoot.innerHTML;
  assert.equal((full.match(/class="overlay/g) || []).length, 1, "a single overlay");
  assert.match(full, /<div class="overlay" data-panel="window">\s*<div class="panel window viewer"[^>]*>/);
  // One header holds Back, Forward and ×.
  assert.match(full, /<div class="panel-head[^"]*">\s*<button[^>]*data-act="nav-back"[^>]*>[\s\S]*?<button[^>]*data-act="nav-fwd"[^>]*>[\s\S]*?data-act="close"/);
  const css = (full.match(/\.panel\.window \{[^}]*\}/) || [""])[0];
  assert.match(css, /width: min\(1500px, 97vw\)/);
  assert.match(css, /[^-]height: 90vh/, "a fixed height, not a max-height");

  // The live window element: later views write into it.
  const node = { className: "panel window viewer", innerHTML: "grid", setAttribute() {}, querySelector: () => null };
  c.shadowRoot.querySelector = (s) => (s === ".panel.window" ? node : null);
  const before = c.shadowRoot.innerHTML;
  tileClick(c, "b.jpg");
  assert.equal(node.className, "panel window light");
  assert.match(node.innerHTML, /class="big"/);
  assert.match(node.innerHTML, /data-act="nav-back"/);
  act(c, "open-tag", { tag: "sea" });
  assert.equal(node.className, "panel window viewer");
  assert.match(node.innerHTML, /data-id="d\.jpg"/);
  act(c, "nav-back");
  assert.equal(node.className, "panel window light");
  act(c, "nav-fwd");
  assert.equal(node.className, "panel window viewer");
  assert.equal(c.shadowRoot.innerHTML, before, "no full render: the window was not re-created");
});

test("a second card's history is its own", async () => {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const { Card } = loadCard();
  const make = async () => {
    const c = new Card();
    c.setConfig({ type: "custom:frame-curator-card" });
    c.hass = hass;
    c.connectedCallback();
    await flush();
    return c;
  };
  const one = await make();
  const two = await make();
  act(one, "all");
  tileClick(one, "a.jpg");
  assert.equal(two._nav.cur, null);
  act(two, "favs");
  assert.equal(one._nav.back.length, 1);
  assert.deepEqual(two._nav.back, []);
});
