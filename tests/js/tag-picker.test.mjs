// The tags of a section of Manage Rotation: "+ Add" opens them, one button
// per tag.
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

async function builder({ frame = {}, items = ITEMS, tags = TAGS, load = {} } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    indexes: { entryA: makeIndex("entryA", { items, tags, frame: { playlist: ["a.jpg"], favorites: ["c.jpg"], ...frame } }) } });
  const { card: c } = await mountCard(hass, {}, load);
  act(c, "builder");
  await flush();
  return c;
}

function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}

// The window's markup, without the card behind it and the styles.
const win = (c) => c.shadowRoot.innerHTML.slice(c.shadowRoot.innerHTML.indexOf('<div class="overlay"'));
const css = (c) => c.shadowRoot.innerHTML.match(/<style>([\s\S]*?)<\/style>/)[1];
const tagButton = (c, name) => win(c).match(new RegExp(`<button class="tag-pick[^"]*"[^>]*data-library-tag="${name}"[^>]*>.*?</button>`))?.[0] ?? "";
const note = (c, name) => tagButton(c, name).match(/<span class="tag-note">(.*?)<\/span><\/button>$/)?.[1];
const picker = (c) => win(c).match(/<section class="tag-picker[^>]*>/)?.[0] ?? "";
const names = (c) => [...win(c).matchAll(/class="tag-pick[^"]*"[^>]*data-library-tag="([^"]*)"/g)].map((m) => m[1]);
const hidden = (c) => names(c).filter((name) => / hidden>/.test(tagButton(c, name)));
const bar = (c) => win(c).match(/<div class="picker-bar wide-bar">([\s\S]*?)<\/div>\s*<\/div>\s*<div class="picker-bar phone-bar">/)?.[1] ?? "";
const chosen = (c) => win(c).match(/<div class="picker-chosen">([\s\S]*?)<\/div>/)?.[1] ?? "";

function pickerDom(c, { rows = [], bars = [], field = null, stick = null, body = null } = {}) {
  const panel = { contains: () => false,
    querySelector: (s) => ({ ".manager-search": field, ".picker-stick": stick })[s] || null,
    querySelectorAll: (s) => s === ".taglist .tag-pick" ? rows : s === ".picker-bar" ? bars : [],
  };
  c.shadowRoot.querySelector = (s) => ({ ".panel.window": panel, ".bgrid.scroll": body })[s] || null;
}

// The buttons of a list as fake nodes; `written` counts the notes written.
function fakeButtons(c) {
  const list = { written: [], buttons: [] };
  list.buttons = names(c).map((name) => {
    const markup = tagButton(c, name);
    const open = markup.slice(0, markup.indexOf(">"));
    const attr = (key) => open.match(new RegExp(` ${key}="([^"]*)"`))?.[1]
      ?.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
    const classes = new Set(attr("class").split(" "));
    const attrs = { "aria-pressed": attr("aria-pressed") };
    const dataset = { act: "tag-pick", libraryTag: attr("data-library-tag"), state: attr("data-state") };
    if (attr("data-tag") !== undefined) dataset.tag = attr("data-tag");
    const span = { set innerHTML(html) { list.written.push([name, html]); } };
    return {
      dataset, classes, attrs, hidden: / hidden$/.test(open),
      classList: { toggle: (key, on) => (on ? classes.add(key) : classes.delete(key)) },
      setAttribute: (key, value) => { attrs[key] = value; },
      querySelector: (s) => (s === ".tag-note" ? span : null),
    };
  });
  list.querySelectorAll = () => list.buttons;
  return list;
}

// Type into the search field.
const type = (c, value) => c.shadowRoot.dispatch("input", { target: { value, classList: { contains: (name) => name === "manager-search" } } });

test("closed: no tag list, + Add in both columns, and the count line", async () => {
  const c = await builder();
  assert.match(picker(c), / hidden>$/);
  assert.match(win(c), /<div class="taglist"><\/div>/);
  assert.doesNotMatch(win(c), /Library tags|manager-find|Find a tag/);
  for (const [sign, name] of [["inc", "Require all"], ["exc", "Exclude any"]]) {
    assert.match(win(c), new RegExp(`<button class="add-term" data-act="manager-pick" data-sign="${sign}" aria-controls="manager-picker" aria-expanded="false" aria-label="Add a tag to ${name}">`));
  }
  assert.match(win(c), /<p class="group-math">1 has winter = <b>1 photo<\/b><\/p>/);
  assert.match(win(c), /<div class="panel window builder" /);
  assert.match(win(c), /<div class="bgrid scroll manager-body" data-pane="groups" data-pick="">/);
});

test("closed: the columns say what they mean, without placeholders", async () => {
  const c = await builder();
  assert.match(win(c), /<h4>Require all <small>A photo must have every tag<\/small><\/h4>/);
  assert.match(win(c), /<h4>Exclude any <small>A photo with one of these is out<\/small><\/h4>/);
  assert.doesNotMatch(win(c), /No required tags|No excluded tags/);
});

test("+ Add opens the tags of its section: one button per tag with the count before and after", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  assert.equal(c._nav.cur.pick, "inc");
  assert.match(win(c), /<div class="panel window builder picking" /);
  assert.match(win(c), /data-pick="inc"/);
  assert.doesNotMatch(picker(c), / hidden/);
  assert.match(win(c), /data-act="manager-pick" data-sign="inc" aria-controls="manager-picker" aria-expanded="true"/);
  assert.match(win(c), /<p class="picker-count">Group 1: <b>1 photo<\/b><\/p>/);
  assert.match(win(c), /<input type="search" class="manager-search" placeholder="Search all 4 tags…" aria-label="Search all tags" value="">/);
  assert.match(win(c), /<button class="pill primary" data-act="picker-done">Done<\/button>/);
  assert.deepEqual(names(c), ["favorites", "antique-etchings", "sea", "winter"]);
  assert.match(tagButton(c, "winter"), /^<button class="tag-pick on" data-act="tag-pick" data-tag="winter" data-library-tag="winter" data-state="[^"]*" aria-pressed="true" title="winter"><b class="tag-name">winter<\/b>/);
  assert.equal(note(c, "winter"), "✓ Added");
  assert.equal(note(c, "favorites"), "no change");
  assert.equal(note(c, "sea"), '1 → <span class="zero">0</span>');
  assert.match(tagButton(c, "sea"), /^<button class="tag-pick nil"/);
  assert.match(tagButton(c, "sea"), / hidden>/, "On these photos: sea is on no photo of the group");
  assert.doesNotMatch(tagButton(c, "favorites"), /data-tag=| hidden/);
});

test("the controls of the open tags: title, section switch, chosen tags, filter, order and letters", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  assert.match(picker(c), /^<section class="tag-picker" id="manager-picker" aria-label="Tag picker" tabindex="-1">$/);
  assert.match(win(c), /<div class="picker-title"><h3>Add to Require all<\/h3><div class="picker-signs" role="group" aria-label="Add to">/);
  assert.match(win(c), /<button class="picker-sign" data-act="picker-sign" data-sign="inc" aria-pressed="true">Require all<\/button>/);
  assert.match(win(c), /<button class="picker-sign" data-act="picker-sign" data-sign="exc" aria-pressed="false">Exclude any<\/button>/);
  assert.match(chosen(c), /^<button class="term-chip" data-act="b-inc" data-tag="winter" data-term="true"\s+aria-label="Remove required tag winter">/);
  assert.match(bar(c), /data-act="picker-which" data-which="used" aria-pressed="true">On these photos · 2<\/button>/);
  assert.match(bar(c), /data-act="picker-which" data-which="all" aria-pressed="false">All tags · 4<\/button>/);
  assert.match(bar(c), /data-act="picker-order" data-order="az" aria-pressed="true">A–Z<\/button>/);
  assert.match(bar(c), /data-act="picker-order" data-order="most" aria-pressed="false">Most photos<\/button>/);
  // Only a shown tag has a letter; favorites stands first and needs none.
  const letters = [...bar(c).matchAll(/data-act="picker-letter" data-letter="([A-Z])"( disabled)?>/g)];
  assert.equal(letters.length, 26);
  assert.deepEqual(letters.filter((m) => !m[2]).map((m) => m[1]), ["W"]);
  act(c, "picker-which", { which: "all" });
  assert.deepEqual([...bar(c).matchAll(/data-letter="([A-Z])">/g)].map((m) => m[1]), ["A", "S", "W"]);
  act(c, "picker-order", { order: "most" });
  assert.doesNotMatch(bar(c), /picker-letter/);
});

test("a click adds the tag to the open section, a second click takes it out", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  act(c, "tag-pick"); // favorites
  assert.equal(c._draftText(), "winter+favorites");
  assert.equal(note(c, "favorites"), "✓ Added");
  act(c, "tag-pick", { tag: "sea" });
  assert.equal(c._draftText(), "winter+favorites+sea");
  assert.match(win(c), /<p class="picker-count">Group 1: <b>1 → 0 photos<\/b><\/p>/);
  act(c, "tag-pick", { tag: "sea" });
  assert.equal(c._draftText(), "winter+favorites");
});

test("a tag of the other section says so first, and a click moves it over", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "exc" });
  assert.match(picker(c), /^<section class="tag-picker exc"/);
  assert.equal(note(c, "winter"), '<i>Required</i> → <span class="zero">0</span>');
  assert.equal(note(c, "sea"), "no change");
  assert.equal(note(c, "favorites"), '1 → <span class="zero">0</span>');
  act(c, "tag-pick", { tag: "winter" });
  assert.equal(c._draftText(), "-winter");
});

test("a moved tag that changes no count says where it is, then no change", async () => {
  const items = [{ id: "a.jpg", title: "a", tags: ["winter"] }, { id: "c.jpg", title: "c", tags: ["winter", "sea"] }];
  const c = await builder({ items, frame: { rule: "winter-favorites" } });
  act(c, "manager-pick", { sign: "inc" });
  assert.equal(note(c, "favorites"), "<i>Excluded,</i> no change");
  const d = await builder({ items, frame: { rule: "winter+sea" } });
  act(d, "manager-pick", { sign: "exc" });
  assert.equal(note(d, "sea"), "<i>Required,</i> no change");
});
test("the other + Add switches the section and keeps the first count", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  act(c, "tag-pick", { tag: "sea" });
  const { base, id } = c._nav.cur.snap;
  act(c, "manager-pick", { sign: "exc" });
  assert.equal(c._nav.cur.pick, "exc");
  assert.match(win(c), /<h3>Add to Exclude any<\/h3>/);
  assert.equal(c._nav.cur.snap.base, base);
  assert.notEqual(c._nav.cur.snap.id, id);
  assert.match(win(c), /<p class="picker-count">Group 1: <b>1 → 0 photos<\/b><\/p>/);
  act(c, "picker-sign", { sign: "inc" });
  assert.equal(c._nav.cur.pick, "inc");
  assert.equal(c._nav.cur.snap.base, base);
});

test("the same + Add closes the tags", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  type(c, "se");
  act(c, "manager-pick", { sign: "inc" });
  assert.deepEqual(["pick", "search", "snap"].filter((key) => key in c._nav.cur), []);
  assert.match(win(c), /<div class="taglist"><\/div>/);
  assert.match(picker(c), / hidden>$/);
  assert.match(win(c), /class="manager-search"[^>]*value=""/);
  act(c, "manager-pick", { sign: "exc" });
  act(c, "picker-done");
  assert.equal("pick" in c._nav.cur, false);
  assert.match(win(c), /<div class="taglist"><\/div>/);
});

test("On these photos and the order are fixed at opening", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const before = [names(c), hidden(c)];
  assert.deepEqual(before[1], ["antique-etchings", "sea"]);
  act(c, "tag-pick", { tag: "sea" }); // no photo left in the group
  assert.equal(c._groupCounts()[0], 0);
  assert.deepEqual([names(c), hidden(c)], before);
  act(c, "tag-pick", { tag: "sea" });
  act(c, "picker-which", { which: "all" });
  assert.equal(c._nav.cur.which, "all");
  assert.deepEqual(hidden(c), []);
  act(c, "picker-order", { order: "most" });
  assert.deepEqual(names(c), ["favorites", "winter", "sea", "antique-etchings"]);
  act(c, "picker-order", { order: "az" });
  act(c, "picker-which", { which: "used" });
  assert.deepEqual(["which", "order"].filter((key) => key in c._nav.cur), []);
  assert.deepEqual([names(c), hidden(c)], before);
});

test("a group without a required tag: every tag shows, and the filter for its photos is off", async () => {
  const c = await builder({ frame: { rule: "-winter" } });
  act(c, "manager-pick", { sign: "inc" });
  assert.equal(c._nav.cur.snap.used, null);
  assert.deepEqual(hidden(c), []);
  assert.match(bar(c), /data-which="used" aria-pressed="false" disabled>On these photos · 0<\/button>/);
  assert.match(bar(c), /data-which="all" aria-pressed="true">/);
  assert.equal(note(c, "sea"), '<span class="zero">0</span> → 2');
});

test("search covers all tags and only hides and shows", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const rows = names(c).map((name) => ({ dataset: { libraryTag: name }, hidden: false }));
  const bars = [{ innerHTML: "" }, { innerHTML: "" }];
  let writes = 0;
  const list = { set innerHTML(html) { writes += 1; } };
  const find = c.shadowRoot.querySelector;
  pickerDom(c, { rows, bars });
  const panel = c._windowNode();
  const query = panel.querySelector;
  panel.querySelector = (s) => (s === ".taglist" ? list : query(s));
  type(c, "SE");
  assert.deepEqual(rows.filter((row) => !row.hidden).map((row) => row.dataset.libraryTag), ["sea"]);
  assert.equal(writes, 0);
  assert.equal(c._nav.cur.search, "SE");
  for (const node of bars) {
    assert.match(node.innerHTML, /1 of 4 tags/);
    assert.match(node.innerHTML, /<button class="save-link" data-act="picker-clear">Clear search<\/button>/);
    assert.doesNotMatch(node.innerHTML, /picker-which|picker-order|picker-letter/);
  }
  c.shadowRoot.querySelector = find;
  c._render();
  assert.match(win(c), /class="manager-search"[^>]*value="SE"/);
  assert.deepEqual(hidden(c), ["favorites", "antique-etchings", "winter"]);
  assert.match(bar(c), /1 of 4 tags/);
});

test("Clear search empties the field, shows the filtered tags again and focuses the field", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  type(c, "se");
  const rows = names(c).map((name) => ({ dataset: { libraryTag: name }, hidden: true }));
  const field = { value: "se", focused: [], focus(options) { this.focused.push(options); } };
  pickerDom(c, { rows, field });
  act(c, "picker-clear");
  assert.equal(field.value, "");
  assert.equal("search" in c._nav.cur, false);
  assert.deepEqual(field.focused, [{ preventScroll: true }]);
  assert.deepEqual(rows.filter((row) => !row.hidden).map((row) => row.dataset.libraryTag), ["favorites", "winter"]);
});

test("Escape and Clear search use the same rule as typing", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const rows = names(c).map((name) => ({ dataset: { libraryTag: name }, hidden: false }));
  pickerDom(c, { rows });
  for (const text of ["se", ""]) {
    c._pickerSearch(text);
    for (const row of rows) assert.equal(row.hidden, !c._pickerShows(row.dataset.libraryTag), `${text} ${row.dataset.libraryTag}`);
    assert.equal(c._pickerFilter(), rows.filter((row) => !row.hidden).length);
  }
  assert.equal(c._pickerFilter(), 2);
});

test("an edit patches only the tags whose state changed", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const list = fakeButtons(c);
  c._editTerm("fav", "favorites", "inc"); // the count stays 1
  c._patchPickerTags(list);
  assert.deepEqual(list.written, [["favorites", "✓ Added"]]);
  const favorites = list.buttons[0];
  assert.deepEqual([favorites.classes.has("on"), favorites.classes.has("nil"), favorites.attrs["aria-pressed"]], [true, false, "true"]);
  assert.match(favorites.dataset.state, /^on\|/);
  list.written = [];
  c._patchPickerTags(list);
  assert.deepEqual(list.written, []);
});

test("the tag button escapes its name", async () => {
  const name = 'snow & "ice"';
  const c = await builder({ items: [...ITEMS, { id: "d.jpg", title: "d", tags: [name] }], tags: [...TAGS, { tag: name, count: 1 }] });
  act(c, "manager-pick", { sign: "inc" });
  const escaped = "snow &amp; &quot;ice&quot;";
  const markup = tagButton(c, escaped);
  for (const part of [`data-tag="${escaped}"`, `data-library-tag="${escaped}"`, `title="${escaped}"`, `<b class="tag-name">${escaped}</b>`]) {
    assert.ok(markup.includes(part), `${part} in ${markup}`);
  }
});

// A library tag that the rule text cannot hold as one term: it is listed, the
// card refuses the click in words (as for + and − before), and no count is
// shown that a click cannot give.
test("a tag that cannot be written as a rule term shows no count, and a click is refused", async () => {
  const odd = ["faves", "sea#deadbeef", "a,b"];
  const c = await builder({
    items: [...ITEMS, { id: "d.jpg", title: "d", tags: ["winter", ...odd] }],
    tags: [...TAGS, ...odd.map((tag) => ({ tag, count: 1 }))],
  });
  for (const sign of ["inc", "exc"]) {
    act(c, "manager-pick", { sign });
    for (const name of odd) {
      assert.equal(note(c, name), "no change", `${sign} ${name}`);
      assert.match(tagButton(c, name), /^<button class="tag-pick"[^>]*aria-pressed="false"/);
      assert.doesNotMatch(tagButton(c, name), / hidden>/, "it is on a photo of the group");
    }
  }
  act(c, "manager-pick", { sign: "exc" });
  act(c, "manager-pick", { sign: "inc" });
  for (const [name, error] of [["faves", /join into another/], ["sea#deadbeef", /contains a picture ID/], ["a,b", /join into another/]]) {
    act(c, "tag-pick", { tag: name });
    assert.equal(c._draftText(), "winter", name);
    assert.match(win(c), new RegExp(`class="draft-feedback warn" role="status">[^<]*${error.source}`));
  }
  act(c, "tag-pick", { tag: "sea" });
  assert.match(win(c), /class="draft-feedback ok" role="status"><\/div>/, "the next click clears the message");
});

test("a refresh with the tags open", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  act(c, "tag-pick", { tag: "sea" });
  const index = c._index;
  const { id, base } = c._nav.cur.snap;
  c._index = { ...index, tags: index.tags.map((t) => ({ ...t, count: t.count + 1 })) };
  c._render();
  assert.equal(c._nav.cur.snap.id, id, "the same tag names keep the frozen view");
  c._index = null;
  c._render();
  assert.equal(c._nav.cur.pick, "inc");
  assert.deepEqual(names(c), []);
  c._index = { ...index, tags: [...index.tags, { tag: "harbor", count: 0 }] };
  c._render();
  assert.equal(c._nav.cur.pick, "inc");
  assert.notEqual(c._nav.cur.snap.id, id);
  assert.equal(c._nav.cur.snap.base, base);
  assert.deepEqual(names(c), ["favorites", "antique-etchings", "harbor", "sea", "winter"]);
});

test("a draft that changed while the manager was not shown freezes the view anew", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const { id } = c._nav.cur.snap;
  c._saveCur();
  assert.equal(c._nav.cur.snap.left, c._items);
  c._render();
  assert.equal(c._nav.cur.snap.id, id, "nothing changed meanwhile");
  assert.equal("left" in c._nav.cur.snap, false);
  c._saveCur();
  c._editTerm("tag", "sea", "inc");
  c._render();
  assert.notEqual(c._nav.cur.snap.id, id);
  assert.equal(c._nav.cur.snap.base, 0, "with a new first count");
});

test("the focus returns to the copy of a filter button that is shown", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const copy = (rects) => {
    const el = {
      dataset: { act: "picker-which", which: "all" }, hidden: false, focused: 0, classList: { contains: () => false },
      getClientRects: () => rects, closest: (s) => (s === ".builder button[data-act]" ? el : null),
      focus() { el.focused += 1; c.shadowRoot.activeElement = el; },
    };
    return el;
  };
  const first = copy([]);
  const second = copy([1]);
  c.shadowRoot.querySelectorAll = (s) => (s === ".builder button[data-act]:not(:disabled)" ? [first, second] : []);
  c.shadowRoot.activeElement = first;
  act(c, "picker-which", { which: "all" });
  assert.deepEqual([first.focused, second.focused], [0, 1]);
});

test("a clicked tag keeps the focus, though its state changed", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const button = (state) => {
    const el = { dataset: { act: "tag-pick", tag: "sea", libraryTag: "sea", state }, focused: 0, closest: () => null,
      getClientRects: () => [1], focus() { el.focused += 1; } };
    return el;
  };
  const fresh = button("on|✓ Added");
  c.shadowRoot.querySelectorAll = () => [fresh];
  c._restoreManagerButton({ ...button("|1 → 0").dataset });
  assert.equal(fresh.focused, 1);
});

test("opening the tags closes an open pane", async () => {
  const c = await builder();
  act(c, "manager-panel", { pane: "settings" });
  act(c, "manager-pick", { sign: "inc" });
  assert.equal(c._nav.cur.pane, null);
  assert.match(win(c), /data-pane="groups" data-pick="inc"/);
});

// The window as far as opening and closing look at it.
function layout(c, width) {
  const focused = [];
  const node = (name, extra = {}) => ({ name, focus(options) { assert.deepEqual(options, { preventScroll: true }); focused.push(name); }, ...extra });
  const body = { scrollTop: 0, getBoundingClientRect: () => ({ top: 100 }) };
  const section = node("section", { getBoundingClientRect: () => ({ top: 100 + 40 - body.scrollTop }) });
  const field = node("search", { value: "" });
  const window_ = node("window", { clientWidth: width, contains: () => false, className: "",
    querySelector: (s) => ({ ".manager-search": field, "#manager-picker": section })[s] || null, querySelectorAll: () => [] });
  const map = { ".panel.window": window_, ".bgrid.scroll": body, ".tag-picker": section, ".manager-search": field,
    '.add-term[data-sign="inc"]': node("add inc"), '.add-term[data-sign="exc"]': node("add exc"),
    '.picker-sign[data-sign="exc"]': node("sign exc") };
  c.shadowRoot.querySelector = (s) => map[s] || null;
  return { body, focused };
}

test("opening goes to the top and focuses the search field, on a narrow window the tags", async () => {
  for (const [width, target] of [[1200, "search"], [600, "section"]]) {
    const c = await builder();
    const w = layout(c, width);
    w.body.scrollTop = 300;
    act(c, "manager-pick", { sign: "inc" });
    assert.equal(w.body.scrollTop, 0, "a first opening goes to the top");
    assert.equal(w.focused.at(-1), target);
  }
});

test("switching, filtering and searching go back to the first tag; Done goes to the top", async () => {
  const c = await builder();
  const w = layout(c, 1200);
  act(c, "manager-pick", { sign: "inc" });
  for (const step of [() => act(c, "picker-sign", { sign: "exc" }), () => act(c, "picker-which", { which: "all" }),
    () => act(c, "picker-order", { order: "most" }), () => c._pickerSearch("se")]) {
    w.body.scrollTop = 500;
    step();
    assert.equal(w.body.scrollTop, 40, "the top of the tags");
    w.body.scrollTop = 10;
    step();
    assert.equal(w.body.scrollTop, 10, "never further down");
  }
  w.body.scrollTop = 500;
  act(c, "picker-done");
  assert.equal(w.body.scrollTop, 0);
  assert.equal(c._scroll.builder, 0);
  assert.equal(w.focused.at(-1), "add exc");
});

test("the section switch keeps the focus on the pressed button", async () => {
  const c = await builder();
  const w = layout(c, 1200);
  act(c, "manager-pick", { sign: "inc" });
  w.focused.length = 0;
  const copy = () => {
    const el = { dataset: { act: "picker-sign", sign: "exc" }, focused: 0, classList: { contains: () => false },
      getClientRects: () => [1], closest: (s) => (s === ".builder button[data-act]" ? el : null), focus() { el.focused += 1; } };
    return el;
  };
  const pressed = copy();
  const fresh = copy();
  c.shadowRoot.activeElement = pressed;
  c.shadowRoot.querySelectorAll = (s) => (s === ".builder button[data-act]:not(:disabled)" ? [fresh] : []);
  act(c, "picker-sign", { sign: "exc" });
  assert.equal(fresh.focused, 1);
  assert.deepEqual(w.focused, [], "neither the search field nor the tags take it");
});
test("a letter brings the first shown tag of that letter below the controls", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const body = { scrollTop: 100, getBoundingClientRect: () => ({ top: 50 }) };
  const stick = { getBoundingClientRect: () => ({ height: 90 }) };
  const tag = (name, top, gone = false) => ({ hidden: gone, dataset: { tag: name }, getBoundingClientRect: () => ({ top }) });
  const favorites = { hidden: false, dataset: {}, getBoundingClientRect: () => ({ top: 0 }) };
  pickerDom(c, { body, stick, rows: [favorites, tag("Sand", 200, true), tag("sea", 400), tag("snow", 500)] });
  act(c, "picker-letter", { letter: "S" });
  assert.equal(body.scrollTop, 100 + (400 - 50 - 90));
});

test("the sticky lines reach the top of the window body", async () => {
  const c = await builder();
  const style = css(c);
  const rules = [...style.matchAll(/\.bgrid\.scroll \{([^}]*)\}/g)].map((m) => m[1].trim());
  assert.equal(rules.length, 1, "the body uses one inset at every width");
  assert.equal(rules[0], "padding-block: 0; padding-inline: max(0px, calc(var(--dlg-pad, 8px) - var(--dlg-sbw, 0px))); overflow-anchor: none;");
  assert.doesNotMatch(style, /\.bgrid\.scroll \{[^}]*padding-top/);
  assert.match(style, /\.manager-groups \{ padding-block: 2px 10px; \}/);
  assert.match(style, /\.manager-groups \{ padding-block: 10px; \}/);
  assert.match(style, /\.manager-body > \.manager-pane \{ padding-block: 10px; \}/);
  const narrow = style.indexOf("@media (max-width: 900px)");
  for (const rule of [".manager-groups { padding-block: 10px; }", ".manager-body > .manager-pane { padding-block: 10px; }"]) {
    assert.ok(style.indexOf(rule) > narrow, rule);
  }
});

test("the tags have their styles", async () => {
  const c = await builder();
  const style = css(c);
  assert.match(style, /\.picker-stick \{ position: sticky; top: 0;/);
  assert.match(style, /\.tag-picker\[hidden\], \.taglist \.tag-pick\[hidden\] \{ display: none; \}/);
  assert.match(style, /\.picking > \.manager-tools, \.picking \.conditions-head, \.picking \.group-math \{ display: none; \}/);
  const narrow = style.slice(style.indexOf(".taglist, .sgrid { grid-template-columns: minmax(0, 1fr); }"));
  assert.match(narrow, /\.add-word \{ display: none; \}/);
  assert.match(narrow, /\.tag-picker \.taglist \{ grid-template-columns: repeat\(2, minmax\(0, 1fr\)\); \}/);
  assert.ok(narrow.indexOf(".tag-picker .taglist") > narrow.indexOf(".singles .singles-more.phone-only"), "after the singles rules");
});

// The browser's history, as in nav.test.mjs.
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
  // The browser's back button: one entry back, then popstate.
  win.pressBack = () => {
    win.history.back();
    win.deliver();
  };
  win.deliver = () => {
    if (!win.pendingPop) return;
    win.pendingPop = false;
    for (const fn of [...(win.listeners.popstate || [])]) fn({ type: "popstate", state: win.history.state });
  };
  return win;
}

// A key on the document, as in nav.test.mjs.
function keyFrom(c, name, path) {
  const event = {
    key: name,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
    composedPath: () => path,
  };
  c._onWindowKey(event);
  return event;
}

const searchField = (value) => ({ tagName: "INPUT", value, classList: { contains: (name) => name === "manager-search" } });

test("the browser's Back closes only the tags, and one history entry stays on top", async () => {
  const win = historyWindow();
  const c = await builder({ load: { globals: { window: win } } });
  act(c, "manager-pick", { sign: "inc" });
  assert.equal(win.stack.length, 2);
  win.pressBack();
  assert.equal(c._nav.cur.kind, "builder", "the window stays");
  assert.equal("pick" in c._nav.cur, false);
  assert.deepEqual([win.index, win.stack.length, !!win.history.state?.frameCurator, c._histGuard], [1, 2, true, true]);
  win.pressBack();
  assert.equal(c._nav.cur, null, "the next Back closes the window");
  assert.equal(win.index, 0);
});

test("Escape clears a search text first, then closes the tags, then acts as Back", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "exc" });
  const field = searchField("se");
  c.shadowRoot.dispatch("input", { target: field });
  pickerDom(c, { field });
  let event = keyFrom(c, "Escape", [field]);
  assert.deepEqual([event.defaultPrevented, field.value, c._nav.cur.search || "", c._nav.cur.pick], [true, "", "", "exc"]);
  event = keyFrom(c, "Escape", [field]);
  assert.deepEqual([event.defaultPrevented, "pick" in c._nav.cur, c._nav.cur.kind], [true, false, "builder"]);
  keyFrom(c, "Escape", []);
  assert.equal(c._nav.cur, null);
});

test("Escape from anywhere but the search field closes the tags, also with a search text", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  c.shadowRoot.dispatch("input", { target: searchField("se") });
  const tag = { tagName: "BUTTON", dataset: { act: "tag-pick", tag: "sea" }, classList: { contains: (name) => name === "tag-pick" } };
  const event = keyFrom(c, "Escape", [tag]);
  assert.deepEqual([event.defaultPrevented, "pick" in c._nav.cur, "search" in c._nav.cur, c._nav.cur.kind], [true, false, false, "builder"]);
});

test("Done closes the tags, goes to the top and focuses the + Add of the section", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "exc" });
  const w = layout(c, 1200);
  w.body.scrollTop = 300;
  act(c, "picker-done");
  assert.equal("pick" in c._nav.cur, false);
  assert.equal(w.body.scrollTop, 0);
  assert.deepEqual(w.focused, ["add exc"]);
});

test("a click on the backdrop closes only the tags; the next one closes the window", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const backdrop = () => {
    const target = { closest: () => null, classList: { contains: () => false }, dataset: {} };
    c._backdropPress = { released: true, overlay: target };
    c._onClick({ target });
  };
  backdrop();
  assert.equal(c._nav.cur?.kind, "builder");
  assert.equal("pick" in c._nav.cur, false);
  backdrop();
  assert.equal(c._nav.cur, null);
});

// Two groups with the tags open, a filter and a scope chosen, two pages loaded.
async function twoGroups() {
  const c = await builder({ frame: { rule: "sea, winter" } });
  act(c, "manager-pick", { sign: "inc" });
  c._nav.cur.which = "all";
  c._nav.cur.scope = "all";
  c._pickerSearch("se");
  c._visible = 3 * c._config.page_size;
  return c;
}

const arrow = (c, key, from) => c._onManagerTabKey({ key, preventDefault() {},
  target: { closest: (s) => (s === '.group-tabs [role="tab"]' ? { dataset: { i: String(from) } } : null) } });

test("another group tab, the arrow keys, + and Remove group close the tags and go to the top", async () => {
  for (const [name, group, step] of [
    ["g-select", 1, (c) => act(c, "g-select", { i: "1" })],
    ["ArrowRight", 1, (c) => arrow(c, "ArrowRight", 0)],
    ["End", 1, (c) => arrow(c, "End", 0)],
    ["g-add", 2, (c) => act(c, "g-add")],
    ["g-confirm", 0, (c) => { act(c, "g-del"); act(c, "g-confirm"); }],
  ]) {
    const c = await twoGroups();
    const w = layout(c, 1200);
    w.body.scrollTop = 300;
    step(c);
    assert.equal(c._group, group, name);
    assert.deepEqual(["pick", "search", "snap", "which", "scope"].filter((key) => key in c._nav.cur), [], name);
    assert.equal(c._visible, c._config.page_size, name);
    assert.deepEqual([w.body.scrollTop, c._scroll.builder], [0, 0], name);
    assert.match(win(c), /<div class="panel window builder" /, name);
    assert.match(win(c), /<div class="taglist"><\/div>/, name);
  }
});

test("the selected tab again, and a removal that is refused, keep the tags", async () => {
  const c = await twoGroups();
  act(c, "g-select", { i: "0" });
  arrow(c, "Home", 0);
  act(c, "g-del");
  c._delGroup = () => false;
  act(c, "g-confirm");
  assert.deepEqual(["pick", "search", "snap", "which", "scope"].filter((key) => key in c._nav.cur), ["pick", "search", "snap", "which", "scope"]);
  assert.equal(c._visible, 3 * c._config.page_size);
});

test("in a tag view, the group actions change no new key", async () => {
  const c = await builder({ frame: { rule: "sea, winter" } });
  act(c, "close");
  act(c, "tag", { tag: "sea" });
  act(c, "gallery-expand");
  const keys = Object.keys(c._nav.cur);
  c._visible = 3 * c._config.page_size;
  for (const step of [() => act(c, "g-select", { i: "1" }), () => arrow(c, "ArrowRight", 1),
    () => act(c, "g-add"), () => { act(c, "g-del"); act(c, "g-confirm"); }]) {
    step();
    assert.deepEqual(Object.keys(c._nav.cur).filter((key) => key !== "removeGroup"), keys);
    assert.equal(c._visible, 3 * c._config.page_size);
  }
});

test("the question Remove group? and the three-dot menu take Escape before the tags", async () => {
  const c = await builder({ frame: { rule: "sea, winter" } });
  act(c, "manager-pick", { sign: "inc" });
  act(c, "g-del");
  keyFrom(c, "Escape", []);
  assert.deepEqual(["removeGroup" in c._nav.cur, c._nav.cur.pick], [false, "inc"]);
  const summary = { focus() {} };
  const menu = { open: true, querySelector: () => summary };
  c.shadowRoot.querySelector = (s) => (s === ".manager-overflow[open]" && menu.open ? menu : null);
  keyFrom(c, "Escape", []);
  assert.deepEqual([menu.open, c._nav.cur.pick], [false, "inc"]);
  keyFrom(c, "Escape", []);
  assert.deepEqual(["pick" in c._nav.cur, c._nav.cur.kind], [false, "builder"]);
});

test("opening the tags drops the question Remove group?", async () => {
  const c = await builder({ frame: { rule: "sea, winter" } });
  act(c, "g-del");
  assert.match(win(c), /class="remove-group"/);
  act(c, "manager-pick", { sign: "inc" });
  assert.equal("removeGroup" in c._nav.cur, false);
  assert.doesNotMatch(win(c), /class="remove-group"/);
});

test("the window's own Back keeps the tags for Forward", async () => {
  const c = await builder();
  act(c, "all");
  act(c, "builder");
  act(c, "manager-pick", { sign: "inc" });
  act(c, "nav-back");
  assert.equal(c._nav.cur.kind, "grid");
  act(c, "nav-fwd");
  assert.equal(c._nav.cur.pick, "inc");
  assert.match(win(c), /<div class="panel window builder picking" /);
  assert.equal(names(c).length, 4);
});

test("Discard keeps the group of the manager", async () => {
  const c = await builder({ frame: { rule: "sea, winter" } });
  act(c, "g-select", { i: "1" });
  act(c, "b-inc", { tag: "sea" });
  act(c, "discard-draft");
  assert.equal(c._draftText(), "sea, winter");
  assert.equal(c._group, 1);
  act(c, "manager-pick", { sign: "inc" });
  act(c, "tag-pick", { tag: "sea" });
  const { id } = c._nav.cur.snap;
  act(c, "discard-draft");
  assert.deepEqual([c._group, c._nav.cur.pick], [1, "inc"]);
  assert.notEqual(c._nav.cur.snap.id, id, "the tags are frozen anew");
  assert.equal(c._nav.cur.snap.base, 1);
  // The group is gone with the draft: the last one is selected.
  act(c, "g-add");
  act(c, "discard-draft");
  assert.equal(c._group, 1);
});

test("in a tag view Discard still selects the first group", async () => {
  const c = await builder({ frame: { rule: "sea, winter" } });
  act(c, "close");
  act(c, "tag", { tag: "sea" });
  act(c, "gallery-expand");
  act(c, "g-select", { i: "1" });
  act(c, "b-inc", { tag: "sea" });
  act(c, "discard-draft");
  assert.equal(c._group, 0);
});

// A library where an edit changes the group's count while one tag is hidden.
const WIDE = {
  items: [["sea"], ["sea", "antique-etchings"], ["winter"], ["winter", "sea"], ["winter", "sea", "harbor"], ["winter", "harbor"]]
    .map((tags, i) => ({ id: `${"abcdef"[i]}.jpg`, title: "abcdef"[i], tags })),
  tags: ["antique-etchings", "harbor", "sea", "winter"].map((tag) => ({ tag, count: 1 })),
};

// A tag's note as a node: text nodes and elements, as a browser parses them.
function noteSpan(value, log) {
  let nodes;
  const parse = (html) => {
    nodes = [...html.matchAll(/<(\w+)[^>]*>[^<]*<\/\1>|[^<]+/g)].map(([part, element]) => {
      if (element) return { nodeType: 1, markup: () => part };
      let data = part;
      return { nodeType: 3, markup: () => data, get data() { return data; }, set data(next) { log("text"); data = next; } };
    });
  };
  parse(value);
  return {
    get childNodes() { return nodes; },
    get innerHTML() { return nodes.map((node) => node.markup()).join(""); },
    set innerHTML(html) { log("note"); parse(html); },
  };
}

// The open tag buttons as nodes that record what is written to them. A class
// toggle that changes nothing writes nothing, as in a browser.
function recorded(c) {
  const writes = [];
  const buttons = names(c).map((name) => {
    const markup = tagButton(c, name);
    const open = markup.slice(0, markup.indexOf(">"));
    const attr = (key) => open.match(new RegExp(` ${key}="([^"]*)"`))?.[1]
      ?.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
    const log = (what) => writes.push(`${name} ${what}`);
    const classes = new Set(attr("class").split(" "));
    const attrs = { "aria-pressed": attr("aria-pressed") };
    const span = noteSpan(markup.match(/<span class="tag-note">(.*?)<\/span><\/button>$/)[1], log);
    let hidden = / hidden$/.test(open);
    const dataset = new Proxy({ act: "tag-pick", libraryTag: attr("data-library-tag"), state: attr("data-state"),
      ...(attr("data-tag") === undefined ? {} : { tag: attr("data-tag") }) },
      { set: (target, key, value) => { log(key); target[key] = value; return true; } });
    return {
      dataset,
      get hidden() { return hidden; },
      set hidden(value) { log("hidden"); hidden = value; },
      classList: { toggle: (key, on) => {
        if (classes.has(key) === on) return;
        log(`class ${key}`);
        if (on) classes.add(key); else classes.delete(key);
      } },
      setAttribute: (key, value) => { log(key); attrs[key] = value; },
      querySelector: (s) => (s === ".tag-note" ? span : null),
      shows: () => [name, classes.has("on"), classes.has("nil"), attrs["aria-pressed"], span.innerHTML, dataset.state],
    };
  });
  return { writes, buttons, querySelectorAll: () => buttons,
    of: (name) => writes.filter((write) => write.startsWith(`${name} `)).map((write) => write.slice(name.length + 1)).sort() };
}

async function wide() {
  const c = await builder(WIDE);
  act(c, "manager-pick", { sign: "inc" });
  const list = recorded(c);
  pickerDom(c, { rows: list.buttons });
  assert.deepEqual(hidden(c), ["antique-etchings"]);
  return { c, list };
}

// The shown buttons against a render from nothing.
function assertFresh(c, list, step) {
  const key = c._tagRowsKey;
  const markup = c._pickerTagsHtml();
  c._tagRowsKey = key;
  const fresh = new Map([...markup.matchAll(/<button class="tag-pick([^"]*)"[^>]*data-library-tag="([^"]*)" data-state="([^"]*)" aria-pressed="(\w+)"[^>]*>.*?<span class="tag-note">(.*?)<\/span><\/button>/g)]
    .map(([, classes, name, state, pressed, html]) => [name,
      [name, classes.split(" ").includes("on"), classes.split(" ").includes("nil"), pressed, html, state.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&")]]));
  const shown = list.buttons.filter((button) => !button.hidden);
  assert.ok(shown.length, step);
  for (const button of shown) assert.deepEqual(button.shows(), fresh.get(button.dataset.libraryTag), `${step}: ${button.dataset.libraryTag}`);
}

test("an edit that changes the group's count writes no hidden button and counts no note for it", async () => {
  const { c, list } = await wide();
  const noted = [];
  const note = c._pickerNote.bind(c);
  c._pickerNote = (key, ...rest) => { noted.push(key); return note(key, ...rest); };
  c._editTerm("tag", "sea", "inc"); // 4 photos become 2
  c._patchPickerTags(list);
  c._pickerFilter();
  assert.deepEqual(list.of("antique-etchings"), []);
  assert.equal(noted.includes("antique-etchings"), false);
  assert.equal(noted.length, list.buttons.length - 1);
});

test("each part of a tag button is written only when it differs", async () => {
  const { c, list } = await wide();
  c._editTerm("tag", "sea", "inc");
  c._patchPickerTags(list);
  assert.deepEqual(list.of("winter"), [], "added before and after");
  assert.deepEqual(list.of("harbor"), ["state", "text"], "only its counts changed");
  assert.deepEqual(list.of("favorites"), ["class nil", "note", "state"]);
  assert.deepEqual(list.of("sea"), ["aria-pressed", "class on", "note", "state"]);
  list.writes.length = 0;
  c._patchPickerTags(list);
  c._pickerFilter();
  assert.deepEqual(list.writes, []);
});

test("a tag that comes into view after edits shows what a fresh render shows", async () => {
  const { c, list } = await wide();
  const edit = (tag, sign) => { c._editTerm("tag", tag, sign); c._patchPickerTags(list); c._pickerFilter(); };
  edit("sea", "inc");
  c._pickerSearch("an");
  assertFresh(c, list, "search");
  c._pickerSearch("harbor"); // antique-etchings is hidden again
  edit("sea", "inc"); // back to 4 photos
  c._pickerSearch("an");
  assertFresh(c, list, "a second search");
  edit("harbor", "inc");
  c._pickerSearch("");
  assertFresh(c, list, "Clear search");
  edit("harbor", "inc");
  c._nav.cur.which = "all"; // the same nodes, as if the list were not built again
  c._pickerFilter();
  assert.equal(list.buttons.filter((button) => button.hidden).length, 0);
  assertFresh(c, list, "All tags");
});

test("a switch of section while the index is missing freezes the tags again, with the first count", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  act(c, "tag-pick", { tag: "sea" });
  const index = c._index;
  const { id, base } = c._nav.cur.snap;
  c._index = null;
  c._render();
  act(c, "picker-sign", { sign: "exc" });
  assert.equal(c._nav.cur.snap.sign, "inc", "nothing to freeze without an index");
  c._index = index;
  c._render();
  assert.deepEqual([c._nav.cur.snap.sign, c._nav.cur.snap.base], ["exc", base]);
  assert.notEqual(c._nav.cur.snap.id, id);
  assert.match(win(c), /<h3>Add to Exclude any<\/h3>/);
});

test("a note's numbers go into its text nodes; a note of another shape is written as markup", async () => {
  const c = await builder();
  const zero = '<span class="zero">0</span>';
  for (const [was, html, expected] of [
    ["4 → 2", "12 → 1", ["text"]],
    [`${zero} → 2`, `${zero} → 14`, ["text"]],
    [`4 → ${zero}`, `2 → ${zero}`, ["text"]],
    ["<i>Excluded</i> → 3", "<i>Excluded</i> → 1", ["text"]],
    ["4 → 2", `4 → ${zero}`, ["note"]],
    [`${zero} → 2`, "3 → 2", ["note"]],
    ["4 → 2", "no change", ["note"]],
    ["<i>Excluded</i> → 3", "<i>Required</i> → 3", ["note"]],
  ]) {
    const writes = [];
    const span = noteSpan(was, (what) => writes.push(what));
    c._writeNote(span, was, html);
    assert.deepEqual([writes, span.innerHTML], [expected, html], `${was} to ${html}`);
  }
});

// ---- the layout on every width ----

// The rules of the style block: those outside every @media block under "", the
// others under their condition (two blocks of one condition are joined).
async function styles() {
  const style = css(await builder()).replace(/\/\*[\s\S]*?\*\//g, "");
  const blocks = { "": "" };
  for (let at = 0; at < style.length;) {
    const media = style.indexOf("@media", at);
    if (media < 0) { blocks[""] += style.slice(at); break; }
    blocks[""] += style.slice(at, media);
    const open = style.indexOf("{", media);
    let end = open + 1;
    for (let depth = 1; depth; end += 1) depth += style[end] === "{" ? 1 : style[end] === "}" ? -1 : 0;
    const condition = style.slice(media + "@media".length, open).trim();
    blocks[condition] = (blocks[condition] || "") + style.slice(open + 1, end - 1);
    at = end;
  }
  // Every declaration that the block gives this selector, in order.
  return (condition, selector) => [...(blocks[condition] || "").matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, list]) => list.split(/,(?![^(]*\))/).some((one) => one.trim() === selector))
    .map(([, , body]) => body.trim().replace(/\s+/g, " ")).join(" ");
}

const WIDE_900 = "(max-width: 900px)";
const PHONE = "(max-width: 600px)";
const hides = /(^|; )display: none;/;

test("layout, wide: one filter row in the sticky controls, no section switch and no chosen tags", async () => {
  const rule = await styles();
  for (const selector of [".picker-signs", ".picker-chosen", ".picker-bar.phone-bar"]) {
    assert.match(rule("", selector), /display: none;$/, selector);
  }
  assert.doesNotMatch(rule("", ".picker-bar.wide-bar"), hides);
  assert.match(rule("", ".picker-bar"), /display: flex;/);
});

test("layout, open tags on a wide window: each section of the conditions is one row", async () => {
  const rule = await styles();
  assert.match(rule("", ".picking .condition-columns > div"), /display: grid; grid-template-columns: auto minmax\(0, 1fr\);/);
  assert.match(rule("", ".picking .condition-columns h4 small"), hides);
  assert.equal(rule("", ".condition-columns > div").includes("display: grid"), false, "closed: the heading stands above the tags");
});

test("layout, up to 1000 px: no letters", async () => {
  const rule = await styles();
  assert.match(rule("(max-width: 1000px)", ".picker-letters"), hides);
});

test("layout, up to 900 px: the section switch and the chosen tags stand for the conditions", async () => {
  const rule = await styles();
  assert.match(rule(WIDE_900, ".picking .group-conditions"), hides);
  assert.match(rule(WIDE_900, ".picking .picker-title h3"), hides);
  assert.match(rule(WIDE_900, ".picker-signs"), /display: inline-flex;/);
  assert.match(rule(WIDE_900, ".picker-chosen"), /display: flex;/);
  assert.match(rule(WIDE_900, ".picker-chosen"), /flex-wrap: nowrap; overflow-x: auto;/);
  assert.match(rule(WIDE_900, ".picker-chosen .term-chip"), /flex: none;.*white-space: nowrap;/);
  // Count and chosen tags on one line below the title, the search and Done.
  assert.match(rule(WIDE_900, ".picker-stick"), /display: grid;/);
  assert.match(rule(WIDE_900, ".picker-head"), /display: contents;/);
  assert.match(rule(WIDE_900, ".picker-count"), /grid-area: 2 \/ 1;/);
  assert.match(rule(WIDE_900, ".picker-chosen"), /grid-area: 2 \/ 2 \/ 3 \/ 4;/);
  assert.match(rule(WIDE_900, ".tag-picker .taglist"), /minmax\(176px, 1fr\)/);
});

test("layout, a phone with open tags: tabs, conditions, Discard and Apply go; the rule line stays", async () => {
  const rule = await styles();
  for (const selector of [".picking .group-bar", ".picking .group-conditions", ".picking .rotation-draft .row"]) {
    assert.match(rule(PHONE, selector), hides, selector);
  }
  const style = css(await builder());
  assert.doesNotMatch(style, /\.rule-line[^{},]*\{[^}]*display: none/);
  assert.doesNotMatch(style, /\.rotation-draft \{[^}]*display: none/);
});

test("layout, a phone: the filter row scrolls away, and the controls are big enough", async () => {
  const rule = await styles();
  assert.match(rule(PHONE, ".picker-bar.wide-bar"), hides);
  assert.match(rule(PHONE, ".picker-bar.phone-bar"), /display: flex;/);
  for (const selector of [".hand-note", ".jump-word", ".add-word"]) assert.match(rule(PHONE, selector), hides, selector);
  assert.match(rule(PHONE, ".jump-short"), /display: inline;/);
  assert.match(rule(PHONE, ".manager-search"), /font-size: 16px;/);
  assert.match(rule(PHONE, ".manager-search"), /min-height: 44px;/);
  assert.match(rule(PHONE, ".taglist .tag-pick"), /min-height: 46px;/);
  assert.match(rule(PHONE, ".picker-signs button"), /flex: 1;.*min-height: 38px;/);
  assert.match(rule(PHONE, ".picker-bar button"), /min-height: 38px;/);
});

test("layout, a phone: each section of the manager's conditions is one row", async () => {
  const rule = await styles();
  assert.match(rule(PHONE, ".manager-top .condition-columns > div"), /display: grid; grid-template-columns: 82px minmax\(0, 1fr\);/);
  assert.match(rule(PHONE, ".manager-top .condition-columns h4 small"), hides);
  // The editor of a tag view and of a photo keeps its own.
  assert.equal(rule(PHONE, ".condition-columns > div"), "");
});

test("layout, a low phone window: no count line", async () => {
  const rule = await styles();
  assert.match(rule("(max-width: 600px) and (max-height: 700px)", ".group-math"), hides);
});

test("layout, a touch screen: the chosen tags' touch areas fit their row, and nothing is 44 px there", async () => {
  const rule = await styles();
  assert.match(rule("(pointer: coarse)", ".picker-stick > .picker-chosen"), /padding-block: 8px;/);
  const coarse = css(await builder()).split("@media (pointer: coarse)")[1].split(".missing {")[0];
  assert.doesNotMatch(coarse, /(width|height): 44px/);
});

test("layout: Done is the filled button of the tag controls", async () => {
  const rule = await styles();
  assert.match(rule("", ".builder .picker-head .primary"), /^background: var\(--rotation-blue\); color: var\(--rotation-surface\);/);
});

// A chip's touch area reaches past the chip; wrapped rows are 8 px apart.
test("layout, a touch screen: the wrapped chips of the manager's conditions keep apart", async () => {
  const rule = await styles();
  const coarse = "(pointer: coarse)";
  assert.match(rule(coarse, ".manager-top .condition-columns .term-chip"), /min-height: 36px;/);
  assert.match(rule(coarse, ".manager-top .condition-columns .term-chip::after"), /inset: -4px -3px;/);
  assert.match(rule(coarse, ".manager-top .active-terms"), /row-gap: 8px;/);
});

test("layout: the row of chosen tags draws no scrollbar, also before Chrome 121", async () => {
  const rule = await styles();
  assert.match(rule(WIDE_900, ".picker-chosen"), /scrollbar-width: none;/);
  assert.match(rule(WIDE_900, ".picker-chosen::-webkit-scrollbar"), hides);
});

// ---- low windows, such as a phone on its side ----

const LOW = "(max-width: 900px) and (max-height: 500px)";

test("layout, a low window with open tags: tabs, Discard and Apply go, and the filter row scrolls away", async () => {
  const rule = await styles();
  for (const selector of [".picking .group-bar", ".picking .rotation-draft .row", ".picker-bar.wide-bar"]) {
    assert.match(rule(LOW, selector), hides, selector);
  }
  assert.match(rule(LOW, ".picker-bar.phone-bar"), /display: flex;/);
  // It wins by order: the block of 900 px shows Discard and Apply as a grid.
  const style = css(await builder());
  assert.ok(style.indexOf(`@media ${LOW}`) > style.indexOf(".builder .rotation-draft .row { display: grid;"));
});

test("opening in a low window does not focus the search field: it would bring up the keyboard", async () => {
  for (const [height, target] of [[501, "search"], [500, "section"]]) {
    const c = await builder();
    const w = layout(c, 844);
    c.shadowRoot.querySelector(".panel.window").clientHeight = height;
    act(c, "manager-pick", { sign: "inc" });
    assert.equal(w.focused.at(-1), target, `${height} px`);
  }
});

test("layout, above 900 px with open tags: the two sections of the conditions have the same width", async () => {
  const rule = await styles();
  assert.match(rule("not all and (max-width: 900px)", ".picking .condition-columns"), /grid-template-columns: 1fr 1fr;/);
  assert.equal(rule("", ".picking .condition-columns").includes("grid-template-columns"), false, "narrow windows keep one column");
});

test("the filter row below the controls has short words and keeps the long names", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const phone = () => win(c).match(/<div class="picker-bar phone-bar">([\s\S]*?)<\/div>\s*<div class="taglist">/)[1];
  const short = [
    'data-which="used" aria-pressed="true" aria-label="On these photos · 2">These photos · 2</button>',
    'data-which="all" aria-pressed="false" aria-label="All tags · 4">All · 4</button>',
    'data-order="most" aria-pressed="false" aria-label="Most photos">Most</button>',
  ];
  for (const text of short) assert.ok(phone().includes(text), text);
  assert.doesNotMatch(bar(c), /aria-label="On these photos/, "the row in the controls keeps its words");
  // Cleared search: each row gets its own words back.
  const rows = [{ className: "picker-bar wide-bar", innerHTML: "" }, { className: "picker-bar phone-bar", innerHTML: "" }];
  pickerDom(c, { bars: rows });
  c._pickerSearch("");
  assert.match(rows[0].innerHTML, />On these photos · 2<\/button>/);
  assert.match(rows[1].innerHTML, />These photos · 2<\/button>/);
});
