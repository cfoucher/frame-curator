// 2.1.3: the "Filter tags" text survives opening a tag. The filter lived
// only in the DOM (the input's value and each chip's style.display), so any
// full render (opening a tag, closing the view, an index refresh) rebuilt
// the header from the template and dropped it.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

async function mounted() {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: () => makeIndex("entryA") } });
  const { card, storage } = await mountCard(hass);
  return { card, storage };
}

// Type into the filter: the delegated input listener on the shadow root.
function type(card, value) {
  card.shadowRoot.dispatch("input", { target: { classList: { contains: (k) => k === "search" }, value } });
}

function click(card, act, dataset = {}) {
  card._onClick({
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act, ...dataset } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

const searchInput = (html) => (html.match(/<input class="search"[^>]*>/) || [""])[0];

// Tags shown in the chip row (not hidden by the filter).
function shownTags(html) {
  const row = html.slice(html.indexOf('<div class="chips">'));
  return [...row.matchAll(/<button class="chip tag[^"]*" data-act="tag" data-tag="([^"]+)"([^>]*)>/g)]
    .filter(([, , rest]) => !/display:\s*none/.test(rest))
    .map(([, tag]) => tag);
}

test("typing filters, and clicking a chip keeps the text and the filtering", async () => {
  const { card } = await mounted();
  type(card, "sn");
  click(card, "tag", { tag: "snow" });
  const html = card.shadowRoot.innerHTML;
  assert.equal(card._view, "snow", "the tag view opened");
  assert.match(searchInput(html), /value="sn"/, "the input keeps its text");
  assert.deepEqual(shownTags(html), ["snow"], "the chips stay filtered");
});

test("closing and switching views keep the filter", async () => {
  const { card } = await mounted();
  type(card, "w");
  click(card, "tag", { tag: "winter" });
  click(card, "close-panel");
  assert.equal(card._view, null);
  assert.match(searchInput(card.shadowRoot.innerHTML), /value="w"/);
  assert.deepEqual(shownTags(card.shadowRoot.innerHTML), ["black-and-white", "snow", "winter"]);
  click(card, "favs");
  click(card, "all");
  assert.deepEqual(shownTags(card.shadowRoot.innerHTML), ["black-and-white", "snow", "winter"]);
});

test("an index refresh keeps the filter", async () => {
  const { card } = await mounted();
  type(card, "sum");
  await card._load();
  await flush();
  assert.match(searchInput(card.shadowRoot.innerHTML), /value="sum"/);
  assert.deepEqual(shownTags(card.shadowRoot.innerHTML), ["summer"]);
});

test("an in-place patch re-applies the chip filtering", async () => {
  const { card } = await mounted();
  click(card, "all");
  type(card, "sn");
  // A fake DOM for the open view: the chips and one tile per shown item.
  const chips = ["black-and-white", "snow", "summer", "winter"].map((tag) => ({ dataset: { tag }, style: { display: "" } }));
  const ids = card._visibleIds();
  const tiles = ids.map((id) => {
    const head = { innerHTML: "" };
    const foot = { innerHTML: "" };
    return { dataset: { id }, querySelector: (s) => (s === ".thead" ? head : s === ".tfoot" ? foot : null) };
  });
  const input = { value: "sn" };
  card.shadowRoot.querySelector = (s) => (s === ".panel.viewer .grid" ? {} : s === ".head .search" || s === "input.search" ? input : null);
  card.shadowRoot.querySelectorAll = (s) => (s === ".chip.tag" ? chips : s === ".panel.viewer .grid .tile" ? tiles : []);
  let renders = 0;
  const render = card._render.bind(card);
  card._render = () => { renders += 1; render(); };
  for (const chip of chips) chip.style.display = ""; // as if something reset them
  card._update();
  assert.equal(renders, 0, "patched in place");
  assert.deepEqual(chips.filter((c) => c.style.display !== "none").map((c) => c.dataset.tag), ["snow"]);
});

test("stepping through the photo popup keeps the filter", async () => {
  const { card } = await mounted();
  type(card, "sn");
  click(card, "all");
  const items = card._viewItems();
  card._openLightbox(items[0], items.map((i) => i.id));
  assert.equal(card._stepLightbox(1), true, "stepped to the next photo");
  card._render();
  assert.match(searchInput(card.shadowRoot.innerHTML), /value="sn"/);
  assert.deepEqual(shownTags(card.shadowRoot.innerHTML), ["snow"]);
});

test("the clear button shows only with text, and clears the filter", async () => {
  const { card } = await mounted();
  const clearBtn = (html) => (html.match(/<button class="search-clear"[^>]*>/) || [""])[0];
  assert.match(clearBtn(card.shadowRoot.innerHTML), /\shidden/, "hidden while empty");
  type(card, "sn");
  card._render();
  assert.doesNotMatch(clearBtn(card.shadowRoot.innerHTML), /\shidden/);
  assert.match(clearBtn(card.shadowRoot.innerHTML), /data-act="clear-tag-filter"/);
  assert.match(clearBtn(card.shadowRoot.innerHTML), /aria-label="Clear tag filter"/);
  click(card, "clear-tag-filter");
  card._render();
  const html = card.shadowRoot.innerHTML;
  assert.equal(card._tagFilter, "");
  assert.doesNotMatch(searchInput(html), /value="[^"]+"/);
  assert.deepEqual(shownTags(html), ["black-and-white", "snow", "summer", "winter"]);
});

test("emptying the input clears the filter", async () => {
  const { card } = await mounted();
  type(card, "sn");
  type(card, "");
  card._render();
  assert.deepEqual(shownTags(card.shadowRoot.innerHTML), ["black-and-white", "snow", "summer", "winter"]);
});

test("the filter text is escaped in the input", async () => {
  const { card } = await mounted();
  type(card, `"><b>&'`);
  card._render();
  assert.match(searchInput(card.shadowRoot.innerHTML), /value="&quot;&gt;&lt;b&gt;&amp;&#39;"/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /"><b>&'/);
});

test("a focused filter gets its focus and caret back after a re-render", async () => {
  const { card } = await mounted();
  type(card, "snow");
  card.shadowRoot.activeElement = { classList: { contains: (k) => k === "search" }, selectionStart: 2, selectionEnd: 3 };
  const calls = [];
  const fresh = {
    focus: (opts) => calls.push(["focus", opts]),
    setSelectionRange: (a, b) => calls.push(["select", a, b]),
  };
  const original = card.shadowRoot.querySelector.bind(card.shadowRoot);
  card.shadowRoot.querySelector = (s) => (s === ".head .search" ? fresh : original(s));
  click(card, "favs");
  assert.deepEqual(calls, [["focus", { preventScroll: true }], ["select", 2, 3]]);
});

test("the filter is not kept across a reload (a new card starts empty)", async () => {
  const { card, storage } = await mounted();
  type(card, "sn");
  assert.ok(![...storage.data.keys()].some((k) => /filter/i.test(k)), "nothing stored");
  const again = await mounted();
  assert.equal(again.card._tagFilter || "", "");
  assert.deepEqual(shownTags(again.card.shadowRoot.innerHTML), ["black-and-white", "snow", "summer", "winter"]);
});
