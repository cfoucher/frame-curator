// The title and the group strip of Manage Rotation, and the names on the card.
import assert from "node:assert/strict";
import test from "node:test";
import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

export const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["snow", "winter"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["snow", "mountains"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["snow"] },
  { id: "d.jpg", title: "d", pid: "dddddddd", tags: ["summer"] },
];
const tagList = (...names) => names.map((tag) => ({ tag, count: 1 }));
const TAGS = tagList("mountains", "snow", "summer", "winter");

async function card(rule = "winter, snow+mountains", { items = ITEMS, tags = TAGS, favorites = [], load = {} } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    indexes: { entryA: () => makeIndex("entryA", { items, tags, frame: { rule, favorites, playlist: ["a.jpg"] } }) } });
  const { card: c } = await mountCard(hass, {}, load);
  return { c, hass };
}
function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}
const html = (c) => c.shadowRoot.innerHTML;
const win = (c) => html(c).slice(html(c).indexOf('data-panel="window"'));

test("the manager is named Manage Rotation on every width", async () => {
  const { c } = await card();
  act(c, "builder");
  assert.match(win(c), /role="dialog" aria-modal="true" aria-label="Manage Rotation"/);
  assert.match(win(c), /<strong>Manage Rotation<\/strong>/);
  assert.doesNotMatch(win(c), /compact-only/);
  assert.equal(c._windowLabel(), "Manage Rotation");
});

test("no visible text says Manage rotation or Current rotation", async () => {
  const { c } = await card();
  const seen = [html(c)];
  for (const open of ["rotation", "builder"]) {
    act(c, open);
    await flush();
    seen.push(html(c));
    act(c, "close");
  }
  act(c, "tag", { tag: "snow" });
  act(c, "gallery-expand");
  seen.push(html(c));
  for (const page of seen) assert.doesNotMatch(page.replace(/<style>[\s\S]*?<\/style>/, ""), /Manage rotation|Current rotation/);
  assert.match(seen[0], /<span class="lbl">Current Rotation<\/span>/);
  assert.match(seen[1], /<strong>Current Rotation<\/strong>/);
  assert.match(seen[3], /<span class="rl-label">Current Rotation:<\/span>/);
});

test("the status lines of the manager say Current Rotation", async () => {
  const { c } = await card();
  act(c, "builder");
  c._saved = [];
  assert.match(c._managerStatusHtml(c._rotationComparison()), /^Current Rotation isn't saved /);
});

const tabs = (c) => c._managerGroupHtml(c._cur());

test("a tab is Group N over its required tags and its photo count", async () => {
  // snow without mountains: a and c; c is excluded by hand. winter with favorites: a.
  const { c } = await card("snow-mountains, winter+favorites, -#cccccccc", { favorites: ["a.jpg"] });
  act(c, "builder");
  assert.deepEqual(c._groupCounts(), [1, 1]);
  assert.match(tabs(c), /aria-label="Group 1, 1 required · 1 excluded, 1 photo" title="snow">\s*<strong>Group 1<\/strong><span class="tab-sub"><span class="tab-tags">snow<\/span><span class="tab-count">· 1<\/span><\/span>/);
  assert.match(tabs(c), /aria-label="Group 2, 2 required · 0 excluded, 1 photo" title="winter \+ favorites">\s*<strong>Group 2<\/strong><span class="tab-sub"><span class="tab-tags">winter \+ favorites<\/span><span class="tab-count">· 1<\/span>/);
  assert.doesNotMatch(tabs(c), /compact-counts|required · \d+ excluded<\/span>/);
});

test("a group without a required tag says no tag yet and counts no photo", async () => {
  const { c } = await card("snow, -summer");
  act(c, "builder");
  act(c, "g-add");
  assert.deepEqual(c._groupCounts(), [3, 0, 0]);
  assert.match(tabs(c), /aria-label="Group 1, 1 required · 0 excluded, 3 photos" title="snow">/);
  assert.match(tabs(c), /aria-label="Group 2, 0 required · 1 excluded, 0 photos" title="no tag yet">[\s\S]*?<span class="tab-tags">no tag yet<\/span><span class="tab-count">· 0<\/span>/);
  assert.match(tabs(c), /id="manager-tab-2"[\s\S]*?<span class="tab-tags">no tag yet<\/span>/);
});

test("the counts of all tabs are computed once per draft, favorites and index", async () => {
  const { c } = await card("snow, winter, summer");
  act(c, "builder");
  // Count how often the fact is made. (Calls of _groupMatches do not show it:
  // the rule line's count, _draftCount, uses that method too.)
  let made = 0;
  const kept = c._kept.bind(c);
  c._kept = (slot, key, make) => kept(slot, key, slot === "groupCounts" ? () => { made += 1; return make(); } : make);
  c._keptFacts = {};
  tabs(c); tabs(c); act(c, "g-select", { i: "1" }); c._render();
  assert.equal(made, 1, "one computation for every tab and every repaint");
  act(c, "b-inc", { tag: "mountains" });
  assert.equal(made, 2, "an edit counts again, once");
  c._favRev = (c._favRev || 0) + 1;
  tabs(c); tabs(c);
  assert.equal(made, 3, "a change of favorites counts again, once");
});

test("an edit counts the groups without lower-casing the tags of every photo again", async () => {
  const items = ITEMS.map((item) => ({ ...item, tags: item.tags.map((tag) => tag.toUpperCase()) }));
  const { c } = await card("snow, winter", { items });
  act(c, "builder");
  assert.deepEqual(c._groupCounts(), [3, 1], "tags match without regard to case");
  let read = 0;
  for (const item of c._index.items) {
    const map = item.tags.map.bind(item.tags);
    item.tags.map = (fn) => { read += 1; return map(fn); };
  }
  c._editTerm("tag", "mountains", "inc"); // the edit alone: no repaint, which reads tags of its own
  assert.deepEqual(c._groupCounts(), [1, 1]);
  assert.equal(read, 0);
});

test("the counts follow tags that a photo edit changes in place", async () => {
  const { c, hass } = await card("snow, winter");
  act(c, "builder");
  assert.deepEqual(c._groupCounts(), [3, 1]);
  c._openTile("d.jpg");
  await flush();
  hass.callService = async () => ({ response: { tags: ["winter", "snow"] } });
  const edit = { name: "d.jpg", tags: new Set(), original: new Set() };
  c._photoTags = edit;
  await c._requestPhotoTags(edit, { add: ["winter", "snow"] });
  assert.deepEqual(c._groupCounts(), [4, 2]);
});

test("+ goes to a group that is still empty instead of adding a second one", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  act(c, "g-add");
  assert.deepEqual([c._groups.length, c._group], [3, 2]);
  act(c, "g-select", { i: "0" });
  act(c, "g-add");
  assert.deepEqual([c._groups.length, c._group], [3, 2], "the empty group is selected, none is added");
  assert.equal(c._draftText(), "snow, winter", "no edit");
  act(c, "b-exc", { tag: "summer" });            // a group with any term is not empty
  act(c, "g-select", { i: "0" });
  act(c, "g-add");
  assert.deepEqual([c._groups.length, c._group], [4, 3]);
});

test("the row above the tabs is gone and + follows the tabs, with its name and tooltip", async () => {
  const { c } = await card();
  act(c, "builder");
  assert.doesNotMatch(win(c), /manager-group-head|<h2>Rotation groups<\/h2>/);
  assert.match(tabs(c), /<div class="group-bar">\s*<div class="group-strip"><div class="group-tabs" role="tablist" aria-label="Rotation groups">[\s\S]*?<\/div><\/div>\s*<button class="group-add" data-act="g-add" aria-label="Add group" title="Add group: a photo plays if it matches any group">\+<\/button>\s*<\/div>/);
  assert.equal((tabs(c).match(/data-act="g-add"/g) || []).length, 1);
});

test("the tab strip is the same in a tag view and below a photo", async () => {
  const same = (editor, tab) => {
    assert.match(editor, /class="group-bar"/);
    assert.match(editor, /class="tab-count">· 1</);
    assert.match(editor, tab);
    assert.doesNotMatch(editor, /manager-group-head|compact-counts/);
  };
  const { c } = await card();
  act(c, "tag", { tag: "snow" });
  act(c, "gallery-expand");
  await flush();
  same(c._editorParts().editor, /<strong>Group 2 <span class="match" aria-hidden="true">✓<span class="wide-only"> has this tag<\/span><\/span><\/strong><span class="tab-sub">/);
  const { c: below } = await card();
  act(below, "all");
  below._openTile("a.jpg");
  await flush();
  same(below._photoEditorParts().editor, /<strong>Group 1 <span class="match" aria-hidden="true">✓<span class="wide-only"> has this photo<\/span><\/span><\/strong><span class="tab-sub">/);
});

test("tag names are escaped in the tab and its title", async () => {
  const tag = 'snow & "ice"';
  const { c } = await card(tag, { items: [{ ...ITEMS[0], tags: [tag] }], tags: tagList(tag) });
  act(c, "builder");
  // The name of a tab says numbers only, so it has no tag name to escape.
  assert.match(tabs(c), /aria-label="Group 1, 1 required · 0 excluded, 1 photo" title="snow &amp; &quot;ice&quot;">/);
  assert.match(tabs(c), /<span class="tab-tags">snow &amp; &quot;ice&quot;<\/span>/);
  assert.doesNotMatch(tabs(c).split('class="group-conditions"')[0], /"ice"|& "/);
});

test("a rule of single photos only has one empty tab", async () => {
  const { c } = await card("+#aaaaaaaa");
  act(c, "builder");
  assert.deepEqual(c._groupCounts(), [0]);
  assert.match(tabs(c), /<span class="tab-tags">no tag yet<\/span><span class="tab-count">· 0<\/span>/);
  act(c, "g-add");
  assert.deepEqual([c._groups.length, c._group], [1, 0]);
  assert.equal((tabs(c).match(/role="tab"/g) || []).length, 1);
});

// The strip and a tab as nodes with measures: the fake DOM has no layout.
function fakeStrip({ scrollLeft = 0, clientWidth = 300, scrollWidth = 900 } = {}) {
  const classes = new Set();
  return { classes, scrollLeft, clientWidth, scrollWidth,
    classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)), contains: (name) => classes.has(name) || name === "group-strip" },
    getBoundingClientRect: () => ({ left: 0, right: 300 }) };
}
function fakeTab(strip, left, right, onFocus = () => {}) {
  return { closest: (s) => (s === ".group-strip" ? strip : null), getBoundingClientRect: () => ({ left, right }),
    focused: [], focus(options) { this.focused.push(options); onFocus(); } };
}
function show(c, strip, tab) {
  c.shadowRoot.querySelectorAll = (s) => (s === ".group-strip" ? [strip] : []);
  c.shadowRoot.querySelector = (s) => (s === '.group-tab[aria-selected="true"]' ? tab : null);
}

test("+ moves the focus to the tab it selects", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  act(c, "g-add");
  act(c, "g-select", { i: "0" });
  const strip = fakeStrip();
  const at = [];
  const tab = fakeTab(strip, 100, 200, () => at.push(c._group));
  show(c, strip, tab);
  act(c, "g-add");
  assert.deepEqual(tab.focused, [{ preventScroll: true }]);
  assert.deepEqual(at, [2], "the empty group was selected first");
});

test("the fade shows where tabs are cut", async () => {
  const { c } = await card();
  act(c, "builder");
  const strip = fakeStrip();
  show(c, strip, null);
  const at = (scrollLeft) => { strip.scrollLeft = scrollLeft; c._fadeStrips(); return [...strip.classes].sort(); };
  assert.deepEqual(at(0), ["fade-r"]);
  assert.deepEqual(at(2), ["fade-r"], "2 px is not a cut");
  assert.deepEqual(at(300), ["fade-l", "fade-r"]);
  assert.deepEqual(at(598), ["fade-l"], "2 px is not a cut");
  assert.deepEqual(at(600), ["fade-l"]);
  strip.scrollWidth = 300;
  assert.deepEqual(at(0), []);
});

test("the fade follows the scroll of the strip and each check of the widths", async () => {
  const { c } = await card();
  act(c, "builder");
  const strip = fakeStrip();
  show(c, strip, null);
  c.shadowRoot.dispatch("scroll", { target: { classList: { contains: () => false } } });
  assert.deepEqual([...strip.classes], [], "another scroll box");
  c.shadowRoot.dispatch("scroll", { target: strip });
  assert.deepEqual([...strip.classes], ["fade-r"]);
  assert.equal(c.shadowRoot.listenerOptions.scroll, true, "a scroll does not bubble: the listener captures");
  strip.classes.clear();
  c._fitWindow();
  assert.deepEqual([...strip.classes], ["fade-r"]);
});

test("a new width of a strip is checked as a rule line's is", async () => {
  class RO {
    static all = [];
    constructor(callback) { this.callback = callback; this.observed = []; RO.all.push(this); }
    observe(el) { this.observed.push(el); }
    disconnect() { this.observed = []; }
  }
  const { c } = await card("snow, winter", { load: { globals: { ResizeObserver: RO } } });
  const strip = fakeStrip();
  c.shadowRoot.querySelectorAll = (s) => (s === ".group-strip" ? [strip] : []);
  act(c, "builder");
  const observer = RO.all.at(-1);
  assert.deepEqual(observer.observed, [strip]);
  observer.callback([{ target: strip, contentRect: { width: 300 } }], observer);
  strip.classes.clear();
  observer.callback([{ target: strip, contentRect: { width: 280 } }], observer);
  assert.deepEqual([...strip.classes], ["fade-r"]);
});

test("a new width of the strip shows the selected tab, without a focus change", async () => {
  class RO {
    static all = [];
    constructor(callback) { this.callback = callback; RO.all.push(this); }
    observe() {}
    disconnect() {}
  }
  const { c } = await card("snow, winter", { load: { globals: { ResizeObserver: RO } } });
  act(c, "builder");
  const { strip, tab } = place(c);
  const observer = RO.all.at(-1);
  const report = (target, width) => observer.callback([{ target, contentRect: { width } }], observer);
  const moved = (width) => { strip.scrollLeft = 100; report(strip, width); return strip.scrollLeft; };

  assert.equal(moved(600), 100, "the first report of a node, as after a repaint");
  assert.equal(moved(600), 100, "the same width");
  assert.equal(moved(300), 476, "a new width");
  assert.equal(moved(300), 100, "and no second time for it");

  const line = { classList: { contains: () => false } };
  report(line, 600);
  strip.scrollLeft = 100;
  report(line, 300);
  assert.equal(strip.scrollLeft, 100, "a rule line's width is not the strip's");

  assert.equal(moved(0), 100, "a hidden strip");
  assert.equal(moved(300), 100, "shown again as wide as it was");
  moved(0);
  assert.equal(moved(280), 476, "shown again with another width");
  assert.deepEqual(tab.focused, []);
});

test("the selected tab is revealed clear of both fades, and a new tab gets the focus", async () => {
  const { c } = await card();
  act(c, "builder");
  const strip = fakeStrip({ scrollLeft: 100 });
  const tab = fakeTab(strip, 10, 80);
  show(c, strip, tab);
  c._revealManagerTab(true);
  assert.equal(strip.scrollLeft, 100 - 26);
  assert.deepEqual(tab.focused, [{ preventScroll: true }]);
  assert.deepEqual([...strip.classes].sort(), ["fade-l", "fade-r"], "the fades follow the reveal");
});

test("a tab clicked under the fade comes clear of it", async () => {
  const { c } = await card();
  act(c, "builder");
  const strip = fakeStrip({ scrollLeft: 0 });
  show(c, strip, fakeTab(strip, 260, 340));
  act(c, "g-select", { i: "1" });
  assert.equal(c._group, 1);
  assert.equal(strip.scrollLeft, 340 - (300 - 36));
});

test("the strip has its styles on every width", async () => {
  const { c } = await card();
  const style = html(c).match(/<style>([\s\S]*?)<\/style>/)[1].replace(/\/\*[\s\S]*?\*\//g, "");
  // The rules outside every @media block, and those for up to 600 px.
  let outside = "";
  let narrow = "";
  for (let at = 0; at < style.length;) {
    const media = style.indexOf("@media", at);
    if (media < 0) { outside += style.slice(at); break; }
    outside += style.slice(at, media);
    let end = style.indexOf("{", media) + 1;
    for (let depth = 1; depth; end += 1) depth += style[end] === "{" ? 1 : style[end] === "}" ? -1 : 0;
    if (style.slice(media, end).startsWith("@media (max-width: 600px)")) narrow += style.slice(media, end);
    at = end;
  }
  const rule = (selector, from = outside) => from.match(new RegExp(`${selector.replace(/[.[\]"=()]/g, "\\$&")} \\{([^}]*)\\}`))?.[1] ?? "";
  assert.match(rule(".group-bar"), /display: flex;[^}]*border-bottom: 1px solid var\(--divider-color\)/);
  assert.match(rule(".group-strip"), /flex: 0 1 auto; min-width: 0; overflow-x: auto/);
  assert.match(rule(".group-add"), /flex: none/);
  assert.match(rule(".group-add"), /width: 44px; height: 44px; margin-inline-start: 6px; padding: 0; border: 0;/);
  const fades = {
    ".group-strip.fade-l": "linear-gradient(90deg, #0000, #000 32px)",
    ".group-strip.fade-r": "linear-gradient(270deg, #0000, #000 32px)",
    ".group-strip.fade-l.fade-r": "linear-gradient(90deg, #0000, #000 32px, #000 calc(100% - 32px), #0000)",
  };
  for (const [selector, mask] of Object.entries(fades)) {
    // Chrome up to 119 knows only the prefixed property.
    assert.equal(rule(selector).trim(), `-webkit-mask-image: ${mask}; mask-image: ${mask};`, selector);
  }
  assert.match(rule(".group-tab"), /max-width: 190px/);
  assert.match(rule(".group-tab"), /min-height: 52px/);
  assert.match(rule(".group-tab", narrow), /max-width: 150px/);
  assert.match(rule(".tab-tags"), /overflow: hidden; text-overflow: ellipsis/);
  assert.match(rule(".tab-count"), /flex: none/);
  assert.doesNotMatch(style, /\.manager-group-head|\.compact-counts/);
  assert.doesNotMatch(style, /\.group-add[^{}]*\{[^}]*position: sticky/);
});

// The CSS of one @media block, without its condition.
function mediaBlock(style, condition) {
  const at = style.indexOf(`@media ${condition} {`);
  if (at < 0) return "";
  let end = style.indexOf("{", at) + 1;
  for (let depth = 1; depth; end += 1) depth += style[end] === "{" ? 1 : style[end] === "}" ? -1 : 0;
  return style.slice(style.indexOf("{", at) + 1, end - 1);
}
const styleOf = (c) => html(c).match(/<style>([\s\S]*?)<\/style>/)[1].replace(/\/\*[\s\S]*?\*\//g, "");

test("above 900 px a tab with a mark is as wide as its first line, and its tags keep a tab's width", async () => {
  const { c } = await card();
  const style = styleOf(c);
  const wide = mediaBlock(style, "not all and (max-width: 900px)");
  assert.match(wide, /\.group-tab:has\(\.match\) \{ max-width: none; \}/);
  // 190 px of a normal tab less its padding of 14 px on each side.
  assert.match(wide, /\.group-tab:has\(\.match\) \.tab-sub \{ max-width: 162px; \}/);
  assert.equal(style.split(".group-tab:has(.match)").length - 1, 2, "up to 900 px nothing changes");
  // Nothing cuts the words of the mark.
  assert.doesNotMatch(style, /\.group-tab (strong|\.match)[^{}]*\{[^}]*(text-overflow|display: flex)/);
});

test("up to 400 px the title of the manager is small enough to stand whole", async () => {
  const { c } = await card();
  const style = styleOf(c);
  assert.match(mediaBlock(style, "(max-width: 400px)"), /\.manager-head strong \{ font-size: 16px; \}/);
  // It must stand after the 18 px of up to 600 px: both rules weigh the same.
  assert.ok(style.indexOf(".manager-head strong { font-size: 16px; }") > style.indexOf(".manager-head strong { font-size: 18px;"));
});

test("a swipe that starts on + or beside it does not step to another photo", async () => {
  const { c } = await card("snow, winter");
  act(c, "all");
  c._openTile("b.jpg");
  await flush();
  const swipe = (inside) => {
    const target = { closest: (s) => (inside.includes(s) ? {} : null), classList: { contains: () => false }, parentElement: null };
    const event = (points) => ({ target, touches: points, changedTouches: points, preventDefault() {}, cancelable: true });
    c.shadowRoot.dispatch("touchstart", event([{ clientX: 300, clientY: 200 }]));
    c.shadowRoot.dispatch("touchend", { ...event([{ clientX: 150, clientY: 200 }]), touches: [] });
  };
  assert.equal(c._lightbox.id, "b.jpg");
  swipe([".panel.light", ".group-bar"]);
  assert.equal(c._lightbox.id, "b.jpg");
  swipe([".panel.light"]);
  assert.notEqual(c._lightbox.id, "b.jpg", "a swipe elsewhere still steps");
});

// The strip and its selected tab for the card's own queries. The tab has a
// place in the strip's content, so a second reveal moves nothing. Revealing a
// tab at 660 to 740 puts the strip at 476 (740 less the 264 clear px), one at
// 40 to 140 seen from the far end puts it at 4 (40 less the 36 clear px).
function place(c, at = [660, 740], strip = fakeStrip({ scrollWidth: 900 })) {
  const tab = fakeTab(strip, 0, 0);
  tab.at = at;
  tab.getBoundingClientRect = () => ({ left: tab.at[0] - strip.scrollLeft, right: tab.at[1] - strip.scrollLeft });
  c.shadowRoot.querySelector = (s) => (s === ".group-strip" ? strip : s === '.group-tab[aria-selected="true"]' ? tab : null);
  c.shadowRoot.querySelectorAll = (s) => (s === ".group-strip" ? [strip] : []);
  return { strip, tab };
}

test("after Discard the selected tab comes back into view", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  act(c, "b-exc", { tag: "summer" });
  act(c, "g-select", { i: "1" });
  const { strip } = place(c, [40, 140]);
  strip.scrollLeft = 600;
  act(c, "discard-draft");
  assert.equal(c._group, 1);
  assert.equal(strip.scrollLeft, 4);
});

test("after a confirmed Remove group the selected tab comes into view, and the question alone moves nothing", async () => {
  const { c } = await card("snow, winter, summer");
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  const { strip } = place(c, [40, 140]);
  strip.scrollLeft = 600;
  act(c, "g-del");
  assert.equal(strip.scrollLeft, 600, "a question is not an edit");
  act(c, "g-confirm");
  assert.equal(c._groups.length, 2);
  assert.equal(strip.scrollLeft, 4);
});

test("after a draft edit in the manager the selected tab, now wider, is wholly in view", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  const { strip, tab } = place(c, [180, 264]);
  act(c, "b-inc", { tag: "mountains" });
  assert.equal(strip.scrollLeft, 0, "it still fits");
  tab.at = [180, 300];
  act(c, "b-inc", { tag: "summer" });
  assert.equal(strip.scrollLeft, 36);
});

test("a manager that is opened or reopened shows its selected group", async () => {
  const { c } = await card("snow, winter");
  const { strip } = place(c);
  act(c, "builder");
  assert.equal(strip.scrollLeft, 476);
  act(c, "close");
  strip.scrollLeft = 0; // the new strip of a new window
  act(c, "builder");
  assert.equal(strip.scrollLeft, 476);
});

test("a refresh or another repaint keeps the user's own scroll of the strip", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  const { strip } = place(c);
  strip.scrollLeft = 100;
  await c._load();
  await flush();
  c._render();
  act(c, "manager-summary");
  assert.equal(strip.scrollLeft, 100);
});

test("back on Groups after the window changed, the selected tab is shown; at the same width the user's scroll stays", async () => {
  const { c } = await card("snow, winter");
  const { strip } = place(c);
  act(c, "builder");
  // A repaint brings a new node: of this width (0 while a pane hides it), not scrolled.
  let width = 300;
  const render = c._renderCard.bind(c);
  c._renderCard = () => { render(); strip.clientWidth = width; strip.scrollLeft = 0; };
  const pane = (name, wide) => { width = wide; act(c, "manager-section", { pane: name }); };
  strip.scrollLeft = 100;
  pane("playback", 0);
  pane("groups", 300);
  assert.equal(strip.scrollLeft, 100, "the same width");
  pane("playback", 0);
  pane("groups", 500);
  assert.equal(strip.scrollLeft, 476, "the window changed while the strip was hidden");
  strip.scrollLeft = 100;
  c._render();
  assert.equal(strip.scrollLeft, 100, "a later repaint at the new width keeps the user's scroll");
});

// A hidden strip has no scroll box: it takes no scroll.
function hidable(strip) {
  let left = 0;
  return Object.defineProperty(strip, "scrollLeft", { get: () => left, set: (value) => { if (strip.clientWidth) left = value; } });
}

// Each repaint brings a new strip node of the width `wide`, 0 while a pane
// hides it. `show(width)` is CSS alone showing the node, as the observer
// reports it: no repaint.
async function paneCard() {
  const observers = [];
  class RO {
    constructor(callback) { this.callback = callback; observers.push(this); }
    observe() {}
    disconnect() {}
  }
  const { c, hass } = await card("snow, winter", { load: { globals: { ResizeObserver: RO } } });
  const emit = (rule) => {
    hass.states["text.living_room_frame_rotation_rule"] = { state: rule, attributes: { full_rule: rule } };
    c.hass = hass;
  };
  emit("snow, winter"); // the first sighting
  act(c, "builder");
  let wide = 300;
  let { strip, tab } = place(c);
  const render = c._renderCard.bind(c);
  c._renderCard = () => { render(); ({ strip, tab } = place(c, [660, 740], hidable(fakeStrip({ clientWidth: wide, scrollWidth: 900 })))); };
  const report = (width) => observers.at(-1).callback([{ target: strip, contentRect: { width } }], observers.at(-1));
  return {
    c,
    get strip() { return strip; },
    get tab() { return tab; },
    paint(width) { wide = width; c._render(); report(width); },
    pane(name, width) { wide = width; act(c, "manager-section", { pane: name }); report(width); },
    show(width) { strip.clientWidth = width; report(width); return strip.scrollLeft; },
    // CSS alone hides the node: no repaint.
    hide() { wide = 0; strip.clientWidth = 0; },
    // The user's scroll, or a scroll event that comes late.
    scroll(left) {
      if (left !== undefined) strip.scrollLeft = left;
      c.shadowRoot.dispatch("scroll", { target: strip });
    },
    // A rule change from outside; its repaint keeps the strip hidden or shown.
    emit,
  };
}

// The user has 100 on the strip at 300 px; then a pane hides it.
async function hiddenAt100() {
  const s = await paneCard();
  s.scroll(100);
  s.pane("playback", 0);
  return s;
}

test("a rule change from outside under a hidden strip shows the selected tab when CSS shows it, not the old place", async () => {
  const s = await hiddenAt100();
  s.emit("summer, winter");
  assert.equal(s.show(300), 476);
  assert.deepEqual(s.tab.focused, []);
});

test("a rule change from outside under a hidden strip shows the selected tab on the way back to Groups", async () => {
  const s = await hiddenAt100();
  s.emit("summer, winter");
  s.pane("groups", 300);
  assert.equal(s.strip.scrollLeft, 476);
});

test("a switch to a saved rotation under a hidden strip shows the selected tab when CSS shows it", async () => {
  const s = await hiddenAt100();
  s.c._saved = [{ id: "s1", name: "Beach", rule: "summer, winter" }];
  await s.c._switchSaved("Beach");
  assert.equal(s.c._draftText(), "summer, winter");
  assert.equal(s.show(300), 476);
});

test("a scroll made before CSS alone hides the strip is the place that comes back", async () => {
  const s = await paneCard();
  s.paint(300);
  s.scroll(400);
  s.hide();
  s.paint(0); // a refresh while hidden: it captures nothing
  assert.equal(s.show(300), 400);
});

test("a late scroll event keeps no place: of a hidden strip, or of a view that is no longer shown", async () => {
  const s = await paneCard();
  const place = () => [s.c._nav.cur.groupScrollLeft, s.c._nav.cur.groupStripWidth];
  s.scroll(400);
  assert.deepEqual(place(), [400, 300]);
  s.hide();
  s.scroll();
  assert.deepEqual(place(), [400, 300], "hidden");
  s.strip.clientWidth = 500;
  s.c._shownEntry = {}; // the next view is current and not painted yet
  s.scroll(50);
  assert.deepEqual(place(), [400, 300], "another view");
});

test("a strip painted while a pane hid it shows the selected tab when CSS shows it at another width", async () => {
  const s = await paneCard();
  s.pane("playback", 0);
  assert.equal(s.show(500), 476);
  assert.deepEqual(s.tab.focused, []);
  s.strip.scrollLeft = 100;
  assert.equal(s.show(500), 100, "the same node again: the user's scroll stays");
});

test("a strip painted while a pane hid it gets the user's scroll back when CSS shows it at the kept width", async () => {
  const s = await paneCard();
  s.strip.scrollLeft = 100;
  s.pane("playback", 0); // keeps 100 at 300 px
  assert.equal(s.show(300), 100);
  assert.deepEqual([...s.strip.classes].sort(), ["fade-l", "fade-r"], "with its fades");
});

test("an ordinary repaint of a shown strip reveals nothing when the observer reports the new node", async () => {
  const s = await paneCard();
  s.strip.scrollLeft = 100;
  s.paint(300);
  assert.equal(s.strip.scrollLeft, 100);
});

test("Back from a photo keeps the saved place of the strip", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  const { strip } = place(c);
  strip.scrollLeft = 100;
  c._openTile("a.jpg");
  await flush();
  strip.scrollLeft = 0; // the strip below the photo is another node
  c._back();
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(strip.scrollLeft, 100);
});

test("a switch to a saved rotation shows its selected group", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  const { strip } = place(c, [40, 140]);
  strip.scrollLeft = 600;
  c._saved = [{ id: "s1", name: "Beach", rule: "summer, winter" }];
  await c._switchSaved("Beach");
  assert.equal(c._draftText(), "summer, winter");
  assert.equal(c._group, 0);
  assert.equal(strip.scrollLeft, 4);
});

test("a rule change from outside shows the selected tab and does not take the focus", async () => {
  const { c, hass } = await card("snow, winter");
  const emit = (rule) => {
    hass.states["text.living_room_frame_rotation_rule"] = { state: rule, attributes: { full_rule: rule } };
    c.hass = hass;
  };
  emit("snow, winter"); // the first sighting
  act(c, "builder");
  act(c, "g-select", { i: "1" });
  const { strip, tab } = place(c, [40, 140]);
  strip.scrollLeft = 600;
  emit("summer, winter");
  assert.deepEqual([c._draftText(), c._group], ["summer, winter", 0]);
  assert.equal(strip.scrollLeft, 4);
  assert.deepEqual(tab.focused, []);
});

test("+ takes away the question to remove a group also when it adds none", async () => {
  const { c } = await card("snow, winter");
  act(c, "builder");
  act(c, "g-add");
  act(c, "g-del");
  assert.match(tabs(c), /Remove group 3\?/);
  act(c, "g-add"); // to the empty group, which is this one: no edit
  assert.deepEqual([c._groups.length, c._group], [3, 2]);
  assert.doesNotMatch(tabs(c), /Remove group 3\?/);

  // Asked on another group: the question does not come back with that group.
  act(c, "g-select", { i: "0" });
  act(c, "g-del");
  act(c, "g-add");
  assert.equal(c._nav.cur.removeGroup, undefined);
});

test("right to left, the fade shows the edge where tabs are cut", async () => {
  const window = { getComputedStyle: () => ({ direction: "rtl" }) };
  const { c } = await card("snow, winter", { load: { globals: { window } } });
  act(c, "builder");
  const strip = fakeStrip();
  show(c, strip, null);
  // Right to left, scrollLeft is 0 at the start and negative towards the end.
  const at = (scrollLeft) => { strip.scrollLeft = scrollLeft; c._fadeStrips(); return [...strip.classes].sort(); };
  assert.deepEqual(at(0), ["fade-l"]);
  assert.deepEqual(at(-2), ["fade-l"], "2 px is not a cut");
  assert.deepEqual(at(-300), ["fade-l", "fade-r"]);
  assert.deepEqual(at(-598), ["fade-r"], "2 px is not a cut");
  assert.deepEqual(at(-600), ["fade-r"]);
  strip.scrollWidth = 300;
  assert.deepEqual(at(0), []);
});

// ---- a rule that changes while another view is open ----

// The manager with the strip at 100 px, the selected tab out of view; then a
// tag view, and a new rule there. `_back()` is the browser's Back, Escape and
// the backdrop: no click reveals the tab for the draft that loads with it.
async function changedUnderATagView(pane) {
  const s = await paneCard();
  s.scroll(100);
  if (pane) s.pane(pane, 0);
  act(s.c, "open-tag", { tag: "snow" });
  s.emit("summer, winter");
  return s;
}

test("a rule that changed under a tag view shows the selected tab on Back, at the same width", async () => {
  const s = await changedUnderATagView();
  s.c._back();
  assert.equal(s.c._draftText(), "summer, winter");
  assert.equal(s.strip.scrollLeft, 476);
  assert.deepEqual(s.tab.focused, []);
});

test("a rule that changed under a tag view shows the selected tab when a pane hides the strip on Back", async () => {
  const s = await changedUnderATagView("playback");
  s.c._back();
  assert.equal(s.c._draftText(), "summer, winter");
  assert.equal(s.show(300), 476, "shown again at the width it had");
});
