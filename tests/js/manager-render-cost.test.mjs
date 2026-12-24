// The open rotation manager keeps its tag list (one row per library tag) and
// the card behind it: an edit, a pane or a refresh repaints only the parts
// around the list.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const TAGS = ["sea", "snow", "winter"];
const PARTS = [".manager-head", ".manager-tools", ".manager-pane", ".manager-group", ".rotation-draft"];

// The manager's window as nodes: the parts beside the list record what
// replaces them, the rows' buttons keep their state like real ones.
function fakeWindow(c, parsed) {
  const button = (row, sign, tag) => {
    const classes = new Set();
    return {
      dataset: { act: `${tag ? "b" : "fav"}-${sign}`, ...(tag ? { tag } : {}) },
      attrs: { "aria-pressed": "false" },
      classes,
      classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) },
      getAttribute(name) { return this.attrs[name]; },
      setAttribute(name, value) { this.attrs[name] = value; },
    };
  };
  const list = { buttons: [], writes: 0 };
  for (const tag of [null, ...TAGS]) for (const sign of ["inc", "exc"]) list.buttons.push(button(list, sign, tag));
  list.querySelectorAll = () => list.buttons;
  Object.defineProperty(list, "innerHTML", { set() { list.writes += 1; } });
  const body = { dataset: { pane: "groups" }, scrollTop: 0 };
  const status = { textContent: "" };
  const live = PARTS.map((name) => ({ name, replaced: 0, replaceWith() { this.replaced += 1; } }));
  const node = {
    contains: () => false,
    querySelector: (s) => ({ ".taglist": list, ".manager-body": body, ".status": status })[s] || null,
    querySelectorAll: () => live,
  };
  c.shadowRoot.querySelector = (s) => (s === ".panel.window" ? node : null);
  parsed.content = {
    querySelector: () => null,
    querySelectorAll: () => PARTS.map((name) => ({ name })),
  };
  let full = 0;
  const html = c.shadowRoot.innerHTML;
  Object.defineProperty(c.shadowRoot, "innerHTML", { configurable: true, get: () => html, set() { full += 1; } });
  return { list, body, live, full: () => full };
}

async function manager() {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = { tags: TAGS.map((tag) => ({ tag, count: 1 })), cursor: 0 };
  const brightness = a.ids.art_brightness;
  const hass = makeHass({
    display: a.display,
    full: a.full,
    states: { [brightness]: { state: "3", attributes: { min: 0, max: 10, step: 1 } } },
    indexes: { entryA: () => makeIndex("entryA", { tags: data.tags, frame: { cursor: data.cursor } }) },
  });
  const parsed = { innerHTML: "", content: null };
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
  return { c, hass, brightness, data, ...fakeWindow(c, parsed) };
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

const pressed = (list) => list.buttons.filter((b) => b.attrs["aria-pressed"] === "true")
  .map((b) => [b.dataset.act, b.dataset.tag, [...b.classes].join()]);

test("edits, groups and panes repaint the manager around its tag list", async () => {
  const { c, list, live, body, full } = await manager();
  act(c, "b-inc", { tag: "sea" });
  assert.deepEqual(pressed(list), [["b-inc", "sea", "inc"], ["b-inc", "winter", "inc"]]);
  act(c, "b-exc", { tag: "sea" });
  act(c, "fav-inc");
  assert.deepEqual(pressed(list), [["fav-inc", undefined, "inc"], ["b-exc", "sea", "exc"], ["b-inc", "winter", "inc"]]);
  act(c, "g-add");
  assert.deepEqual(pressed(list), [], "the new group has no terms");
  act(c, "manager-panel", { pane: "settings" });
  assert.equal(body.dataset.pane, "settings");
  act(c, "manager-summary");
  assert.equal(full(), 0, "the card was not rendered again");
  assert.equal(list.writes, 0, "the tag list was not written again");
  assert.deepEqual(live.map((part) => part.replaced), PARTS.map(() => 6));
});

test("a refresh rebuilds the manager's tag list only when the tags changed", async () => {
  const { c, list, data, full } = await manager();
  data.cursor = 1;
  await c._load();
  assert.equal(list.writes, 0, "only the cursor moved");
  data.tags = [...data.tags, { tag: "yellow", count: 1 }];
  await c._load();
  assert.equal(list.writes, 1);
  assert.equal(full(), 0);
});

test("a changed frame setting does not rebuild the manager's tag list", async () => {
  const { c, hass, brightness, list, live, full } = await manager();
  c.hass = { ...hass, states: { ...hass.states, "sensor.other": { state: "1", attributes: {} } } };
  assert.deepEqual(live.map((part) => part.replaced), PARTS.map(() => 0), "another entity repaints nothing");
  c.hass = { ...hass, states: { ...hass.states, [brightness]: { state: "4", attributes: { min: 0, max: 10, step: 1 } } } };
  assert.deepEqual(live.map((part) => part.replaced), PARTS.map(() => 1));
  assert.equal(list.writes + full(), 0);
});

test("the manager's off-screen tag rows are not laid out", async () => {
  const { c } = await manager();
  assert.match(c.shadowRoot.innerHTML, /\.taglist \.brow \{[^}]*content-visibility: auto; contain-intrinsic-size: auto 44px;/);
});

test("no style rule makes an inserted element restyle every tag row", async () => {
  const { c } = await manager();
  const css = c.shadowRoot.innerHTML.match(/<style>([\s\S]*?)<\/style>/)[1].replace(/\/\*[\s\S]*?\*\//g, "");
  // Chromium answers "button + button" or "div + div" by restyling every
  // button or div in the parent of an element that is inserted.
  assert.deepEqual(css.match(/[^{};]*(?:^|[\s>])[a-z][\w-]*\s*[+~]\s*[a-z][\w-]*[^{};]*\{/g), null);
});
