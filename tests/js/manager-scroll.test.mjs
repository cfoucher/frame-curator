// The user keeps their place in Manage Rotation while tags and photos change,
// and "Back to tags".
import assert from "node:assert/strict";
import test from "node:test";
import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", tags: ["sea"] },
  { id: "b.jpg", title: "b", tags: ["sea", "land"] },
  { id: "c.jpg", title: "c", tags: ["land"] },
];
const TAGS = [{ tag: "land", count: 2 }, { tag: "sea", count: 2 }];

class FakeRO {
  static all = [];
  constructor(callback) {
    this.callback = callback;
    this.observed = [];
    FakeRO.all.push(this);
  }
  observe(el) { this.observed.push(el); }
  disconnect() { this.observed = []; }
  fire(target, width) { this.callback([{ target, contentRect: { width } }], this); }
}

// The manager of `rule`, with the tags of section `sign` open (null: closed).
async function open(rule = "sea", sign = "inc", load = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    indexes: { entryA: makeIndex("entryA", { items: ITEMS, tags: TAGS, frame: { rule, favorites: [], playlist: ["a.jpg"] } }) } });
  const loaded = await mountCard(hass, {}, load);
  const c = loaded.card;
  act(c, "builder");
  await flush();
  if (sign) act(c, "manager-pick", { sign });
  return { c, env: loaded.env };
}

function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}

const win = (c) => c.shadowRoot.innerHTML.slice(c.shadowRoot.innerHTML.indexOf('<div class="overlay"'));
const css = (c) => c.shadowRoot.innerHTML.match(/<style>([\s\S]*?)<\/style>/)[1];
const scroll = (c, target) => c.shadowRoot.dispatch("scroll", { target });

// The window as nodes with measures. `m` can change, so that a test moves the
// layout "by" a repaint. The body starts at 100 px of the screen.
function measured(c, m) {
  const focused = [];
  const focus = (name) => (options) => {
    assert.deepEqual(options, { preventScroll: true });
    focused.push(name);
  };
  const body = {
    scrollTop: 0,
    get scrollHeight() { return m.height ?? 10000; },
    clientHeight: 600,
    get clientWidth() { return m.width ?? 1200; },
    style: { set: {}, setProperty(name, value) { this.set[name] = value; } },
    classList: { contains: (name) => name === "manager-body" },
    getBoundingClientRect: () => ({ top: 100 }),
    scrolls: [],
    scrollTo(options) { this.scrolls.push(options); },
  };
  const at = (key, fallback) => ({ getBoundingClientRect: () => ({ top: 100 + (m[key] ?? fallback) - body.scrollTop }) });
  const list = at("tagsAt", 400);
  const photos = at("photosAt", 5000);
  const picker = { ...at("pickerAt", 350), hidden: false, focus: focus("picker") };
  const box = { style: { minHeight: "" }, get offsetHeight() { return Math.max(m.box ?? 120, parseFloat(this.style.minHeight) || 0); } };
  const stick = { offsetHeight: 150 };
  const jump = { hidden: true, focus: focus("jump") };
  const map = {
    ".bgrid.scroll": body, ".manager-body": body, ".manager-photos": photos,
    ".tag-picker": picker, "#manager-picker": picker, ".group-conditions": box, ".photo-jump": jump,
  };
  c.shadowRoot.querySelector = (s) => map[s] || null;
  // Supply a panel only for layout reads. This fixture still exercises the
  // full repaint path, not the separate live DOM patcher.
  const panel = { querySelector: (s) => ({ ".tag-picker": picker, ".taglist": list, ".picker-stick": stick })[s] || null,
    querySelectorAll: () => [] };
  for (const method of ["_managerPlace", "_fitManager", "_pickerSearch"]) {
    const original = c[method].bind(c);
    c[method] = (...args) => {
      const find = c._windowNode;
      c._windowNode = () => panel;
      try { return original(...args); }
      finally { c._windowNode = find; }
    };
  }
  return { body, list, photos, picker, box, stick, jump, map, focused };
}

test("rule 1: when the chosen tags wrap to one line more, the page scrolls with them, and the box does not shrink", async () => {
  const { c } = await open("sea", "inc");
  const m = { tagsAt: 400, photosAt: 5000, box: 120 };
  const w = measured(c, m);
  w.body.scrollTop = 900;
  c._fitManager(null);
  const before = c._managerPlace();
  assert.deepEqual(before, { inPhotos: null, tagsTop: -500 });
  Object.assign(m, { tagsAt: 436, photosAt: 5036, box: 156 });
  c._fitManager(before);
  assert.equal(w.body.scrollTop, 936, "the clicked tag stays under the pointer");
  Object.assign(m, { box: 120 });                // the line goes away again
  c._fitManager(c._managerPlace());
  assert.equal(w.box.style.minHeight, "156px");
});

// The same through real edits: _render takes the place, the repaint changes
// the layout, _afterWindow fits. The fake nodes stay while the card repaints.
test("rule 1 through real edits: a repaint fits the lines and strips, and never resets the box", async () => {
  const { c } = await open("sea", "inc");
  const m = { tagsAt: 400, photosAt: 5000, box: 120 };
  const w = measured(c, m);
  w.body.scrollTop = 900;
  c._captureScrolls();                           // _afterWindow puts this back
  c._afterWindow();
  let resets = 0;
  const reset = c._managerWidthChanged.bind(c);
  c._managerWidthChanged = () => { resets += 1; reset(); };
  let next = { tagsAt: 436, photosAt: 5036, box: 156 };
  const paint = c._renderCard.bind(c);
  c._renderCard = () => { paint(); Object.assign(m, next); };
  act(c, "tag-pick", { tag: "land" });           // the chosen tags wrap to one line more
  assert.equal(w.body.scrollTop, 936);
  assert.equal(w.box.style.minHeight, "120px", "the height before this repaint");
  next = { box: 120 };                           // without min-height the box would be lower again
  act(c, "tag-pick", { tag: "land" });
  assert.equal(w.box.style.minHeight, "156px", "the box keeps its largest height");
  assert.equal(w.body.scrollTop, 936);
  assert.equal(resets, 0, "an edit is not a change of width");
});

test("a repaint of the same window keeps the place too", async () => {
  const { c } = await open("sea", "inc");
  const m = {};
  const w = measured(c, m);
  const node = { className: "", innerHTML: "", setAttribute() {}, querySelector: () => null, contains: () => false, focus() {} };
  w.map[".panel.window"] = node;
  w.body.scrollTop = 900;
  c._fitManager(null);
  const fit = c._afterWindow.bind(c);
  c._afterWindow = () => { Object.assign(m, { tagsAt: 436 }); fit(); };
  c._paintWindow(true);
  assert.equal(w.body.scrollTop, 936);
});

test("tags that were not shown before a repaint have no place to keep", async () => {
  const { c } = await open("sea", "inc");
  const w = measured(c, {});
  w.picker.hidden = true;
  assert.deepEqual(c._managerPlace(), { inPhotos: null, tagsTop: null });
});

test("rule 2: the photo section is one window body high while the tags are open", async () => {
  const { c } = await open("sea", "inc");
  assert.match(css(c), /\.picking \.manager-body \{ container-type: size; \}/);
  // border-box: the padding of the section counts in the 100cqh.
  assert.match(css(c), /\.picking \.manager-photos \{[^}]*box-sizing: border-box;[^}]*min-height: 100cqh;[^}]*\}/);
  assert.match(css(c), /\.bgrid\.scroll \{ padding-block: 0;[^}]*overflow-anchor: none; \}/);
  const w = measured(c, { height: 900, photosAt: 700 });
  w.body.scrollTop = 200;
  c._fitManager(null);
  assert.equal(w.body.scrollTop, 200, "nothing to keep, so nothing moves");
});

test("rule 3: a user in the photos stays there when the tags above change their height", async () => {
  const { c } = await open("sea", "inc");
  const m = { tagsAt: 400, photosAt: 5000, box: 120 };
  const w = measured(c, m);
  w.body.scrollTop = 5600;
  c._jumpState();
  assert.equal(c._inPhotos, 600);
  assert.equal(w.jump.hidden, false);
  const before = c._managerPlace();
  Object.assign(m, { photosAt: 3200 });          // Discard, a refresh or another width
  c._fitManager(before);
  assert.equal(w.body.scrollTop, 3800);
  assert.equal(c._scroll.builder, 3800);
});

test("the photos start where the body can scroll to, at most", async () => {
  const { c } = await open("sea", "inc");
  const w = measured(c, { height: 5200, photosAt: 5000 });
  w.body.scrollTop = 100;
  assert.deepEqual(c._managerJump(), { body: w.body, max: 4600, to: 4600, there: false });
  w.body.scrollTop = 4592;
  assert.equal(c._managerJump().there, true, "8 px before is there");
  w.body.scrollTop = 4591;
  assert.equal(c._managerJump().there, false);
});

test("rule 4: the tags and the photos keep clear of the sticky lines", async () => {
  const { c } = await open("sea", "inc");
  const w = measured(c, { pickerAt: 350 });
  c._fitManager(null);
  assert.equal(w.body.style.set["--stick-h"], "150px");
  assert.match(css(c), /\.tag-pick \{ scroll-margin-top: calc\(var\(--stick-h, 170px\) \+ 4px\); \}/);
  assert.match(css(c), /\.manager-grid \.tile-open \{ scroll-margin-top: 56px; \}/);
  w.body.scrollTop = 1500;
  c.shadowRoot.dispatch("input", { target: { value: "se", classList: { contains: (name) => name === "manager-search" } } });
  assert.equal(w.body.scrollTop, 350, "the start of the tags, not below it");
});

test("the height of the sticky controls is written only when it differs", async () => {
  const { c } = await open("sea", "inc");
  const w = measured(c, {});
  let writes = 0;
  w.body.style = { set: {}, setProperty(name, value) { writes += 1; this.set[name] = value; }, getPropertyValue(name) { return this.set[name] ?? ""; } };
  c._fitManager(null);
  c._fitManager(null);
  assert.equal(writes, 1, "a new value of a custom property restyles every tag");
  w.stick.offsetHeight = 180;
  c._fitManager(null);
  assert.equal(w.body.style.set["--stick-h"], "180px");
});

test("Back to tags shows only in the photos with the tags open, scrolls to the start of the tags and moves the focus", async () => {
  const { c, env } = await open("sea", "inc");
  const w = measured(c, { pickerAt: 350 });
  w.body.scrollTop = 1000;
  scroll(c, w.body);
  c._fitWidth = 1200;
  scroll(c, w.body);
  assert.equal(w.jump.hidden, true);
  w.body.scrollTop = 5600;
  scroll(c, w.body);
  assert.equal(w.jump.hidden, false);
  act(c, "manager-jump");
  assert.deepEqual(w.body.scrolls, [{ top: 350, behavior: "smooth" }]);
  assert.deepEqual(w.focused, ["picker"]);
  const asked = [];
  env.window.matchMedia = (query) => { asked.push(query); return { matches: true }; };
  act(c, "manager-jump");
  assert.deepEqual(asked, ["(prefers-reduced-motion: reduce)"]);
  assert.deepEqual(w.body.scrolls.at(-1), { top: 350, behavior: "instant" });
  w.focused.length = 0;
  c.shadowRoot.activeElement = w.jump;
  w.body.scrollTop = 100;
  scroll(c, w.body);
  assert.equal(w.jump.hidden, true);
  assert.deepEqual(w.focused, ["picker"], "the focus does not stay on a hidden button");
});

test("with the tags closed there is no jump button and no kept place", async () => {
  const { c } = await open("sea", null);
  assert.doesNotMatch(win(c), /manager-jump/);
  const w = measured(c, {});
  w.box.style.minHeight = "200px";
  w.body.scrollTop = 5600;
  c._fitManager(null);
  scroll(c, w.body);
  assert.equal(c._inPhotos, null);
  assert.equal(w.box.style.minHeight, "");
  assert.equal(c._boxHeight, 0);
  assert.equal(w.body.scrollTop, 5600);
});

test("closing the tags forgets the box and the place in the photos", async () => {
  const { c } = await open("sea", "inc");
  const w = measured(c, { box: 140 });
  w.body.scrollTop = 5600;
  c._fitManager(null);
  assert.equal(c._inPhotos, 600);
  assert.equal(c._boxHeight, 140);
  act(c, "picker-done");
  assert.equal(c._inPhotos, null);
  assert.equal(c._boxHeight, 0);
  assert.equal(w.box.style.minHeight, "");
  assert.equal(w.body.scrollTop, 0);
});

test("only a change of the body's width measures the box again, and the place in the photos is kept", async () => {
  FakeRO.all = [];
  const { c } = await open("sea", "inc", { globals: { ResizeObserver: FakeRO } });
  const m = { box: 156 };
  const w = measured(c, m);
  c._afterWindow();
  const ro = FakeRO.all.at(-1);
  assert.ok(ro.observed.includes(w.body), "the observer watches the body");
  assert.equal(c._boxHeight, 156);
  const calls = { width: 0, fit: 0 };
  const changed = c._managerWidthChanged.bind(c);
  c._managerWidthChanged = () => { calls.width += 1; changed(); };
  const fit = c._fitWindow.bind(c);
  c._fitWindow = () => { calls.fit += 1; fit(); };

  w.body.scrollTop = 5600;
  c._jumpState();
  ro.fire(w.body, 1200);
  assert.equal(calls.width, 0, "the first report of a node only stores its width");
  ro.fire(w.body, 1200);
  assert.equal(calls.width, 0);
  Object.assign(m, { box: 120, width: 900, photosAt: 3000 });
  ro.fire(w.body, 900);
  assert.equal(calls.width, 1);
  assert.equal(calls.fit, 1);
  assert.equal(c._boxHeight, 120, "measured again, without the old min-height");
  assert.equal(w.box.style.minHeight, "0px");
  assert.equal(w.body.scrollTop, 3600, "600 px into the photos, as before");
  c._afterWindow();
  assert.equal(w.box.style.minHeight, "120px");

  const line = { classList: { contains: () => false } };
  ro.fire(line, 300);
  ro.fire(line, 200);
  assert.equal(calls.width, 1, "a rule line is not the body");
  assert.ok(calls.fit >= 2);

  w.body.scrollTop = 42;
  w.box.style.minHeight = "333px";
  c._fitWindow();
  assert.equal(w.body.scrollTop, 42);
  assert.equal(w.box.style.minHeight, "333px");
});

test("a scroll event at a width that is not fitted yet does not move the kept place", async () => {
  const { c } = await open("sea", "inc");
  const m = {};
  const w = measured(c, m);
  w.body.scrollTop = 5600;
  c._fitManager(null);
  assert.equal(c._inPhotos, 600);
  m.width = 900;                                 // the window is being dragged narrower
  w.body.scrollTop = 3000;
  scroll(c, w.body);
  assert.equal(c._inPhotos, 600);
  c._managerWidthChanged();
  assert.equal(w.body.scrollTop, 5600);
  w.body.scrollTop = 5700;
  scroll(c, w.body);
  assert.equal(c._inPhotos, 700);
});

test("a late scroll event of a view no longer shown keeps nothing", async () => {
  const { c } = await open("sea", "inc");
  const w = measured(c, {});
  w.body.scrollTop = 5600;
  c._fitManager(null);
  c._shownEntry = { kind: "grid" };
  w.body.scrollTop = 5700;
  scroll(c, w.body);
  assert.equal(c._inPhotos, 600);
});

// As with a hidden strip: HA or CSS can hide the card, and every measure is 0.
test("a hidden window body is not measured, so the place stays", async () => {
  const { c } = await open("sea", "inc");
  const m = {};
  const w = measured(c, m);
  w.body.scrollTop = 5600;
  c._fitManager(null);
  Object.assign(m, { width: 0, box: 0 });
  w.body.scrollTop = 0;
  c._managerWidthChanged();
  c._fitManager(c._managerPlace());
  c._jumpState();
  assert.equal(c._inPhotos, 600);
  assert.equal(c._boxHeight, 120);
  assert.equal(w.jump.hidden, false);
});

test("a scope change in the photos keeps the header line at the top", async () => {
  const { c } = await open("sea", "inc");
  const m = {};
  const w = measured(c, m);
  const paint = c._renderCard.bind(c);
  c._renderCard = () => { paint(); Object.assign(m, { photosAt: 4800 }); };
  w.body.scrollTop = 5600;
  c._fitManager(null);
  act(c, "manager-scope", { scope: "all" });
  assert.equal(w.body.scrollTop, 4800, "the list starts at its first photo");
  assert.equal(c._scroll.builder, 4800);
  assert.equal(c._inPhotos, 0);
  assert.equal(w.jump.hidden, false);
  w.body.scrollTop = 900;                        // in the tags
  c._jumpState();
  act(c, "manager-scope", { scope: "group" });
  assert.equal(w.body.scrollTop, 900);
});

test("the conditions box counts its border", async () => {
  const { c } = await open("sea", null);
  assert.match(css(c), /\.group-conditions \{ box-sizing: border-box;[^}]*border: 1px solid/);
});

// Before Chromium 129, container-type makes an element the reference box of its
// position: fixed descendants (measured in Chromium 107).
test("nothing inside the manager body is position: fixed", async () => {
  const why = "`.picking .manager-body` has container-type: size, and before Chromium 129 that makes it the box of a fixed descendant";
  const { c } = await open("sea", null);
  const style = css(c).replace(/\/\*[\s\S]*?\*\//g, "");
  const fixed = [...style.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, , rules]) => /position\s*:\s*fixed/.test(rules))
    .flatMap(([, selectors]) => selectors.split(",").map((s) => s.trim()));
  assert.deepEqual(fixed, [".overlay"], `only the overlay may be position: fixed: ${why}`);

  const body = () => {
    const html = win(c);
    const part = html.slice(html.indexOf("manager-body"), html.indexOf("rotation-draft"));
    assert.ok(part.length > 500, "the manager body");
    return part;
  };
  const check = (state) => assert.doesNotMatch(body(), /class="overlay"|position\s*:\s*fixed/, `${state}: ${why}`);
  check("tags closed");
  assert.match(body(), /class="tile mtile/, "with photos");
  act(c, "manager-pick", { sign: "inc" });
  check("tags open");
  c._pickerSearch("se");
  c._render();
  check("search");
  act(c, "picker-done");
  act(c, "g-add");
  act(c, "g-del");
  assert.match(body(), /Remove group 2\?/);
  check("removal question");
});

test("without layout nothing moves and nothing throws", async () => {
  for (const sign of [null, "inc"]) {
    const { c } = await open("sea", sign);
    assert.equal(c._managerJump(), null);
    assert.equal(c._managerPlace(), null);
    c._jumpState();
    c._fitManager(null);
    c._fitManager({ inPhotos: 10, tagsTop: 10 });
    c._managerWidthChanged();
    c._onInnerScroll({ target: null });
    c._onInnerScroll({ target: { classList: { contains: (name) => name === "manager-body" } } });
    assert.equal(c._inPhotos, null);
  }
});

// With content-visibility a skipped tag is as high as it was at another width:
// after a resize, tags above the photos would shrink after the fit.
test("a tag has one height at each width, and it grows with the font", async () => {
  const { c } = await open("sea", "inc");
  const rules = [...css(c).matchAll(/\.taglist \.tag-pick \{([^}]*)\}/g)].map((m) => m[1]);
  assert.equal(rules.length, 2, "the base rule and the phone one");
  assert.match(rules[0], / height: max\(38px, 2\.7em\);/);
  assert.match(rules[1], / height: max\(46px, 3\.25em\);/);
});

test("a width changed while a photo was open: the box is measured anew on Back", async () => {
  const { c } = await open("sea", "inc");
  const m = { width: 900, box: 156 };
  const w = measured(c, m);
  c._fitManager(null);
  assert.equal(c._boxHeight, 156);
  c._openTile("a.jpg");
  Object.assign(m, { width: 1200, box: 120 });
  act(c, "nav-back");
  assert.equal(w.box.style.minHeight, "0px");
  assert.equal(c._boxHeight, 120);
});

// ---- Back and Forward after a rotation or a resize below an opened photo ----

// The manager, `top` px into the scroll, with the photos 5000 px down.
async function leftAt(top, rule = "sea", sign = "inc") {
  const { c } = await open(rule, sign);
  const m = { width: 390, photosAt: 5000 };
  const w = measured(c, m);
  c.shadowRoot.querySelector = (s) => (c._builder ? w.map[s] || null : null);
  w.body.scrollTop = top;
  c._fitManager(null);
  return { c, m, w };
}

// The other view; then the manager's new DOM, at the top, `width` px wide.
function returnAt({ c, m, w }, width, go = () => c._back()) {
  Object.assign(m, { width, photosAt: width === 390 ? 5000 : 3200 });
  w.body.scrollTop = 0;
  go();
  assert.equal(c._nav.cur.kind, "builder");
  return w.body.scrollTop;
}

test("Back from a photo at another width keeps the distance into the photos", async () => {
  for (const [top, into] of [[5000, 0], [5600, 600]]) {
    const made = await leftAt(top);
    made.c._openTile("a.jpg");
    assert.equal(returnAt(made, 844), 3200 + into);
    assert.equal(made.c._inPhotos, into);
    made.w.body.scrollTop = 100;
    scroll(made.c, made.w.body);
    made.c._render();
    assert.equal(made.w.body.scrollTop, 100, "the kept place is used once");
  }
});

test("Back from a photo at the same width keeps the scroll, as does a user in the tags", async () => {
  const same = await leftAt(5600);
  same.c._openTile("a.jpg");
  same.m.photosAt = 4000;
  same.w.body.scrollTop = 0;
  same.c._back();
  assert.equal(same.w.body.scrollTop, 5600);

  const tags = await leftAt(900);
  tags.c._openTile("a.jpg");
  assert.equal(returnAt(tags, 844), 900);
});

test("with the tags closed, Back at another width keeps the distance into the photos too", async () => {
  for (const [top, expected] of [[5000, 3200], [5600, 3800], [900, 900]]) {
    const made = await leftAt(top, "sea", null);
    made.c._openTile("a.jpg");
    assert.equal(returnAt(made, 844), expected);
  }
});

test("Forward to the manager at another width keeps the place too", async () => {
  const { c } = await open("sea", null);
  c._go({ kind: "grid", view: c.constructor.ALL_VIEW });
  c._go({ kind: "builder" });
  act(c, "manager-pick", { sign: "inc" });
  const m = { width: 390, photosAt: 5000 };
  const w = measured(c, m);
  c.shadowRoot.querySelector = (s) => (c._builder ? w.map[s] || null : null);
  w.body.scrollTop = 5600;
  c._fitManager(null);
  c._back();
  assert.equal(returnAt({ c, m, w }, 844, () => c._forward()), 3800);
});

test("a manager whose view was reset behind the photo starts at the top at any width", async () => {
  const made = await leftAt(5600, "sea, land");
  made.c._openTile("a.jpg");
  made.c._removeFromManagers(0);
  assert.equal(returnAt(made, 844), 0);
});
