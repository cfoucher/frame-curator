// The rule line: it opens in place, and it has a caret only when the rule is cut.
import assert from "node:assert/strict";
import test from "node:test";
import { copyEvent, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["snow", "winter"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["snow", "mountains"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["snow"] },
  { id: "d.jpg", title: "d", pid: "dddddddd", tags: ["summer"] },
];
const TAGS = ["mountains", "snow", "summer", "winter"].map((tag) => ({ tag, count: 1 }));
const TAB = '.builder [role="tab"][aria-selected="true"]';

async function card(rule = "winter, snow+mountains", { load = {}, ruleState } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    states: ruleState ? { [a.ids.rotation_rule]: ruleState } : {},
    indexes: { entryA: () => makeIndex("entryA", { items: ITEMS, tags: TAGS, frame: { rule, favorites: [], playlist: ["a.jpg"] } }) } });
  const { card: c } = await mountCard(hass, {}, load);
  return { c, hass };
}
function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}
const html = (c) => c.shadowRoot.innerHTML;
const win = (c) => html(c).slice(html(c).indexOf('data-panel="window"'));
const css = (c) => html(c).match(/<style>([\s\S]*?)<\/style>/)[1];

class FakeRO {
  static all = [];
  constructor(callback) {
    this.callback = callback;
    this.observed = [];
    this.disconnected = false;
    FakeRO.all.push(this);
  }
  observe(el) { this.observed.push(el); }
  unobserve(el) { this.observed = this.observed.filter((e) => e !== el); }
  disconnect() { this.disconnected = true; this.observed = []; }
  fire(entries) { this.callback(entries, this); }
}
const live = () => FakeRO.all.filter((ro) => !ro.disconnected);
const observing = () => { FakeRO.all = []; return { load: { globals: { ResizeObserver: FakeRO } } }; };
const width = (target, value) => [{ target, contentRect: { width: value } }];

function counted(c) {
  const count = { fits: 0 };
  const fit = c._fitRuleLines.bind(c);
  c._fitRuleLines = () => { count.fits += 1; fit(); };
  return count;
}

const button = (dataset, extra = {}) => {
  const el = { dataset, focused: 0, focus(options) { assert.deepEqual(options, { preventScroll: true }); el.focused += 1; }, ...extra };
  return el;
};

// The line as nodes with measures: the fake DOM has no layout.
function fakeLine(c, { scrollWidth, clientWidth = 300, lineWidth = 300 }) {
  const open = / class="rule-line open"/.test(c._rotationDraftHtml());
  const classes = new Set(open ? ["open"] : []);
  const attrs = { "aria-expanded": String(open) };
  const seen = [];                       // [caret hidden, line open] at each measure
  const page = { scrollTop: 700 };       // the window's scroll box
  const caret = { hidden: !open, focused: 0, dataset: { act: "manager-summary" },
    setAttribute(name, value) { attrs[name] = value; },
    focus(options) { assert.deepEqual(options, { preventScroll: true }); caret.focused += 1; c.shadowRoot.activeElement = caret; } };
  const rule = { width: scrollWidth, clientWidth, scrollTop: 0,
    get scrollWidth() { seen.push([caret.hidden, classes.has("open")]); return this.width; } };
  const line = {
    clientWidth: lineWidth,
    // A closed line makes the page lower: the browser moves the scroll.
    classList: { remove: (n) => { if (classes.delete(n)) page.scrollTop = 0; }, toggle: (n, on) => (on ? classes.add(n) : classes.delete(n)), contains: (n) => classes.has(n) },
    querySelector: (s) => ({ ".rule-text": rule, ".rule-caret": caret })[s] || null,
  };
  c.shadowRoot.querySelectorAll = (s) => (s === ".rule-line" ? [line] : []);
  c.shadowRoot.querySelector = (s) => (s === ".bgrid.scroll" ? page : null);
  return { line, rule, caret, attrs, seen, page, open: () => classes.has("open") };
}

test("the line is label, rule, count and a separate caret; the rule shows once", async () => {
  const { c } = await card();
  act(c, "builder");
  const draft = c._rotationDraftHtml();
  assert.match(draft, /<div class="rule-line">\s*<span class="rl-label">Current Rotation:<\/span><b class="rule-text" id="manager-rule"><span class="rg"><span class="rt">winter<\/span>,<\/span> <span class="rg"><span class="rt">snow<\/span> <b class="ro">\+<\/b> <span class="rt">mountains<\/span><\/span><\/b><span class="summary-count">2 photos<\/span>\s*<button class="rule-caret" data-act="manager-summary" aria-controls="manager-rule" aria-expanded="false" aria-label="Show the whole rule" title="Show the whole rule" hidden>/);
  assert.doesNotMatch(win(c), /draft-preview|class="manager-summary"/);
  assert.equal(win(c).split('id="manager-rule"').length - 1, 1);
  assert.equal(c._ruleText(), "winter, snow+mountains");
  act(c, "manager-summary");
  assert.match(c._rotationDraftHtml(), /<div class="rule-line open">[\s\S]*aria-expanded="true" aria-label="Show less" title="Show less">/);
});

test("an empty draft shows 'none yet' as plain text", async () => {
  const { c } = await card("");
  act(c, "builder");
  assert.match(c._rotationDraftHtml(), /id="manager-rule">none yet<\/b>/);
});

test("an open line puts each group on its own line and preserves the whitespace in a term", async () => {
  const { c } = await card();
  assert.match(css(c), /\.rule-line\.open \.rule-text \.rg \{ display: block; \}/);
  assert.match(css(c), /\.rt \{ white-space: pre; \}/);
  assert.doesNotMatch(css(c), /\.rt \{[^}]*nowrap/);
});

test("both the closed and open rule line allow text selection inside Lovelace", async () => {
  const { c } = await card();
  assert.match(css(c), /\.rule-text \{[^}]*-webkit-user-select: text;\s*user-select: text;/);
  assert.doesNotMatch(css(c), /\.rule-line\.open \.rule-text \{[^}]*user-select: none/);
});

test("copying the Manage Rotation rule line uses the exact stored rule", async () => {
  const stored = " winter, snow+mountains, -#951876d4";
  const { c } = await card("summer", {
    ruleState: { state: stored, attributes: { readable_rule: "winter, snow + mountains, - #951876d4" } },
  });
  act(c, "builder");
  act(c, "manager-summary");
  const rendered = win(c);
  assert.match(rendered, /id="manager-rule"><span class="rg"><span class="rt">winter<\/span>,<\/span> <span class="rg"><span class="rt">snow<\/span> <b class="ro">\+<\/b> <span class="rt">mountains<\/span>,<\/span> <span class="rg"><b class="ro x">-<\/b> <span class="rt x">#951876d4<\/span><\/span>/);
  const data = new Map();
  const event = copyEvent("#manager-rule", { setData: (type, value) => data.set(type, value) }, {
    rendered: "winter,\nsnow + mountains,\n- #951876d4",
  });
  c.shadowRoot.dispatch("copy", event);
  assert.equal(data.get("text/plain"), stored);
  assert.equal(event.defaultPrevented, true);
  assert.equal(win(c), rendered);
});

test("native copy of the full Manage Rotation draft includes unapplied edits", async () => {
  const stored = " winter, -#951876d4";
  const { c } = await card("winter", { ruleState: { state: stored, attributes: {} } });
  act(c, "builder");
  c._openTile("a.jpg");
  act(c, "pic-exclude");
  act(c, "nav-back");
  assert.match(win(c), /Edited — not applied/);
  assert.match(win(c), /id="manager-rule">.*<span class="rt x">#aaaaaaaa<\/span>/);
  const rendered = "winter, - #951876d4, - #aaaaaaaa";
  const clipboard = new Map();
  const event = copyEvent("#manager-rule", { setData: (type, value) => clipboard.set(type, value) }, { rendered });
  c.shadowRoot.dispatch("copy", event);
  const pasted = event.defaultPrevented ? clipboard.get("text/plain") : rendered;
  assert.equal(pasted, rendered);
  assert.equal(event.defaultPrevented, false);
  assert.equal(clipboard.size, 0, "the browser copies the visible draft selection");
});

test("the closed Manage Rotation line copies the exact rule with a trailing newline selected", async () => {
  const stored = " snow+mountains";
  const { c } = await card(stored);
  act(c, "builder");
  assert.match(win(c), /class="rule-line">/);
  const data = new Map();
  const event = copyEvent("#manager-rule", { setData: (type, text) => data.set(type, text) }, {
    rendered: "snow + mountains", selected: "snow + mountains\n",
  });
  c.shadowRoot.dispatch("copy", event);
  assert.equal(data.get("text/plain"), stored);
  assert.equal(event.defaultPrevented, true);
});

test("Manage Rotation still copies the exact rule if getComposedRanges throws", async () => {
  const stored = " winter, snow+mountains";
  const { c } = await card(stored);
  act(c, "builder");
  act(c, "manager-summary");
  const data = new Map();
  const event = copyEvent("#manager-rule", { setData: (type, text) => data.set(type, text) }, {
    rendered: "winter,\nsnow + mountains",
    getComposedRanges() { throw new TypeError("Unsupported shadowRoots option"); },
  });
  c.shadowRoot.dispatch("copy", event);
  assert.equal(data.get("text/plain"), stored);
  assert.equal(event.defaultPrevented, true);
});

test("Manage Rotation leaves partial, empty and cross-boundary selections to native copy", async () => {
  const { c } = await card(" winter, snow+mountains, -#951876d4");
  act(c, "builder");
  act(c, "manager-summary");
  const rendered = "winter,\nsnow + mountains,\n- #951876d4";
  const data = new Map();
  const clipboard = { setData: (type, text) => data.set(type, text) };
  for (const selection of [
    { selected: "mountains" },
    { selected: "mountains,\n- #951876d4\n" },
    { selected: "" },
    { selected: `${rendered} 2 photos`, inside: false, after: " 2 photos" },
    { selected: rendered, inside: false, after: "2" },
  ]) {
    const event = copyEvent("#manager-rule", clipboard, { rendered, ...selection });
    c.shadowRoot.dispatch("copy", event);
    assert.equal(event.defaultPrevented, false, selection.selected);
    assert.equal(data.size, 0, selection.selected);
  }
});

test("the card leaves native copy alone outside the rule line or when the clipboard refuses", async () => {
  const { c } = await card(" winter");
  act(c, "builder");
  const data = new Map();
  for (const event of [
    copyEvent("input", { setData: (type, text) => data.set(type, text) }),
    copyEvent("#manager-rule", undefined, { rendered: "winter" }),
    copyEvent("#manager-rule", { setData() { throw new Error("Clipboard refused"); } }, { rendered: "winter" }),
  ]) {
    c.shadowRoot.dispatch("copy", event);
    assert.equal(event.defaultPrevented, false);
  }
  assert.equal(data.size, 0);
});

test("the manager, a tag view with its editor and an opened photo have the same line", async () => {
  for (const open of [["builder"], ["tag", "gallery-expand"], ["all"]]) {
    const { c } = await card();
    for (const name of open) act(c, name, { tag: "snow" });
    if (open[0] === "all") c._openTile("a.jpg");
    await flush();
    assert.match(win(c), /<div class="rule-line">\s*<span class="rl-label">Current Rotation:<\/span><b class="rule-text" id="manager-rule">/, open[0]);
    assert.doesNotMatch(win(c), /draft-preview|class="manager-summary"/, open[0]);
  }
});

test("the caret shows only when the rule is cut", async () => {
  const { c } = await card();
  act(c, "builder");
  const cut = fakeLine(c, { scrollWidth: 900 });
  c._fitRuleLines();
  assert.deepEqual([cut.caret.hidden, cut.open(), cut.attrs["aria-expanded"]], [false, false, "false"]);
  c._fitRuleLines();                     // again, now with the caret shown
  assert.deepEqual(cut.seen, [[true, false], [true, false]], "always measured closed and without the caret");
  assert.equal(cut.caret.hidden, false);
  const fits = fakeLine(c, { scrollWidth: 300 });
  c._fitRuleLines();
  assert.equal(fits.caret.hidden, true);
});

test("a rule cut by one pixel has its caret, and a rule that just fits has none", async () => {
  const { c } = await card();
  act(c, "builder");
  const cut = fakeLine(c, { scrollWidth: 301 });
  c._fitRuleLines();
  assert.equal(cut.caret.hidden, false, "it ends in an ellipsis, so the caret shows");
  const fits = fakeLine(c, { scrollWidth: 300 });
  c._fitRuleLines();
  assert.equal(fits.caret.hidden, true);
});

test("an open line stays open while the rule is cut, and closes for good when the rule fits", async () => {
  const { c } = await card();
  act(c, "builder");
  act(c, "manager-summary");
  const w = fakeLine(c, { scrollWidth: 900 });
  w.rule.scrollTop = 40;
  c._fitRuleLines();
  assert.deepEqual([w.open(), w.attrs["aria-expanded"], w.attrs["aria-label"], w.rule.scrollTop], [true, "true", "Show less", 40]);
  assert.deepEqual(w.seen, [[true, false]], "measured closed and without the caret");
  assert.equal(w.page.scrollTop, 700, "the measure does not move the page");
  w.rule.width = 200;
  c._fitRuleLines();
  assert.deepEqual([w.open(), w.caret.hidden, w.attrs["aria-expanded"]], [false, true, "false"]);
  assert.equal("summary" in c._nav.cur, false, "a longer rule later starts closed");
});

test("the check keeps the focus on the caret, starts no render, and leaves a line without layout alone", async () => {
  const { c } = await card();
  act(c, "builder");
  let renders = 0;
  for (const name of ["_render", "_renderCard", "_paintWindow"]) { const run = c[name].bind(c); c[name] = (...args) => { renders += 1; return run(...args); }; }
  const w = fakeLine(c, { scrollWidth: 900 });
  c.shadowRoot.activeElement = w.caret;
  c._fitRuleLines();
  assert.deepEqual([w.caret.focused, renders], [1, 0]);
  const hidden = fakeLine(c, { scrollWidth: 0, clientWidth: 0, lineWidth: 0 });
  c._fitRuleLines();
  assert.deepEqual([hidden.caret.hidden, hidden.seen.length], [true, 0], "unchanged");
});

test("a rule squeezed to nothing in a line that has a width is cut", async () => {
  const { c } = await card();
  act(c, "builder");
  const w = fakeLine(c, { scrollWidth: 200, clientWidth: 0 });
  c._fitRuleLines();
  assert.equal(w.caret.hidden, false, "text is hidden, so the caret shows");
});

test("an edited line is marked in all three places, and an unedited line is not", async () => {
  for (const open of [["builder"], ["tag", "gallery-expand"], ["all"]]) {
    const { c } = await card();
    for (const name of open) act(c, name, { tag: "snow" });
    if (open[0] === "all") c._openTile("a.jpg");
    await flush();
    assert.doesNotMatch(win(c), / data-edited/, open[0]);
    act(c, "b-inc", { tag: "summer" });
    assert.match(win(c), /<div class="rule-line" data-edited>\s*<span class="rl-label">Edited — not applied<\/span>/, open[0]);
    act(c, "manager-summary");
    assert.match(win(c), /<div class="rule-line open" data-edited>/, open[0]);
    act(c, "discard-draft");
    assert.doesNotMatch(win(c), / data-edited/, open[0]);
  }
});

test("up to 600 px the label of an edited line takes a row of its own", async () => {
  const { c } = await card();
  const style = css(c);
  const phone = (rule) => new RegExp(`@media \\(max-width: 600px\\) \\{(?:(?!@media)[\\s\\S])*?${rule.replace(/[.{}()[\]]/g, "\\$&")}`);
  for (const rule of [".rule-line[data-edited] { flex-wrap: wrap; row-gap: 0; }",
    ".rule-line[data-edited] .rl-label { flex: 1 0 100%; }",
    ".rule-line[data-edited]:not(.open) .rule-text { flex: 1 1 0; }",
    ".rule-line[data-edited] .rule-caret { margin-bottom: 0; }"]) {
    assert.match(style, phone(rule), rule);
    assert.equal(style.split(rule).length - 1, 1, `only there: ${rule}`);
  }
});

test("the check runs after a full render, after an in-place repaint of the editor, and after a change of width only", async () => {
  const { c } = await card("winter, snow+mountains", observing());
  act(c, "builder");
  const count = counted(c);
  c._render();
  assert.ok(count.fits >= 1, "a full render");
  act(c, "close");
  act(c, "tag", { tag: "snow" });
  act(c, "gallery-expand");
  await flush();
  // The tag view's editor and bar as nodes: an edit repaints these in place.
  const node = (extra = {}) => ({ innerHTML: "", dataset: {}, hidden: false, querySelector: () => null, setAttribute() {}, classList: { toggle() {} }, ...extra });
  const inBar = { ".after-apply": node(), ".bar-draft": node() };
  const mine = { ".rotation-edit": node(), ".rotation-bar": node({ querySelector: (s) => inBar[s] || null }),
    "#manager-rotation": node(), '[data-act="gallery-expand"]': node() };
  c.shadowRoot.querySelector = (s) => mine[s] || null;
  let renders = 0;
  const render = c._renderCard.bind(c);
  c._renderCard = () => { renders += 1; render(); };
  count.fits = 0;
  act(c, "b-inc", { tag: "snow" });
  assert.equal(renders, 0, "the repaint in place");
  assert.ok(count.fits >= 1, "a repaint of the editor");

  act(c, "close");
  act(c, "builder");
  const w = fakeLine(c, { scrollWidth: 900 });
  c._render();
  const [observer] = live();
  assert.deepEqual(observer.observed, [w.line]);
  count.fits = 0;
  observer.fire(width(w.line, 300));
  assert.equal(count.fits, 0, "the first report of a node only stores its width");
  observer.fire(width(w.line, 300));
  assert.equal(count.fits, 0, "the same width, as after a change of height");
  observer.fire(width(w.line, 280));
  assert.equal(count.fits, 1);
  observer.fire(width({}, 100));
  assert.equal(count.fits, 1, "a node not seen before");
});

test("the observer goes when the window closes and when the card is detached", async () => {
  const { c } = await card("winter", observing());
  assert.equal(live().length, 0, "no window");
  act(c, "builder");
  assert.equal(live().length, 1);
  act(c, "close");
  assert.equal(live().length, 0);
  act(c, "builder");
  c.disconnectedCallback();
  assert.equal(live().length, 0);
  c.connectedCallback();
  assert.equal(live().length, 1);
});

test("without ResizeObserver the check still runs after each repaint", async () => {
  const { c } = await card("winter", { load: { globals: { ResizeObserver: undefined } } });
  act(c, "builder");
  const count = counted(c);
  c._render();
  assert.ok(count.fits >= 1);
  c.disconnectedCallback();
  c.connectedCallback();
});

test("the page keeps its scroll through the check, after a repaint and after a change of width", async () => {
  const { c } = await card("winter, snow+mountains", observing());
  act(c, "builder");
  act(c, "manager-summary");
  const w = fakeLine(c, { scrollWidth: 900 });
  c._scroll.builder = 700;              // _afterWindow puts this back before the check
  c._afterWindow();
  assert.equal(w.seen.length, 1);
  assert.equal(w.page.scrollTop, 700);
  const [observer] = live();
  observer.fire(width(w.line, 300));
  observer.fire(width(w.line, 280));
  assert.equal(w.seen.length, 2, "the change of width");
  assert.equal(w.page.scrollTop, 700);
});

test("each of the window's scroll boxes keeps its place through the check", async () => {
  const { c } = await card();
  act(c, "builder");
  act(c, "manager-summary");
  for (const selector of [".bgrid.scroll", ".panel.viewer .scroll", ".panel.light .scroll"]) {
    const w = fakeLine(c, { scrollWidth: 900 });
    c.shadowRoot.querySelector = (s) => (s === selector ? w.page : null);
    c._fitRuleLines();
    assert.equal(w.page.scrollTop, 700, selector);
  }
});

test("a caret that had the focus and went away gives the focus to the selected tab", async () => {
  const { c } = await card();
  act(c, "builder");
  const tab = button({});
  const gone = button({ act: "manager-summary" }, { hidden: true });
  c.shadowRoot.querySelectorAll = (s) => (s.startsWith(".builder button[data-act]") ? [gone] : []);
  c.shadowRoot.querySelector = (s) => (s === TAB ? tab : null);
  c._restoreManagerButton({ act: "manager-summary" });
  assert.deepEqual([gone.focused, tab.focused], [0, 1], "after a repaint");
  const w = fakeLine(c, { scrollWidth: 200 });
  const find = c.shadowRoot.querySelector;
  c.shadowRoot.querySelector = (s) => (s === TAB ? tab : find(s));
  c.shadowRoot.activeElement = w.caret;
  c._fitRuleLines();
  assert.deepEqual([w.caret.focused, tab.focused], [0, 2], "in the check");
});

test("with the tabs hidden by another pane, a gone caret gives the focus to the pressed pane button, else the window", async () => {
  const PANE = '.builder .manager-sections button[aria-pressed="true"]';
  const { c } = await card();
  act(c, "builder");
  const none = { getClientRects: () => [] };
  const box = { getClientRects: () => [{}] };
  const tab = button({}, none);
  const pane = button({ act: "manager-section" }, box);
  // A later repaint asks the window node too.
  const win = button({}, { querySelector: () => null, contains: () => false });
  const gone = button({ act: "manager-summary" }, { hidden: true });
  const page = (parts) => (s) => parts[s] || null;
  const lost = (parts) => {
    const all = { [TAB]: tab, ".panel.window": win, ...parts };
    c.shadowRoot.querySelectorAll = (s) => (s.startsWith(".builder button[data-act]") ? [gone] : []);
    c.shadowRoot.querySelector = page(all);
    c._restoreManagerButton({ act: "manager-summary" });
    const w = fakeLine(c, { scrollWidth: 200 });
    c.shadowRoot.querySelector = page(all);
    c.shadowRoot.activeElement = w.caret;
    c._fitRuleLines();
  };
  lost({ [PANE]: pane });
  assert.deepEqual([tab.focused, pane.focused, win.focused], [0, 2, 0], "after a repaint and in the check");
  lost({ [PANE]: button({}, none) });
  assert.deepEqual([tab.focused, pane.focused, win.focused], [0, 2, 2], "no pane button is shown");
  lost({});
  assert.equal(win.focused, 4, "there is no pane button");
});

test("the focus goes back to a button that is shown", async () => {
  const { c } = await card();
  act(c, "builder");
  const away = button({ act: "apply" }, { getClientRects: () => [] });
  const shown = button({ act: "apply" }, { getClientRects: () => [{}] });
  const buttons = (...found) => { c.shadowRoot.querySelectorAll = (s) => (s.startsWith(".builder button[data-act]") ? found : []); };
  buttons(away, shown);
  c._restoreManagerButton({ act: "apply" });
  assert.deepEqual([away.focused, shown.focused], [0, 1]);
  const plain = button({ act: "apply" });
  buttons(away, plain);
  c._restoreManagerButton({ act: "apply" });
  assert.equal(plain.focused, 1, "a button without measures counts as shown");
  // A button in the closed three-dot menu has no box, and its summary gets the focus.
  const summary = button({});
  const inMenu = button({ act: "clear", compact: "" }, { getClientRects: () => [],
    closest: (s) => (s === ".manager-overflow" ? { querySelector: () => summary } : null) });
  buttons(inMenu);
  c._restoreManagerButton({ act: "clear", compact: "" });
  assert.deepEqual([inMenu.focused, summary.focused], [0, 1]);
});

// The attributes that the check writes on the rule text of a fake line.
function ruleAttributes(w) {
  const attrs = {};
  Object.assign(w.rule, { setAttribute: (name, value) => { attrs[name] = value; }, removeAttribute: (name) => { delete attrs[name]; },
    focused: 0, focus(options) { assert.deepEqual(options, { preventScroll: true }); w.rule.focused += 1; } });
  return attrs;
}
const ruleNode = () => button({}, { tagName: "B", id: "manager-rule", tabIndex: 0, getClientRects: () => [{}] });

test("the check makes the rule a tab stop only while its line is open", async () => {
  const { c } = await card();
  act(c, "builder");
  act(c, "manager-summary");
  const w = fakeLine(c, { scrollWidth: 900 });
  const attrs = ruleAttributes(w);
  c.shadowRoot.activeElement = w.caret;
  c._fitRuleLines();
  assert.deepEqual(attrs, { tabindex: "0", role: "region", "aria-label": "Whole rule" });
  assert.deepEqual([w.caret.focused, w.rule.focused], [1, 0], "the focus stays on the caret");
  c._nav.cur.summary = false;
  c._fitRuleLines();
  assert.deepEqual(attrs, {});
});

test("a focused rule keeps the focus while its line is open, and hands it on when the line closes", async () => {
  const { c } = await card();
  act(c, "builder");
  act(c, "manager-summary");
  const w = fakeLine(c, { scrollWidth: 900 });
  ruleAttributes(w);
  const tab = button({});
  c.shadowRoot.querySelector = (s) => (s === TAB ? tab : null);
  c.shadowRoot.activeElement = w.rule;
  c._fitRuleLines();
  assert.deepEqual([tab.focused, w.rule.focused], [0, 0], "nothing moves");
  w.rule.width = 200;
  c._fitRuleLines();
  assert.equal(tab.focused, 1, "the rule fits: the line is closed");
});

test("Left and Right on the focused rule of an opened photo do not step", async () => {
  const { c } = await card();
  act(c, "all");
  c._openTile("b.jpg");
  await flush();
  const node = (name) => ({ tagName: "B", classList: { contains: (cls) => cls === name } });
  const press = (key, path) => {
    const event = { key, defaultPrevented: false, composedPath: () => path, preventDefault() { this.defaultPrevented = true; } };
    c._onWindowKey(event);
    return [c._lightbox.id, event.defaultPrevented];
  };
  for (const key of ["ArrowLeft", "ArrowRight"]) assert.deepEqual(press(key, [node("rule-text")]), ["b.jpg", false], key);
  assert.notEqual(press("ArrowRight", [node("member")])[0], "b.jpg", "from elsewhere it steps");
});

test("a repaint keeps the focus on the opened rule; a line that closed hands it to the tab", async () => {
  const { c } = await card();
  act(c, "builder");
  act(c, "manager-summary");
  const w = fakeLine(c, { scrollWidth: 900 });
  const attrs = ruleAttributes(w);
  // The rule of the new markup: a tab stop only once the check has made it one.
  Object.assign(w.rule, { tagName: "B", id: "manager-rule", tabIndex: 0, getClientRects: () => [{}] });
  const tab = button({});
  const box = button({}, { querySelector: () => null, contains: () => true,
    querySelectorAll: () => (attrs.tabindex ? [w.rule] : []) });
  c.shadowRoot.querySelector = (s) => ({ ".panel.window": box, [TAB]: tab })[s] || null;
  c.shadowRoot.activeElement = ruleNode();
  c._render();
  assert.deepEqual([w.rule.focused, tab.focused, box.focused], [1, 0, 0]);
  c._nav.cur.summary = false;
  delete attrs.tabindex; // the new markup of a closed line has none
  c.shadowRoot.activeElement = ruleNode();
  c._render();
  assert.deepEqual([w.rule.focused, tab.focused, box.focused], [1, 1, 0]);
});

test("an edit or a refresh in place keeps the focus on the opened rule of a tag view", async () => {
  const { c } = await card();
  act(c, "tag", { tag: "snow" });
  act(c, "gallery-expand");
  act(c, "manager-summary");
  await flush();
  const old = ruleNode();
  const next = ruleNode();
  const tab = button({});
  let rule = old;
  const node = (extra = {}) => ({ innerHTML: "", dataset: {}, hidden: false, querySelector: () => null, setAttribute() {}, classList: { toggle() {} }, ...extra });
  const inBar = { ".after-apply": node(), ".bar-draft": { set innerHTML(value) { rule = next; } } };
  const mine = { ".rotation-edit": node(), ".rotation-bar": node({ querySelector: (s) => (s === ".rule-text" ? rule : inBar[s] || null) }),
    "#manager-rotation": node(), '[data-act="gallery-expand"]': node(), [TAB]: tab };
  c.shadowRoot.querySelector = (s) => mine[s] || null;
  c.shadowRoot.activeElement = old;
  assert.equal(c._patchRotationEditor(), true);
  assert.deepEqual([next.focused, tab.focused], [1, 0]);
  c._nav.cur.summary = false;
  rule = old;
  c.shadowRoot.activeElement = old;
  c._patchRotationEditor();
  assert.deepEqual([next.focused, tab.focused], [1, 1], "the line closed");
});

// A click on the caret: Enter and Space give one without a count (detail 0).
function pressCaret(c, detail) {
  c._onClick({ detail, target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: "manager-summary" } } : null), classList: { contains: () => false }, dataset: {} } });
}

test("a key that opens the line moves the focus on to the rule; a mouse or touch click does not", async () => {
  for (const open of [["builder"], ["tag", "gallery-expand"], ["all"]]) {
    const { c } = await card();
    for (const name of open) act(c, name, { tag: "snow" });
    if (open[0] === "all") c._openTile("a.jpg");
    await flush();
    const rule = button({});
    // The check makes the rule of an open line a tab stop, if it has a layout.
    let layout = true;
    const find = c.shadowRoot.querySelector.bind(c.shadowRoot);
    c.shadowRoot.querySelector = (s) => (s === ".builder .rule-text[tabindex]" ? (layout && c._nav.cur.summary ? rule : null) : find(s));
    const after = (detail) => { pressCaret(c, detail); return [!!c._nav.cur.summary, rule.focused]; };
    assert.deepEqual(after(1), [true, 0], `${open[0]}: a mouse or touch click`);
    assert.deepEqual(after(1), [false, 0], `${open[0]}: closed again`);
    assert.deepEqual(after(0), [true, 1], `${open[0]}: a key`);
    assert.deepEqual(after(0), [false, 1], `${open[0]}: a key closes it`);
    layout = false;
    assert.deepEqual(after(0), [true, 1], `${open[0]}: no tab stop, so the focus stays`);
  }
});

test("the opened rule shows its focus", async () => {
  const { c } = await card();
  assert.match(css(c), /\.rule-text:focus-visible \{ outline: 2px solid var\(--primary-color\); outline-offset: 2px; \}/);
});

test("the caret's touch area and the opened rule have their styles", async () => {
  const { c } = await card();
  const style = css(c);
  assert.match(style, /\.rule-line\.open \.rule-text \{[^}]*max-height: 86px;[^}]*overflow: auto;/);
  assert.match(style, /@media \(max-width: 900px\) \{(?:(?!@media)[\s\S])*?\.rule-line\.open \.rule-text \{[^}]*max-height: 64px;/);
  assert.ok(style.includes(".rule-caret[hidden] { display: none; }"));
  const coarse = style.split("@media (pointer: coarse)")[1].split(".missing {")[0];
  assert.ok(coarse.includes(".rule-caret::after"));
  assert.ok(coarse.includes(".rule-caret::after { inset: -2px; }"));
  assert.doesNotMatch(style, /\.manager-summary|\.draft-preview/);
});
