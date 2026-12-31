import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const TAGS = [
  { tag: "Alps", count: 3 }, { tag: "birds", count: 5 },
  { tag: "city", count: 5 }, { tag: "samsung-artist-martin-parr", count: 2 },
];
const ITEMS = [
  { id: "a.jpg", tags: ["Alps"] }, { id: "b.jpg", tags: ["Alps"] },
  { id: "c.jpg", tags: ["city"] }, { id: "d.jpg", tags: ["birds"] },
];

async function mounted({ tags = TAGS, items = ITEMS, playlist = ["a.jpg", "b.jpg", "c.jpg"], load = {} } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    indexes: { entryA: makeIndex("entryA", { tags, items, frame: { playlist, rule: "Alps, city" } }) } });
  const { card } = await mountCard(hass, {}, load);
  return { card, hass };
}

function click(card, act, data = {}) {
  card.shadowRoot.dispatch("click", {
    target: {
      closest: (s) => s === "button[data-act]" ? { dataset: { act, ...data } } : null,
      classList: { contains: () => false }, dataset: {},
    },
  });
}

async function picker() {
  const { card } = await mounted();
  click(card, "builder");
  click(card, "manager-pick", { sign: "inc" });
  return card;
}

const GOLDEN = JSON.parse(readFileSync(new URL("../fixtures/picker_markup.json", import.meta.url), "utf8"));

test("the picker tiles are byte-identical to the base", async () => {
  assert.equal((await picker())._pickerTagsHtml(), GOLDEN.tiles);
});

test("the wide and short picker bars are byte-identical to the base", async () => {
  const card = await picker();
  assert.deepEqual([card._pickerBarHtml(), card._pickerBarHtml(true)], GOLDEN.bars);
});

test("the picker filters, patches, searches and jumps only inside the window", async () => {
  const card = await picker();
  const root = [];
  const window = [];
  const stale = { dataset: { libraryTag: "Alps", tag: "Alps" }, hidden: true };
  const tile = { dataset: { libraryTag: "birds", tag: "birds" }, hidden: false };
  card._staleTags = new WeakSet([stale]);
  const updated = [];
  card._tagPatcher = () => (button) => {
    updated.push([button.dataset.tag, button.hidden]);
    card._staleTags.delete(button);
  };
  const bar = { innerHTML: "" };
  const field = { value: "" };
  const node = { contains: () => false,
    querySelector: (s) => { window.push(s); return s === ".manager-search" ? field : null; },
    querySelectorAll: (s) => {
      window.push(s);
      return s === ".taglist .tag-pick" ? [stale, tile] : s === ".picker-bar" ? [bar] : [];
    },
  };
  card.shadowRoot.querySelector = (s) => { root.push(s); return s === ".panel.window" ? node : null; };
  card.shadowRoot.querySelectorAll = (s) => { root.push(s); return []; };
  card._pickerSearch("Al");
  card._pickerLetter("A");
  for (const s of [".taglist .tag-pick", ".picker-bar", ".picker-stick", ".manager-search"]) {
    assert.ok(window.includes(s), s);
    assert.ok(!root.includes(s), s);
  }
  assert.deepEqual(updated, [["Alps", true]], "patch before the tile becomes visible");
  assert.deepEqual([stale.hidden, tile.hidden, field.value], [false, true, "Al"]);
  assert.match(bar.innerHTML, /1 of 5 tags/);
});

test("the manager measures the picker tags and not the library tags", async () => {
  const card = await picker();
  const at = (top) => ({ getBoundingClientRect: () => ({ top }) });
  const node = { querySelector: (s) => s === ".taglist" ? at(400)
    : s === ".tag-picker" ? { hidden: false } : null };
  card.shadowRoot.querySelector = (s) => s === ".panel.window" ? node : s === ".bgrid.scroll" ? at(100)
    : s === ".taglist" ? at(-50) : s === ".tag-picker" ? { hidden: false } : null;
  assert.equal(card._managerPlace().tagsTop, 300);
});

test("tag sorters distinguish name, count, fewest and picker use", async () => {
  const { card } = await mounted();
  const tags = new Map([
    ["a", { name: "a", count: 3 }], ["b", { name: "B", count: 5 }],
    ["c", { name: "c", count: 5 }], ["d", { name: "d", count: 1 }],
  ]);
  const { byName, byCount, byFewest, byUse } = card._tagSorters(tags, new Map([["a", 2], ["c", 1]]));
  for (const [compare, want] of [[byName, "abcd"], [byCount, "bcad"], [byFewest, "dabc"], [byUse, "acbd"]]) {
    assert.equal([...tags.keys()].sort(compare).join(""), want);
  }
});

test("a segment uses the accessible name and appends the decoration", async () => {
  const { card } = await mounted();
  assert.equal(card._segHtml({ cls: "picker-order", label: "Order", act: "lib-sort", name: "sort", options: [
    { value: "az", text: "Z–A", on: true, say: 'Z–A, "descending"', mark: "<i>↓</i>" },
    { value: "most", text: "Most photos", on: false },
  ] }), '<span class="picker-order" role="group" aria-label="Order">'
    + '<button data-act="lib-sort" data-sort="az" aria-pressed="true" aria-label="Z–A, &quot;descending&quot;">Z–A<i>↓</i></button>'
    + '<button data-act="lib-sort" data-sort="most" aria-pressed="false">Most photos</button></span>');
});

test("letter lookup skips hidden and untagged tiles", async () => {
  const { card } = await mounted();
  const tiles = [{ dataset: { tag: "Alps" }, hidden: false }, { dataset: { tag: "city" }, hidden: true },
    { dataset: { tag: "Coast" }, hidden: false }, { dataset: {}, hidden: false }];
  assert.equal(card._letterTile(tiles, "c"), tiles[2]);
  assert.equal(card._letterTile(tiles, "A"), tiles[0]);
  assert.equal(card._letterTile(tiles, "Z"), null);
});
