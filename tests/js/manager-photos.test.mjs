// The photos of Manage Rotation: those of the selected group or of the whole
// rotation, page by page with the loader of the views.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const pid = (i) => (0xa0000000 + i).toString(16);

function library(count, tagEvery = 0) {
  const items = [];
  for (let i = 0; i < count; i += 1) {
    const tags = tagEvery && i % tagEvery === 0 ? ["sea"] : ["land"];
    // Names in the order "Newest first" shows them: img0000 is the newest.
    const at = new Date(Date.UTC(2026, 0, 1) - i * 60000).toISOString();
    items.push({ id: `img${String(i).padStart(4, "0")}.jpg`, title: `img${i}`, pid: pid(i), tags, processed_at: at });
  }
  return items;
}

// Every second photo has only "sea", the others have "land" and "sea".
const both = (count) => library(count, 2).map((item) => ({ ...item, tags: item.tags.includes("sea") ? item.tags : [...item.tags, "sea"] }));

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

// The manager's DOM after a render: the window body, the grid, the end line and
// the sentinel. Appends go into grid.added.
function fakeDom(c) {
  const dom = {
    scroll: { scrollTop: 0 },
    grid: { added: "", insertAdjacentHTML(where, html) { assert.equal(where, "beforeend"); this.added += html; } },
    end: { innerHTML: "" },
    sentinel: { id: "sentinel" },
  };
  const map = {
    ".bgrid.scroll": dom.scroll,
    ".manager-photos .grid": dom.grid,
    ".manager-photos .pageend": dom.end,
    ".manager-photos .sentinel": dom.sentinel,
  };
  c.shadowRoot.querySelector = (selector) => map[selector] || null;
  return dom;
}

async function card(items, { rule = "sea", io = true, favorites = [], globals = {} } = {}) {
  FakeIO.all = [];
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const tags = [...new Set(items.flatMap((item) => item.tags))].sort().map((tag) => ({ tag, count: items.filter((item) => item.tags.includes(tag)).length }));
  const data = { items, tags, rule, playlist: [] };
  const hass = makeHass({
    display: a.display,
    full: a.full,
    service: () => ({ context: {}, response: { count: 2 } }),
    indexes: { entryA: () => makeIndex("entryA", { items: data.items, tags: data.tags, frame: { rule: data.rule, playlist: data.playlist, cursor: 0, favorites } }) },
  });
  const { card: c } = await mountCard(hass, {}, { globals: { ...(io ? { IntersectionObserver: FakeIO } : {}), ...globals } });
  const dom = fakeDom(c);
  // The rule entity reports a value, as after a change of the rule.
  const emit = (value) => {
    hass.states[a.ids.rotation_rule] = { state: value, attributes: { full_rule: value } };
    c.hass = hass;
  };
  return { c, dom, data, hass, emit };
}

function act(c, name, dataset = {}) {
  c._onClick({
    target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} },
  });
}

// The window's markup, without the card behind it and the styles.
const win = (c) => c.shadowRoot.innerHTML.slice(c.shadowRoot.innerHTML.indexOf('<div class="overlay"'));
const tiles = (html) => (html.match(/<div class="tile[ "]/g) || []).length;
const emptyLine = (html) => html.match(/<p class="manager-empty"( hidden)?>([^<]*)<\/p>/)?.slice(1);
const NO_TAG = "Add a required tag to see photos.";
const NO_PHOTO = "No photo matches. Remove a required or an excluded tag.";

test("the manager lists the photos of the group in the order of the All view, and opens with one page", async () => {
  const { c } = await card(library(500, 2)); // 250 photos with sea
  act(c, "builder");
  assert.deepEqual(c._managerItems().map((i) => i.id), c._viewItems(c.constructor.ALL_VIEW).filter((i) => i.tags.includes("sea")).map((i) => i.id));
  assert.equal(tiles(win(c)), 60);
  assert.match(win(c), /<button data-act="manager-scope" data-scope="group" aria-pressed="true">Group 1 · 250<\/button>\s*<button data-act="manager-scope" data-scope="all" aria-pressed="false">Whole rotation · 250<\/button>/);
  assert.match(win(c), /class="pageend[^"]*"[^>]*>Loading… 60 of 250</);
  assert.match(win(c), /<section class="manager-photos" aria-label="Photos">/);
  assert.deepEqual(emptyLine(win(c)), [" hidden", NO_PHOTO]);
  assert.doesNotMatch(win(c), /photo-jump|hand-note/);
});

test("the manager's list is made once per draft", async () => {
  const { c } = await card(library(100, 2));
  act(c, "builder");
  const list = c._managerItems();
  c._render();
  assert.equal(c._managerItems(), list, "a repaint does not make it again");
  act(c, "b-exc", { tag: "land" });
  assert.notEqual(c._managerItems(), list, "an edit does");
});

test("one observer at the window body loads the next page in place", async () => {
  const { c, dom } = await card(library(500, 2));
  act(c, "builder");
  assert.equal(live().length, 1);
  assert.equal(live()[0].options.root, dom.scroll);
  assert.deepEqual(live()[0].observed, [dom.sentinel]);
  live()[0].fire(true);
  assert.equal(tiles(dom.grid.added), 60);
  assert.equal(dom.end.innerHTML, "Loading… 120 of 250");
  assert.equal(c._visible, 120);
  act(c, "close");
  assert.equal(live().length, 0, "no observer after the window closed");
});

test("a photo excluded by hand stays in its group with the mark, and the count leaves it out", async () => {
  const { c } = await card(library(40, 2), { rule: `sea, -#${pid(0)}` });
  act(c, "builder");
  assert.match(win(c), />Group 1 · 19<\/button>/);
  assert.equal(c._managerItems().length, 20);
  assert.match(win(c), /<div class="tile mtile out" data-id="img0000\.jpg"[\s\S]*?aria-label="Open img0, excluded by hand"><\/button>\s*<em class="tile-out">Excluded<\/em>/);
  assert.match(win(c), /<button class="save-link hand-note" data-act="manager-scope" data-scope="all">1 photo excluded by hand<\/button>/);
  act(c, "manager-scope", { scope: "all" });
  assert.equal(c._managerItems().length, 19);
  assert.equal(c._managerItems().length, c._draftCount());
  assert.match(win(c), /<section class="singles" aria-label="Single photos"><div class="singles-head">/);
});

test("Whole rotation shows each photo once, also one included by hand", async () => {
  // Of each three: "sea", "land" and "sea", "land".
  const items = library(30).map((item, i) => ({ ...item, tags: [["sea"], ["land", "sea"], ["land"]][i % 3] }));
  const { c } = await card(items, { rule: `sea, land+sea, +#${pid(2)}` });
  act(c, "builder");
  act(c, "manager-scope", { scope: "all" });
  const ids = c._managerItems().map((item) => item.id);
  assert.equal(new Set(ids).size, ids.length, "no photo twice");
  assert.ok(ids.includes("img0002.jpg"), "the photo included by hand");
  assert.equal(ids.length, 21);
  assert.equal(ids.length, c._draftCount());
  assert.match(win(c), /aria-pressed="true">Whole rotation · 21<\/button>/);
  assert.match(win(c), /<span class="hand-note">A photo in two groups counts once\.<\/span>/);
  assert.equal(tiles(win(c)), 21);
});

test("Group is the default, and a change of group goes back to it", async () => {
  const { c } = await card(library(500, 2), { rule: "sea, land" });
  act(c, "builder");
  assert.equal("scope" in c._nav.cur, false);
  act(c, "manager-scope", { scope: "all" });
  assert.equal(c._nav.cur.scope, "all");
  live()[0].fire(true);
  assert.equal(c._visible, 120);
  act(c, "manager-scope", { scope: "all" });
  assert.equal(c._visible, 120, "the pressed button keeps the loaded pages");
  act(c, "g-select", { i: "1" });
  assert.equal("scope" in c._nav.cur, false);
  assert.equal(c._visible, 60);
  assert.match(win(c), /data-scope="group" aria-pressed="true">Group 2 · 250</);
  act(c, "manager-scope", { scope: "all" });
  act(c, "manager-scope", { scope: "group" });
  assert.equal("scope" in c._nav.cur, false);
});

test("without IntersectionObserver the manager has Show more", async () => {
  const { c, dom } = await card(library(500, 2), { io: false });
  act(c, "builder");
  assert.match(win(c), /<button class="more" data-act="more">Show more \(190 left\)<\/button>/);
  act(c, "more");
  assert.equal(tiles(dom.grid.added), 60);
  assert.match(dom.end.innerHTML, /120 of 250 shown/);
  assert.match(dom.end.innerHTML, /Show more \(130 left\)/);
});

test("the two empty states", async () => {
  const empty = await card(library(40, 2));
  act(empty.c, "builder");
  act(empty.c, "g-add");
  assert.deepEqual(emptyLine(win(empty.c)), [undefined, NO_TAG]);
  assert.equal(tiles(win(empty.c)), 0);
  assert.match(win(empty.c), /<div class="grid manager-grid"><\/div>/);

  const none = await card(library(40, 2), { rule: "sea+land" });
  act(none.c, "builder");
  assert.deepEqual(emptyLine(win(none.c)), [undefined, NO_PHOTO]);
  assert.equal(tiles(win(none.c)), 0);

  const byHand = await card(library(40, 2), { rule: `+#${pid(1)}` });
  act(byHand.c, "builder");
  act(byHand.c, "manager-scope", { scope: "all" });
  assert.equal(tiles(win(byHand.c)), 1);
  assert.equal(emptyLine(win(byHand.c))[0], " hidden");

  const css = byHand.c.shadowRoot.innerHTML.match(/<style>([\s\S]*?)<\/style>/)[1];
  assert.match(css, /\.manager-empty:not\(\[hidden\]\) ~ \.pageend \{ display: none; \}/, "no 'All 0 shown' below it");
});

test("a manager tile has a picture, up to two tags and no action buttons", async () => {
  const items = library(3);
  items[0].tags = ["sea", "snow & ice", "a\"b", "lights"];
  items[1].tags = ["sea"];
  items[2].tags = ["Sea", "cozy"];
  const { c } = await card(items);
  act(c, "builder");
  const tile = (id) => win(c).match(new RegExp(`<div class="tile mtile" data-id="${id}"[\\s\\S]*?<div class="tile-tags">[^<]*</div>`))[0];
  const tags = (id) => tile(id).match(/<div class="tile-tags">([^<]*)</)[1];
  assert.equal(tags("img0000.jpg"), "snow &amp; ice, a&quot;b", "the required tag is left out");
  assert.equal(tags("img0001.jpg"), "sea", "nothing else: its own tags");
  assert.equal(tags("img0002.jpg"), "cozy");
  assert.match(tile("img0000.jpg"), /title="sea, snow &amp; ice, a&quot;b, lights">/);
  assert.match(tile("img0000.jpg"), /<img class="thumb" loading="lazy" src="\/thumb\/img0000\.jpg" alt="img0">\s*<button type="button" class="tile-open" data-act="open-photo" data-id="img0000\.jpg" aria-label="Open img0"><\/button>/);
  assert.doesNotMatch(win(c), /data-act="fav"|data-act="tv"|class="thead"|class="tfoot"|tile-out/);
});

test("the Single photos section stands before the photos with the tags closed and after them with the tags open", async () => {
  const { c } = await card(library(40, 2), { rule: `sea, -#${pid(0)}` });
  act(c, "builder");
  const places = () => {
    const html = c._builderHtml();
    return ['<section class="singles"', 'class="grid manager-grid"', 'class="sentinel"'].map((part) => html.indexOf(part));
  };
  assert.match(c._builderHtml(), /<section class="singles" aria-label="Single photos" hidden><\/section>/, "Group has no Single photos");
  act(c, "manager-scope", { scope: "all" });
  let [singles, grid, sentinel] = places();
  assert.ok(singles > 0 && singles < grid && grid < sentinel, "closed");
  act(c, "manager-pick", { sign: "inc" });
  [singles, grid, sentinel] = places();
  assert.ok(grid > 0 && grid < sentinel && sentinel < singles, "open");
});

test("with the tags open the photo header has the way back to the tags, hidden", async () => {
  const { c } = await card(library(40, 2));
  act(c, "builder");
  act(c, "manager-pick", { sign: "inc" });
  assert.match(win(c), /<button class="photo-jump" data-act="manager-jump" aria-label="Back to tags" hidden><span class="jump-word">Back to tags <\/span><span class="jump-short">Tags <\/span><span aria-hidden="true">↑<\/span><\/button>/);
});

test("Previous and Next step through the list of the manager, also for a photo of two groups", async () => {
  const { c } = await card(both(200), { rule: "land, sea" });
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  const ids = c._managerItems().map((item) => item.id);
  assert.equal(ids.length, 200);
  const photo = c._managerItems().find((item) => item.tags.includes("land"));
  c._openTile(photo.id);
  assert.equal(c._nav.cur.kind, "picture");
  assert.deepEqual(c._nav.cur.list, ids, "the list of group 2, not the 100 of group 1");
  assert.equal(c._group, 0, "the photo selects its first group, as before");
});

test("a photo from the Single photos section has no neighbours", async () => {
  const { c } = await card(library(40, 2), { rule: `sea, +#${pid(1)}` });
  act(c, "builder");
  act(c, "manager-scope", { scope: "all" });
  act(c, "open-pid", { pid: pid(1) });
  assert.deepEqual([c._nav.cur.kind, c._nav.cur.list], ["picture", ["img0001.jpg"]]);
});

test("a click on a manager tile opens the photo", async () => {
  const { c } = await card(library(40, 2));
  act(c, "builder");
  act(c, "open-photo", { id: "img0002.jpg" });
  assert.deepEqual([c._nav.cur.kind, c._nav.cur.id, c._nav.cur.list.length], ["picture", "img0002.jpg", 20]);
});

test("a manager opened after a view starts with one page", async () => {
  const { c } = await card(library(500, 2));
  act(c, "all");
  c._visible = 180;
  act(c, "builder");
  assert.equal(c._visible, 60);
  assert.equal(tiles(win(c)), 60);
});

test("Discard that changes the manager's group starts the filter, the scope and the pages anew", async () => {
  const { c } = await card(library(500, 2));
  act(c, "builder");
  act(c, "g-add");
  act(c, "manager-pick", { sign: "inc" });
  act(c, "picker-which", { which: "all" });
  act(c, "tag-pick", { tag: "sea" });
  act(c, "manager-scope", { scope: "all" });
  c._visible = 180;
  act(c, "discard-draft");
  const cur = c._nav.cur;
  assert.deepEqual([c._group, cur.pick, c._visible], [0, "inc", 60]);
  assert.deepEqual(["which" in cur, "scope" in cur], [false, false]);
  assert.equal(cur.snap.group, 0);
});

test("Discard that keeps the manager's group keeps the filter, the scope and the pages", async () => {
  const { c } = await card(library(500, 2), { rule: "sea, land" });
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  act(c, "manager-pick", { sign: "exc" });
  act(c, "picker-which", { which: "all" });
  act(c, "manager-scope", { scope: "all" });
  act(c, "tag-pick", { tag: "sea" });
  c._visible = 180;
  act(c, "discard-draft");
  const cur = c._nav.cur;
  assert.deepEqual([c._group, cur.pick, cur.which, cur.scope, c._visible], [1, "exc", "all", "all", 180]);
});

// Group 6 of six on Whole rotation with four pages loaded and the filter on
// "All tags": what a new rule with another selected group must not keep.
async function onGroup6(options) {
  const made = await card(library(500, 2), { rule: "sea, land, sea, land, sea, land", ...options });
  const { c, emit } = made;
  emit("sea, land, sea, land, sea, land"); // the first sighting is no change
  act(c, "builder");
  act(c, "g-select", { i: "5" });
  act(c, "manager-pick", { sign: "inc" });
  act(c, "picker-which", { which: "all" });
  act(c, "manager-scope", { scope: "all" });
  c._visible = 240;
  return made;
}

const view = (c) => [c._group, c._nav.cur.which, c._nav.cur.scope, c._visible];

const RELOADS = {
  "Switch to": async ({ c }, rule) => {
    c._saved = [{ id: "s", name: "New", rule }];
    await c._switchSaved("New");
  },
  "a rule change from outside": async ({ emit }, rule) => emit(rule),
  "an index refresh after an echo of an older write": async ({ c, data, emit }, rule) => {
    // The card's own rule is applied; then the entity shows the text of an
    // older write, and the index confirms that it is the rule now.
    c._appliedRuleOverride = { rule: c._lastRule };
    c._ruleEchoes.push({ rule, until: Date.now() + 60000 });
    emit(rule);
    assert.equal(c._draftText(), "sea, land, sea, land, sea, land", "an echo alone changes nothing");
    data.rule = rule;
    await c._load();
  },
};

for (const [name, reload] of Object.entries(RELOADS)) {
  test(`${name} that changes the manager's group starts the filter, the scope and the pages anew`, async () => {
    const made = await onGroup6();
    assert.deepEqual(view(made.c), [5, "all", "all", 240]);
    await reload(made, "sea+land");
    await flush();
    assert.equal(made.c._draftText(), "sea+land", "the new rule is the draft");
    assert.deepEqual(view(made.c), [0, undefined, undefined, 60]);
    assert.deepEqual(["which" in made.c._nav.cur, "scope" in made.c._nav.cur], [false, false]);
  });

  test(`${name} that keeps the manager's group keeps the filter, the scope and the pages`, async () => {
    const made = await onGroup6();
    act(made.c, "g-select", { i: "0" });
    act(made.c, "manager-pick", { sign: "inc" });
    act(made.c, "picker-which", { which: "all" });
    act(made.c, "manager-scope", { scope: "all" });
    made.c._visible = 240;
    await reload(made, "sea+land");
    await flush();
    assert.equal(made.c._draftText(), "sea+land");
    assert.deepEqual(view(made.c), [0, "all", "all", 240]);
  });
}

test("a new rule while a view is open leaves the view's loaded pages alone", async () => {
  const made = await onGroup6();
  act(made.c, "close");
  act(made.c, "all");
  made.c._group = 5;
  made.c._visible = 180;
  made.emit("sea+land");
  made.c._ensureSelection();
  assert.deepEqual([made.c._group, made.c._visible], [0, 180]);
});

test("a manager without an index has no photos", async () => {
  const { c } = await card(library(40, 2));
  act(c, "builder");
  c._index = null;
  c._render();
  assert.equal(c._managerItems().length, 0);
  assert.equal(tiles(win(c)), 0);
  assert.equal(live().length, 0);
});

test("hidden parts are not shown", async () => {
  const { c } = await card(library(5));
  act(c, "builder");
  assert.match(c.shadowRoot.innerHTML, /\.photo-jump\[hidden\], \.manager-empty\[hidden\] \{ display: none; \}/);
});

// ---- the in-place patch of the photos ----

const unescape = (text) => text.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");

// The tiles of a piece of markup as nodes; `writes` names each change of one.
function fakeTile(html, writes) {
  const attr = (markup, name) => unescape(markup.match(new RegExp(` ${name}="([^"]*)"`))?.[1] ?? "");
  const id = attr(html, "data-id");
  const log = (what) => writes.push(`${id} ${what}`);
  const node = (name, attrs, text = "") => ({
    getAttribute: (key) => attrs[key] ?? null,
    setAttribute: (key, value) => { log(`${name} ${key}`); attrs[key] = String(value); },
    get textContent() { return text; },
    set textContent(value) { log(`${name} text`); text = value; },
  });
  const img = node("img", { src: attr(html.match(/<img[^>]*>/)[0], "src"), alt: attr(html.match(/<img[^>]*>/)[0], "alt") });
  const open = node("open", { "aria-label": attr(html.match(/<button[^>]*>/)[0], "aria-label") });
  const tags = node("tags", {}, unescape(html.match(/<div class="tile-tags">([^<]*)</)[1]));
  let mark = html.includes('class="tile-out"') ? { remove() { log("mark removed"); mark = null; } } : null;
  tags.insertAdjacentHTML = (where, markup) => {
    assert.deepEqual([where, markup], ["beforebegin", '<em class="tile-out">Excluded</em>']);
    log("mark added");
    mark = { remove() { log("mark removed"); mark = null; } };
  };
  const classes = new Set(html.match(/<div class="([^"]*)"/)[1].split(" "));
  const own = node("tile", { title: attr(html.slice(0, html.indexOf(">") + 1), "title") });
  return Object.assign(own, {
    dataset: { id, ...(html.includes(' data-out="1"') ? { out: "1" } : {}) },
    classes,
    classList: { toggle: (name, want) => (want ? classes.add(name) : classes.delete(name)) },
    querySelector: (s) => ({ "img.thumb": img, ".tile-open": open, ".tile-tags": tags, ".tile-out": mark })[s] ?? null,
  });
}

function fakeGrid(c, writes) {
  const parse = (html) => html.split(/(?=<div class="tile mtile)/).filter((part) => part.startsWith('<div class="tile mtile'))
    .map((part) => fakeTile(part, writes));
  const grid = { children: [] };
  grid.adopt = (el) => Object.assign(el, { remove() { writes.push(`${el.dataset.id} removed`); grid.children.splice(grid.children.indexOf(el), 1); } });
  grid.insertBefore = (el, next) => {
    writes.push(`${el.dataset.id} inserted`);
    grid.children.splice(next ? grid.children.indexOf(next) : grid.children.length, 0, grid.adopt(el));
  };
  grid.children = parse(c._managerTilesHtml(0, c._visible)).map(grid.adopt);
  const moves = [];
  const sentinel = { nextElementSibling: null, after(el) { moves.push("after the sentinel"); sentinel.nextElementSibling = el; grid.previousElementSibling = null; } };
  grid.previousElementSibling = null;
  grid.before = (el) => { moves.push("before the grid"); grid.previousElementSibling = el; sentinel.nextElementSibling = null; };
  const singles = {};
  const empty = { hidden: true, textContent: NO_PHOTO };
  const end = { innerHTML: "" };
  const map = { ".manager-grid": grid, ".manager-empty": empty, ".manager-photos .pageend": end, ".manager-photos .sentinel": sentinel, ".singles": singles };
  const template = {
    set innerHTML(html) { template.content = { children: parse(html) }; },
  };
  return { grid, empty, end, moves, parse, template, node: { querySelector: (s) => map[s] ?? null } };
}

async function patched(items, options) {
  const writes = [];
  let template;
  const document = {
    visibilityState: "visible", documentElement: { style: {} }, addEventListener() {}, removeEventListener() {},
    createElement: () => template,
  };
  const made = await card(items, { ...options, globals: { document } });
  act(made.c, "builder");
  await flush();
  const fake = fakeGrid(made.c, writes);
  template = fake.template;
  writes.length = 0;
  return { ...made, ...fake, writes };
}

test("a photo that stays follows the group, and nothing else is written to it", async () => {
  const items = library(4);
  items[0].tags = ["sea", "cozy", "snow", "lights"];
  items[1].tags = ["sea"];
  items[2].tags = ["sea", "cozy"];
  const { c, grid, node, writes } = await patched(items);
  const kept = [...grid.children];
  c._patchManagerPhotos(node);
  assert.deepEqual(writes, [], "nothing changed, nothing written");
  c._editTerm("tag", "cozy", "inc");
  c._patchManagerPhotos(node);
  assert.deepEqual(writes, ["img0001.jpg removed", "img0000.jpg tags text", "img0002.jpg tags text"]);
  assert.deepEqual(grid.children, [kept[0], kept[2]], "the same nodes");
  assert.equal(kept[0].querySelector(".tile-tags").textContent, "snow, lights");
  assert.equal(kept[2].querySelector(".tile-tags").textContent, "sea, cozy", "all required: its own tags");
});

test("a photo that stays gets and loses the Excluded mark", async () => {
  const { c, grid, node, writes } = await patched(library(2), { rule: "land" });
  const [first] = grid.children;
  c._editPid(pid(0), "exc");
  c._patchManagerPhotos(node);
  assert.deepEqual(writes, ["img0000.jpg mark added", "img0000.jpg open aria-label"]);
  assert.deepEqual([first.classes.has("out"), first.dataset.out, first.querySelector(".tile-open").getAttribute("aria-label")],
    [true, "1", "Open img0, excluded by hand"]);
  writes.length = 0;
  c._editPid(pid(0), "exc");
  c._patchManagerPhotos(node);
  assert.deepEqual(writes, ["img0000.jpg mark removed", "img0000.jpg open aria-label"]);
  assert.deepEqual([first.classes.has("out"), "out" in first.dataset], [false, false]);
});

test("a photo that stays takes its re-signed picture after a refresh", async () => {
  const { c, data, grid, node, writes } = await patched(library(2), { rule: "land" });
  const kept = [...grid.children];
  data.items = data.items.map((item, i) => (i ? item : { ...item, title: "renamed", thumb: "/thumb/new" }));
  await c._load();
  c._patchManagerPhotos(node);
  assert.deepEqual(grid.children, kept);
  assert.deepEqual(writes, ["img0000.jpg img src", "img0000.jpg img alt", "img0000.jpg open aria-label"]);
});

test("the patch sets the end line and the empty state, and places the Single photos by the state of the tags", async () => {
  const { c, grid, empty, end, moves, node } = await patched(library(100, 2));
  c._patchManagerPhotos(node);
  assert.equal(end.innerHTML, "All 50 shown");
  assert.deepEqual(moves, ["before the grid"]);
  c._patchManagerPhotos(node);
  assert.deepEqual(moves, ["before the grid"], "no second move");
  c._nav.cur.pick = "inc";
  c._patchManagerPhotos(node);
  c._patchManagerPhotos(node);
  assert.deepEqual(moves, ["before the grid", "after the sentinel"]);
  c._editTerm("tag", "land", "inc");
  c._patchManagerPhotos(node);
  assert.deepEqual([grid.children.length, empty.hidden, empty.textContent], [0, false, NO_PHOTO]);
});

// ---- Back from a photo ----

const back = (c) => act(c, "nav-back");

test("Back from a photo returns to the same group, scope, section, search, pages and scroll", async () => {
  const { c, dom } = await card(both(500), { rule: "land, sea" });
  act(c, "builder");
  act(c, "g-select", { i: "1" }); // sea: all 500
  act(c, "manager-pick", { sign: "exc" });
  c.shadowRoot.dispatch("input", { target: { value: "la", classList: { contains: (n) => n === "manager-search" } } });
  live()[0].fire(true); // two pages
  dom.scroll.scrollTop = 2300;
  const ids = c._managerItems().map((item) => item.id);
  const photo = c._managerItems().slice(70, 120).find((item) => item.tags.includes("land")); // also in group 1
  c._openTile(photo.id);
  assert.equal(c._nav.cur.kind, "picture");
  assert.equal(c._group, 0, "the photo selects its first group, as today");
  assert.deepEqual(c._nav.cur.list, ids, "Previous and Next keep the list of the manager's group");
  assert.equal(c._nav.back.at(-1).group, 1, "the manager's entry keeps the manager's group");
  back(c);
  dom.scroll.scrollTop = 0; // a new window starts at the top
  c._afterWindow();
  const cur = c._nav.cur;
  assert.deepEqual([cur.kind, c._group, cur.pick, cur.search, c._visible, dom.scroll.scrollTop], ["builder", 1, "exc", "la", 120, 2300]);
  assert.equal("scope" in cur, false);
  assert.equal(tiles(win(c)), 120);
});

test("Next past the loaded pages loads them for Back", async () => {
  const { c } = await card(library(500, 2));
  act(c, "builder");
  c._openTile(c._managerItems()[59].id);
  act(c, "lb-next");
  assert.equal(c._nav.back.at(-1).visible, 120, "the 61st photo is on the second page");
  act(c, "lb-next");
  assert.equal(c._nav.back.at(-1).visible, 120);
  back(c);
  assert.equal(tiles(win(c)), 120);
});

test("a fresh manager entry has no leftover key", async () => {
  const { c } = await card(library(500, 2));
  act(c, "builder");
  c._openTile(c._managerItems()[0].id);
  act(c, "lb-next");
  assert.deepEqual(c._nav.back, [{ kind: "builder", scrollTop: 0 }]);
});

// Three groups: "land" (50 photos), "sea" (all 100), "land+sea" (50). The
// manager on group `from` with everything chosen that a group can lose.
async function onThree(from) {
  const made = await card(both(100), { rule: "land, sea, land+sea" });
  const { c, dom } = made;
  act(c, "builder");
  act(c, "g-select", { i: String(from) });
  act(c, "manager-pick", { sign: "exc" });
  act(c, "picker-which", { which: "all" });
  act(c, "manager-scope", { scope: "all" });
  c._visible = 100;
  dom.scroll.scrollTop = 900;
  c._openTile("img0001.jpg");
  return made;
}

// The group bar of the photo: choose a group and remove it.
function remove(c, i) {
  act(c, "g-select", { i: String(i) });
  act(c, "g-del");
  act(c, "g-confirm");
}

const kept = (c) => {
  const cur = c._nav.cur;
  return [c._group, cur.pick, cur.which, cur.scope, c._visible, c._scroll.builder];
};

test("Back restores the group unless the user removed it", async () => {
  const { c } = await onThree(2);
  remove(c, 2);
  back(c);
  assert.equal(c._groups.length, 2);
  // Its group is gone: the manager starts anew, as after Remove group there.
  assert.deepEqual(kept(c), [0, undefined, undefined, undefined, 60, 0]);
  assert.equal((win(c).match(/<button[^>]*class="group-tab[ "]/g) || []).length, 2);
});

test("a group removed before the manager's one leaves the manager on its group, one place earlier", async () => {
  const { c } = await onThree(2);
  remove(c, 0);
  back(c);
  assert.deepEqual(kept(c), [1, "exc", "all", "all", 100, 900]);
  assert.equal(c._nav.cur.snap.group, 1);
});

test("a group removed below also corrects a manager that Forward returns to", async () => {
  const { c } = await card(both(100), { rule: "land, sea, land+sea" });
  act(c, "open-tag", { tag: "sea" });
  act(c, "builder");
  act(c, "g-select", { i: "2" });
  back(c);
  assert.equal(c._nav.fwd.at(-1).group, 2);
  act(c, "gallery-expand");
  remove(c, 0);
  act(c, "nav-fwd");
  assert.deepEqual([c._nav.cur.kind, c._group, c._groups.length], ["builder", 1, 2]);
});

const noteOf = (c, name) => win(c).match(new RegExp(`<button class="tag-pick[^"]*"[^>]*data-library-tag="${name}"[^>]*>.*?<span class="tag-note">(.*?)</span></button>`))[1];
const expectedNote = (c, name) => c._pickerNote(name, c._pickerCounts("exc"), c._cur(), "exc").html;

async function onTags() {
  const made = await card(both(100), { rule: "land, sea" });
  const { c } = made;
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  act(c, "manager-pick", { sign: "exc" });
  act(c, "b-inc", { tag: "land" }); // an edit before the photo opens
  return made;
}

test("Back from a photo without an edit keeps the frozen view of the tags", async () => {
  const { c } = await onTags();
  const { id, base } = c._nav.cur.snap;
  c._openTile(c._managerItems()[0].id);
  back(c);
  assert.deepEqual([c._group, c._nav.cur.pick, c._nav.cur.snap.id, c._nav.cur.snap.base], [1, "exc", id, base]);
});

test("Back after an edit below the photo shows the new counts", async () => {
  const { c } = await onTags();
  const { id } = c._nav.cur.snap;
  c._openTile(c._managerItems()[0].id);
  act(c, "g-select", { i: "1" });
  act(c, "b-exc", { tag: "land" });
  back(c);
  assert.deepEqual([c._group, c._nav.cur.pick], [1, "exc"]);
  assert.notEqual(c._nav.cur.snap.id, id);
  for (const name of ["land", "sea"]) assert.equal(noteOf(c, name), expectedNote(c, name), name);
});

test("Back after Discard below the photo stays on the manager's group with the draft's counts", async () => {
  const { c } = await onTags();
  const { id } = c._nav.cur.snap;
  act(c, "manager-scope", { scope: "all" });
  c._openTile(c._managerItems()[0].id);
  act(c, "discard-draft");
  back(c);
  assert.equal(c._draftText(), "land, sea");
  assert.deepEqual([c._group, c._nav.cur.pick, c._nav.cur.scope], [1, "exc", "all"]);
  assert.notEqual(c._nav.cur.snap.id, id);
  for (const name of ["land", "sea"]) assert.equal(noteOf(c, name), expectedNote(c, name), name);
});

test("Back after a Discard below that takes the manager's group away starts anew", async () => {
  const { c } = await card(library(500, 2), { rule: "sea, land" });
  act(c, "builder");
  act(c, "g-add");
  act(c, "b-inc", { tag: "land" });
  act(c, "manager-scope", { scope: "all" });
  c._visible = 120;
  c._openTile(c._managerItems()[0].id);
  act(c, "discard-draft");
  back(c);
  assert.deepEqual([c._group, c._nav.cur.scope, c._visible], [1, undefined, 60]);
});

test("Back after a refresh that added a tag has its button and keeps the first count", async () => {
  const { c, data } = await onTags();
  const { id, base } = c._nav.cur.snap;
  c._openTile(c._managerItems()[0].id);
  data.items = data.items.map((item, i) => (i ? item : { ...item, tags: [...item.tags, "zebra"] }));
  data.tags = [...data.tags, { tag: "zebra", count: 1 }];
  await c._load();
  back(c);
  assert.match(win(c), /<button class="tag-pick[^"]*"[^>]*data-library-tag="zebra"/);
  assert.notEqual(c._nav.cur.snap.id, id);
  assert.deepEqual([c._group, c._nav.cur.snap.base], [1, base]);
});

test("a photo opened from the Single photos section keeps the manager's group too", async () => {
  const { c } = await card(library(40, 2), { rule: `sea, land, +#${pid(1)}` });
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  act(c, "manager-scope", { scope: "all" });
  act(c, "open-pid", { pid: pid(0) }); // a "sea" photo: group 1
  assert.equal(c._group, 0);
  back(c);
  assert.deepEqual([c._group, c._nav.cur.scope], [1, "all"]);
});

test("Back from a photo shows the manager's selected tab", async () => {
  const items = library(40).map((item, i) => ({ ...item, tags: [`t${i % 20}`] }));
  const { c, dom } = await card(items, { rule: Array.from({ length: 20 }, (_, i) => `t${i}`).join(",") });
  const classes = new Set();
  const strip = { scrollLeft: 0, clientWidth: 300, scrollWidth: 2000,
    classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)), contains: (name) => classes.has(name) },
    getBoundingClientRect: () => ({ left: 0, right: 300 }) };
  // The selected tab stands at its group's place in the strip.
  const tab = { closest: () => strip, focus() {},
    getBoundingClientRect: () => ({ left: c._group * 100 - strip.scrollLeft, right: c._group * 100 + 80 - strip.scrollLeft }) };
  c.shadowRoot.querySelector = (s) => ({ ".group-strip": strip, '.group-tab[aria-selected="true"]': tab, ".bgrid.scroll": dom.scroll })[s] ?? null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".group-strip" ? [strip] : []);
  const shown = () => tab.getBoundingClientRect().left >= 0 && tab.getBoundingClientRect().right <= 300;
  act(c, "builder");
  act(c, "manager-scope", { scope: "all" });
  assert.ok(shown());
  c._openTile("img0018.jpg");
  assert.equal(c._group, 18);
  assert.ok(shown(), "the photo's tab");
  back(c);
  assert.equal(c._group, 0);
  assert.ok(shown(), "the manager's tab");
});

test("Forward from the manager returns to the photo", async () => {
  const { c } = await card(library(40, 2));
  act(c, "builder");
  c._openTile("img0002.jpg");
  back(c);
  act(c, "nav-fwd");
  assert.deepEqual([c._nav.cur.kind, c._nav.cur.id], ["picture", "img0002.jpg"]);
  back(c);
  assert.equal(c._nav.cur.kind, "builder");
});

// A rule that changes while the manager is not shown. In a photo the new draft
// loads at once; under a tag view it loads with the Back.
const AWAY = {
  "a photo": (c) => c._openTile(c._managerItems()[0].id),
  "a tag view": (c) => act(c, "open-tag", { tag: "sea" }),
};

for (const [name, leave] of Object.entries(AWAY)) {
  test(`a new rule under ${name} starts the manager in the history with its group's photos`, async () => {
    const { c, emit } = await onGroup6();
    leave(c);
    emit("sea+land");
    back(c);
    assert.equal(c._nav.cur.kind, "builder");
    assert.equal(c._draftText(), "sea+land");
    assert.deepEqual(view(c), [0, undefined, undefined, 60]);
    assert.equal("group" in c._nav.cur, false);
  });

  test(`a new rule under ${name} keeps what the manager on its first group showed`, async () => {
    const { c, emit } = await onGroup6();
    act(c, "g-select", { i: "0" });
    act(c, "manager-pick", { sign: "inc" });
    act(c, "picker-which", { which: "all" });
    act(c, "manager-scope", { scope: "all" });
    c._visible = 240;
    leave(c);
    emit("sea+land");
    back(c);
    assert.equal(c._draftText(), "sea+land");
    assert.deepEqual(view(c), [0, "all", "all", 240]);
  });
}

test("a new rule also corrects a manager that Forward returns to", async () => {
  const { c, emit } = await onGroup6();
  act(c, "close");
  act(c, "all");
  act(c, "builder");
  act(c, "g-select", { i: "5" });
  act(c, "manager-scope", { scope: "all" });
  c._visible = 240;
  back(c);
  emit("sea+land");
  act(c, "nav-fwd");
  assert.equal(c._nav.cur.kind, "builder");
  assert.deepEqual(view(c), [0, undefined, undefined, 60]);
});

// ---- the hidden manager after the draft changes below a photo ----

test("an edit below the photo reveals the manager's selected tab on Back; without one the strip stays", async () => {
  const items = library(40).map((item, i) => ({ ...item, tags: [`t${i % 20}`, "x"] }));
  const { c, dom } = await card(items, { rule: Array.from({ length: 20 }, (_, i) => `t${i}`).join(",") });
  let wider = 0; // what the edits add to the tabs before the selected one
  const classes = new Set();
  const strip = { scrollLeft: 0, clientWidth: 300, scrollWidth: 2400,
    classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)), contains: (name) => classes.has(name) },
    getBoundingClientRect: () => ({ left: 0, right: 300 }) };
  const left = () => c._group * 100 + wider - strip.scrollLeft;
  const tab = { closest: () => strip, focus() {}, getBoundingClientRect: () => ({ left: left(), right: left() + 80 }) };
  c.shadowRoot.querySelector = (s) => ({ ".group-strip": strip, '.group-tab[aria-selected="true"]': tab, ".bgrid.scroll": dom.scroll })[s] ?? null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".group-strip" ? [strip] : []);
  act(c, "builder");
  act(c, "g-select", { i: "12" });
  strip.scrollLeft = 1000; // the user's own place; a reveal would move it
  c._openTile("img0012.jpg");
  back(c);
  assert.equal(strip.scrollLeft, 1000, "no edit: the user's place");
  c._openTile("img0012.jpg");
  for (let i = 0; i < 10; i += 1) {
    act(c, "g-select", { i: String(i) });
    act(c, "b-inc", { tag: "x" });
  }
  wider = 200;
  back(c);
  assert.equal(c._group, 12);
  assert.ok(left() >= 0 && left() + 80 <= 300, `the tab stands in the strip, at ${left()}`);
});

test("Discard after a removal below the photo returns the manager to its own group", async () => {
  const { c } = await onThree(2);
  remove(c, 0);
  act(c, "discard-draft");
  back(c);
  assert.equal(c._draftText(), "land, sea, land+sea");
  assert.deepEqual(kept(c), [2, "exc", "all", "all", 100, 900]);
});

test("the index remembered for a removal is dropped with another tab or another applied rule", async () => {
  const tab = await onThree(2);
  remove(tab.c, 0);
  back(tab.c);
  act(tab.c, "g-select", { i: "0" });
  tab.c._openTile("img0001.jpg");
  act(tab.c, "discard-draft");
  back(tab.c);
  assert.equal(tab.c._group, 0, "the tab chosen since");

  const applied = await onThree(2);
  remove(applied.c, 0);
  applied.data.rule = applied.c._draftText(); // Apply: the removal is the rule now
  await applied.c._load();
  act(applied.c, "b-exc", { tag: "land" });
  act(applied.c, "discard-draft");
  back(applied.c);
  assert.deepEqual([applied.c._groups.length, applied.c._group], [2, 1]);
});

test("Discard in the manager drops the index remembered for a removal", async () => {
  const { c } = await onThree(2);
  remove(c, 0);
  back(c);
  act(c, "discard-draft"); // the manager stays on its tab: group 2 of the rule
  c._openTile("img0001.jpg");
  act(c, "discard-draft");
  back(c);
  assert.equal(c._group, 1);
});

test("a new rule that moves a hidden manager to its first group starts it at the top", async () => {
  for (const [from, top] of [["5", 0], ["0", 900]]) {
    const { c, dom, emit } = await onGroup6();
    if (from === "0") act(c, "g-select", { i: from });
    dom.scroll.scrollTop = 900;
    c._openTile(c._managerItems()[0].id);
    emit("sea+land");
    back(c);
    assert.deepEqual([c._group, c._scroll.builder, dom.scroll.scrollTop], [0, top, top], `from group ${from}`);
  }
});

// ---- open tags and a rule that is not the manager's own edit ----

async function onSea() {
  const items = library(6).map((item, i) => ({ ...item, tags: i < 2 ? ["sea", "beach"] : ["sea"] }));
  const made = await card(items);
  made.emit("sea"); // the first sighting is no change
  act(made.c, "builder");
  act(made.c, "manager-pick", { sign: "inc" });
  return made;
}

const tagOf = (c, name) => win(c).match(new RegExp(`<button class="tag-pick[^"]*"[^>]*data-library-tag="${name}"[^>]*>.*?</button>`))?.[0] ?? "";
const countLine = (c) => win(c).match(/<p class="picker-count">(.*?)<\/p>/)?.[1];

test("a rule from outside with the tags open builds the tag view anew", async () => {
  const { c, emit } = await onSea();
  assert.equal(countLine(c), "Group 1: <b>6 photos</b>");
  emit("sea+beach");
  c._render();
  assert.equal(countLine(c), "Group 1: <b>2 photos</b>", "no number of the old rule before it");
  assert.match(tagOf(c, "beach"), /<span class="tag-note">\u2713 Added<\/span>/);
  assert.doesNotMatch(tagOf(c, "beach"), / hidden>/);
});

test("the user's own Apply leaves the frozen tag view as it was", async () => {
  const { c, data, emit, hass } = await onSea();
  act(c, "tag-pick", { tag: "beach" });
  const frozen = c._nav.cur.snap.id;
  let answer;
  hass.callService = () => new Promise((resolve) => { answer = resolve; });
  data.rule = c._draftText();
  const applying = c._applyBuilder();
  emit(data.rule); // the echo of the write, before set_rule answers
  c._render();
  assert.equal(c._nav.cur.snap.id, frozen);
  assert.equal(countLine(c), "Group 1: <b>6 \u2192 2 photos</b>");
  answer({ context: {}, response: { count: 2 } });
  await applying;
  assert.equal(c._nav.cur?.snap?.id, frozen, "Apply keeps the open picker and its frozen tag view");
  assert.equal(countLine(c), "Group 1: <b>2 photos</b>");
});

test("an edit during Apply compares the draft with the confirmed picker count", async () => {
  const { c, data, hass } = await onSea();
  act(c, "tag-pick", { tag: "beach" });
  const frozen = c._nav.cur.snap.id;
  let answer;
  hass.callService = (_domain, _service, { rule }) => {
    data.rule = rule;
    return new Promise((resolve) => { answer = resolve; });
  };
  const pending = c._applyBuilder();
  assert.equal(countLine(c), "Group 1: <b>6 → 2 photos</b>");
  act(c, "tag-pick", { tag: "beach" });
  assert.equal(countLine(c), "Group 1: <b>6 photos</b>");
  // The confirmation reads a revised library. One more photo now has beach.
  data.items[2] = { ...data.items[2], tags: ["sea", "beach"] };
  answer({ response: { count: 2 } });
  await pending;
  assert.equal(c._nav.cur.snap.id, frozen);
  assert.equal(c._appliedRule(), "sea+beach");
  assert.match(win(c), /Edited — not applied/);
  assert.equal(countLine(c), "Group 1: <b>3 → 6 photos</b>");
});

function applyHistory() {
  const calls = [];
  return { calls, window: { history: {
    state: null,
    pushState(state) { this.state = state; calls.push("push"); },
    back() { this.state = null; calls.push("back"); },
  } } };
}

test("successful Apply refreshes the selected group and whole rotation without leaving the manager", async () => {
  const history = applyHistory();
  const items = library(4).map((item, i) => ({ ...item, tags: [["sea"], ["land"], ["land"], ["forest"]][i] }));
  const { c, data, hass, emit } = await card(items, { rule: "sea, land", globals: { window: history.window } });
  emit(data.rule);
  data.playlist = items.slice(0, 3).map((item) => item.id);
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  assert.match(win(c), />Group 2 · 2<\/button>/);
  assert.match(win(c), />Whole rotation · 3<\/button>/);

  c._openTile(items[2].id);
  act(c, "pic-exclude");
  act(c, "nav-back");
  c._editPid(items[0].pid, "exc");
  c._editPid(items[3].pid, "inc");
  const entry = c._nav.cur;
  const nextPhoto = c._nav.fwd[0];
  const submitted = `sea, land, -#${pid(2)}, -#${pid(0)}, +#${pid(3)}`;
  const call = hass.callService;
  hass.callService = (...args) => {
    data.rule = args[2].rule;
    data.playlist = [items[1].id, items[3].id];
    return call(...args);
  };

  const applied = c._applyBuilder();
  assert.match(win(c), /Applying…/);
  await applied;

  assert.deepEqual(history.calls, ["push"]);
  assert.equal(c._nav.cur, entry);
  assert.equal(c._nav.fwd[0], nextPhoto, "the photo stays in Forward history");
  assert.deepEqual(hass.calls.services.at(-1), {
    domain: "frame_curator", service: "set_rule", data: { rule: submitted, saved_link: "keep" },
    target: { entity_id: FRAME_A.media_player }, returnResponse: true,
  });
  assert.equal(c._appliedRule(), submitted, "index read confirms the rule without waiting for an entity echo");
  assert.deepEqual(c._playlist(), data.playlist);
  assert.match(win(c), />Group 2 · 1<\/button>/);
  assert.match(win(c), />Whole rotation · 2<\/button>/);
  assert.match(win(c), /class="tile mtile out" data-id="img0002\.jpg"[\s\S]*?<em class="tile-out">Excluded<\/em>/);
  assert.match(win(c), /id="manager-rule"[^]*?#a0000003/);
  assert.match(win(c), /data-act="discard-draft" disabled>Discard all edits/);
  assert.match(win(c), /data-act="apply" disabled>Apply to rotation/);
  assert.match(win(c), /Applied: 2 artworks in the rotation/);
  assert.doesNotMatch(win(c), /Edited — not applied/);
  act(c, "manager-scope", { scope: "all" });
  assert.match(win(c), /class="tile mtile" data-id="img0003\.jpg"/);
  assert.doesNotMatch(win(c), /class="tile mtile[^"]*" data-id="img0002\.jpg"/);
});

test("a failed Apply keeps Manage Rotation open with the error and unapplied edits", async () => {
  const history = applyHistory();
  const { c, hass } = await card(library(4, 2), { globals: { window: history.window } });
  act(c, "builder");
  const entry = c._nav.cur;
  c._editPid(pid(1), "inc");
  hass.callService = async () => ({ response: { error: "Could not update the frame" } });

  await c._applyBuilder();

  assert.equal(c._nav.cur, entry);
  assert.deepEqual(history.calls, ["push"]);
  assert.match(win(c), /class="draft-feedback warn" role="status">Could not update the frame/);
  assert.match(win(c), /Edited — not applied/);
  assert.match(win(c), /data-act="apply">Apply to rotation/);
});
