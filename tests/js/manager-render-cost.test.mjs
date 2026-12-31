// The open rotation manager keeps its tag list (one button per library tag) and
// the card behind it: an edit, a pane or a refresh repaints only the parts
// around the list, and the window then shows what a full render would show.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const PARTS = [".manager-head", ".manager-tools", ".manager-pane", ".manager-group", ".picker-title", ".picker-count",
  ".picker-chosen", ".picker-bar", ".photos-head", ".singles", ".rotation-draft"];
// What an edit replaces while the single photos and the filter rows are unchanged.
const ONCE = [".manager-head", ".manager-tools", ...Array(3).fill(".manager-pane"), ".manager-group", ".picker-title",
  ".picker-count", ".picker-chosen", ".photos-head", ".rotation-draft"];
// Every part that the window has.
const FOUND = [...ONCE.slice(0, 9), ".picker-bar", ".picker-bar", ".photos-head", ".singles", ".rotation-draft"];
// What a changed single photo replaces.
const WITH_SINGLES = FOUND.filter((name) => name !== ".picker-bar");

// The manager's markup as nodes: the parts around the tag list and the photo
// grid in document order, and the list with its buttons. A part replaced by
// nothing throws.
function model(html) {
  const marks = [...html.matchAll(/<\w+[^>]*?class="([^"]*)"/g)].map((m) => {
    const names = m[1].split(/\s+/);
    return { at: m.index, cut: names.includes("manager-search") || names.includes("taglist") || names.includes("manager-grid"),
      name: PARTS.find((p) => names.includes(p.slice(1))) };
  }).filter((mark) => mark.name || mark.cut);
  // The Single photos end with their section: they stand before or after the grid.
  const parts = marks.map(({ at, name }, i) => ({ name, html: html.slice(at, marks[i + 1]?.at)
    .replace(/^(<section class="singles"[\s\S]*?<\/section>)[\s\S]*/, "$1").trim() })).filter((p) => p.name);
  return { parts, list: tagList(html.match(/<div class="taglist">([\s\S]*?)<\/div>/)?.[1] ?? "") };
}

// The manager's markup without the parts that a repaint replaces and without
// what a repaint writes in place: a live value in the rest would never be repainted.
function outside(html) {
  const part = /<(\w+)[^>]*?class="[^"]*(?<![\w-])(?:manager-head|manager-tools|manager-pane|manager-group|picker-title|picker-count|picker-chosen|picker-bar|photos-head|singles|rotation-draft)(?![\w-])[^"]*"[^>]*>/;
  for (let start; (start = html.match(part));) {
    const tags = new RegExp(`<(/?)${start[1]}\\b[^>]*>`, "g");
    tags.lastIndex = start.index;
    let depth = 0;
    do depth += tags.exec(html)[1] ? -1 : 1; while (depth);
    html = html.slice(0, start.index) + html.slice(tags.lastIndex);
  }
  return html.replace(/data-pane="[^"]*" data-pick="[^"]*"/, "").replace(/<section class="tag-picker[^>]*>/, "<section>")
    .replace(/<input type="search" class="manager-search"[^>]*>/, "<input>")
    .replace(/<p class="manager-empty"[^>]*>[^<]*<\/p>/, "<p>")
    .replace(/(<div class="pageend muted">)[\s\S]*?(<\/div>\s*<div class="sentinel")/, "$1$2")
    .replace(/\s+/g, " ");
}

const unescape = (text) => text.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");

function tagList(first) {
  const list = { writes: 0, notes: 0 };
  const parse = (html) => {
    const found = [...html.matchAll(/<button class="tag-pick([^"]*)" data-act="tag-pick"(?: data-tag="([^"]*)")? data-library-tag="([^"]*)" data-state="([^"]*)" aria-pressed="(\w+)" title="[^"]*"( hidden)?><b class="tag-name">[^<]*<\/b><span class="tag-note">(.*?)<\/span><\/button>/g)];
    list.buttons = found.map(([, cls, tag, library, state, on, hidden, note]) => {
      const classes = new Set(cls.split(" ").filter(Boolean));
      const attrs = { "aria-pressed": on };
      const span = { html: note, set innerHTML(value) { list.notes += 1; span.html = value; } };
      return {
        dataset: { act: "tag-pick", ...(tag === undefined ? {} : { tag: unescape(tag) }), libraryTag: unescape(library), state: unescape(state) },
        attrs, classes, note: span, hidden: !!hidden,
        classList: { toggle: (name, want) => (want ? classes.add(name) : classes.delete(name)) },
        setAttribute: (name, value) => { attrs[name] = value; },
        querySelector: (s) => (s === ".tag-note" ? span : null),
      };
    });
  };
  parse(first);
  Object.defineProperty(list, "innerHTML", { set(html) { list.writes += 1; parse(html); } });
  Object.defineProperty(list, "rows", { get: () => list.buttons.map((b) => [b.dataset.libraryTag, b.note.html]) });
  list.querySelectorAll = () => list.buttons;
  return list;
}

const shown = ({ parts, list }) => ({
  parts: parts.map((part) => [part.name, part.html]),
  buttons: list.buttons.map((b) => [b.dataset.act, b.dataset.tag, b.dataset.libraryTag, b.dataset.state, b.note.html,
    [...b.classes].sort().join(), b.attrs["aria-pressed"], b.hidden]),
});

function fakeWindow(c, parsed) {
  const select = (parts, selector) => {
    const names = selector.split(",").map((name) => name.trim());
    return parts.filter((part) => names.includes(part.name));
  };
  Object.defineProperty(parsed, "innerHTML", {
    set(html) {
      const next = model(html).parts;
      const children = [...html.matchAll(/<div class="tile mtile[^"]*" data-id="([^"]*)"/g)].map(([, id]) => ({ dataset: { id } }));
      parsed.content = { children, querySelector: () => null, querySelectorAll: (s) => select(next, s) };
    },
  });
  const html = c.shadowRoot.innerHTML;
  const live = model(html);
  const attribute = (pattern) => html.match(pattern)?.[1] ?? "";
  const classes = new Set();
  const w = { live, full: 0, replaced: [], status: { textContent: "" }, controls: [],
    body: { dataset: { pane: "groups", pick: attribute(/data-pane="[^"]*" data-pick="([^"]*)"/) }, scrollTop: 0 },
    picker: { hidden: /<section class="tag-picker[^>]* hidden>/.test(html), classes,
      classList: { toggle: (name, want) => (want ? classes.add(name) : classes.delete(name)) } },
    search: { value: attribute(/class="manager-search"[^>]* value="([^"]*)"/), placeholder: attribute(/class="manager-search" placeholder="([^"]*)"/), focus() {} } };
  if (/<section class="tag-picker exc"/.test(html)) classes.add("exc");
  // The feedback line inside ".rotation-draft": a new draft part brings a new node.
  const feedback = (markup) => {
    const [, className, textContent] = markup.match(/class="(draft-feedback[^"]*)" role="status">([^<]*)</);
    return { className, textContent, replaceWith(node) { w.feedback = node; } };
  };
  const adopt = (part) => Object.assign(part, {
    isEqualNode: (other) => part.html === other.html,
    replaceWith(next) {
      if (part.name === ".rotation-draft") w.feedback = feedback(next.html);
      live.parts[live.parts.indexOf(part)] = adopt(next);
      w.replaced.push(part.name);
      w.body.scrollTop = 0; // as when a browser clamps it
      if (c.shadowRoot.activeElement?.part === part.name) c.shadowRoot.activeElement = null;
    },
  });
  live.parts.forEach(adopt);
  w.feedback = feedback(live.parts.find((p) => p.name === ".rotation-draft").html);
  const node = w.node = {
    className: attribute(/<div class="(panel window[^"]*)"/),
    contains: (el) => w.controls.includes(el),
    querySelector: (s) => (s === ".draft-feedback" ? w.feedback
      : ({ ".taglist": live.list, ".manager-body": w.body, ".status": w.status, ".tag-picker": w.picker, ".manager-search": w.search,
        ".manager-grid": w.grid })[s] || null),
    querySelectorAll: (s) => (s.startsWith("button,") ? w.controls : select(live.parts, s)),
  };
  c.shadowRoot.querySelector = (s) => ({ ".panel.window": node, ".bgrid.scroll": w.body, ".manager-search": w.search })[s] || null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".taglist .tag-pick" ? live.list.buttons : []);
  Object.defineProperty(c.shadowRoot, "innerHTML", { configurable: true, get: () => html, set() { w.full += 1; } });
  // A control in `part` ("list" for a tag row) that has the focus.
  w.focus = (part, id) => {
    const el = { part, id, tagName: "BUTTON", dataset: {}, tabIndex: 0, getClientRects: () => [1], focused: 0,
      focus() { el.focused += 1; c.shadowRoot.activeElement = el; } };
    w.controls = [el];
    c.shadowRoot.activeElement = el;
    return el;
  };
  return w;
}

// `tags: false`: the window with the tags closed. `whole`: with "Whole rotation".
async function manager(frame = {}, items, { tags = true, all = false, whole = false } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = { tags: ["sea", "snow", "winter"].map((tag) => ({ tag, count: 1 })), cursor: 0, favorites: ["c.jpg"] };
  const brightness = a.ids.art_brightness;
  const hass = makeHass({
    display: a.display,
    full: a.full,
    states: { [brightness]: { state: "3", attributes: { min: 0, max: 10, step: 1 } } },
    indexes: { entryA: () => makeIndex("entryA", { tags: data.tags, ...(items ? { items } : {}), frame: { cursor: data.cursor, favorites: data.favorites, ...frame } }) },
  });
  const parsed = {};
  const document = {
    visibilityState: "visible",
    documentElement: { style: {} },
    addEventListener() {},
    removeEventListener() {},
    createElement: () => parsed,
  };
  const { card: c } = await mountCard(hass, {}, { globals: { document } });
  act(c, "builder");
  await flush();
  if (whole) act(c, "manager-scope", { scope: "all" });
  if (all) c._nav.cur.which = "all"; // every tag shows, so every button is up to date
  if (tags) act(c, "manager-pick", { sign: "inc" });
  const w = fakeWindow(c, parsed);
  const opened = outside(c._builderHtml("", ""));
  assert.doesNotMatch(opened, /manager-(head|tools|pane)\b|class="manager-group[ "]|rotation-draft|picker-(title|count|chosen|bar)/);
  assert.match(opened, /class="picker-stick"[\s\S]*class="taglist"/);
  const same = () => {
    const key = c._tagRowsKey;
    assert.deepEqual(shown(w.live), shown(model(c._builderHtml())));
    assert.equal(outside(c._builderHtml("", "")), opened, "nothing changed outside the repainted parts");
    c._tagRowsKey = key; // the comparison is not a repaint
  };
  return { c, hass, brightness, data, w, same };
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

const part = (w, name) => w.live.parts.filter((p) => p.name === name).map((p) => p.html).join("\n");

test("edits, groups and panes repaint the manager around its tag list", async () => {
  const { c, w, same } = await manager({}, undefined, { all: true });
  assert.deepEqual(w.live.parts.map((p) => p.name), FOUND, "every part is found");
  const step = (name, dataset, replaced = ONCE) => {
    w.replaced = [];
    act(c, name, dataset);
    assert.deepEqual(w.replaced, replaced, `${name} replaces each part once`);
    same();
  };
  step("tag-pick", { tag: "sea" });
  assert.match(part(w, ".manager-group"), /aria-label="Group 1, 2 required · 0 excluded, 0 photos" title="winter \+ sea"[\s\S]*aria-label="Remove required tag sea"/);
  assert.match(part(w, ".picker-chosen"), /aria-label="Remove required tag sea"/);
  assert.match(part(w, ".rotation-draft"), /Edited — not applied<\/span><b class="rule-text" id="manager-rule"><span class="rg"><span class="rt">winter<\/span> <b class="ro">\+<\/b> <span class="rt">sea<\/span><\/span><\/b>/);
  step("tag-pick", {});
  assert.deepEqual(w.live.list.buttons.filter((b) => b.attrs["aria-pressed"] === "true").map((b) => [b.dataset.libraryTag, [...b.classes].join()]),
    [["favorites", "on"], ["sea", "on"], ["winter", "on"]]);
  assert.equal(w.full + w.live.list.writes, 0, "neither the card nor the tag list was built again");
  // The other section: its title and filter rows are new, and the list is built once.
  step("picker-sign", { sign: "exc" }, FOUND.filter((name) => name !== ".singles")); // the filter rows count anew
  assert.equal(w.live.list.writes, 1);
  assert.deepEqual([w.body.dataset.pick, [...w.picker.classes]], ["exc", ["exc"]]);
  step("tag-pick", { tag: "sea" });
  step("manager-summary");
  assert.match(part(w, ".rotation-draft"), /aria-controls="manager-rule" aria-expanded="true"/);
  assert.equal(w.full + w.live.list.writes, 1, "neither the card nor the tag list was built again");
});

test("groups and panes repaint the manager while the tags are closed", async () => {
  const { c, w, same } = await manager({}, undefined, { tags: false });
  const step = (name, dataset) => {
    w.replaced = [];
    act(c, name, dataset);
    assert.deepEqual(w.replaced, ONCE, `${name} replaces each part once`);
    same();
  };
  step("g-add");
  assert.match(part(w, ".manager-group"), /<h3>Group 2 conditions<\/h3>/);
  step("manager-panel", { pane: "settings" });
  assert.equal(w.body.dataset.pane, "settings");
  assert.match(part(w, ".manager-tools"), /data-pane="settings"\s+aria-controls="manager-settings" aria-expanded="true"/);
  assert.match(part(w, ".manager-pane"), /id="manager-settings" class="manager-pane" aria-label="[^"]*">/);
  assert.equal(w.full + w.live.list.writes, 0);
});

test("opening, switching, searching, clearing and closing the tags change the window in place", async () => {
  const { c, w, same } = await manager({}, undefined, { tags: false });
  const bars = () => w.live.parts.filter((p) => p.name === ".picker-bar");
  const visible = () => w.live.list.buttons.filter((b) => !b.hidden).map((b) => b.dataset.libraryTag);
  act(c, "manager-pick", { sign: "inc" });
  assert.equal(w.node.className, "panel window builder picking");
  assert.equal(w.body.dataset.pick, "inc");
  assert.equal(w.picker.hidden, false);
  assert.equal(w.live.list.writes, 1);
  assert.equal(w.search.placeholder, "Search all 4 tags…");
  same();
  act(c, "picker-sign", { sign: "exc" });
  assert.deepEqual([w.picker.classes.has("exc"), w.body.dataset.pick, w.live.list.writes], [true, "exc", 2]);
  same();
  // The bars are written directly while typing: give the parts an innerHTML to take it.
  const written = [{ innerHTML: "" }, { innerHTML: "" }];
  c.shadowRoot.querySelectorAll = (s) => (s === ".taglist .tag-pick" ? w.live.list.buttons : s === ".picker-bar" ? written : []);
  c.shadowRoot.dispatch("input", { target: { value: "se", classList: { contains: (name) => name === "manager-search" } } });
  assert.deepEqual(visible(), ["sea"]);
  for (const bar of written) assert.match(bar.innerHTML, /1 of 4 tags/);
  assert.equal(w.live.list.writes, 2, "search writes no list");
  w.search.value = "se";
  act(c, "picker-clear");
  assert.equal(w.search.value, "");
  assert.deepEqual(visible(), w.live.list.buttons.map((b) => b.dataset.libraryTag).filter((name) => c._pickerShows(name)));
  assert.equal(w.live.list.writes, 2);
  c.shadowRoot.dispatch("input", { target: { value: "se", classList: { contains: (name) => name === "manager-search" } } });
  w.search.value = "se";
  act(c, "picker-done");
  assert.equal(w.node.className, "panel window builder");
  assert.equal(w.body.dataset.pick, "");
  assert.equal(w.picker.hidden, true);
  assert.deepEqual([w.live.list.writes, w.live.list.buttons.length], [3, 0], "the list was emptied once");
  assert.equal(w.search.value, "");
  assert.equal(w.full, 0);
  same();
  act(c, "g-add");
  assert.equal(w.live.list.writes, 3, "a closed list is not written again");
});

const SINGLES = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["sea"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["winter"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["winter"] },
];

test("the manager keeps the node of an unchanged Single photos section, and replaces it when a single photo changes", async () => {
  const { c, w, same } = await manager({ rule: "winter, -#aaaaaaaa" }, SINGLES, { tags: false, whole: true });
  const section = () => w.live.parts.find((p) => p.name === ".singles");
  assert.match(section().html, /data-act="pid-exc" data-pid="aaaaaaaa"/);
  const keeps = (name, dataset) => {
    const node = section();
    w.replaced = [];
    act(c, name, dataset);
    assert.deepEqual(w.replaced, ONCE, `${name} replaces every other part once`);
    assert.equal(section(), node, `${name} keeps the section's node`);
    same();
  };
  keeps("b-inc", { tag: "sea" });
  // Another group goes back to "Group", where the section is empty.
  act(c, "g-add");
  assert.match(section().html, / hidden><\/section>$/);
  same();
  act(c, "manager-scope", { scope: "all" });
  keeps("manager-summary");
  w.replaced = [];
  act(c, "pid-exc", { pid: "aaaaaaaa" });
  assert.deepEqual(w.replaced, WITH_SINGLES, "x replaces the section too");
  assert.match(section().html, /class="single removed pending"/);
  same();
  w.replaced = [];
  act(c, "pid-exc", { pid: "aaaaaaaa" });     // Undo
  assert.deepEqual(w.replaced, WITH_SINGLES);
  assert.doesNotMatch(section().html, /removed/);
  same();
  assert.equal(w.full + w.live.list.writes, 0, "neither the card nor the tag list was built again");
});

test("an edit keeps the nodes of the photos that stay", async () => {
  const items = [["sea"], ["sea", "snow"], ["sea", "winter"], ["sea"], ["sea"]]
    .map((tags, i) => ({ id: `${"abcde"[i]}.jpg`, title: "abcde"[i], tags }));
  const { c, w } = await manager({ rule: "sea-winter" }, items, { tags: false });
  const grid = w.grid = { writes: 0, inserted: [], set innerHTML(html) { this.writes += 1; } };
  const adopt = (el) => Object.assign(el, { remove() { grid.children.splice(grid.children.indexOf(el), 1); } });
  grid.insertBefore = (el, next) => {
    grid.inserted.push(el.dataset.id);
    grid.children.splice(next ? grid.children.indexOf(next) : grid.children.length, 0, adopt(el));
  };
  grid.children = ["a.jpg", "b.jpg", "d.jpg", "e.jpg"].map((id) => adopt({ dataset: { id } }));
  const [a, b, d, e] = grid.children;
  c._editTerm("tag", "winter", "exc"); // no longer excluded: c comes in
  c._editTerm("tag", "snow", "exc"); // excluded: b leaves
  c._render();
  assert.deepEqual(grid.children.map((el) => el.dataset.id), ["a.jpg", "c.jpg", "d.jpg", "e.jpg"]);
  assert.deepEqual([grid.children[0], grid.children[2], grid.children[3]], [a, d, e]);
  assert.ok([a, d, e].every((el, i) => el === grid.children[[0, 2, 3][i]]), "the same objects");
  assert.ok(!grid.children.includes(b));
  assert.deepEqual(grid.inserted, ["c.jpg"], "only the new tile is inserted");
  assert.equal(grid.writes + w.full, 0, "the grid is never written whole");
});

test("a refresh rebuilds the manager's tag list only when what it shows changed", async () => {
  const { c, w, data, same } = await manager();
  const note = (name) => w.live.list.rows.find(([tag]) => tag === name)?.[1];
  const names = () => w.live.list.rows.map(([tag]) => tag);
  const refresh = async (writes, change) => {
    Object.assign(data, change);
    await c._load();
    assert.equal(w.live.list.writes, writes, JSON.stringify(change));
    same();
  };
  act(c, "picker-which", { which: "all" });
  assert.equal(w.live.list.writes, 1);
  const { base } = c._nav.cur.snap;
  await refresh(1, { cursor: 1 });
  await refresh(2, { tags: [...data.tags, { tag: "tide", count: 1 }] });
  assert.equal(c._nav.cur.pick, "inc", "the tags stay open");
  assert.deepEqual(names(), ["favorites", "sea", "snow", "tide", "winter"]);
  assert.equal(c._nav.cur.snap.base, base, "the first count is kept");
  await refresh(3, { tags: data.tags.filter((t) => t.tag !== "tide") });
  assert.deepEqual(names(), ["favorites", "sea", "snow", "winter"]);
  await refresh(3, { tags: data.tags.map((t) => ({ ...t, count: t.count + 1 })) });
  const notes = w.live.list.notes;
  const favorites = note("favorites");
  await refresh(3, { favorites: ["b.jpg", "c.jpg"] }); // b.jpg is the photo of the group
  assert.ok(w.live.list.notes > notes);
  assert.notEqual(note("favorites"), favorites, "the favorites note follows");
  c._index = null;
  c._render();
  assert.deepEqual([w.live.list.writes, w.live.list.buttons.length], [4, 0]);
  c._render();
  assert.equal(w.live.list.writes, 4, "emptied once");
  assert.equal(w.full, 0);
});

test("a refresh with the tags closed writes no tag list", async () => {
  const { c, w, data, same } = await manager({}, undefined, { tags: false });
  for (const change of [{ cursor: 1 }, { tags: [...data.tags, { tag: "yellow", count: 1 }] },
    { tags: data.tags.map((t) => ({ ...t, count: t.count + 1 })) }, { favorites: ["a.jpg", "c.jpg"] }]) {
    Object.assign(data, change);
    await c._load();
    same();
  }
  c._index = null;
  c._render();
  assert.equal(w.live.list.writes + w.full, 0);
});

test("a changed frame setting repaints the manager once, another entity does not", async () => {
  const { c, hass, brightness, w, same } = await manager();
  const push = (id, state) => { c.hass = { ...hass, states: { ...c._hass.states, [id]: { state, attributes: { min: 0, max: 10, step: 1 } } } }; };
  push("sensor.other", "1");
  assert.deepEqual(w.replaced, []);
  push(brightness, "4");
  push("sensor.other", "2");
  assert.deepEqual(w.replaced, ONCE);
  assert.match(part(w, ".manager-pane"), /data-set="art_brightness"[^>]* value="4"/);
  same();
  assert.equal(w.live.list.writes + w.full, 0);
});

test("a repaint keeps the manager's focus, scroll position and status line", async () => {
  const { c, w } = await manager();
  const tab = w.focus(".manager-group", "manager-tab-0");
  w.body.scrollTop = 95;
  w.status.textContent = "Previous";
  c._status = "Next";
  c._render();
  assert.equal(c.shadowRoot.activeElement, tab, "the replaced control's successor gets the focus");
  assert.equal(w.body.scrollTop, 95);
  assert.equal(w.status.textContent, "Next");
  const row = w.focus("list", "");
  c._render();
  assert.deepEqual([c.shadowRoot.activeElement, row.focused], [row, 0], "a control in the list is left alone");
});

test("Discard in the manager moves the focus to the selected group tab", async () => {
  const { c, w } = await manager();
  act(c, "b-inc", { tag: "sea" });
  const tab = { tagName: "BUTTON", focused: 0, focus() { tab.focused += 1; c.shadowRoot.activeElement = tab; } };
  const lookup = c.shadowRoot.querySelector;
  c.shadowRoot.querySelector = (s) => (s === '.builder [role="tab"][aria-selected="true"]' ? tab : lookup(s));
  c.shadowRoot.querySelectorAll = () => [];
  const discard = w.focus(".rotation-draft", "");
  discard.dataset = { act: "discard-draft" };
  discard.closest = () => discard;
  act(c, "discard-draft");
  assert.equal(c.shadowRoot.activeElement, tab);
});

test("the manager's feedback line stays one node, so a refused edit is announced", async () => {
  const { c, w } = await manager();
  const line = w.feedback;
  act(c, "b-inc", { tag: "sea" });
  assert.equal(w.feedback, line, "an edit puts the same node back");
  act(c, "b-inc", { tag: "sea#deadbeef" });     // a tag name with a picture ID: the edit is refused
  assert.equal(w.feedback, line);
  assert.equal(line.className, "draft-feedback warn");
  assert.match(line.textContent, /contains a picture ID/);
  act(c, "b-exc", { tag: "sea" });
  assert.deepEqual([w.feedback, line.textContent], [line, ""], "the next edit clears the message in the same node");
  assert.equal(w.full, 0);
});

test("a manager entry that the window does not show yet is rendered in full", async () => {
  const { c, w } = await manager();
  c._nav.cur = { kind: "builder", scrollTop: 0, search: "sea" }; // another search text
  c._render();
  assert.deepEqual([w.full, w.replaced], [1, []]);
});

test("the manager's off-screen tag rows are not laid out", async () => {
  const { c } = await manager();
  const css = c.shadowRoot.innerHTML.match(/<style>([\s\S]*?)<\/style>/)[1];
  const narrow = css.slice(css.indexOf(".taglist, .sgrid {"));
  // The reserved size is the height of the content: without padding and border.
  for (const [style, content] of [[css, 32], [narrow, 40]]) {
    const rule = style.match(/\.taglist \.tag-pick \{([^}]*)\}/)[1];
    const px = (pattern) => Number(rule.match(pattern)[1]);
    const height = px(/min-height: (\d+)px;/) - 2 * px(/padding: (\d+)px \d+px;/) - 2 * px(/border: (\d+)px /);
    assert.equal(height, content);
    assert.match(rule, /box-sizing: border-box;/);
    assert.match(rule, /content-visibility: auto;/);
    assert.ok(rule.includes(`contain-intrinsic-size: auto ${height}px;`), rule);
  }
});

test("no style rule makes an inserted element restyle every tag row", async () => {
  const { c } = await manager();
  const css = c.shadowRoot.innerHTML.match(/<style>([\s\S]*?)<\/style>/)[1].replace(/\/\*[\s\S]*?\*\//g, "");
  // Chromium answers "button + button" or "div + div" by restyling every
  // button or div in the parent of an element that is inserted.
  assert.deepEqual(css.match(/[^{};]*(?:^|[\s>])[a-z][\w-]*\s*[+~]\s*[a-z][\w-]*[^{};]*\{/g), null);
});

test("photo tiles show the hand pointer", async () => {
  const { c } = await manager();
  assert.match(c.shadowRoot.innerHTML, /\n\s*\.tile \{[^}]*cursor: pointer; \}/);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /zoom-in|\.ptile \{/);
});

test("an edit does not filter the tags; other tag names, a search and a filter change do", async () => {
  const { c, w, data } = await manager();
  let calls = 0;
  const filter = c._pickerFilter.bind(c);
  c._pickerFilter = () => { calls += 1; return filter(); };
  const calledBy = async (step) => { const before = calls; await step(); return calls - before; };
  const load = (change) => () => { Object.assign(data, change); return c._load(); };
  const type = (value) => () => c.shadowRoot.dispatch("input", { target: { value, classList: { contains: (name) => name === "manager-search" } } });
  assert.equal(await calledBy(() => act(c, "tag-pick", { tag: "snow" })), 0, "an edit");
  assert.equal(await calledBy(load({ favorites: ["b.jpg", "c.jpg"] })), 0, "a refresh with the same tag names");
  assert.equal(await calledBy(load({ tags: [...data.tags, { tag: "tide", count: 1 }] })), 1, "other tag names");
  assert.equal(await calledBy(type("se")), 1, "a search");
  assert.equal(await calledBy(() => act(c, "picker-clear")), 1, "a cleared search");
  assert.equal(await calledBy(() => act(c, "picker-which", { which: "all" })), 1, "the filter");
  assert.equal(w.full, 0);
});
