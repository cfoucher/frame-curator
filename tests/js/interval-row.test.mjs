// 3.1.0: `custom:frame-curator-interval-row`, an entities-card row that sets
// the frame's Rotation interval number from a dropdown of presets.

import assert from "node:assert/strict";
import test from "node:test";

import {
  FRAME_A,
  flush,
  frameRegistry,
  librarySyncRegistry,
  loadCard,
  makeHass,
  makeIndex,
  mountCard,
  serviceCalls,
} from "./helpers.mjs";

const ENTITY = "number.living_room_frame_rotation_interval";
const LABELS = ["15 min", "30 min", "1 h", "2 h", "4 h", "6 h", "12 h", "24 h"];
const MINUTES = [15, 30, 60, 120, 240, 360, 720, 1440];

function intervalState(state, attributes = {}) {
  return {
    entity_id: ENTITY,
    state,
    attributes: { friendly_name: "Living Room Rotation interval", icon: "mdi:timer-outline", min: 1, max: 1440, step: 1, ...attributes },
  };
}

function mountRow(state, config = {}) {
  const { defined } = loadCard();
  const Row = defined["frame-curator-interval-row"];
  assert.ok(Row, "frame-curator-interval-row is registered");
  const row = new Row();
  row.setConfig({ entity: ENTITY, ...config });
  const hass = makeHass({ states: state ? { [ENTITY]: state } : {} });
  row.hass = hass;
  return { row, hass };
}

// [value, label, selected] for each <option>.
function options(html) {
  return [...html.matchAll(/<option value="([^"]*)"( selected)?>([^<]*)<\/option>/g)].map((m) => [m[1], m[3], !!m[2]]);
}

test("renders presets and selects current (120 → \"2 h\")", () => {
  const { row } = mountRow(intervalState("120"));
  const html = row.shadowRoot.innerHTML;
  const opts = options(html);
  assert.deepEqual(opts.map(([v]) => v), MINUTES.map(String));
  assert.deepEqual(opts.map(([, l]) => l), LABELS);
  assert.deepEqual(opts.filter(([, , s]) => s).map(([, l]) => l), ["2 h"]);
  assert.match(html, /Living Room Rotation interval/);
  assert.match(html, /<ha-icon icon="mdi:timer-outline"/);
  assert.match(html, /<select/);
  assert.doesNotMatch(html, /<select[^>]*disabled/);
});

test("config name replaces the friendly name", () => {
  const { row } = mountRow(intervalState("120"), { name: "Every <x>" });
  const html = row.shadowRoot.innerHTML;
  assert.match(html, /Every &lt;x&gt;/);
  assert.doesNotMatch(html, /Living Room Rotation interval/);
});

test("a float state such as \"120.0\" still selects its preset", () => {
  const { row } = mountRow(intervalState("120.0"));
  const opts = options(row.shadowRoot.innerHTML);
  assert.equal(opts.length, 8);
  assert.deepEqual(opts.filter(([, , s]) => s).map(([, l]) => l), ["2 h"]);
});

test("non-preset 45 shows \"Custom (45 min)\" selected", () => {
  const { row } = mountRow(intervalState("45"));
  const opts = options(row.shadowRoot.innerHTML);
  assert.deepEqual(opts[0], ["45", "Custom (45 min)", true]);
  assert.deepEqual(opts.slice(1).map(([, l]) => l), LABELS);
  assert.equal(opts.filter(([, , s]) => s).length, 1);
});

test("choosing 4 h calls number.set_value with 240", async () => {
  const { row, hass } = mountRow(intervalState("45"));
  row.shadowRoot.dispatch("change", { target: { tagName: "SELECT", value: "240" } });
  await flush();
  assert.deepEqual(
    serviceCalls(hass, "number", "set_value").map((c) => c.data),
    [{ entity_id: ENTITY, value: 240 }],
  );
  // Re-selecting the current value does not call again.
  hass.states = { [ENTITY]: intervalState("240") };
  row.hass = hass;
  row.shadowRoot.dispatch("change", { target: { tagName: "SELECT", value: "240" } });
  await flush();
  assert.equal(serviceCalls(hass, "number", "set_value").length, 1);
});

test("missing entity throws in setConfig", () => {
  const { defined } = loadCard();
  const row = new defined["frame-curator-interval-row"]();
  assert.throws(() => row.setConfig({}), /entity/);
  assert.throws(() => row.setConfig(null), /entity/);
});

test("unavailable entity renders disabled", async () => {
  for (const state of [intervalState("unavailable"), null]) {
    const { row, hass } = mountRow(state);
    const html = row.shadowRoot.innerHTML;
    assert.match(html, /<select[^>]*disabled/);
    assert.equal(options(html).filter(([, , s]) => s).length, 0);
    assert.deepEqual(allOptions(html).filter(([, , s]) => s).map(([, l]) => l), ["—"]);
    row.shadowRoot.dispatch("change", { target: { tagName: "SELECT", value: "240" } });
    await flush();
    assert.equal(serviceCalls(hass, "number").length, 0);
  }
});

test("the row registers alongside the card, but is not a picker card", () => {
  const window = {};
  const { defined } = loadCard({ globals: { window } });
  assert.deepEqual(Object.keys(defined).sort(), ["frame-curator-card", "frame-curator-interval-row", "frame-curator-rule-row"]);
  assert.deepEqual(window.customCards.map((c) => c.type), ["frame-curator-card"]);
});

test("card settings put rotation, display and cache controls in separate sections", async () => {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const lib = librarySyncRegistry();
  const states = {
    [a.ids.slideshow_interval]: { state: "60", attributes: { min: 1, max: 1440, step: 1 } },
    [a.ids.tv_window]: { state: "20", attributes: { min: 1, max: 200, step: 1 } },
    [a.ids.ha_window]: { state: "50", attributes: { min: 0, max: 500, step: 1 } },
  };
  const hass = makeHass({
    display: { ...a.display, ...lib.display },
    full: { ...a.full, ...lib.full },
    states,
    indexes: { entryA: makeIndex("entryA") },
  });
  const { card } = await mountCard(hass);
  card._builder = true;
  card._render();
  const labels = [...card.shadowRoot.innerHTML.matchAll(/<span class="sl">([^<]*)<\/span>/g)].map((m) => m[1]);
  assert.deepEqual(labels, ["Enabled", "Interval", "Matte style", "Matte color", "Brightness", "On TV", "In Home Assistant"]);
  for (const title of ["Rotation", "Display", "Cache"]) {
    assert.match(card.shadowRoot.innerHTML, new RegExp(`data-setting-section="${title}"><h3>${title}</h3>`));
  }
});

// Every <option> with its attributes: [value, label, selected, disabled].
function allOptions(html) {
  return [...html.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)].map((m) => [
    m[1],
    m[3],
    / selected/.test(m[2]),
    / disabled/.test(m[2]),
  ]);
}

test("unknown state selects a disabled placeholder, not the first preset", async () => {
  const { row, hass } = mountRow(intervalState("unknown"));
  const html = row.shadowRoot.innerHTML;
  // Not unavailable: the select itself stays usable.
  assert.doesNotMatch(html, /<select[^>]*disabled/);
  const opts = allOptions(html);
  assert.deepEqual(opts[0], ["", "—", true, true]);
  assert.deepEqual(opts.slice(1).map(([, l]) => l), LABELS);
  assert.deepEqual(opts.filter(([, , s]) => s).map(([, l]) => l), ["—"]);
  // Choosing a preset from there still sets it.
  row.shadowRoot.dispatch("change", { target: { tagName: "SELECT", value: "60" } });
  await flush();
  assert.deepEqual(
    serviceCalls(hass, "number", "set_value").map((c) => c.data),
    [{ entity_id: ENTITY, value: 60 }],
  );
});

test("a known value shows no placeholder", () => {
  const { row } = mountRow(intervalState("120"));
  assert.ok(!allOptions(row.shadowRoot.innerHTML).some(([v]) => v === ""));
});

test("loading the module twice does not define either element twice", () => {
  const registry = {};
  const customElements = {
    define(name, cls) {
      if (registry[name]) throw new Error(`${name} has already been defined`);
      registry[name] = cls;
    },
    get(name) {
      return registry[name];
    },
  };
  const first = loadCard({ globals: { customElements } });
  assert.doesNotThrow(() => loadCard({ globals: { customElements } }));
  assert.deepEqual(Object.keys(registry).sort(), ["frame-curator-card", "frame-curator-interval-row", "frame-curator-rule-row"]);
  // The first load's classes stay registered.
  assert.equal(registry["frame-curator-card"], first.Card);
});
