// The open rotation manager keeps its tag list (one row per library tag) and
// the card behind it: an edit, a pane or a refresh repaints only the parts
// around the list, and the window then shows what a full render would show.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const HINT = ".manager-find > .manager-hint";
const PARTS = [".manager-head", ".manager-tools", ".manager-pane", ".manager-group", ".singles", HINT, ".rotation-draft"];
// What an edit replaces while the single photos are unchanged.
const ONCE = [".manager-head", ".manager-tools", ...Array(3).fill(".manager-pane"), ".manager-group", HINT, ".rotation-draft"];
// Every part that the window has.
const FOUND = [...ONCE.slice(0, 6), ".singles", ...ONCE.slice(6)];

// The manager's markup as nodes: the parts around the tag list in document
// order, and the list with its rows. A part replaced by nothing throws.
function model(html) {
  const marks = [...html.matchAll(/<\w+[^>]*?class="([^"]*)"/g)].map((m) => {
    const names = m[1].split(/\s+/);
    const hint = m[0].startsWith("<span") && names.includes("manager-hint") && html.slice(0, m.index).endsWith("</h2>");
    return { at: m.index, cut: names.includes("manager-search-box") || names.includes("taglist"),
      name: hint ? HINT : PARTS.find((p) => p !== HINT && names.includes(p.slice(1))) };
  }).filter((mark) => mark.name || mark.cut);
  const parts = marks.map(({ at, name }, i) => ({ name, html: html.slice(at, marks[i + 1]?.at).trim() })).filter((p) => p.name);
  return { parts, list: tagList(html.match(/<div class="taglist">([\s\S]*?)<\/div>\s*<\/div>\s*<\/div>\s*<div class="rotation-draft">/)?.[1] ?? "") };
}

// The manager's markup without the parts that a repaint replaces and without
// the pane name on the body: a live value in the rest would never be repainted.
function outside(html) {
  const part = /<(\w+)[^>]*?class="[^"]*(?<![\w-])(?:manager-head|manager-tools|manager-pane|manager-group|singles|rotation-draft)(?![\w-])[^"]*"[^>]*>/;
  for (let start; (start = html.match(part));) {
    const tags = new RegExp(`<(/?)${start[1]}\\b[^>]*>`, "g");
    tags.lastIndex = start.index;
    let depth = 0;
    do depth += tags.exec(html)[1] ? -1 : 1; while (depth);
    html = html.slice(0, start.index) + html.slice(tags.lastIndex);
  }
  return html.replace(/(<\/h2>)<span class="manager-hint">[^<]*<\/span>/, "$1").replace(/data-pane="[^"]*"/, "");
}

function tagList(first) {
  const list = { writes: 0 };
  const parse = (html) => {
    list.rows = [...html.matchAll(/data-library-tag="([^"]*)"[\s\S]*?<span class="c">(\d+)<\/span>/g)].map((m) => [m[1], m[2]]);
    list.buttons = [...html.matchAll(/<button class="([^"]*)" data-act="([^"]+)"(?: data-tag="([^"]*)")?[^>]*aria-pressed="(\w+)"/g)]
      .filter((m) => m[1].split(/\s+/).includes("b"))
      .map(([, cls, act, tag, on]) => {
        const classes = new Set(cls.split(/\s+/).filter((name) => name && name !== "b"));
        const attrs = { "aria-pressed": on };
        return {
          dataset: tag === undefined ? { act } : { act, tag }, attrs, classes,
          classList: { toggle: (name, want) => (want ? classes.add(name) : classes.delete(name)) },
          getAttribute: (name) => attrs[name],
          setAttribute: (name, value) => { attrs[name] = value; },
        };
      });
  };
  parse(first);
  Object.defineProperty(list, "innerHTML", { set(html) { list.writes += 1; parse(html); } });
  list.querySelectorAll = () => list.buttons;
  return list;
}

const shown = ({ parts, list }) => ({
  parts: parts.map((part) => [part.name, part.html]),
  rows: list.rows,
  buttons: list.buttons.map((b) => [b.dataset.act, b.dataset.tag, [...b.classes].join(), b.attrs["aria-pressed"]]),
});

function fakeWindow(c, parsed) {
  const select = (parts, selector) => {
    const names = selector.split(",").map((name) => name.trim());
    return parts.filter((part) => names.includes(part.name));
  };
  Object.defineProperty(parsed, "innerHTML", {
    set(html) {
      const next = model(html).parts;
      parsed.content = { querySelector: () => null, querySelectorAll: (s) => select(next, s) };
    },
  });
  const html = c.shadowRoot.innerHTML;
  const live = model(html);
  const w = { live, full: 0, replaced: [], body: { dataset: { pane: "groups" }, scrollTop: 0 }, status: { textContent: "" }, controls: [] };
  // The feedback line inside ".rotation-draft": a new draft part brings a new node.
  const feedback = (markup) => {
    const [, className, textContent] = markup.match(/class="(draft-feedback[^"]*)" role="status">([^<]*)</);
    return { className, textContent, replaceWith(node) { w.feedback = node; } };
  };
  const adopt = (part) => Object.assign(part, {
    isEqualNode: (other) => part.html === other.html,
    replaceWith(next) {
      if (part.name === ".rotation-draft") w.feedback = feedback(next.html);
      live.parts[live.parts.indexOf(part)] = adopt(next);
      w.replaced.push(part.name);
      w.body.scrollTop = 0; // as when a browser clamps it
      if (c.shadowRoot.activeElement?.part === part.name) c.shadowRoot.activeElement = null;
    },
  });
  live.parts.forEach(adopt);
  w.feedback = feedback(live.parts.find((p) => p.name === ".rotation-draft").html);
  const node = {
    contains: (el) => w.controls.includes(el),
    querySelector: (s) => (s === ".draft-feedback" ? w.feedback : s === ".singles" ? live.parts.find((p) => p.name === ".singles")
      : ({ ".taglist": live.list, ".manager-body": w.body, ".status": w.status })[s] || null),
    querySelectorAll: (s) => (s.startsWith("button,") ? w.controls : select(live.parts, s)),
  };
  c.shadowRoot.querySelector = (s) => ({ ".panel.window": node, ".bgrid.scroll": w.body })[s] || null;
  Object.defineProperty(c.shadowRoot, "innerHTML", { configurable: true, get: () => html, set() { w.full += 1; } });
  // A control in `part` ("list" for a tag row) that has the focus.
  w.focus = (part, id) => {
    const el = { part, id, tagName: "BUTTON", dataset: {}, tabIndex: 0, getClientRects: () => [1], focused: 0,
      focus() { el.focused += 1; c.shadowRoot.activeElement = el; } };
    w.controls = [el];
    c.shadowRoot.activeElement = el;
    return el;
  };
  return w;
}

async function manager(frame = {}, items) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = { tags: ["sea", "snow", "winter"].map((tag) => ({ tag, count: 1 })), cursor: 0, favorites: ["c.jpg"] };
  const brightness = a.ids.art_brightness;
  const hass = makeHass({
    display: a.display,
    full: a.full,
    states: { [brightness]: { state: "3", attributes: { min: 0, max: 10, step: 1 } } },
    indexes: { entryA: () => makeIndex("entryA", { tags: data.tags, ...(items ? { items } : {}), frame: { cursor: data.cursor, favorites: data.favorites, ...frame } }) },
  });
  const parsed = {};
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
  const w = fakeWindow(c, parsed);
  const opened = outside(c._builderHtml(""));
  assert.doesNotMatch(opened, /manager-(head|tools|pane)\b|class="manager-group[ "]|rotation-draft|Edits go to group/);
  assert.match(opened, /manager-search-box[\s\S]*class="taglist"/);
  const same = () => {
    const key = c._tagRowsKey;
    assert.deepEqual(shown(w.live), shown(model(c._builderHtml())));
    assert.equal(outside(c._builderHtml("")), opened, "nothing changed outside the repainted parts");
    c._tagRowsKey = key; // the comparison is not a repaint
  };
  return { c, hass, brightness, data, w, same };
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

const part = (w, name) => w.live.parts.filter((p) => p.name === name).map((p) => p.html).join("\n");

test("edits, groups and panes repaint the manager around its tag list", async () => {
  const { c, w, same } = await manager();
  assert.deepEqual(w.live.parts.map((p) => p.name), FOUND, "every part is found");
  const step = (name, dataset) => {
    w.replaced = [];
    act(c, name, dataset);
    assert.deepEqual(w.replaced, ONCE, `${name} replaces each part once`);
    same();
  };
  step("b-inc", { tag: "sea" });
  assert.match(part(w, ".manager-group"), /aria-label="Group 1, 2 required · 0 excluded, 0 photos" title="winter \+ sea"[\s\S]*aria-label="Remove required tag sea"/);
  assert.match(part(w, ".rotation-draft"), /Edited — not applied<\/span><b class="rule-text" id="manager-rule">winter\+sea<\/b>/);
  step("b-exc", { tag: "sea" });
  step("fav-inc");
  assert.deepEqual(w.live.list.buttons.filter((b) => b.attrs["aria-pressed"] === "true").map((b) => [b.dataset.act, b.dataset.tag, [...b.classes].join()]),
    [["fav-inc", undefined, "inc"], ["b-exc", "sea", "exc"], ["b-inc", "winter", "inc"]]);
  step("g-add");
  assert.match(part(w, HINT), /Edits go to group 2</);
  step("manager-panel", { pane: "settings" });
  assert.equal(w.body.dataset.pane, "settings");
  assert.match(part(w, ".manager-tools"), /data-pane="settings"\s+aria-controls="manager-settings" aria-expanded="true"/);
  assert.match(part(w, ".manager-pane"), /id="manager-settings" class="manager-pane" aria-label="[^"]*">/);
  step("manager-summary");
  assert.match(part(w, ".rotation-draft"), /aria-controls="manager-rule" aria-expanded="true"/);
  assert.equal(w.full + w.live.list.writes, 0, "neither the card nor the tag list was built again");
});

const SINGLES = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["sea"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["winter"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["winter"] },
];

test("the manager keeps the node of an unchanged Single photos section, and replaces it when a single photo changes", async () => {
  const { c, w, same } = await manager({ rule: "winter, -#aaaaaaaa" }, SINGLES);
  const section = () => w.live.parts.find((p) => p.name === ".singles");
  const first = section();
  assert.match(first.html, /data-act="pid-exc" data-pid="aaaaaaaa"/);
  for (const [name, dataset] of [["b-inc", { tag: "sea" }], ["g-add", {}], ["manager-summary", {}]]) {
    w.replaced = [];
    act(c, name, dataset);
    assert.deepEqual(w.replaced, ONCE, `${name} replaces every other part once`);
    assert.equal(section(), first, `${name} keeps the section's node`);
    same();
  }
  w.replaced = [];
  act(c, "pid-exc", { pid: "aaaaaaaa" });
  assert.deepEqual(w.replaced, FOUND, "x replaces the section too");
  assert.match(section().html, /class="single removed pending"/);
  same();
  w.replaced = [];
  act(c, "pid-exc", { pid: "aaaaaaaa" });     // Undo
  assert.deepEqual(w.replaced, FOUND);
  assert.doesNotMatch(section().html, /removed/);
  same();
  assert.equal(w.full + w.live.list.writes, 0, "neither the card nor the tag list was built again");
});

test("a refresh rebuilds the manager's tag list only when what it shows changed", async () => {
  const { c, w, data, same } = await manager();
  const refresh = async (writes, change) => {
    Object.assign(data, change);
    await c._load();
    assert.equal(w.live.list.writes, writes, JSON.stringify(change));
    same();
  };
  await refresh(0, { cursor: 1 });
  await refresh(1, { tags: [...data.tags, { tag: "yellow", count: 1 }] });
  assert.deepEqual(w.live.list.rows.at(-1), ["yellow", "1"]);
  await refresh(2, { tags: data.tags.map((t) => ({ ...t, count: t.count + 1 })) });
  assert.deepEqual(w.live.list.rows.at(-1), ["yellow", "2"]);
  await refresh(3, { favorites: ["a.jpg", "c.jpg"] });
  assert.deepEqual(w.live.list.rows[0], ["favorites", "2"]);
  assert.equal(w.full, 0);
});

test("a changed frame setting repaints the manager once, another entity does not", async () => {
  const { c, hass, brightness, w, same } = await manager();
  const push = (id, state) => { c.hass = { ...hass, states: { ...c._hass.states, [id]: { state, attributes: { min: 0, max: 10, step: 1 } } } }; };
  push("sensor.other", "1");
  assert.deepEqual(w.replaced, []);
  push(brightness, "4");
  push("sensor.other", "2");
  assert.deepEqual(w.replaced, ONCE);
  assert.match(part(w, ".manager-pane"), /data-set="art_brightness"[^>]* value="4"/);
  same();
  assert.equal(w.live.list.writes + w.full, 0);
});

test("a repaint keeps the manager's focus, scroll position and status line", async () => {
  const { c, w } = await manager();
  const tab = w.focus(".manager-group", "manager-tab-0");
  w.body.scrollTop = 95;
  w.status.textContent = "Previous";
  c._status = "Next";
  c._render();
  assert.equal(c.shadowRoot.activeElement, tab, "the replaced control's successor gets the focus");
  assert.equal(w.body.scrollTop, 95);
  assert.equal(w.status.textContent, "Next");
  const row = w.focus("list", "");
  c._render();
  assert.deepEqual([c.shadowRoot.activeElement, row.focused], [row, 0], "a control in the list is left alone");
});

test("Discard in the manager moves the focus to the selected group tab", async () => {
  const { c, w } = await manager();
  act(c, "b-inc", { tag: "sea" });
  const tab = { tagName: "BUTTON", focused: 0, focus() { tab.focused += 1; c.shadowRoot.activeElement = tab; } };
  const lookup = c.shadowRoot.querySelector;
  c.shadowRoot.querySelector = (s) => (s === '.builder [role="tab"][aria-selected="true"]' ? tab : lookup(s));
  c.shadowRoot.querySelectorAll = () => [];
  const discard = w.focus(".rotation-draft", "");
  discard.dataset = { act: "discard-draft" };
  discard.closest = () => discard;
  act(c, "discard-draft");
  assert.equal(c.shadowRoot.activeElement, tab);
});

test("the manager's feedback line stays one node, so a refused edit is announced", async () => {
  const { c, w } = await manager();
  const line = w.feedback;
  act(c, "b-inc", { tag: "sea" });
  assert.equal(w.feedback, line, "an edit puts the same node back");
  act(c, "b-inc", { tag: "sea#deadbeef" });     // a tag name with a picture ID: the edit is refused
  assert.equal(w.feedback, line);
  assert.equal(line.className, "draft-feedback warn");
  assert.match(line.textContent, /contains a picture ID/);
  act(c, "b-exc", { tag: "sea" });
  assert.deepEqual([w.feedback, line.textContent], [line, ""], "the next edit clears the message in the same node");
  assert.equal(w.full, 0);
});

test("a manager entry that the window does not show yet is rendered in full", async () => {
  const { c, w } = await manager();
  c._nav.cur = { kind: "builder", scrollTop: 0, search: "sea" }; // another search text
  c._render();
  assert.deepEqual([w.full, w.replaced], [1, []]);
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

test("photo tiles show the hand pointer", async () => {
  const { c } = await manager();
  assert.match(c.shadowRoot.innerHTML, /\n\s*\.tile \{[^}]*cursor: pointer; \}/);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /zoom-in|\.ptile \{/);
});
