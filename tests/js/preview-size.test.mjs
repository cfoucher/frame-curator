// Preview size (Small / Medium / Large) in All art, Favorites and tag views.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, FRAME_B, frameRegistry, makeHass, makeIndex, makeStorage, mountCard } from "./helpers.mjs";

const KEY = "frame_curator.preview.v1:u1";
const VIEWS = [["all", {}], ["favs", {}], ["tag", { tag: "sea" }]];
const ITEMS = ["a.jpg", "b.jpg", "c.jpg"].map((id) => ({
  id, title: id, tags: ["sea"], thumb: `/thumb/${id}?authSig=1`, full: `/full/${id}?authSig=1`,
}));

async function card({ storage = makeStorage(), globals = {}, config = {}, items = ITEMS } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const b = frameRegistry(FRAME_B, "parents_frame", "devB");
  const frame = { playlist: ["a.jpg", "b.jpg"], cursor: 0, favorites: ["a.jpg", "b.jpg"] };
  const hass = makeHass({
    frames: [FRAME_A, FRAME_B],
    display: { ...a.display, ...b.display },
    full: { ...a.full, ...b.full },
    indexes: { entryA: makeIndex("entryA", { items, frame }), entryB: makeIndex("entryB", { items, frame }) },
  });
  hass.user = { id: "u1" };
  const { card: c, Card } = await mountCard(hass, { frame: FRAME_A.media_player, ...config }, { storage, globals });
  return { c, hass, storage, Card };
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

const choose = (c, size) => act(c, "preview-size", { size });
const html = (c) => c.shadowRoot.innerHTML.replace(/<style>[\s\S]*?<\/style>/, "");
const grid = (c) => html(c).match(/<div class="(grid[^"]*)">/)?.[1];
const pressed = (c) => [...html(c).matchAll(/data-act="preview-size"[^>]*aria-label="(\w+)"[^>]*aria-pressed="true"/g)].map((m) => m[1]);
const images = (c) => html(c).match(/<img [^>]*>/g) || [];
const large = (c) => images(c).filter((img) => img.includes('class="hi"'));

test("the control sits before the sort menu in All art, Favorites and tag views", async () => {
  const { c } = await card();
  for (const [view, data] of VIEWS) {
    act(c, view, data);
    const text = html(c);
    const control = text.indexOf('<span class="psize" role="group" aria-label="Preview size">');
    assert.ok(control > 0, view);
    assert.ok(control < text.indexOf('<select class="sort"'), view);
    if (view === "tag") assert.ok(control > text.indexOf('class="gallery-split"'), view);
    assert.deepEqual([...text.matchAll(/data-act="preview-size"[^>]*aria-label="(\w+)"/g)].map((m) => m[1]),
      ["Small", "Medium", "Large"], view);
  }
});

test("Current rotation has the control and follows the chosen size", async () => {
  const { c } = await card();
  act(c, "all");
  choose(c, "l");
  act(c, "rotation");
  const text = html(c);
  const control = text.indexOf('<span class="psize" role="group" aria-label="Preview size">');
  assert.ok(control > text.lastIndexOf('class="gallery-split"'));
  assert.doesNotMatch(text, /<select class="sort"/);
  assert.equal(grid(c), "grid ps-l");
  assert.deepEqual(pressed(c), ["Large"]);
  assert.equal(large(c).length, 2);
});

test("nothing chosen: today's grid, with the matching button highlighted", async () => {
  const wide = await card();
  act(wide.c, "all");
  assert.deepEqual(pressed(wide.c), ["Small"]);
  assert.equal(grid(wide.c), "grid");
  assert.equal(wide.storage.getItem(KEY), null);

  const phone = await card({ globals: { window: { matchMedia: (q) => ({ matches: q === "(max-width: 401px)" }) } } });
  act(phone.c, "all");
  assert.deepEqual(pressed(phone.c), ["Medium"]);
  assert.equal(grid(phone.c), "grid");
  assert.equal(phone.storage.getItem(KEY), null);
});

test("Large: stored, highlighted, and a 960 preview waits over each small one", async () => {
  const { c, hass, storage } = await card();
  act(c, "all");
  const before = [c._visible, c._sortFor(), c._viewItems().map((i) => i.id)];
  choose(c, "l");
  assert.equal(storage.getItem(KEY), "l");
  assert.equal(grid(c), "grid ps-l");
  assert.deepEqual(pressed(c), ["Large"]);
  assert.equal(large(c).length, 3);
  assert.match(html(c), /<img class="thumb"[^>]*src="\/thumb\/a\.jpg\?authSig=1"[^>]*>\s*<img class="hi"[^>]*data-src="\/thumb\/a\.jpg\?authSig=1&amp;width=960"/);
  assert.ok(large(c).every((img) => !/ src=/.test(img)), "nothing is fetched before the tile is near the screen");
  assert.deepEqual([c._visible, c._sortFor(), c._viewItems().map((i) => i.id)], before);
  assert.deepEqual(hass.calls.services, []);
});

test("Small: no 960 layer and no work for it", async () => {
  let observers = 0;
  const { c } = await card({ globals: { IntersectionObserver: class { constructor() { observers += 1; } observe() {} disconnect() {} } } });
  act(c, "all");
  choose(c, "s");
  assert.equal(grid(c), "grid ps-s");
  assert.deepEqual(large(c), []);
  observers = 0;
  c.shadowRoot.querySelector = () => assert.fail("touched the DOM");
  c._syncLarge();
  assert.equal(observers, 0);
});

test("an unknown size is ignored", async () => {
  const { c, storage } = await card();
  act(c, "all");
  choose(c, "xl");
  assert.equal(storage.getItem(KEY), null);
  assert.equal(grid(c), "grid");
});

test("one choice for every view, every frame and the next page load", async () => {
  const { c, hass, storage, Card } = await card();
  act(c, "tag", { tag: "sea" });
  choose(c, "m");
  for (const [view, data] of VIEWS) {
    act(c, view, data);
    assert.equal(grid(c), "grid ps-m", view);
  }
  const other = new Card();
  other.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  other._hass = hass;
  assert.equal(other._previewChoice(Card.ALL_VIEW), "m", "another card on the page");

  const reloaded = await card({ storage, config: { frame: FRAME_B.media_player } });
  act(reloaded.c, "all");
  assert.equal(grid(reloaded.c), "grid ps-m", "after a reload");
});

test("blocked storage: the choice lasts until the page is reloaded", async () => {
  const blocked = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); }, removeItem() {} };
  const { c } = await card({ storage: blocked });
  act(c, "all");
  choose(c, "l");
  c._render();
  assert.equal(grid(c), "grid ps-l");
});

// A tile's image, with only what the card uses.
function fakeImage(src = null, dataset = {}) {
  return {
    tagName: "IMG", dataset, src, removed: false,
    classList: { contains: () => false },
    getAttribute: (name) => (name === "src" ? src : null),
    setAttribute(name, value) { if (name === "src") { src = value; this.src = value; } },
    remove() { this.removed = true; },
  };
}
const largeImage = (src, dataset) => ({ ...fakeImage(src, dataset), classList: { contains: (name) => name === "hi" } });

test("warm start: a tile drawn before its URL is known gets the 960 layer later", async () => {
  const { c } = await card({ items: ITEMS.map((item) => ({ ...item, thumb: undefined })) });
  act(c, "all");
  choose(c, "m");
  assert.equal(large(c).length, 3);
  assert.ok(large(c).every((img) => !img.includes("data-src")));

  const small = fakeImage();
  const hi = largeImage(null, {});
  const el = { querySelector: (s) => (s === "img.hi" ? hi : small) };
  c._patchThumb(el, { thumb: "/thumb/a.jpg?authSig=1" });
  assert.equal(hi.dataset.src, "/thumb/a.jpg?authSig=1&width=960");
  assert.equal(hi.getAttribute("src"), null, "the observer decides when to fetch it");

  hi.setAttribute("src", hi.dataset.src);
  c._patchThumb(el, { thumb: "/thumb/a.jpg?authSig=2" });
  assert.equal(hi.dataset.src, "/thumb/a.jpg?authSig=2&width=960");
  assert.equal(hi.getAttribute("src"), "/thumb/a.jpg?authSig=2&width=960", "a shown one follows the new signature");
});

test("a data refresh that keeps the tiles looks for 960 previews again", async () => {
  const { c } = await card();
  act(c, "all");
  choose(c, "m");
  const tiles = c._visibleIds().map((id) => ({
    dataset: { foot: c._tileFootState(c._index.items.find((i) => i.id === id), c._onTvSet().has(id)) },
    querySelector: (s) => (s === ".thead" || s === ".tfoot" ? { innerHTML: "" } : null),
  }));
  c.shadowRoot.querySelector = (s) => (s === ".panel.viewer .grid" ? {} : null);
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.viewer .grid .tile" ? tiles : []);
  let synced = 0;
  c._syncLarge = () => { synced += 1; };
  assert.equal(c._patchView(), true);
  assert.equal(synced, 1);
});

test("960 is fetched only where the tile needs more pixels than the 420 has", async () => {
  const needs = async (size, width, devicePixelRatio) => {
    const { c } = await card({ globals: { window: { devicePixelRatio } } });
    return c._needsLarge(size, width);
  };
  assert.equal(await needs("s", 500, 3), false);
  assert.equal(await needs("m", 230, 1), false);
  assert.equal(await needs("m", 230, 1.34), true);
  assert.equal(await needs("m", 170, 3), true);
  assert.equal(await needs("l", 349, 1), false);
  assert.equal(await needs("l", 349, 1.34), true);
});

test("a failed 420 asks for the 960 at any density, but not at Small", async () => {
  const observed = [];
  const IntersectionObserver = class { observe(img) { observed.push(img); } disconnect() {} };
  const { c } = await card({ globals: { IntersectionObserver, window: { devicePixelRatio: 1 } } });
  act(c, "all");
  const hi = largeImage(null, { src: "/thumb/a.jpg?authSig=1&width=960" });
  const small = { ...fakeImage("/thumb/a.jpg?authSig=1"), classList: { contains: (name) => name === "thumb" } };
  const root = {
    querySelector: () => ({ getBoundingClientRect: () => ({ width: 200 }) }),
    querySelectorAll: (s) => (s.includes("img.thumb[data-failed]") && !("failed" in small.dataset) ? [] : [hi]),
  };
  const query = c.shadowRoot.querySelector.bind(c.shadowRoot);
  for (const [size, expected] of [["s", []], ["m", [hi]], ["l", [hi]]]) {
    choose(c, size);
    delete small.dataset.failed;
    c.shadowRoot.querySelector = (s) => (s === ".panel.viewer .scroll" ? root : query(s));
    observed.length = 0;
    c._syncLarge();
    assert.deepEqual(observed, [], `${size}: the 420 is enough`);
    c._onImageError({ target: small });
    assert.deepEqual(observed, expected, size);
    c.shadowRoot.querySelector = query;
  }
});

test("a tile never loads the original, also after its previews fail", async () => {
  const { c } = await card();
  act(c, "all");
  for (const size of ["s", "m", "l"]) {
    choose(c, size);
    assert.equal(images(c).filter((img) => img.includes('class="thumb"')).length, 3);
    assert.ok(images(c).every((img) => !img.includes("/full/")), size);
  }
  const hi = largeImage("/thumb/a.jpg?authSig=1&width=960", {});
  c._onImageError({ target: hi });
  assert.equal(hi.removed, true, "the small preview below it stays");
  assert.equal(c._refreshTimer, null, "a missing 960 preview is no reason to read the index again");
  const small = fakeImage("/thumb/a.jpg?authSig=1");
  c._onImageError({ target: small });
  assert.equal(small.src, "/thumb/a.jpg?authSig=1");
  assert.equal(small.removed, false);
  c._render();
  assert.ok(images(c).every((img) => !img.includes("/full/")));
});
