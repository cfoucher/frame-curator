import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { FRAME_A, frameRegistry, makeHass, makeIndex, makeStorage, mountCard, viewDom } from "./helpers.mjs";

const TAGS = [
  { tag: "Alps", count: 3 }, { tag: "birds", count: 5 },
  { tag: "city", count: 5 }, { tag: "samsung-artist-martin-parr", count: 2 },
];
const ITEMS = [
  { id: "a.jpg", tags: ["Alps"] }, { id: "b.jpg", tags: ["Alps"] },
  { id: "c.jpg", tags: ["city"] }, { id: "d.jpg", tags: ["birds"] },
];

async function mounted({
  tags = TAGS, items = ITEMS, playlist = ["a.jpg", "b.jpg", "c.jpg"], rule = "Alps, city", entityRule, load = {},
} = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const states = entityRule === undefined ? {} : {
    [a.ids.rotation_rule]: { state: rule, attributes: { full_rule: entityRule } },
  };
  const hass = makeHass({ display: a.display, full: a.full,
    states, indexes: { entryA: makeIndex("entryA", { tags, items, frame: { playlist, rule } }) } });
  const { card } = await mountCard(hass, {}, load);
  return { card, hass, ruleId: a.ids.rotation_rule };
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

const html = (card) => card.shadowRoot.innerHTML;
const lib = (card) => html(card).split('<div class="lib">')[1]?.split("</ha-card>")[0] || "";
const bar = (card) => lib(card).split('<div class="taglist lib-grid">')[0];
const tagTiles = (card) => [...lib(card).matchAll(/<button class="tag-pick lib-tag[^"]*" data-act="tag" data-tag="([^"]+)"([^>]*)>/g)];
const tags = (card, onlyShown = false) => tagTiles(card).filter((m) => !onlyShown || !/\shidden\b/.test(m[2])).map((m) => m[1]);
const type = (card, value) => card.shadowRoot.dispatch("input", {
  target: { value, classList: { contains: (s) => s === "search" } },
});
const STORE = "frame_curator.sort.v1:entryA";

test("the library shows a grid of tiles with total and rotation counts", async () => {
  const { card } = await mounted();
  assert.match(lib(card), /<div class="taglist lib-grid">/);
  assert.doesNotMatch(html(card), /class="chips"|class="chip tag/);
  assert.match(lib(card), /<button class="tag-pick lib-tag on" data-act="tag" data-tag="Alps" title="Alps"><b class="tag-name">Alps<\/b><span class="tag-note">3 photos<i class="lib-in"> · 2 in rotation<\/i><\/span><\/button>/);
  assert.match(lib(card), /class="tag-pick lib-tag" data-act="tag" data-tag="birds" title="birds"><b class="tag-name">birds<\/b><span class="tag-note">5 photos<\/span>/);
  for (const [markup] of tagTiles(card)) {
    assert.deepEqual([...markup.matchAll(/\b(data-[\w-]+)=/g)].map((m) => m[1]), ["data-act", "data-tag"]);
  }
});

test("rotation counts count each tag once per photo, ignoring case", async () => {
  const { card } = await mounted({ items: [
    { id: "a.jpg", tags: ["Alps", "ALPS", "alps"] }, { id: "b.jpg", tags: ["alps"] },
  ], playlist: ["a.jpg", "b.jpg", "missing.jpg"] });
  assert.match(lib(card), /data-tag="Alps"[^>]*>[^]*?3 photos<i class="lib-in"> · 2 in rotation/);
  assert.match(bar(card), /In rotation · 1/);
});

test("the scope and sort controls name their counts, order and next direction", async () => {
  const { card } = await mounted();
  for (const [sort, name, count, letters] of [
    ["az", ["A–Z", "ascending. Activate to sort Z to A.", "↑", true], ["Most photos", "descending", "↓", false], true],
    ["za", ["Z–A", "descending. Activate to sort A to Z.", "↓", true], ["Most photos", "descending", "↓", false], true],
    ["most", ["A–Z", "ascending", "↑", false], ["Most photos", "descending. Activate for fewest photos.", "↓", true], false],
    ["fewest", ["A–Z", "ascending", "↑", false], ["Fewest photos", "ascending. Activate for most photos.", "↑", true], false],
  ]) {
    card._setTagSort(sort);
    const markup = bar(card);
    assert.match(markup, /All tags · 4/);
    assert.equal(markup.split("In rotation").length - 1, 1);
    assert.match(markup, /In rotation · 2/);
    const buttons = [...markup.matchAll(/<button data-act="lib-sort"[^>]*>[^]*?<\/button>/g)].map((m) => m[0]);
    assert.deepEqual(buttons, [name, count].map(([label, say, arrow, on], i) =>
      `<button data-act="lib-sort" data-sort="${i === 0 ? "az" : "most"}" aria-pressed="${on}" aria-label="${label}, ${say}">${label}<i class="lib-dir" aria-hidden="true">${arrow}</i></button>`));
    assert.doesNotMatch(markup, /data-dir=|aria-sort=/);
    assert.deepEqual([...markup.matchAll(/data-letter="([A-Z])"/g)].map((m) => m[1]), letters ? [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"] : []);
  }
});

test("sort toggles the current direction and starts the other sort in its default direction", async () => {
  const { card } = await mounted();
  for (const [button, expected, order] of [
    ["az", "za", [TAGS[3].tag, "city", "birds", "Alps"]],
    ["az", "az", ["Alps", "birds", "city", TAGS[3].tag]],
    ["most", "most", ["birds", "city", "Alps", TAGS[3].tag]],
    ["most", "fewest", [TAGS[3].tag, "Alps", "birds", "city"]],
    ["az", "az", ["Alps", "birds", "city", TAGS[3].tag]],
    ["az", "za", [TAGS[3].tag, "city", "birds", "Alps"]],
    ["most", "most", ["birds", "city", "Alps", TAGS[3].tag]],
  ]) {
    click(card, "lib-sort", { sort: button });
    assert.equal(card._tagSort(), expected);
    assert.deepEqual(tags(card), order);
  }
  click(card, "lib-sort", { sort: "bogus" });
  click(card, "lib-sort");
  assert.equal(card._tagSort(), "most");
});

test("sort preferences persist by frame without replacing gallery sorts", async () => {
  const storage = makeStorage({ [STORE]: JSON.stringify({ tag: "name" }) });
  const load = { storage };
  const { card } = await mounted({ load });
  click(card, "lib-sort", { sort: "most" });
  click(card, "lib-sort", { sort: "most" });
  assert.deepEqual(JSON.parse(storage.getItem(STORE)), { tag: "name", tags: "fewest" });
  assert.match(bar((await mounted({ load })).card), /aria-pressed="true" aria-label="Fewest photos, ascending/);
  for (const value of ["za", "most", "az", "rotation", "bogus", 7, null, { by: "az", dir: "desc" }]) {
    storage.setItem(STORE, JSON.stringify({ tags: value }));
    const { card: again } = await mounted({ load });
    assert.equal(again._tagSort(), ["za", "most"].includes(value) ? value : "az");
    assert.equal(bar(again).includes('class="picker-letters"'), value !== "most");
  }
});

test("an unavailable storage write keeps the choice in memory only for that frame", async () => {
  const storage = makeStorage({ [STORE]: JSON.stringify({ tags: "az" }) });
  const { card } = await mounted({ load: { storage } });
  storage.setItem = () => { throw new Error("quota exceeded"); };
  click(card, "lib-sort", { sort: "most" });
  click(card, "lib-sort", { sort: "most" });
  card._setTagSort("rotation");
  card._setTagSort("bogus");
  assert.equal(card._tagSort(), "fewest");
  assert.match(bar(card), /aria-pressed="true" aria-label="Fewest photos, ascending/);
  assert.deepEqual(tags(card), [TAGS[3].tag, "Alps", "birds", "city"]);
  const frame = card._frame;
  card._frame = { entry_id: "entryB" };
  assert.equal(card._tagSort(), "az");
  card._frame = frame;
  assert.equal(card._tagSort(), "fewest");
});

test("rotation scope filters tiles, but search looks in all tags and scope is not persisted", async () => {
  const storage = makeStorage();
  const { card } = await mounted({ load: { storage } });
  click(card, "lib-scope", { scope: "rotation" });
  assert.deepEqual(tags(card, true), ["Alps", "city"]);
  type(card, "BIR");
  card._render();
  assert.deepEqual(tags(card, true), ["birds"]);
  assert.match(bar(card), /1 of 4 tags.*Clear search/);
  click(card, "clear-tag-filter");
  card._render();
  assert.deepEqual(tags(card, true), ["Alps", "city"]);
  const { card: again } = await mounted({ load: { storage } });
  assert.match(bar(again), /data-scope="all" aria-pressed="true"/);
  assert.deepEqual(tags(again, true), tags(again));
});

test("scope returns to All tags if a fresh index has no tags in rotation", async () => {
  const playlist = ["a.jpg"];
  const { card } = await mounted({ playlist });
  click(card, "lib-scope", { scope: "rotation" });
  click(card, "lib-sort", { sort: "az" });
  assert.deepEqual(tags(card, true), ["Alps"]);
  playlist.pop();
  await card._load();
  assert.match(bar(card), /data-scope="rotation" aria-pressed="false" disabled>In rotation · 0/);
  assert.match(bar(card), /data-scope="all" aria-pressed="true"/);
  assert.deepEqual(tags(card, true), [TAGS[3].tag, "city", "birds", "Alps"]);
});

const RULE_TAGS = [...TAGS.slice(0, 3), { tag: "coast", count: 1 }];
const missingRows = (card) => [...lib(card).matchAll(/<div class="tag-pick lib-tag rule-missing[^"]*"[^>]*>[^]*?<\/div>/g)]
  .map(([row]) => row);
const shownTags = (tiles) => tiles.filter((tile) => !tile.hidden).map((tile) => tile.dataset.tag);

test("In rule is third in Which tags and counts unique tag terms from the applied rule", async () => {
  const { card } = await mounted({
    tags: RULE_TAGS, rule: "coast", entityRule: "Alps + favorites + #a1b2c3d4, -birds + city + ALPS",
  });
  const scopes = bar(card).match(/aria-label="Which tags">([^]*?)<\/span>/)[1];
  assert.deepEqual([...scopes.matchAll(/data-scope="([^"]+)"/g)].map((m) => m[1]), ["all", "rotation", "rule"]);
  assert.match(scopes, /In rule · 3/);
  assert.equal(card._ruleTagScope().count, 3);
  click(card, "lib-scope", { scope: "rule" });
  assert.deepEqual(tags(card, true), ["Alps", "birds", "city"]);
});

test("rule scope marks included, excluded and shared terms once with counts", async () => {
  const { card } = await mounted({
    tags: [{ tag: "Alps", count: 3 }, { tag: "shared", count: 5 }, { tag: "coast", count: 1 }, { tag: "ash", count: 2 }],
    items: [{ id: "a.jpg", tags: ["Alps"] }, { id: "b.jpg", tags: ["shared"] }],
    playlist: ["a.jpg"], rule: "alps + shared, missing -Shared -ash",
  });
  assert.match(bar(card), /In rule · 4/);
  click(card, "lib-scope", { scope: "rule" });
  assert.equal(card._tagSort(), "az");
  click(card, "lib-sort", { sort: "most" });
  assert.deepEqual(tags(card, true), ["shared", "Alps", "ash"]);
  click(card, "lib-sort", { sort: "az" });
  assert.deepEqual(tags(card, true), ["Alps", "ash", "shared"]);
  const tile = (name) => lib(card).match(new RegExp(`<button class="tag-pick lib-tag[^"]*" data-act="tag" data-tag="${name}"[^]*?</button>`))[0];
  assert.match(tile("Alps"), /class="tag-pick lib-tag rule-inc".*3 photos<i class="lib-in"> · 1 in rotation<\/i>.*>Included</);
  assert.doesNotMatch(tile("Alps"), /Excluded/);
  assert.match(tile("ash"), /class="tag-pick lib-tag rule-exc".*>Excluded</);
  assert.doesNotMatch(tile("ash"), /Included/);
  assert.match(tile("shared"), /class="tag-pick lib-tag rule-inc rule-exc".*5 photos<i class="lib-in"> · 0 in rotation<\/i>.*>Included<.*>Excluded</);
  assert.match(missingRows(card)[0], /data-tag="missing".*Not in library/);
  const css = html(card).split("</style>")[0];
  assert.match(css, /\.lib \.tag-pick\.rule-inc \{ border-color: var\(--rotation-blue\); background: var\(--rotation-blue-tint\);/);
  assert.match(css, /\.lib \.tag-pick\.rule-exc \{ border-color: var\(--rotation-red\); background: var\(--rotation-red-tint\);/);
  assert.match(css, /\.lib \.tag-pick:is\(\.rule-inc, \.rule-exc\) \.tag-note \{ white-space: normal; overflow-wrap: anywhere; \}/);
  assert.match(css, /\.lib \.taglist \.tag-pick:is\(\.rule-inc, \.rule-exc\):not\(\[hidden\]\) \{[^}]*height: auto;/);
});

test("rule scope lists missing terms once as non-links", async () => {
  const { card } = await mounted({
    tags: [{ tag: "coast", count: 1 }], items: [{ id: "a.jpg", tags: ["coast"] }],
    rule: "+Ghost, favorites -ghost, +a<b, +#deadbeef",
  });
  assert.match(bar(card), /In rule · 2/);
  click(card, "lib-scope", { scope: "rule" });
  const rows = missingRows(card);
  assert.equal(rows.length, 2);
  assert.match(rows[0], /data-tag="a&lt;b" title="a&lt;b"><b class="tag-name">a&lt;b<\/b>/);
  assert.match(rows[1], /data-tag="ghost".*>Included<.*>Excluded</);
  for (const row of rows) {
    assert.match(row, /Not in library/);
    assert.doesNotMatch(row, /<button|data-act=|href=/);
  }
  assert.match(bar(card), /data-letter="A" disabled/);
  assert.match(bar(card), /data-letter="G" disabled/);
});

test("rule tags omit favorites and picture IDs and fall back when the applied rule has no tag terms", async () => {
  const { card, hass, ruleId } = await mounted({ tags: RULE_TAGS, entityRule: "favorites + #a1b2c3d4, -faves -#deadbeef" });
  assert.match(bar(card), /data-scope="rule" aria-pressed="false" disabled>In rule · 0/);
  click(card, "lib-scope", { scope: "rule" });
  assert.equal(card._libScope, "all");
  hass.states[ruleId] = { state: "Alps", attributes: { full_rule: "Alps" } };
  card._render();
  click(card, "lib-scope", { scope: "rule" });
  assert.match(bar(card), /data-scope="rule" aria-pressed="true">In rule · 1/);
  hass.states[ruleId] = { state: "favorites", attributes: { full_rule: "favorites" } };
  card._render();
  assert.equal(card._libScope, "all");
  assert.match(bar(card), /data-scope="all" aria-pressed="true">All tags · 4/);
});

test("rule scope survives an empty playlist and does not persist across reloads", async () => {
  const playlist = ["a.jpg"];
  const load = { storage: makeStorage() };
  const { card } = await mounted({ tags: RULE_TAGS, playlist, rule: "Alps", load });
  click(card, "lib-scope", { scope: "rule" });
  playlist.pop();
  await card._load();
  assert.match(bar(card), /data-scope="rotation" aria-pressed="false" disabled>In rotation · 0/);
  assert.match(bar(card), /data-scope="rule" aria-pressed="true">In rule · 1/);
  assert.deepEqual(tags(card, true), ["Alps"]);
  assert.match(bar((await mounted({ tags: RULE_TAGS, playlist, load })).card), /data-scope="all" aria-pressed="true"/);
});

test("rule scope search and clear search match render and live-patch paths", async () => {
  const { card } = await mounted({ tags: RULE_TAGS, rule: "Alps, missingterm" });
  click(card, "lib-scope", { scope: "rule" });
  assert.match(bar(card), /data-scope="all" aria-pressed="false">All tags · 4/);
  type(card, "cIt");
  card._render();
  assert.deepEqual(tags(card, true), ["city"]);
  assert.match(bar(card), /1 of 5 tags.*Clear search/);
  assert.match(missingRows(card)[0], /data-tag="missingterm"[^>]* hidden>/);

  const tiles = [
    { dataset: { tag: "city" }, hidden: true },
    { dataset: { tag: "birds" }, hidden: true },
    { dataset: { tag: "Alps" }, hidden: true },
    { dataset: { tag: "missingterm" }, hidden: false, tagName: "DIV" },
  ];
  const field = { value: "" };
  const result = { innerHTML: "" };
  card.shadowRoot.querySelectorAll = (s) => s === "ha-card .lib-grid .tag-pick" ? tiles : [];
  card.shadowRoot.querySelector = (s) => ({ ".head .search": field, "ha-card .lib-bar": result })[s] || null;
  card._applyTagFilter();
  assert.equal(field.value, "cIt");
  assert.deepEqual(shownTags(tiles), ["city"]);
  assert.match(result.innerHTML, /1 of 5 tags.*Clear search/);
  type(card, "i");
  assert.deepEqual(shownTags(tiles), ["city", "birds", "missingterm"]);
  assert.match(result.innerHTML, /3 of 5 tags.*Clear search/);
  type(card, "TERM");
  assert.deepEqual(shownTags(tiles), ["missingterm"]);
  click(card, "clear-tag-filter");
  assert.equal(field.value, "");
  assert.match(result.innerHTML, /data-scope="rule" aria-pressed="true">In rule · 2/);
  assert.deepEqual(shownTags(tiles), ["Alps", "missingterm"]);
  card._render();
  assert.deepEqual(tags(card, true), ["Alps"]);
  assert.doesNotMatch(missingRows(card)[0], / hidden>/);
});

test("live filtering hides stale missing rows after the rule loses its terms", async () => {
  const { card, hass, ruleId } = await mounted({ tags: RULE_TAGS, entityRule: "Alps, missingterm" });
  click(card, "lib-scope", { scope: "rule" });
  assert.match(bar(card), /data-scope="rule" aria-pressed="true"/);
  const tiles = [
    { dataset: { tag: "city" }, hidden: true, tagName: "BUTTON" },
    { dataset: { tag: "Alps" }, hidden: false, tagName: "BUTTON" },
    { dataset: { tag: "missingterm" }, hidden: false, tagName: "DIV" },
  ];
  const result = { innerHTML: "" };
  card.shadowRoot.querySelectorAll = (s) => s === "ha-card .lib-grid .tag-pick" ? tiles : [];
  card.shadowRoot.querySelector = (s) => s === "ha-card .lib-bar" ? result : null;
  hass.states[ruleId] = { state: "favorites", attributes: { full_rule: "favorites" } };
  card._applyTagFilter();
  assert.deepEqual(shownTags(tiles), ["city", "Alps"]);
  assert.match(result.innerHTML, /data-scope="all" aria-pressed="true">All tags · 4/);
});

test("closing an open gallery renders the latest rule marks and missing rows", async () => {
  const { card, hass, ruleId } = await mounted({ tags: RULE_TAGS, entityRule: "Alps, missingterm" });
  click(card, "lib-scope", { scope: "rule" });
  click(card, "all");
  const { dom, parse } = viewDom(card);
  parse();
  assert.ok(dom.tiles.length > 0);
  assert.match(html(card), /<ha-card inert>/);
  assert.match(lib(card), /class="tag-pick lib-tag rule-inc" data-act="tag" data-tag="Alps"/);

  hass.states[ruleId] = { state: "birds -Alps, newterm", attributes: { full_rule: "birds -Alps, newterm" } };
  const inert = html(card);
  card._update();
  assert.equal(html(card), inert);
  click(card, "close");

  assert.doesNotMatch(html(card), /<ha-card inert>/);
  assert.deepEqual(tags(card, true), ["Alps", "birds"]);
  assert.match(lib(card), /class="tag-pick lib-tag rule-exc" data-act="tag" data-tag="Alps"/);
  assert.deepEqual(missingRows(card).map((row) => row.match(/data-tag="([^"]+)"/)[1]), ["newterm"]);
});

test("typing updates only tile visibility, the result bar and the empty message", async () => {
  const { card } = await mounted();
  const tiles = TAGS.map(({ tag }) => ({ dataset: { tag }, hidden: false }));
  const result = { innerHTML: "" };
  const empty = { hidden: true };
  const root = card.shadowRoot;
  root.querySelectorAll = (s) => s === "ha-card .lib-grid .tag-pick" ? tiles : [];
  root.querySelector = (s) => ({ "ha-card .lib-bar": result, "ha-card .lib-empty": empty })[s] || null;
  const snapshot = root.innerHTML;
  let builds = 0;
  Object.defineProperty(root, "innerHTML", { get: () => snapshot, set: () => { builds++; } });
  type(card, "cIt");
  assert.deepEqual(tiles.filter((tile) => !tile.hidden).map((tile) => tile.dataset.tag), ["city"]);
  assert.match(result.innerHTML, /1 of 4 tags/);
  assert.equal(empty.hidden, true);
  type(card, "zebra");
  assert.match(result.innerHTML, /0 of 4 tags/);
  assert.ok(tiles.every((tile) => tile.hidden));
  assert.equal(empty.hidden, false);
  assert.equal(builds, 0);
});

test("a tag opens its gallery without changing the rule; the tile receives focus again", async () => {
  const { card, hass } = await mounted();
  const focused = [];
  const tile = { dataset: { act: "tag", tag: "Alps" }, tagName: "BUTTON", tabIndex: 0, isConnected: false,
    getClientRects: () => [1], focus: (opts) => focused.push(opts) };
  card.shadowRoot.querySelectorAll = (s) => s.startsWith("button,") ? [tile] : [];
  card._onClick({ target: {
    closest: (s) => s === "button[data-act]" ? tile : null,
    classList: { contains: () => false }, dataset: {},
  } });
  assert.equal(card._view, "Alps");
  assert.match(lib(card), /class="tag-pick lib-tag on active" data-act="tag" data-tag="Alps"/);
  assert.equal(card._index.frame.rule, "Alps, city");
  assert.deepEqual(hass.calls.services, []);
  click(card, "close");
  assert.deepEqual(focused, [{ preventScroll: true }]);
});

test("a sort flip restores focus without moving the page", async () => {
  const scrolls = [];
  const { card } = await mounted({ load: { globals: { window: { scrollTo: (...args) => scrolls.push(args) } } } });
  const focused = [];
  const before = { tagName: "BUTTON", dataset: { act: "lib-sort", sort: "az" } };
  const after = { ...before, tabIndex: 0, getClientRects: () => [1], focus: (opts) => focused.push(opts) };
  const root = card.shadowRoot;
  root.activeElement = before;
  root.querySelector = (s) => s === "ha-card .lib"
    ? { contains: (el) => el === before, querySelectorAll: () => [after] } : null;
  let markup = root.innerHTML;
  Object.defineProperty(root, "innerHTML", {
    get: () => markup, set: (value) => { markup = value; root.activeElement = null; },
  });
  click(card, "lib-sort", { sort: "az" });
  assert.match(bar(card), /data-sort="az" aria-pressed="true" aria-label="Z–A, descending/);
  assert.deepEqual(focused, [{ preventScroll: true }]);
  click(card, "lib-scope", { scope: "rotation" });
  assert.deepEqual(scrolls, []);
});

test("a letter jumps to the first shown tile in page order and gives it focus", async () => {
  const { card } = await mounted();
  const calls = [];
  const asked = [];
  const tile = (tag, hidden = false) => ({ dataset: { tag }, hidden,
    scrollIntoView: (opts) => calls.push(["scroll", tag, opts]), focus: (opts) => calls.push(["focus", tag, opts]),
  });
  const tiles = [tile("castle", true), tile("city"), tile("coast")];
  card.shadowRoot.querySelectorAll = (s) => { asked.push(s); return s === "ha-card .lib-grid button.tag-pick" ? tiles : []; };
  card.shadowRoot.querySelector = (s) => { asked.push(s); return null; };
  click(card, "lib-letter", { letter: "C" });
  click(card, "lib-letter", { letter: "Z" });
  tiles.reverse();
  click(card, "lib-letter", { letter: "C" });
  assert.deepEqual(calls, ["city", "coast"].flatMap((tag) => [
    ["scroll", tag, { block: "start" }], ["focus", tag, { preventScroll: true }],
  ]));
  assert.ok(!asked.some((s) => [".bgrid.scroll", ".picker-stick", ".taglist .tag-pick"].includes(s)));
});

test("a picker letter never scrolls a library tile", async () => {
  const card = await picker();
  const libraryTile = { dataset: { tag: "Alps" },
    scrollIntoView: () => assert.fail("the picker scrolled a library tile"),
    focus: () => assert.fail("the picker focused a library tile") };
  card.shadowRoot.querySelectorAll = (s) => {
    if (s === ".taglist .tag-pick") assert.fail("the picker queried tiles on the root");
    return s === "ha-card .lib-grid .tag-pick" ? [libraryTile] : [];
  };
  click(card, "picker-letter", { letter: "A" });
  assert.ok(card._builder);
});

test("the tile tag and visible name are escaped", async () => {
  const { card } = await mounted({ tags: [{ tag: 'a<b"c', count: 2 }] });
  assert.match(lib(card), /data-tag="a&lt;b&quot;c" title="a&lt;b&quot;c"><b class="tag-name">a&lt;b&quot;c<\/b>/);
  assert.doesNotMatch(lib(card), /<b"c/);
});

test("library styles keep hidden tiles hidden and place tiles in the page", async () => {
  const { card } = await mounted();
  const css = html(card).split("</style>")[0];
  assert.doesNotMatch(html(card), /lib-scroll/);
  assert.doesNotMatch(css, /\.lib(?:-bar|-grid)?\s*\{[^}]*(max-height|overflow|mask|position:\s*sticky)/);
  assert.deepEqual(Object.keys(card._scroll).sort(), ["builder", "light", "view"]);
  assert.match(css, /\.lib \.taglist \.tag-pick:not\(\[hidden\]\) \{ display: grid; [^}]*height: max\(46px, 3\.25em\);/);
  assert.match(css, /\.taglist \.tag-pick\[hidden\] \{ display: none; \}/);
  assert.match(css, /\.taglist \.tag-pick \{[^}]*content-visibility: auto;/);
  assert.match(css, /\.lib \.tag-pick \{ scroll-margin-top: calc\(var\(--header-height, 56px\) \+ 8px\); \}/);
  assert.match(css, /\.tag-pick \{ scroll-margin-top: calc\(var\(--stick-h, 170px\) \+ 4px\); \}/);
  assert.equal([...css.matchAll(/\.lib, \.panel\.window \{/g)].length, 2);
  assert.match(css, /@container fab-card \(max-width: 480px\) \{\s*\.lib \.taglist \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \}/);
});
