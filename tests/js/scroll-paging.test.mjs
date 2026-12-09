// 2.1.0: continuous scroll in the library views (IntersectionObserver on a
// sentinel), with "Show more" as the fallback and manual trigger.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

function library(count, tagEvery = 0) {
  const items = [];
  for (let i = 0; i < count; i += 1) {
    const tags = tagEvery && i % tagEvery === 0 ? ["sea"] : ["land"];
    // Names in the order "Newest first" shows them: img0000 is the newest.
    const at = new Date(Date.UTC(2026, 0, 1) - i * 60000).toISOString();
    items.push({ id: `img${String(i).padStart(4, "0")}.jpg`, title: `img${i}`, tags, processed_at: at });
  }
  return items;
}

class FakeIO {
  static all = [];
  constructor(callback, options) {
    this.callback = callback;
    this.options = options;
    this.observed = [];
    this.disconnected = false;
    FakeIO.all.push(this);
  }
  observe(el) { this.observed.push(el); }
  unobserve(el) { this.observed = this.observed.filter((e) => e !== el); }
  disconnect() { this.disconnected = true; this.observed = []; }
  fire(isIntersecting = true) { this.callback(this.observed.map((target) => ({ target, isIntersecting })), this); }
}

const live = () => FakeIO.all.filter((io) => !io.disconnected);

// The viewer's DOM after a render: the scroll box, its grid, the end line and
// the sentinel. Appends go into grid.added.
function fakeDom(c) {
  const dom = {
    scroll: { scrollTop: 0, id: "scroll" },
    grid: { added: "", insertAdjacentHTML(where, html) { assert.equal(where, "beforeend"); this.added += html; } },
    end: { innerHTML: "" },
    sentinel: { id: "sentinel" },
  };
  const map = {
    ".panel.viewer .scroll": dom.scroll,
    ".panel.viewer .grid": dom.grid,
    ".panel.viewer .pageend": dom.end,
    ".panel.viewer .sentinel": dom.sentinel,
  };
  c.shadowRoot.querySelector = (selector) => map[selector] || null;
  return dom;
}

async function card(items, { io = true, playlist = [] } = {}) {
  FakeIO.all = [];
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: { entryA: makeIndex("entryA", { items, frame: { playlist, cursor: 0, favorites: [] } }) },
  });
  const { card: c } = await mountCard(hass, {}, { globals: io ? { IntersectionObserver: FakeIO } : {} });
  const dom = fakeDom(c);
  let renders = 0;
  const render = c._render.bind(c);
  c._render = () => { renders += 1; render(); };
  return { c, dom, renders: () => renders };
}

function act(c, name, dataset = {}) {
  c.shadowRoot.dispatch("click", {
    target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} },
  });
}

const tiles = (html) => (html.match(/<div class="tile[ "]/g) || []).length;
const tileIds = (html) => [...html.matchAll(/<div class="tile[^"]*" data-id="([^"]+)"/g)].map((m) => m[1]);

test("opening All observes a sentinel in the viewer's scroll box, one screen ahead; no button", async () => {
  const { c, dom } = await card(library(1881));
  act(c, "all");
  assert.equal(tiles(c.shadowRoot.innerHTML), 60, "page 1");
  assert.equal(live().length, 1);
  const io = live()[0];
  assert.equal(io.options.root, dom.scroll);
  assert.match(io.options.rootMargin, /100%/);
  assert.deepEqual(io.observed, [dom.sentinel]);
  assert.match(c.shadowRoot.innerHTML, /<div class="sentinel"/);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="more"/, "IntersectionObserver: no button");
  assert.match(c.shadowRoot.innerHTML, /class="pageend[^"]*"[^>]*>Loading… 60 of 1881</);
});

test("reaching the sentinel appends one page in place, without a full render", async () => {
  const { c, dom, renders } = await card(library(1881));
  act(c, "all");
  const before = renders();
  live()[0].fire(true);
  assert.equal(renders(), before, "no re-render of the existing tiles");
  assert.equal(tiles(dom.grid.added), 60);
  assert.deepEqual(tileIds(dom.grid.added).slice(0, 2), ["img0060.jpg", "img0061.jpg"]);
  assert.match(dom.grid.added, /loading="lazy"/);
  assert.equal(dom.end.innerHTML, "Loading… 120 of 1881");
  // Not intersecting: nothing.
  live()[0].fire(false);
  assert.equal(tiles(dom.grid.added), 60);
});

test("without IntersectionObserver the Show more button appends a page", async () => {
  const { c, dom, renders } = await card(library(1881), { io: false });
  act(c, "all");
  assert.match(c.shadowRoot.innerHTML, /<button class="more" data-act="more">Show more \(1821 left\)<\/button>/);
  const before = renders();
  act(c, "more");
  assert.equal(renders(), before);
  assert.equal(tiles(dom.grid.added), 60);
  assert.match(dom.end.innerHTML, /120 of 1881 shown/);
  assert.match(dom.end.innerHTML, /Show more \(1761 left\)/);
});

test("the button and the observer share one page loader: no double append", async () => {
  const { c, dom } = await card(library(1881));
  act(c, "all");
  act(c, "more");
  live()[0].fire(true);
  const ids = tileIds(dom.grid.added);
  assert.equal(ids.length, 120);
  assert.equal(new Set(ids).size, 120, "no tile twice");
  assert.equal(ids[0], "img0060.jpg");
  assert.equal(ids[119], "img0179.jpg");
  assert.equal(c._visible, 180);
});

test("loading to the end reads 'All N shown' and stops observing", async () => {
  const { c, dom } = await card(library(1881, 8)); // 236 "sea" items
  act(c, "tag", { tag: "sea" });
  for (let i = 0; i < 10; i += 1) if (live().length) live()[0].fire(true);
  assert.equal(tiles(dom.grid.added), 236 - 60);
  assert.equal(dom.end.innerHTML, "All 236 shown");
  assert.equal(live().length, 0, "nothing left to load");
  c._render();
  assert.match(c.shadowRoot.innerHTML, />All 236 shown</);
  assert.equal(tiles(c.shadowRoot.innerHTML), 236);
});

test("a sort change resets to page 1 at the top", async () => {
  const { c, dom } = await card(library(1881));
  act(c, "all");
  live()[0].fire(true);
  live()[0].fire(true);
  dom.scroll.scrollTop = 900;
  c._onChange({ target: { classList: { contains: (k) => k === "sort" }, value: "name", dataset: {} } });
  assert.equal(c._visible, 60);
  assert.equal(dom.scroll.scrollTop, 0);
  assert.equal(tiles(c.shadowRoot.innerHTML), 60);
  assert.equal(live().length, 1, "observing again after the full render");
});

test("the observer is disconnected when the view closes and when the card disconnects; re-observed after a render", async () => {
  const { c } = await card(library(500));
  act(c, "all");
  const first = live()[0];
  c._render();
  assert.equal(first.disconnected, true, "a full render replaces the observer");
  assert.equal(live().length, 1);
  act(c, "close");
  assert.equal(live().length, 0);
  act(c, "all");
  assert.equal(live().length, 1);
  c.disconnectedCallback();
  assert.equal(live().length, 0);
});

test("popup previous/next past the loaded pages loads more", async () => {
  const { c, dom } = await card(library(1881));
  act(c, "all");
  c._onClick({ target: { closest: (s) => (s === ".tile" ? { dataset: { id: "img0059.jpg" } } : null), classList: { contains: () => false }, dataset: {} } });
  assert.equal(c._lbList.length, 1881, "steps through the whole sorted list");
  act(c, "lb-next");
  assert.equal(c._lightbox.id, "img0060.jpg");
  // 3.4.0: the picture replaced the grid in the window; the grid it came
  // from follows in its history entry, and Back shows it with img0060 loaded.
  assert.equal(c._nav.back[0].visible, 120, "the grid follows");
  act(c, "nav-back");
  assert.equal(c._visible, 120);
  assert.equal(tileIds(c.shadowRoot.innerHTML)[60], "img0060.jpg");
  assert.equal(live().length, 1, "observing for the next page again");
});

test("Current rotation is paged the same way", async () => {
  const items = library(400);
  const { c, dom } = await card(items, { playlist: items.map((i) => i.id) });
  act(c, "rotation");
  assert.equal(live().length, 1);
  live()[0].fire(true);
  assert.equal(tiles(dom.grid.added), 60);
  assert.match(dom.grid.added, /data-pos="60"/, "absolute playlist positions");
});
