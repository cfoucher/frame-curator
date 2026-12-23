// 2.1.0 review fixes: with all 1881 tiles loaded, a status flash, a
// favourite toggle and an index refresh patch the open view in place (no
// full grid rebuild, scroll kept); the view's sort is memoised.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const N = 1881;

function library() {
  const items = [];
  for (let i = 0; i < N; i += 1) {
    const at = new Date(Date.UTC(2026, 0, 1) - i * 60000).toISOString();
    items.push({ id: `img${String(i).padStart(4, "0")}.jpg`, title: `img${i}`, tags: ["sea"], processed_at: at, last_shown: i % 3 ? at : null });
  }
  return items;
}

// A fake DOM for the open viewer: tiles parsed from the last full render.
function fakeDom(c) {
  const dom = {
    status: { textContent: "" },
    scroll: { scrollTop: 4321 },
    grid: { added: "", insertAdjacentHTML(_w, html) { this.added += html; } },
    end: { innerHTML: "" },
    count: { textContent: "" },
    tiles: [],
  };
  const parse = () => {
    const markup = /<div class="(tile[^"]*)" data-id="([^"]+)"[^>]*data-foot="([^"]+)"[^>]*>[\s\S]*?<div class="thead">([\s\S]*?)<\/div>\s*<div class="tfoot">([\s\S]*?)<\/div>/g;
    dom.tiles = [...c.shadowRoot.innerHTML.matchAll(markup)].map(([, cls, id, footState, headHtml, footHtml]) => {
      const head = { innerHTML: headHtml };
      const foot = { innerHTML: footHtml };
      const classes = new Set(cls.split(" "));
      return {
        dataset: { id, foot: footState },
        classes,
        classList: { toggle: (k, on) => (on ? classes.add(k) : classes.delete(k)), contains: (k) => classes.has(k) },
        querySelector: (s) => (s === ".thead" ? head : s === ".tfoot" ? foot : null),
        head,
        foot,
      };
    });
  };
  const map = {
    ".status": dom.status,
    ".panel.viewer .scroll": dom.scroll,
    ".panel.viewer .grid": dom.grid,
    ".panel.viewer .pageend": dom.end,
    ".panel.viewer .panel-head .count": dom.count,
  };
  c.shadowRoot.querySelector = (s) => map[s] || null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.viewer .grid .tile" ? dom.tiles : []);
  return { dom, parse };
}

async function setup({ playlist = ["img0003.jpg"], cursor = 0 } = {}) {
  const items = library();
  let frame = { playlist, cursor, favorites: [], on_tv: [] };
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: { entryA: () => JSON.parse(JSON.stringify(makeIndex("entryA", { items, frame }))) },
  });
  const { card: c } = await mountCard(hass);
  const { dom, parse } = fakeDom(c);
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: "all" } } : null), classList: { contains: () => false }, dataset: {} } });
  c._visible = N;
  c._render();
  parse();
  assert.equal(dom.tiles.length, N);
  dom.scroll.scrollTop = 4321; // the user scrolled down
  const spies = { grid: 0, render: 0 };
  const grid = c._grid.bind(c);
  c._grid = (...args) => { spies.grid += 1; return grid(...args); };
  const render = c._render.bind(c);
  c._render = () => { spies.render += 1; render(); };
  return { c, dom, spies, setFrame: (f) => { frame = { ...frame, ...f }; } };
}

const tile = (dom, id) => dom.tiles.find((t) => t.dataset.id === id);

test("C4: an unchanged tile head and foot are left in place", async () => {
  const { c, dom } = await setup();
  const writes = [];
  const unchanged = tile(dom, "img1500.jpg");
  for (const part of [unchanged.head, unchanged.foot]) {
    const markup = part.innerHTML;
    Object.defineProperty(part, "innerHTML", {
      get: () => markup,
      set: (value) => writes.push(value),
    });
  }
  c._update();
  assert.deepEqual(writes, []);
});

test("a status flash writes the .status node in place, set and cleared, without a render", async () => {
  const { c, dom, spies } = await setup();
  c._flasher("Next", 20);
  assert.equal(dom.status.textContent, "Next");
  await new Promise((r) => setTimeout(r, 40));
  assert.equal(dom.status.textContent, "");
  assert.deepEqual(spies, { grid: 0, render: 0 });
  assert.match(c.shadowRoot.innerHTML, /<div class="status" role="status"><\/div>/, "the live region is always there");
});

test("a favourite toggle patches the tile's foot, no grid rebuild", async () => {
  const { c, dom, spies } = await setup();
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: "fav", id: "img1500.jpg" } } : null), classList: { contains: () => false }, dataset: {} } });
  assert.equal(spies.grid, 0);
  assert.equal(spies.render, 0);
  assert.match(tile(dom, "img1500.jpg").foot.innerHTML, /class="ov fav on"/);
  await flush();
  assert.equal(dom.status.textContent, "Added to favorites");
  assert.equal(dom.scroll.scrollTop, 4321, "scroll kept");
});

test("an index refresh (a tick moved the cursor) patches badges in place", async () => {
  const { c, dom, spies, setFrame } = await setup();
  setFrame({ playlist: ["img0003.jpg", "img0007.jpg"], cursor: 1, on_tv: ["img0009.jpg"] });
  await c._load();
  await flush();
  assert.equal(spies.grid, 0, "no full grid rebuild");
  assert.equal(spies.render, 0);
  assert.match(tile(dom, "img0007.jpg").head.innerHTML, /badge now/);
  assert.doesNotMatch(tile(dom, "img0003.jpg").head.innerHTML, /badge now/);
  assert.match(tile(dom, "img0009.jpg").foot.innerHTML, /Cached TV/);
  assert.equal(dom.count.textContent, `${N} artworks`);
  assert.equal(dom.scroll.scrollTop, 4321);
  // Closing the view renders the (stale) card once.
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: "close" } } : null), classList: { contains: () => false }, dataset: {} } });
  assert.equal(spies.render, 1);
});

test("a changed order falls back to a full render", async () => {
  const { c, spies } = await setup();
  c._onChange({ target: { classList: { contains: (k) => k === "sort" }, value: "name", dataset: {} } });
  assert.equal(spies.render, 1);
});

test("the view's sort is memoised on (index, view, sort, favourites) and dates parse once per index", async () => {
  const { c } = await setup();
  let sorts = 0;
  let parses = 0;
  const sorted = c._sorted.bind(c);
  c._sorted = (...args) => { sorts += 1; return sorted(...args); };
  const time = c._time.bind(c);
  c._time = (...args) => { parses += 1; return time(...args); };
  c._memo = null;
  c._dates = null;
  for (let i = 0; i < 5; i += 1) c._viewItems();
  c._ensureLoaded("img1800.jpg");
  assert.equal(sorts, 1);
  assert.equal(parses, 2 * N, "processed_at and last_shown, once each");
  c._onChange({ target: { classList: { contains: (k) => k === "sort" }, value: "least", dataset: {} } });
  c._viewItems();
  assert.equal(sorts, 2);
  assert.equal(parses, 2 * N, "a new sort reuses the parsed dates");
  c._onChange({ target: { classList: { contains: (k) => k === "sort" }, value: "favs", dataset: {} } });
  const before = c._viewItems()[0].id;
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: "fav", id: "img1700.jpg" } } : null), classList: { contains: () => false }, dataset: {} } });
  assert.equal(c._viewItems()[0].id, "img1700.jpg", "a favourite change re-sorts");
  assert.notEqual(before, "img1700.jpg");
  await c._load();
  c._viewItems();
  assert.ok(parses > 2 * N, "a new index parses again");
});
