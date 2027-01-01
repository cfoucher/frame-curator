import assert from "node:assert/strict";
import test from "node:test";
import { copyEvent, FakeNode, loadCard, makeHass } from "./helpers.mjs";

const ENTITY = "text.living_room_frame_rotation_rule";
const FRAME = "media_player.living_room_frame";
const state = (value, attributes = {}) => ({ entity_id: ENTITY, state: value, attributes });

class Host {
  constructor() {
    Object.assign(this, { attrs: {}, listeners: {}, events: [], writes: 0, children: [] });
    this.ownerDocument = { createElement: (tagName) => ({ tagName, textContent: "" }) };
  }
  appendChild(child) { this.children.push(child); }
  attachShadow() {
    const host = this;
    let html = "";
    this.shadowRoot = new FakeNode();
    Object.defineProperty(this.shadowRoot, "innerHTML", {
      get() { return html; },
      set(value) { html = value; host.writes += 1; },
    });
    return this.shadowRoot;
  }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  dispatchEvent(event) { this.events.push(event); return true; }
  fire(type, init = {}) {
    const event = { type, prevented: 0, preventDefault() { this.prevented += 1; }, ...init };
    for (const fn of this.listeners[type] || []) fn(event);
    return event;
  }
}
const FakeEvent = class { constructor(type, init) { Object.assign(this, { type }, init); } };

function newRow() {
  const { defined } = loadCard({ globals: { HTMLElement: Host, Event: FakeEvent } });
  assert.ok(defined["frame-curator-rule-row"], "the rule row is registered");
  return new defined["frame-curator-rule-row"]();
}

const hassFor = (value) => makeHass({ states: value ? { [ENTITY]: value } : {} });
const html = (row) => row.shadowRoot.innerHTML;

function mountRow(value, config = {}) {
  const row = newRow();
  row.setConfig({ entity: ENTITY, ...config });
  row.connectedCallback();
  row.hass = hassFor(value);
  return row;
}

test("the dashboard row shows readable_rule with its exclusions and one group per line", () => {
  const row = mountRow(state("christmas-neon", {
    readable_rule: "christmas - neon, favorites", full_rule: "christmas-neon, favorites",
  }));
  assert.match(html(row), /<span class="rg"><span class="rt">christmas<\/span> <b class="ro x">-<\/b> <span class="rt x">neon<\/span>,<\/span> <span class="rg"><span class="rt">favorites<\/span><\/span>/);
  assert.match(html(row), /\.rg \{ display: block; \}/);
  assert.match(html(row), /--rotation-red: var\(--error-color, #d34539\)/);
  assert.match(html(row), /Tap to open Manage Rotation/);
  assert.equal(row.getCardSize(), 1);
});

test("the row keeps the spaces inside a term", () => {
  const row = mountRow(state("holiday   decoration-blue", { readable_rule: "holiday   decoration - blue" }));
  assert.match(html(row), /<span class="rt">holiday   decoration<\/span>/);
  assert.match(html(row), /\.rule \{[^}]*-webkit-user-select: text;\s*user-select: text;/);
});

test("the row wraps long styled terms without collapsing spaces or adding a scroll box", () => {
  const tag = "W".repeat(60);
  const row = mountRow(state(tag, { readable_rule: tag }));
  assert.ok(html(row).includes(`<span class="rt">${tag}</span>`));
  assert.match(html(row), /\.rule\.plain, \.rule \.rt \{[^}]*white-space: pre-wrap;[^}]*overflow-wrap: anywhere;/);
  assert.doesNotMatch(html(row), /overflow-x:\s*(auto|scroll)/);
});

test("spaces between block groups do not create blank lines", () => {
  const rule = "first, second, third";
  const row = mountRow(state(rule, { readable_rule: rule }));
  assert.equal((html(row).match(/<span class="rg">/g) || []).length, 3);
  assert.match(html(row), /\.rg \{ display: block; \}/);
  assert.match(html(row), /\.rule \{[^}]*white-space: normal;/);
});

test("copying the dashboard row uses the exact stored rule instead of the rendered text", () => {
  const stored = " samsung-joyful-new-year, painting+winter+oil painting - santa claus, -#951876d4";
  const row = mountRow(state(stored, {
    readable_rule: "samsung-joyful-new-year, painting + winter + oil painting - santa claus, - #951876d4",
    full_rule: stored,
  }));
  const rendered = html(row);
  assert.equal((rendered.match(/<span class="rg">/g) || []).length, 3);
  assert.match(rendered, /<span class="rt">oil painting<\/span> <b class="ro x">-<\/b> <span class="rt x">santa claus<\/span>/);
  assert.match(rendered, /<span class="rg"><b class="ro x">-<\/b> <span class="rt x">#951876d4<\/span><\/span>/);
  const data = new Map();
  const event = copyEvent(".rule", { setData: (type, value) => data.set(type, value) }, {
    rendered: "samsung-joyful-new-year,\npainting + winter + oil painting - santa claus,\n- #951876d4",
    selected: "samsung-joyful-new-year,\r\npainting + winter + oil painting - santa claus,\r\n- #951876d4",
  });
  row.shadowRoot.dispatch("copy", event);
  assert.equal(data.get("text/plain"), stored);
  assert.equal(event.defaultPrevented, true);
  assert.equal(html(row), rendered);
});

test("the row copies a whole multi-group rule when the browser selects spaces between groups", () => {
  const stored = " painting+winter, -#951876d4";
  const row = mountRow(state(stored, { readable_rule: "painting + winter, - #951876d4" }));
  const data = new Map();
  const event = copyEvent(".rule", { setData: (type, text) => data.set(type, text) }, {
    rendered: "painting + winter,\n- #951876d4",
    selected: "painting + winter, \t- #951876d4",
  });
  row.shadowRoot.dispatch("copy", event);
  assert.equal(data.get("text/plain"), stored);
  assert.equal(event.defaultPrevented, true);
});

test("copying a shortened row uses the full rule and copying an older row uses its state", () => {
  const stored = ` ${"a".repeat(260)}, -#951876d4`;
  for (const value of [state(`${stored.slice(0, 254)}…`, { full_rule: stored }), state(stored)]) {
    const row = mountRow(value);
    const data = new Map();
    row.shadowRoot.dispatch("copy", copyEvent(".rule", { setData: (type, text) => data.set(type, text) }, { rendered: stored }));
    assert.equal(data.get("text/plain"), stored);
  }
});

test("the row leaves native copy alone outside the rule or when the clipboard refuses", () => {
  const row = mountRow(state(" winter"));
  const data = new Map();
  const outside = copyEvent(".name", { setData: (type, text) => data.set(type, text) });
  for (const event of [
    outside,
    copyEvent(".rule", undefined, { rendered: " winter" }),
    copyEvent(".rule", { setData() { throw new Error("Clipboard refused"); } }, { rendered: " winter" }),
  ]) {
    row.shadowRoot.dispatch("copy", event);
    assert.equal(event.defaultPrevented, false);
  }
  assert.equal(data.size, 0);
});

test("the row copies the exact rule when the selection ends one whitespace character past it", () => {
  const stored = " painting+winter";
  const row = mountRow(state(stored, { readable_rule: "painting + winter" }));
  const data = new Map();
  const event = copyEvent(".rule", { setData: (type, text) => data.set(type, text) }, {
    rendered: "painting + winter", selected: "painting + winter\n", inside: false, after: "\n",
  });
  row.shadowRoot.dispatch("copy", event);
  assert.equal(data.get("text/plain"), stored);
  assert.equal(event.defaultPrevented, true);
});

test("the dashboard row leaves partial, empty and cross-boundary selections to native copy", () => {
  const row = mountRow(state(" painting + winter, -#951876d4", {
    readable_rule: "painting + winter, - #951876d4",
  }));
  const rendered = "painting + winter,\n- #951876d4";
  const data = new Map();
  const clipboard = { setData: (type, text) => data.set(type, text) };
  for (const selection of [
    { selected: "painting" },
    { selected: "winter,\n- #951876d4\n", inside: false, after: "\n" },
    { selected: "" },
    { selected: `${rendered}\nTap to open Manage Rotation`, inside: false, after: "\nTap to open Manage Rotation" },
    { selected: rendered, inside: false, after: "Tap" },
  ]) {
    const event = copyEvent(".rule", clipboard, { rendered, ...selection });
    row.shadowRoot.dispatch("copy", event);
    assert.equal(event.defaultPrevented, false, selection.selected);
    assert.equal(data.size, 0, selection.selected);
  }
});

test("the row falls back to full_rule, then to the state, as plain text", () => {
  for (const attrs of [{ full_rule: "a-b" }, { readable_rule: null, full_rule: "a-b" }, {}]) {
    const row = mountRow(state(attrs.full_rule ? "shortened…" : "a-b", attrs));
    assert.match(html(row), />a-b</);
    assert.doesNotMatch(html(row), /class="rt"/);
  }
});

test("a string attribute that reads like a sentinel is still the rule", () => {
  for (const word of ["unknown", "unavailable", "none"]) {
    const styled = mountRow(state(word, { readable_rule: word, full_rule: word }));
    assert.ok(html(styled).includes(`<span class="rt">${word}</span>`));
    assert.doesNotMatch(html(styled), />—</);
    const raw = mountRow(state(word, { full_rule: word }));
    assert.ok(html(raw).includes(`>${word}<`));
    assert.doesNotMatch(html(raw), />—</);
  }
});

test("an empty rule and a missing or unavailable entity show an em dash", () => {
  for (const value of [state("", { full_rule: "", readable_rule: "" }), state("unknown"), state("unavailable"), null]) {
    assert.match(html(mountRow(value)), />—</);
  }
});

test("config overrides the name and icon; the default icon is filter-variant", () => {
  const value = state("a-b", { friendly_name: "Entity name", icon: "mdi:image" });
  const row = mountRow(value, { name: "Custom name", icon: "mdi:palette" });
  assert.match(html(row), />Custom name</);
  assert.match(html(row), /icon="mdi:palette"/);
  assert.match(html(mountRow(value)), /icon="mdi:image"/);
  assert.match(html(mountRow(state("a-b"))), /icon="mdi:filter-variant"/);
});

test("setConfig rejects a missing or blank entity", () => {
  for (const config of [null, {}, { entity: "" }, { entity: "   " }, { entity: 7 }]) {
    assert.throws(() => newRow().setConfig(config), /frame-curator-rule-row needs an entity/);
  }
});

test("a click, Enter and Space send fresh Manage Rotation requests", () => {
  const row = mountRow(state("a-b"), { frame: FRAME });
  row.fire("click");
  row.fire("keydown", { key: "Enter" });
  const space = row.fire("keydown", { key: " " });
  assert.equal(space.prevented, 1);
  assert.equal(row.events.length, 3);
  for (const event of row.events) {
    assert.equal(event.type, "ll-custom");
    assert.equal(event.bubbles, true);
    assert.equal(event.composed, true);
    assert.deepEqual(event.detail, { action: "fire-dom-event", frame_curator: { manage: true, frame: FRAME } });
  }
  assert.notEqual(row.events[0].detail, row.events[1].detail);
});

const press = (row, x, y) => row.fire("pointerdown", { clientX: x, clientY: y, button: 0, isPrimary: true });
const pointerClick = (row, x, y) => row.fire("click", { clientX: x, clientY: y, detail: 1 });

test("the drag click is ignored but a plain click on the label opens with the selection intact", () => {
  const row = mountRow(state("a-b", { readable_rule: "a - b" }), { frame: FRAME });
  press(row, 20, 28);
  row.shadowRoot.getSelection = () => ({ toString: () => "a - b" });
  pointerClick(row, 80, 28);
  assert.deepEqual(row.events, []);

  press(row, 20, 10);
  pointerClick(row, 20, 10);
  assert.equal(row.events.length, 1);
  assert.equal(row.events[0].type, "ll-custom");
  assert.deepEqual(row.events[0].detail, {
    action: "fire-dom-event", frame_curator: { manage: true, frame: FRAME },
  });
});

test("selection elsewhere and small pointer movement do not prevent a plain click", () => {
  const row = mountRow(state("a-b"));
  row.ownerDocument.getSelection = () => ({ toString: () => "Text from outside the row" });
  press(row, 20, 10);
  pointerClick(row, 22, 11);
  assert.deepEqual(row.events.map((event) => event.type), ["ll-custom"]);
});

test("Enter and Space still open Manage Rotation when text is selected", () => {
  const row = mountRow(state("a-b"));
  row.ownerDocument.getSelection = () => ({ toString: () => "a-b" });
  row.fire("keydown", { key: "Enter" });
  row.fire("keydown", { key: " " });
  assert.deepEqual(row.events.map((event) => event.type), ["ll-custom", "ll-custom"]);
});

test("without a usable frame the request names none", () => {
  for (const frame of [undefined, "", "  ", 7, null]) {
    const row = mountRow(state("a-b"), { frame });
    row.fire("click");
    assert.deepEqual(row.events[0].detail, { action: "fire-dom-event", frame_curator: { manage: true } });
  }
});

test("other keys and a held key ask nothing; held Space does not scroll", () => {
  const row = mountRow(state("a-b"));
  for (const key of ["a", "Tab", "Escape"]) assert.equal(row.fire("keydown", { key }).prevented, 0);
  row.fire("keydown", { key: "Enter", repeat: true });
  assert.equal(row.fire("keydown", { key: " ", repeat: true }).prevented, 1);
  assert.deepEqual(row.events, []);
});

test("a missing or unavailable entity still asks the card", () => {
  for (const value of [null, state("unavailable")]) {
    const row = mountRow(value, { frame: FRAME });
    assert.match(html(row), />—</);
    row.fire("click");
    assert.deepEqual(row.events[0].detail, { action: "fire-dom-event", frame_curator: { manage: true, frame: FRAME } });
  }
});

test("the host is the only tab stop and it advertises a dialog", () => {
  const value = state("a-b", { friendly_name: "Entity name" });
  const row = mountRow(value, { name: "Custom name" });
  assert.equal(row.attrs.tabindex, "0");
  assert.equal(row.attrs.role, "button");
  assert.equal(row.attrs["aria-haspopup"], "dialog");
  assert.doesNotMatch(html(row), /role="button"|tabindex=/);
});

test("the accessible name starts with the visible label and includes the rule without a description", () => {
  const row = mountRow(state("holiday   decoration-blue", {
    readable_rule: "holiday   decoration - blue, favorites",
  }), { name: "Rotation rule" });
  assert.equal(row.attrs["aria-label"], "Rotation rule: holiday   decoration - blue, favorites");
  assert.equal(Object.hasOwn(row.attrs, "aria-describedby"), false);
  assert.deepEqual(row.children, []);

  row.hass = hassFor(state("favorites", { readable_rule: "favorites" }));
  row.connectedCallback();
  assert.equal(row.attrs["aria-label"], "Rotation rule: favorites");
  assert.equal(Object.hasOwn(row.attrs, "aria-describedby"), false);
  row.hass = hassFor(state("unavailable"));
  assert.equal(row.attrs["aria-label"], "Rotation rule");
});

test("the accessible name flattens line breaks and keeps literal rule characters", () => {
  const row = mountRow(state("a-b", { friendly_name: "Entity name", full_rule: 'a<b&\r\nwinter "stars"' }));
  assert.equal(row.attrs["aria-label"], 'Entity name: a<b& winter "stars"');
  assert.equal(mountRow(state("winter")).attrs["aria-label"], `${ENTITY}: winter`);
});

test("the rule, name and icon are escaped", () => {
  const row = mountRow(state("a-b", { readable_rule: "a<b& - x" }), { name: "<i>", icon: 'x" foo="bar' });
  assert.match(html(row), /a&lt;b&amp;/);
  assert.match(html(row), /&lt;i&gt;/);
  assert.match(html(row), /icon="x&quot; foo=&quot;bar"/);
  assert.doesNotMatch(html(row), /a<b|<i>| foo="bar"/);
  assert.match(html(mountRow(state("a-b", { full_rule: "<mark>" }))), />&lt;mark&gt;</);
});

test("the same text with a new state object does not repaint the row", () => {
  const row = mountRow(state("a-b", { readable_rule: "a - b" }));
  assert.equal(row.writes, 1);
  row.hass = hassFor(state("a-b", { readable_rule: "a - b" }));
  assert.equal(row.writes, 1);
  row.hass = hassFor(state("a-b", { readable_rule: "a-b" }));
  assert.equal(row.writes, 2);
  assert.match(html(row), />a-b<\/span>/);
});
