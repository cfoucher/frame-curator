import assert from "node:assert/strict";
import test from "node:test";
import { loadCard, makeHass } from "./helpers.mjs";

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
    this.shadowRoot = { get innerHTML() { return html; }, set innerHTML(value) { html = value; host.writes += 1; } };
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
  assert.match(html(row), /\.rt \{ white-space: pre; \}/);
  assert.match(html(row), /\.rule \{[^}]*-webkit-user-select: text;\s*user-select: text;/);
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
  assert.equal(row.attrs["aria-label"], "Custom name");
  assert.equal(mountRow(value).attrs["aria-label"], "Entity name");
  assert.equal(mountRow(state("a-b")).attrs["aria-label"], ENTITY);
  assert.doesNotMatch(html(row), /role="button"|tabindex=/);
});

test("the rule is a separate accessible description in the host's own tree", () => {
  const row = mountRow(state("a-b", { readable_rule: "a - b" }), { name: "Rotation rule" });
  const description = row.children.find((node) => node.id && node.id === row.attrs["aria-describedby"]);
  assert.ok(description, "aria-describedby resolves outside the shadow root");
  assert.equal(description.hidden, true);
  assert.equal(description.textContent, "a - b");
  assert.equal(row.attrs["aria-label"], "Rotation rule");

  row.hass = hassFor(state("favorites", { readable_rule: "favorites" }));
  row.connectedCallback();
  assert.deepEqual(row.children, [description]);
  assert.equal(description.textContent, "favorites");
  const second = new row.constructor();
  second.setConfig({ entity: ENTITY });
  second.hass = hassFor(state("winter", { readable_rule: "winter" }));
  second.connectedCallback();
  assert.notEqual(second.attrs["aria-describedby"], row.attrs["aria-describedby"]);
  assert.equal(second.children[0].textContent, "winter");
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
