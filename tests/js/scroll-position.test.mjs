// 2.1.0 bug: opening a view jumped the dashboard to the top (live 2.0.4).
// HA sets html { height: 100vh } and body { height: 100% }; the 2.0.3 lock
// also put overflow: hidden on <body>, which then clips the page to one
// screen, so the browser clamps window.scrollY to 0. The model below does
// that, and can also reset the scroll when <html> is locked (some browsers).

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { CARD_PATH, FRAME_A, flush, frameRegistry, loadCard, makeHass, makeIndex } from "./helpers.mjs";

function browser({ resetOnHtmlLock = false } = {}) {
  const win = {
    scrollY: 0,
    scrollCalls: [],
    scrollTo(x, y) {
      this.scrollCalls.push(y);
      this.scrollY = this.maxScroll() >= y ? y : this.maxScroll();
    },
    maxScroll() {
      // body clipped at 100vh: nothing left to scroll.
      return body.style.overflow === "hidden" ? 0 : 5000;
    },
    addEventListener() {},
    removeEventListener() {},
  };
  const style = (onSet) => new Proxy({ overflow: "", scrollbarGutter: "" }, {
    set(target, key, value) {
      target[key] = value;
      onSet(key, value);
      return true;
    },
  });
  const body = { style: style(() => { if (win.scrollY > win.maxScroll()) win.scrollY = win.maxScroll(); }) };
  const html = {
    style: style((key, value) => { if (key === "overflow" && value === "hidden" && resetOnHtmlLock) win.scrollY = 0; }),
  };
  const document = {
    visibilityState: "visible",
    documentElement: html,
    body,
    addEventListener() {},
    removeEventListener() {},
    createElement() {
      return { innerHTML: "", content: { firstElementChild: null } };
    },
  };
  return { win, document, html, body };
}

async function cards(model, count = 1) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const loaded = loadCard({ globals: { window: model.win, document: model.document } });
  const made = [];
  for (let i = 0; i < count; i += 1) {
    const card = new loaded.Card();
    card.setConfig({ type: "custom:frame-curator-card" });
    card.hass = hass;
    card.connectedCallback();
    made.push(card);
  }
  await flush();
  return made;
}

function act(c, name, dataset = {}) {
  c._onClick({
    target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} },
  });
}

for (const [label, open, close] of [
  ["a tag view", (c) => act(c, "tag", { tag: "winter" }), (c) => act(c, "close")],
  ["All", (c) => act(c, "all"), (c) => act(c, "close")],
  ["the photo popup", (c) => c._openLightbox(c._index.items[0], []), (c) => act(c, "close")],
  ["the builder", (c) => act(c, "builder"), (c) => act(c, "close")],
]) {
  test(`opening ${label} at scrollY 1200 keeps the dashboard at 1200, open and after close`, async () => {
    const model = browser();
    const [c] = await cards(model);
    model.win.scrollY = 1200;
    open(c);
    assert.equal(model.html.style.overflow, "hidden", "the page is locked");
    assert.equal(model.body.style.overflow, "", "body is not touched");
    assert.equal(model.win.scrollY, 1200, "while open");
    close(c);
    assert.equal(model.html.style.overflow, "");
    assert.equal(model.win.scrollY, 1200, "after close");
  });
}

test("a browser that resets the scroll on the html lock is put back", async () => {
  const model = browser({ resetOnHtmlLock: true });
  const [c] = await cards(model);
  model.win.scrollY = 1200;
  act(c, "all");
  assert.equal(model.win.scrollY, 1200, "re-asserted after locking");
  act(c, "close");
  assert.equal(model.win.scrollY, 1200);
});

test("opening and closing a view keeps the rendered ha-card slot in the page", async () => {
  const model = browser();
  const [c] = await cards(model);
  const root = c.shadowRoot;
  const page = {
    children: [],
    previousElementSibling: { textContent: "card CSS" },
    nextElementSibling: null,
    toggleAttribute(name, value) { assert.equal(name, "inert"); page.inert = value; },
    replaceChildren(...nodes) { page.children = nodes; },
  };
  root.querySelector = (s) => s === "ha-card" ? page : null;
  root.append = (overlay) => { page.nextElementSibling = overlay; };
  Object.defineProperty(root, "innerHTML", { set() {
    // A new Lit ha-card has no slot until its first update. The dashboard
    // collapses and the browser clamps its scroll position in the meantime.
    model.win.scrollY = 0;
  } });
  const overlay = { remove() { page.nextElementSibling = null; } };
  model.document.createElement = () => ({
    content: { querySelector: (s) => s === "ha-card" ? {
      childNodes: ["rendered art library"],
      previousElementSibling: { textContent: "card CSS" },
      nextElementSibling: c._windowOpen() ? overlay : null,
      hasAttribute: () => c._windowOpen(),
    } : null },
  });
  model.win.scrollY = 1200;
  act(c, "tag", { tag: "winter" });
  assert.equal(model.win.scrollY, 1200);
  assert.equal(page.inert, true);
  assert.equal(page.nextElementSibling, overlay);
  act(c, "close");
  assert.equal(model.win.scrollY, 1200);
  assert.equal(page.inert, false);
  assert.equal(page.nextElementSibling, null);
  assert.deepEqual(page.children, ["rendered art library"]);
});

test("the lock reserves the scrollbar gutter, so nothing shifts, and puts it back", async () => {
  const model = browser();
  model.html.style.scrollbarGutter = "auto";
  const [c] = await cards(model);
  act(c, "all");
  assert.equal(model.html.style.scrollbarGutter, "stable");
  act(c, "close");
  assert.equal(model.html.style.scrollbarGutter, "auto");
});

test("two cards share one lock: saved once, restored once", async () => {
  const model = browser({ resetOnHtmlLock: true });
  const [a, b] = await cards(model, 2);
  model.win.scrollY = 1200;
  act(a, "all");
  model.win.scrollCalls = [];
  act(b, "builder");
  assert.deepEqual(model.win.scrollCalls, [], "the second lock does not move the page");
  act(a, "close");
  assert.equal(model.html.style.overflow, "hidden", "still open in the other card");
  assert.equal(model.win.scrollY, 1200);
  act(b, "close");
  assert.equal(model.html.style.overflow, "");
  assert.equal(model.win.scrollY, 1200);
  assert.ok(model.win.scrollCalls.length <= 1, `restored once (${model.win.scrollCalls})`);
});

test("no focus call can scroll the page", () => {
  const source = readFileSync(CARD_PATH, "utf8");
  // The explicit library letter jump is the one exception to the page scroll rule.
  assert.doesNotMatch(source.replace(/  _libraryLetter\(letter\) \{[^]*?\n  \}/, (jump) =>
    jump.replace('target.scrollIntoView({ block: "start" });', "")), /scrollIntoView\s*\(/);
  for (const match of source.matchAll(/\.focus\(([^)]*)\)/g)) {
    assert.match(match[1], /preventScroll:\s*true/, `focus(${match[1]})`);
  }
  // No direct window scroll except when the scroll lock restores the page.
  assert.doesNotMatch(source.replace(/window\.scrollTo\(0, (?:saved|shared\.scrollY)\)/g, ""), /window\.scrollTo\(|scrollTo\(0,\s*0\)/);
});

test("refreshing the manager keeps its focused search and scroll", async () => {
  const model = browser();
  const [c] = await cards(model);
  model.win.scrollY = 1200;
  act(c, "builder");
  const field = {
    value: "win", selectionStart: 1, selectionEnd: 2,
    classList: { contains: (name) => name === "manager-search" },
  };
  c.shadowRoot.activeElement = field;
  c.shadowRoot.dispatch("input", { target: field });
  const list = { scrollTop: 95 };
  const restored = [];
  const replacement = {
    focus(options) { restored.push(options); },
    setSelectionRange(start, end) { restored.push([start, end]); },
  };
  c.shadowRoot.querySelector = (selector) => ({
    ".bgrid.scroll": list, ".manager-search": replacement,
  })[selector] || null;
  await c._load();
  assert.deepEqual(restored.slice(-2), [{ preventScroll: true }, [1, 2]]);
  assert.equal(c._scroll.builder, 95);
  assert.equal(list.scrollTop, 95);
  assert.equal(model.win.scrollY, 1200);
});
