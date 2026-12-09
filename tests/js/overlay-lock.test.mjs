// Every card overlay (viewer, builder, photo popup) keeps the page behind it
// still: the document is locked, and wheel/touch scrolling that would leak
// out of an overlay is stopped.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

async function card() {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const mounted = await mountCard(hass);
  const { documentElement: html, body } = mounted.env.document;
  html.style.overflow = "auto";
  body.style.overflow = "";
  return { c: mounted.card, html, body };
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

function tileClick(c, id) {
  c._onClick({
    target: {
      closest: (s) => (s === ".tile" ? { dataset: { id } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

test("the Current rotation view locks the page; closing it unlocks", async () => {
  const { c, html, body } = await card();
  act(c, "rotation");
  assert.equal(html.style.overflow, "hidden");
  // 2.1.0: <body> is never locked; with HA's body { height: 100% } that
  // collapsed the page and dropped the dashboard scroll to the top.
  assert.equal(body.style.overflow, "");
  act(c, "close");
  assert.equal(html.style.overflow, "auto");
  assert.equal(body.style.overflow, "");
});

test("viewer, then photo popup: closing the popup stays locked; closing the viewer unlocks", async () => {
  const { c, html } = await card();
  act(c, "all");
  tileClick(c, "a.jpg");
  assert.equal(html.style.overflow, "hidden");
  act(c, "nav-back");
  assert.equal(html.style.overflow, "hidden", "the viewer is still open");
  act(c, "close");
  assert.equal(html.style.overflow, "auto");
});

test("the builder locks the page; disconnect with it open unlocks", async () => {
  const { c, html } = await card();
  act(c, "builder");
  assert.equal(html.style.overflow, "hidden");
  act(c, "close");
  assert.equal(html.style.overflow, "auto");
  act(c, "builder");
  c.disconnectedCallback();
  assert.equal(html.style.overflow, "auto");
});

// A minimal element tree: overlay > panel > scroll > tile.
function el(classes, parent, box = {}) {
  return {
    classList: { contains: (k) => classes.includes(k) },
    parentElement: parent,
    scrollTop: 0,
    scrollHeight: 100,
    clientHeight: 100,
    ...box,
  };
}

function wheel(c, target, deltaY) {
  const event = {
    target,
    deltaY,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
  };
  c.shadowRoot.dispatch("wheel", event);
  return event.defaultPrevented;
}

function tree() {
  const overlay = el(["overlay"], null);
  const panel = el(["panel", "viewer"], overlay);
  const scroll = el(["scroll"], panel, { scrollTop: 0, scrollHeight: 1000, clientHeight: 400 });
  const tile = el(["tile"], scroll);
  return { overlay, panel, scroll, tile };
}

test("wheel on the backdrop is prevented", async () => {
  const { c } = await card();
  const { overlay } = tree();
  assert.equal(wheel(c, overlay, 40), true);
  assert.equal(wheel(c, overlay, -40), true);
});

test("wheel inside a panel that can still scroll is not prevented", async () => {
  const { c } = await card();
  const { scroll, tile } = tree();
  scroll.scrollTop = 200;
  assert.equal(wheel(c, tile, 40), false);
  assert.equal(wheel(c, tile, -40), false);
});

test("wheel at the panel's edge is prevented in that direction only", async () => {
  const { c } = await card();
  const { scroll, tile } = tree();
  scroll.scrollTop = 0;
  assert.equal(wheel(c, tile, -40), true, "at the top, scrolling up would leak");
  assert.equal(wheel(c, tile, 40), false);
  scroll.scrollTop = 600; // 600 + 400 = 1000: at the bottom
  assert.equal(wheel(c, tile, 40), true, "at the bottom, scrolling down would leak");
  assert.equal(wheel(c, tile, -40), false);
});

test("touch drag follows the same rule; events outside overlays are left alone", async () => {
  const { c } = await card();
  const { scroll, tile } = tree();
  const touch = (type, y, target = tile) => {
    const event = {
      target,
      touches: [{ clientY: y }],
      defaultPrevented: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
    };
    c.shadowRoot.dispatch(type, event);
    return event.defaultPrevented;
  };
  scroll.scrollTop = 0;
  touch("touchstart", 300);
  // Finger moves down: content would scroll up, past the top.
  assert.equal(touch("touchmove", 340), true);
  touch("touchstart", 300);
  assert.equal(touch("touchmove", 260), false);

  const outside = el(["tile"], el(["grid"], null));
  assert.equal(wheel(c, outside, 40), false);
});

// -- 2.0.3 review ------------------------------------------------------------

test("pinch-zoom (two touches) is never prevented and resets the touch origin", async () => {
  const { c } = await card();
  const { scroll, tile } = tree();
  scroll.scrollTop = 0;
  const send = (type, ys) => {
    const event = {
      target: tile,
      touches: ys.map((y) => ({ clientY: y })),
      defaultPrevented: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
    };
    c.shadowRoot.dispatch(type, event);
    return event.defaultPrevented;
  };
  send("touchstart", [300]);
  // A second finger lands and both move down: at the top this would leak,
  // but it is a pinch, so the browser must get it.
  assert.equal(send("touchmove", [340, 200]), false);
  assert.equal(c._touchY, null);
  // The pinch must not leave a stale origin for the next one-finger move.
  assert.equal(send("touchmove", [380]), false);
});

test("wheel with ctrl (zoom, trackpad pinch) or mostly horizontal is left alone", async () => {
  const { c } = await card();
  const { overlay } = tree();
  const send = (extra) => {
    const event = {
      target: overlay,
      deltaY: 40,
      deltaX: 0,
      defaultPrevented: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
      ...extra,
    };
    c.shadowRoot.dispatch("wheel", event);
    return event.defaultPrevented;
  };
  assert.equal(send({ ctrlKey: true }), false);
  assert.equal(send({ deltaX: 60, deltaY: 10 }), false);
  assert.equal(send({ deltaX: 10, deltaY: 40 }), true, "a vertical wheel on the backdrop is still stopped");
});

test("a frame reset with the builder open releases the lock", async () => {
  const { c, html } = await card();
  act(c, "builder");
  assert.equal(html.style.overflow, "hidden");
  c._resetFrame();
  assert.equal(html.style.overflow, "auto");
});

test("a config error render releases the lock", async () => {
  const { c, html } = await card();
  act(c, "all");
  assert.equal(html.style.overflow, "hidden");
  c._configError = "No Frame Curator frame is loaded.";
  c._render();
  assert.equal(html.style.overflow, "auto");
});

test("_scrollable uses the computed overflow when getComputedStyle exists", async () => {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const { card: c, env } = await mountCard(hass);
  const overflow = new Map();
  env.window.getComputedStyle = (node) => ({ overflowY: overflow.get(node) || "visible" });
  // A scroller the class fallback would not recognise.
  const overlay = el(["overlay"], null);
  const list = el(["list"], overlay, { scrollTop: 100, scrollHeight: 1000, clientHeight: 400 });
  const tile = el(["tile"], list);
  overflow.set(list, "auto");
  assert.equal(wheel(c, tile, 40), false, "overflow-y: auto and room to scroll");
  overflow.set(list, "hidden");
  assert.equal(wheel(c, tile, 40), true, "overflow-y: hidden cannot scroll");
  // A .scroll element with overflow visible is not a scroller in the live path.
  const scroll = el(["scroll"], overlay, { scrollTop: 100, scrollHeight: 1000, clientHeight: 400 });
  assert.equal(wheel(c, el(["tile"], scroll), 40), true);
});
