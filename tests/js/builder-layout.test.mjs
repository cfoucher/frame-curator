// 3.4.1: the rotation builder. A tag's name opens the grid of its pictures
// (as a tag pill does in the picture view), favorites opens the favorites
// grid, and Back returns to the builder. Layout guards: a setting's control
// sits right after its own label, and the Saved rotations section keeps its
// height instead of being squeezed by the tag list below it.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", tags: ["sea"] },
  { id: "b.jpg", title: "b", tags: ["sea", "antique-etchings"] },
  { id: "c.jpg", title: "c", tags: ["winter"] },
];

const TAGS = [
  { tag: "antique-etchings", count: 1 },
  { tag: "sea", count: 2 },
  { tag: "winter", count: 1 },
];

async function builder() {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: { entryA: makeIndex("entryA", { items: ITEMS, tags: TAGS, frame: { playlist: ["a.jpg"], cursor: 0, favorites: ["c.jpg"] } }) },
  });
  const { card } = await mountCard(hass);
  act(card, "builder");
  await flush();
  return card;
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
const css = (c) => (html(c).match(/<style>([\s\S]*?)<\/style>/) || ["", ""])[1];
const rule = (c, selector) => {
  const m = css(c).match(new RegExp(`(?:^|[}\\s])${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^}]*)\\}`));
  return m ? m[1] : null;
};

test("each builder tag name is a button that opens that tag's grid", async () => {
  const c = await builder();
  assert.equal(c._nav.cur.kind, "builder");
  assert.match(html(c), /<button class="bt"[^>]*data-act="open-tag" data-tag="antique-etchings"[^>]*>antique-etchings<\/button>/);
  act(c, "open-tag", { tag: "antique-etchings" });
  assert.deepEqual([c._nav.cur.kind, c._view], ["grid", "antique-etchings"]);
  act(c, "nav-back");
  assert.equal(c._nav.cur.kind, "builder", "Back returns to the builder");
});

test("the builder's favorites name opens the favorites grid, and Back returns", async () => {
  const c = await builder();
  assert.match(html(c), /<button class="bt"[^>]*data-act="open-favs"[^>]*>favorites<\/button>/);
  act(c, "open-favs");
  assert.deepEqual([c._nav.cur.kind, c._view], ["grid", c.constructor.FAV_VIEW]);
  act(c, "nav-back");
  assert.equal(c._nav.cur.kind, "builder");
});

test("a setting's label does not stretch, so its control sits next to it", async () => {
  const c = await builder();
  const sl = rule(c, ".setting .sl");
  assert.ok(sl, ".setting .sl rule exists");
  assert.doesNotMatch(sl, /flex:\s*1\b/);
});

test("the Saved rotations section does not shrink in the window's column", async () => {
  const c = await builder();
  const saved = rule(c, ".saved");
  assert.ok(saved, ".saved rule exists");
  assert.match(saved, /flex:\s*0 0 auto/);
});

test("Back from a tag's grid restores the builder's tag list scroll", async () => {
  const c = await builder();
  // The fake shadow root has no DOM: give it the builder's tag list.
  const list = { scrollTop: 480 };
  c.shadowRoot.querySelector = (sel) => (sel === ".bgrid.scroll" && c._builder ? list : null);
  act(c, "open-tag", { tag: "sea" });
  list.scrollTop = 0; // a fresh builder DOM starts at the top
  act(c, "nav-back");
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(list.scrollTop, 480);
});

test("a builder tag button only covers its name, not the row's empty width", async () => {
  const c = await builder();
  const bt = rule(c, ".brow button.bt");
  assert.ok(bt, ".brow button.bt rule exists");
  assert.match(bt, /flex:\s*0 1 auto/);
});

test("a builder opened again after × starts at the top of the tag list", async () => {
  const c = await builder();
  const list = { scrollTop: 480 };
  c.shadowRoot.querySelector = (sel) => (sel === ".bgrid.scroll" && c._builder ? list : null);
  act(c, "open-tag", { tag: "sea" });
  act(c, "nav-back");
  assert.equal(list.scrollTop, 480, "Back keeps the position");
  act(c, "close");
  act(c, "builder");
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(list.scrollTop, 0, "a fresh builder is a fresh view");
});
