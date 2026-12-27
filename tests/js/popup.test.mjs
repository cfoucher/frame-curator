// The photo popup locks the page behind it and always gives the scroll back.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, loadCard, makeHass, makeIndex, mountCard } from "./helpers.mjs";

async function card() {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const mounted = await mountCard(hass);
  const { documentElement: html, body } = mounted.env.document;
  // Inline values the page had before; the card must put these back.
  html.style.overflow = "auto";
  body.style.overflow = "";
  return { ...mounted, html, body };
}

function tileClick(c, id) {
  c._onClick({
    target: {
      closest: (s) => (s === ".tile" ? { dataset: { id } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

function overlayClick(c, { pressInside = false, releaseInside = false, captured = false } = {}) {
  const overlay = {
    closest: () => null,
    classList: { contains: (k) => k === "overlay" },
    hasPointerCapture: () => captured,
  };
  const inside = { closest: () => null, classList: { contains: () => false } };
  const pointer = { pointerType: captured ? "touch" : "mouse", pointerId: 1, button: 0 };
  c.shadowRoot.elementFromPoint = () => releaseInside ? inside : overlay;
  c.shadowRoot.dispatch("pointerdown", { ...pointer, target: pressInside ? inside : overlay });
  c.shadowRoot.dispatch("pointerup", { ...pointer, target: releaseInside && !captured ? inside : overlay });
  c.shadowRoot.dispatch("click", { target: overlay });
}

test("open locks the page; close restores the previous values", async () => {
  const { card: c, html, body } = await card();

  tileClick(c, "a.jpg");
  assert.ok(c._lightbox);
  assert.equal(html.style.overflow, "hidden");
  assert.equal(body.style.overflow, "", "2.1.0: body is never locked");

  // A re-render while open keeps the lock and does not re-save "hidden".
  c._render();
  assert.equal(html.style.overflow, "hidden");

  c._onClick({
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act: "close" } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
  assert.equal(c._lightbox, null);
  assert.equal(html.style.overflow, "auto");
  assert.equal(body.style.overflow, "");
});

test("closing by the backdrop restores; over a grid it goes back to the grid first", async () => {
  const { card: c, html, body } = await card();
  tileClick(c, "b.jpg");
  overlayClick(c, { pressInside: true });
  assert.equal(c._lightbox?.id, "b.jpg", "a drag from inside the window must not dismiss it");
  overlayClick(c);
  assert.equal(html.style.overflow, "auto");
  assert.equal(body.style.overflow, "");

  // 3.4.0: the backdrop acts as Back. A picture opened from a grid goes back
  // to the grid (still locked); the next click closes.
  c._onClick({
    target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: "all" } } : null), classList: { contains: () => false }, dataset: {} },
  });
  tileClick(c, "b.jpg");
  assert.equal(body.style.overflow, "", "2.1.0: body is never locked");
  overlayClick(c);
  assert.equal(c._lightbox, null);
  assert.equal(c._view, c.constructor.ALL_VIEW);
  assert.equal(html.style.overflow, "hidden");
  overlayClick(c);
  assert.equal(c._view, null);
  assert.equal(html.style.overflow, "auto");
  assert.equal(body.style.overflow, "");
});

for (const captured of [false, true]) {
  test(`a backdrop press that ends inside keeps the window open (${captured ? "captured touch" : "mouse"})`, async () => {
    const { card: c } = await card();
    tileClick(c, "b.jpg");
    overlayClick(c, { releaseInside: true, captured });
    assert.equal(c._lightbox?.id, "b.jpg");
  });
}

test("disconnect while open restores; reconnect locks again", async () => {
  const { card: c, html, body } = await card();
  tileClick(c, "c.jpg");
  assert.equal(html.style.overflow, "hidden");

  c.disconnectedCallback();
  assert.equal(html.style.overflow, "auto");
  assert.equal(body.style.overflow, "");

  c.connectedCallback();
  assert.equal(html.style.overflow, "hidden");
  c._close();
  assert.equal(html.style.overflow, "auto");
});

test("two cards share one scroll lock: closing A keeps B locked", async () => {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  // One page: both cards come from the same loaded module and share a document.
  const { Card, env } = loadCard();
  const make = async () => {
    const c = new Card();
    c.setConfig({ type: "custom:frame-curator-card" });
    c.hass = hass;
    c.connectedCallback();
    await flush();
    return c;
  };
  const cardA = await make();
  const cardB = await make();
  const { documentElement: html, body } = env.document;
  html.style.overflow = "auto";
  body.style.overflow = "";

  tileClick(cardA, "a.jpg");
  tileClick(cardB, "b.jpg");
  assert.equal(html.style.overflow, "hidden");

  cardA._close();
  assert.equal(html.style.overflow, "hidden", "B's popup is still open");
  assert.equal(body.style.overflow, "", "2.1.0: body is never locked");

  cardB._close();
  assert.equal(html.style.overflow, "auto");
  assert.equal(body.style.overflow, "");

  // Disconnect while open releases that card's share only once.
  tileClick(cardA, "a.jpg");
  cardA.disconnectedCallback();
  cardA.disconnectedCallback();
  assert.equal(html.style.overflow, "auto");
  tileClick(cardB, "b.jpg");
  assert.equal(html.style.overflow, "hidden");
  cardB._close();
  assert.equal(html.style.overflow, "auto");
});

// An element with one of these is the frame of reference for the "position:
// fixed" elements inside it. For container-type that is so before Chrome 129,
// Firefox 133 and Safari 18.4: there the popup covered the card, not the screen.
const HOLDS_FIXED = /(?:^|[;\s])(?:container(?:-type)?|contain|content-visibility|transform|translate|rotate|scale|perspective|filter|backdrop-filter|will-change)\s*:/;

// The elements that are open where `marker` starts, outermost first.
function openAt(html, marker) {
  const at = html.indexOf(marker);
  assert.notEqual(at, -1, `${marker} is in the card`);
  const open = [];
  const before = html.slice(0, at).replace(/<style>[\s\S]*?<\/style>/g, "");
  for (const [, end, tag, attributes] of before.matchAll(/<(\/?)([a-z][\w-]*)((?:"[^"]*"|[^">])*)>/g)) {
    if (end) assert.equal(open.pop()?.tag, tag, `</${tag}> closes its own element`);
    else if (!/\/$/.test(attributes) && !/^(?:br|img|input)$/.test(tag)) open.push({ tag, attributes });
  }
  return open.map(({ tag, attributes }) => tag + (attributes.match(/class="([^"]*)"/)?.[1] ?? "").replace(/^(?=.)|\s+/g, "."));
}

test("every popup is placed on the screen, also in an older browser", async () => {
  const { card: c } = await card();
  const press = (act) => c._onClick({
    target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act } } : null), classList: { contains: () => false }, dataset: {} },
  });
  for (const [kind, open] of [["viewer", () => press("all")], ["light", () => tileClick(c, "a.jpg")], ["builder", () => press("builder")]]) {
    open();
    const html = c.shadowRoot.innerHTML;
    assert.match(html, new RegExp(`class="panel window ${kind}"`));
    assert.deepEqual(openAt(html, '<div class="overlay"'), [], `${kind}: only the host is around the popup`);
    const hosts = [...html.matchAll(/:host(?:\([^)]*\))?\s*\{([^}]*)\}/g)].map(([, body]) => body);
    assert.ok(hosts.length, "the host has a rule");
    for (const body of hosts) assert.doesNotMatch(body, HOLDS_FIXED, `${kind}: the host does not hold the popup`);
    press("close");
  }
});
