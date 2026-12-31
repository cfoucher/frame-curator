import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, FRAME_B, flush, frameRegistry, librarySyncRegistry, loadCard, makeHass, makeIndex, makeStorage, mountCard } from "./helpers.mjs";

const index = (options) => makeIndex("entryA", options);
const hassFor = (options = {}) => makeHass({ indexes: { entryA: index() }, ...options });

function click(card, act, data = {}) {
  card._onClick({
    target: { closest: (s) => s === "button[data-act]" ? { dataset: { act, ...data } } : null },
  });
}

function tileClick(card, id) {
  card._onClick({
    target: { closest: (s) => s === ".tile" ? { dataset: { id } } : null },
  });
}

test("C1: status messages update the live region inside the window", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const html = card.shadowRoot.innerHTML.split('<div class="overlay"')[1];
  assert.match(html, /class="status"[^>]*role="status"/);
  const cardStatus = {};
  const windowStatus = {};
  const window = { querySelector: (s) => s === ".status" ? windowStatus : null };
  card.shadowRoot.querySelector = (s) => ({ ".panel.window": window, ".status": cardStatus })[s] || null;
  card._flasher("Next");
  assert.equal(windowStatus.textContent, "Next");
  assert.notEqual(cardStatus.textContent, "Next");
});

test("C2: a photo's native open button leads to keyboard-accessible rotation actions", async () => {
  const hass = hassFor();
  const { card } = await mountCard(hass);
  click(card, "rotation");
  const html = card.shadowRoot.innerHTML;
  assert.match(html, /<button[^>]*data-act="open-photo"[^>]*data-id="b.jpg"[^>]*aria-label="Open b"/);
  click(card, "open-photo", { id: "b.jpg" });
  assert.equal(card._lightbox?.id, "b.jpg");
  assert.match(card.shadowRoot.innerHTML, /<button[^>]*data-act="pl-play-next"/);
  assert.match(card.shadowRoot.innerHTML, /<button[^>]*data-act="pl-to-end"/);
  click(card, "pl-to-end", { id: "b.jpg" });
  assert.equal(hass.calls.services.at(-1)?.service, "playlist_move_to_end");
});

test("C3: the window has modal dialog semantics and a view label", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  assert.match(card.shadowRoot.innerHTML, /class="panel window viewer"[^>]*role="dialog"[^>]*aria-modal="true"[^>]*aria-label="All art"/);
});

test("C3: opening, wrapping Tab, repainting and closing keep focus in context", async () => {
  const { card } = await mountCard(hassFor());
  const root = card.shadowRoot;
  const focusable = (tagName, dataset = {}) => ({
    tagName, dataset, tabIndex: 0,
    focus() { root.activeElement = this; },
    getClientRects: () => [{}],
  });
  const opener = focusable("BUTTON", { act: "all" });
  const restored = focusable("BUTTON", { act: "all" });
  const first = focusable("SELECT");
  let close = focusable("BUTTON", { act: "close" });
  const panel = {
    focus() { root.activeElement = this; },
    contains: (el) => [panel, first, close].includes(el),
    querySelector: () => null,
    querySelectorAll: () => [first, close],
    setAttribute() {},
    set innerHTML(_html) {
      close = focusable("BUTTON", { act: "close" });
      root.activeElement = null;
    },
  };
  root.querySelector = (s) => s === ".panel.window" && card._windowOpen() ? panel : null;
  root.querySelectorAll = () => [restored];
  opener.focus();
  card._onClick({ target: { closest: (s) => s === "button[data-act]" ? opener : null } });
  assert.equal(root.activeElement, panel, "initial focus moves into the window");
  const tab = (shiftKey) => {
    const event = { key: "Tab", shiftKey, preventDefault() { this.defaultPrevented = true; } };
    card._onWindowKey(event);
    assert.equal(event.defaultPrevented, true);
  };
  first.focus();
  tab(true);
  assert.equal(root.activeElement, close, "Shift+Tab wraps from first to last");
  tab(false);
  assert.equal(root.activeElement, first, "Tab wraps from last to first");
  close.focus();
  card._paintWindow(true);
  assert.equal(root.activeElement, close, "the replacement Close button receives focus");
  click(card, "close");
  assert.equal(root.activeElement, restored, "closing restores focus to the opener");
});

function windowControls(card) {
  const root = card.shadowRoot;
  let controls;
  const button = () => ({
    tagName: "BUTTON", className: "pill", tabIndex: 0, reads: 0,
    focus() { root.activeElement = this; },
    getClientRects() { this.reads += 1; return [{}]; },
  });
  const panel = {
    contains: (element) => element === panel || controls.includes(element),
    focus() { root.activeElement = this; },
    querySelector: () => null,
    querySelectorAll: () => controls,
    setAttribute() {},
    set innerHTML(_html) {
      controls = controls.map(button);
      root.activeElement = null;
    },
  };
  controls = [button(), button()];
  root.querySelector = (s) => s === ".panel.window" ? panel : null;
  const tab = (inside = true) => ({
    key: "Tab",
    composedPath: () => inside ? [panel] : [{ tagName: "HA-DIALOG" }],
    preventDefault() { this.defaultPrevented = true; },
  });
  return { panel, tab, root, controls: () => controls };
}

test("M4: document navigation works without Array.prototype.at", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const at = Array.prototype.at;
  try {
    Array.prototype.at = undefined;
    assert.doesNotThrow(() => card._onKeyBound({ key: "Escape", preventDefault() {} }));
    assert.equal(card._windowOpen(), false);
  } finally {
    Array.prototype.at = at;
  }
});

test("M4: Tab works without Array.prototype.findLast", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const { panel, tab, root, controls } = windowControls(card);
  panel.focus();
  const findLast = Array.prototype.findLast;
  try {
    Array.prototype.findLast = undefined;
    assert.doesNotThrow(() => card._onWindowKey(tab()));
    assert.equal(root.activeElement, controls()[0]);
  } finally {
    Array.prototype.findLast = findLast;
  }
});

test("M5: Tab checks the visibility of a lone enabled control once", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const { panel, tab, controls } = windowControls(card);
  const [first, last] = controls();
  last.disabled = true;
  panel.focus();
  card._onWindowKey(tab());
  assert.equal(first.reads, 1);
});

test("R2-C3/C4: a Home Assistant dialog keeps its keyboard events", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const { root, tab } = windowControls(card);
  root.activeElement = null;
  for (const key of ["Tab", "Escape"]) {
    const event = { ...tab(false), key };
    card._onKeyBound(event);
    assert.equal(root.activeElement, null);
    assert.equal(event.defaultPrevented, undefined);
    assert.equal(card._windowOpen(), true);
  }
});

test("R2-C3: repaint leaves focus outside, but keeps focus on the panel itself", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const { root, panel } = windowControls(card);
  root.activeElement = null;
  card._paintWindow(true);
  assert.equal(root.activeElement, null);
  card._render();
  assert.equal(root.activeElement, null);
  panel.focus();
  card._render();
  assert.equal(root.activeElement, panel);
});

test("R2-C4: Tab and Shift+Tab from the dashboard return to the open panel", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const { root, tab, controls } = windowControls(card);
  for (const shiftKey of [false, true]) {
    root.activeElement = null;
    const event = { ...tab(), composedPath: () => [{ tagName: "HA-SIDEBAR" }], shiftKey };
    card._onKeyBound(event);
    assert.equal(event.defaultPrevented, true);
    assert.equal(root.activeElement, controls()[shiftKey ? 1 : 0]);
  }
});

test("H2: repaint restores the focused unkeyed control instead of its first match", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  const { root, controls } = windowControls(card);
  controls()[1].focus();
  card._paintWindow(true);
  assert.equal(root.activeElement, controls()[1]);
});

test("C5: an incomplete registry can recover on a hass update", async () => {
  const a = frameRegistry(FRAME_A, "living", "a");
  const hass = hassFor({ display: { [FRAME_A.media_player]: a.display[FRAME_A.media_player] }, full: a.full });
  const { card } = await mountCard(hass);
  assert.equal(card._entities.next, undefined);
  card.hass = { ...hass, entities: a.display, states: { [a.ids.next]: { state: "" } } };
  await flush();
  assert.equal(card._entities.next, a.ids.next);
});

test("I1: optional missing entities do not make periodic loads query the registry", async () => {
  const a = frameRegistry(FRAME_A, "living", "a");
  delete a.display[a.ids.art_brightness];
  const hass = hassFor({ display: a.display, full: a.full });
  const { card } = await mountCard(hass);
  const before = hass.calls.ws.length;
  await card._load();
  assert.deepEqual(hass.calls.ws.slice(before), [{ type: "frame_curator/index", entry_id: "entryA" }]);
});

test("I1: unrelated registry entries never trigger a lookup for a partial result", async () => {
  const a = frameRegistry(FRAME_A, "living", "a");
  const hass = hassFor({ display: a.display, full: a.full });
  const { card } = await mountCard(hass);
  const before = hass.calls.ws.length;
  card.hass = { ...hass, entities: { ...hass.entities, "button.extra": { platform: "other", device_id: "a" } } };
  await flush();
  assert.equal(hass.calls.ws.length, before);
});

async function throttledRegistry() {
  const a = frameRegistry(FRAME_A, "living", "a");
  const hass = hassFor({ display: { [FRAME_A.media_player]: a.display[FRAME_A.media_player] }, full: a.full });
  const timers = new Map();
  const { card } = await mountCard(hass, {}, { globals: {
    Date: class extends Date { static now() { return 10_000; } },
    setTimeout(fn, ms) { const timer = Symbol(); timers.set(timer, { fn, ms }); return timer; },
    clearTimeout(timer) { timers.delete(timer); },
  } });
  const registry = { ...hass.entities };
  const requests = () => hass.calls.ws.filter(({ type }) => type === "config/entity_registry/get_entries");
  const add = async (key) => {
    registry[a.ids[key]] = a.display[a.ids[key]];
    card.hass = { ...hass, entities: { ...registry } };
    await flush();
  };
  const pending = () => [...timers.values()].find(({ ms }) => ms > 0 && ms <= 1000);
  return { card, ids: a.ids, requests, add, pending };
}

test("I1: relevant registry additions retry once immediately and coalesce within the throttle", async () => {
  const { card, ids, requests, add, pending } = await throttledRegistry();
  const before = requests().length;
  for (const key of ["next", "previous", "shuffle"]) await add(key);
  assert.equal(requests().length, before + 1);
  assert.equal(card._entities.shuffle, undefined);
  const trailing = pending();
  assert.ok(trailing);
  trailing.fn();
  await flush();
  assert.equal(requests().length, before + 2);
  assert.equal(card._entities.shuffle, ids.shuffle);
});

test("N3: detaching cancels the trailing entity registry retry", async () => {
  const { card, requests, add, pending } = await throttledRegistry();
  await add("next");
  await add("previous");
  assert.ok(pending(), "a trailing retry is scheduled");
  const before = requests().length;
  card.disconnectedCallback();
  pending()?.fn();
  await flush();
  assert.equal(requests().length, before, "a detached card must not query the registry");
});

for (const failure of ["rejected", "timed out"]) {
  test(`a ${failure} registry lookup backs off and recovers a renamed entity`, async () => {
    const a = frameRegistry(FRAME_A, "living", "a");
    const original = a.ids.next;
    const renamed = "button.advance_art";
    const display = { ...a.display, [renamed]: { ...a.display[original], entity_id: renamed } };
    delete display[original];
    const timers = new Map();
    let attempts = 0;
    const hass = hassFor({
      display,
      getEntries: () => {
        attempts += 1;
        if (attempts === 1 && failure === "timed out") return new Promise(() => {});
        if (attempts < 3) throw new Error("registry temporarily unavailable");
        return { [renamed]: { ...a.full[original], entity_id: renamed } };
      },
    });
    const { card } = await mountCard(hass, {}, { globals: {
      setTimeout(fn, ms) { const timer = Symbol(); timers.set(timer, { fn, ms }); return timer; },
      clearTimeout(timer) { timers.delete(timer); },
    } });
    assert.equal(attempts, 1);
    if (failure === "timed out") {
      const [deadline] = timers.values();
      assert.ok(deadline, "a stalled registry request has a deadline");
      deadline.fn();
      await card._loadPromise;
    }
    assert.equal(card._entities.next, undefined);
    assert.ok(card._index, "the library still loads while discovery backs off");
    await card._load();
    assert.equal(attempts, 1, "an index refresh respects the registry backoff");
    const [first] = timers.values();
    assert.ok(first, "the card schedules a retry without a registry change");
    first.fn();
    await flush();
    assert.equal(attempts, 2);
    const [second] = timers.values();
    assert.ok(second?.ms > first.ms, "the delay increases after another failure");
    second.fn();
    await flush();
    assert.equal(card._entities.next, renamed);
    assert.equal(timers.size, 0);
    await card._load();
    assert.equal(attempts, 3, "the successful partial result can be cached");
  });
}

test("reattaching during an entity retry does not queue another lookup after success", async () => {
  const a = frameRegistry(FRAME_A, "living", "a");
  const timers = new Map();
  let attempts = 0;
  let finishRetry;
  const hass = hassFor({
    display: a.display,
    getEntries: () => {
      attempts += 1;
      if (attempts === 1) throw new Error("registry temporarily unavailable");
      return new Promise((resolve) => { finishRetry = () => resolve(a.full); });
    },
  });
  const { card } = await mountCard(hass, {}, { globals: {
    setTimeout(fn, ms) { const timer = Symbol(); timers.set(timer, { fn, ms }); return timer; },
    clearTimeout(timer) { timers.delete(timer); },
  } });
  card.disconnectedCallback();
  assert.equal(timers.size, 0);
  card.connectedCallback();
  const [retry] = timers.values();
  assert.ok(retry, "reattach resumes discovery");
  retry.fn();
  await flush();
  assert.ok(finishRetry, "the registry retry is in flight");
  card.disconnectedCallback();
  card.connectedCallback();
  finishRetry();
  await flush();
  for (const { fn } of [...timers.values()]) fn();
  assert.equal(attempts, 2);
});

test("C5: a missing entity resolves to its new name", async () => {
  const a = frameRegistry(FRAME_A, "living", "a");
  const lib = librarySyncRegistry();
  const oldId = a.ids.next;
  const newId = "button.new_next";
  const display = { ...a.display, ...lib.display };
  const full = { ...a.full, ...lib.full };
  const hass = hassFor({ display, full, states: { [oldId]: { state: "" } } });
  const { card } = await mountCard(hass);
  display[newId] = { ...display[oldId], entity_id: newId };
  full[newId] = { ...full[oldId], entity_id: newId };
  delete display[oldId];
  delete full[oldId];
  card.hass = { ...hass, states: { [newId]: { state: "" } } };
  await flush();
  assert.equal(card._entities.next, newId);
});

test("C5: registry discovery catches a rename that arrives during a lookup", async () => {
  const a = frameRegistry(FRAME_A, "living", "a");
  const original = a.ids.next;
  const renamed = "button.renamed_next";
  let release;
  const hass = hassFor({
    display: a.display,
    getEntries: ({ entity_ids }) => {
      if (!entity_ids.includes(renamed)) return new Promise((resolve) => { release = () => resolve(a.full); });
      return { [renamed]: { ...a.full[original], entity_id: renamed } };
    },
  });
  const { Card } = loadCard();
  const card = new Card();
  card.setConfig({});
  card.hass = hass;
  await flush();
  assert.ok(release, "the old registry lookup is in flight");
  card.hass = { ...hass, entities: { [renamed]: { ...a.display[original], entity_id: renamed } } };
  release();
  await card._loadPromise;
  await flush();
  assert.equal(card._entities.next, renamed);
});

for (const [pageSize, first, second] of [[0, 12, 24], ["60", 60, 120], [-5, 12, 24], [800, 500, 600], ["bad", 60, 120],
  ["", 60, 120], ["   ", 60, 120], [null, 60, 120], [undefined, 60, 120]]) {
  test(`C7: page_size ${pageSize} loads ${first} then ${second} items`, async () => {
    const items = Array.from({ length: 600 }, (_, i) => ({ id: `${i}.jpg`, tags: [] }));
    const { card } = await mountCard(hassFor({ indexes: { entryA: index({ items }) } }), { page_size: pageSize });
    click(card, "all");
    assert.equal(card._visibleIds().length, first);
    assert.equal(card._loadNextPage(), true);
    assert.equal(card._visibleIds().length, second);
  });
}

test("M1: a realistic library of 5,000 photos fits the metadata cache", async () => {
  const items = Array.from({ length: 5000 }, (_, i) => ({
    id: `mountain-lake-${i}.jpg`, pid: i.toString(16).padStart(8, "0"),
    title: `Mountain Lake ${i}`, tags: ["mountain", "landscape", "photography", "summer"],
    last_shown: "2026-12-10T12:30:00+00:00", thumb: "/thumb?authSig=temp", full: "/full?authSig=temp",
  }));
  const data = index({ items, frame: { playlist: items.map(({ id }) => id) } });
  const storage = makeStorage();
  const { card } = await mountCard(hassFor({ indexes: { entryA: data } }), {}, { storage });
  assert.equal(card._readCache()?.items.length, 5000);
  assert.doesNotMatch(storage.getItem(card._cacheKey()), /authSig/);
});

test("M2: a cached photo announces loading and shows the image when the index arrives", async () => {
  const data = index({ items: [{ id: "a.jpg", pid: "01020304", tags: [] }] });
  const storage = makeStorage();
  await mountCard(hassFor({ indexes: { entryA: data } }), {}, { storage });
  let release;
  const { card } = await mountCard(hassFor({ indexes: {
    entryA: () => new Promise((resolve) => { release = () => resolve(data); }),
  } }), {}, { storage });
  click(card, "all");
  tileClick(card, "a.jpg");
  assert.match(card.shadowRoot.innerHTML, /role="status">Loading photo…/);
  release();
  await card._loadPromise;
  assert.match(card.shadowRoot.innerHTML, /class="big" src="\/full\/a.jpg"/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /Loading photo…/);
});

test("C8: stored indexes omit signed URLs and purge obsolete frame keys only", async () => {
  const storage = makeStorage({
    "frame_curator.index.v2:entryA": "{}",
    "frame_curator.index.v3:removed": "{}",
    "frame_curator.index.v3:entryB": JSON.stringify({ metadata: true, frame: { entry_id: "entryB" }, items: [] }),
    "frame_curator.sort.v1:removed": "{}",
    "unrelated": "keep",
  });
  const hass = hassFor({
    frames: [FRAME_A, FRAME_B],
    indexes: { entryA: index({ items: [{ id: "a.jpg", pid: "01020304", tags: ["sea"], thumb: "/thumb?authSig=secret", full: "/full?authSig=secret" }] }) },
  });
  const { card } = await mountCard(hass, { frame: FRAME_A.media_player }, { storage });
  assert.doesNotMatch(storage.getItem(card._cacheKey()), /authSig|"(thumb|full)"/);
  assert.equal(card._readCache().items[0].id, "a.jpg");
  assert.equal(storage.getItem("frame_curator.index.v2:entryA"), null);
  assert.equal(storage.getItem("frame_curator.index.v3:removed"), null);
  assert.ok(storage.getItem("frame_curator.index.v3:entryB"));
  assert.equal(storage.getItem("frame_curator.sort.v1:removed"), "{}");
  assert.equal(storage.getItem("unrelated"), "keep");
});

test("C8: an index above the size cap removes the previous cache", async () => {
  let data = index();
  const storage = makeStorage();
  const { card } = await mountCard(hassFor({ indexes: { entryA: () => structuredClone(data) } }), {}, { storage });
  const key = card._cacheKey();
  assert.ok(storage.getItem(key));
  data = index({ items: [{ id: "a.jpg", pid: "01020304", tags: [], title: "a".repeat(2_000_000) }] });
  await card._load();
  assert.equal(storage.getItem(key), null);
  assert.equal(card._index.items.length, 1);
});

test("C8: a quota failure removes the stale cache", async () => {
  const storage = makeStorage();
  const { card } = await mountCard(hassFor(), {}, { storage });
  assert.ok(storage.getItem(card._cacheKey()));
  storage.setItem = () => { throw new Error("quota exceeded"); };
  await card._load();
  assert.equal(storage.getItem(card._cacheKey()), null);
});

test("R2-C1: coarse pointer controls enlarge their hit areas without changing the layout", async () => {
  const { card } = await mountCard(hassFor());
  const coarse = card.shadowRoot.innerHTML.split("@media (pointer: coarse)")[1].split(".missing {")[0];
  for (const selector of [".ov", ".ptile .handle", ".term-chip", ".rule-caret", ".manager-head .close", ".manager-head .navb", ".manager-sections button"]) assert.ok(coarse.includes(`${selector}::after`));
  // A button of 36 px (34 px inside its border) with 5 px on each side is 44 px or more.
  for (const rule of [".sized :is(.navb, .close, .psize button)::after { content: \"\"; position: absolute; inset: -5px; }", ".manager-head .navb::after { inset: -5px; }", ".manager-sections button::after { inset: -5px 0; }"]) {
    assert.ok(card.shadowRoot.innerHTML.includes(rule), rule);
  }
  assert.match(card.shadowRoot.innerHTML, /\n *\.navb \{[^}]*box-sizing: border-box; width: 36px; height: 36px;/);
  assert.doesNotMatch(coarse, /(?:width|height): 44px|\.tmid/);
});

test("H2: Manage rotation provides usable theme colors even without color-mix", async () => {
  const { card } = await mountCard(hassFor());
  const [fallbacks, overrides] = card.shadowRoot.innerHTML.split("@supports (color: color-mix(in srgb, red, blue))");
  for (const property of ["blue", "red", "blue-tint", "red-tint"]) {
    assert.match(fallbacks, new RegExp(`--rotation-${property}: (?:var\\(|#)`));
    assert.match(overrides ?? "", new RegExp(`--rotation-${property}: color-mix\\(`));
  }
});

test("R2-C13: repaint reuses the window's live status node", async () => {
  const { card, env } = await mountCard(hassFor());
  click(card, "all");
  const status = {};
  const placeholder = { replaceWith(node) { this.node = node; } };
  env.document.createElement = () => ({
    content: { querySelector: (s) => s === ".status" ? placeholder : null },
  });
  const panel = {
    querySelector: (s) => s === ".status" ? status : null,
    setAttribute() {},
    appendChild() {},
  };
  card.shadowRoot.querySelector = (s) => s === ".panel.window" ? panel : null;
  card._flasher("Next");
  card._paintWindow(true);
  assert.equal(placeholder.node, status);
  assert.equal(status.textContent, "Next");
});

test("R2-C13: a window repaint keeps the status node attached", async () => {
  const { card, env } = await mountCard(hassFor());
  click(card, "all");
  const oldBody = { remove() { panel.children.shift(); } };
  const newBody = {};
  const status = {};
  const slot = { remove() { fragment.children.pop(); } };
  const fragment = {
    children: [newBody, slot],
    querySelector: (s) => s === ".status" ? slot : null,
  };
  const panel = {
    children: [oldBody, status],
    get firstChild() { return this.children[0]; },
    querySelector: (s) => s === ".status" ? status : null,
    setAttribute() {},
    insertBefore(content, before) {
      this.children.splice(this.children.indexOf(before), 0, ...content.children);
    },
  };
  status.parentNode = panel;
  slot.parentNode = fragment;
  env.document.createElement = () => ({ content: fragment });
  card.shadowRoot.querySelector = (s) => s === ".panel.window" ? panel : null;
  card._flasher("Next");
  card._paintWindow(true);
  assert.deepEqual(panel.children, [newBody, status]);
  assert.equal(status.parentNode, panel);
  assert.equal(status.textContent, "Next");
});

test("changing the pinned frame clears the mounted card's live status", async () => {
  const timers = new Map();
  const hass = makeHass({
    frames: [FRAME_A, FRAME_B],
    indexes: { entryA: makeIndex("entryA"), entryB: makeIndex("entryB") },
  });
  const { card, env } = await mountCard(hass, { frame: FRAME_A.media_player }, { globals: {
    setTimeout(fn) { const id = Symbol(); timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
  } });
  // Model the nested live region from the real render, including how a
  // detached template's status slot adopts the old node before the patch.
  function parseCard(html) {
    const body = html.match(/<ha-card>([\s\S]*?)<\/ha-card>/)?.[1];
    const statusMarkup = body?.match(/<div class="status" role="status">([^<]*)<\/div>/);
    assert.ok(statusMarkup, "the card's rendered template has a status slot");
    const slot = {
      textContent: statusMarkup[1],
      replaceWith(node) { this.parentNode.replaceChildren(header, node); },
    };
    const header = { html: body.slice(0, statusMarkup.index) };
    const page = {
      querySelector: (s) => s === ".status" ? page.childNodes[1] : null,
      toggleAttribute() {},
      hasAttribute: () => false,
      replaceChildren(...nodes) {
        this.childNodes = nodes;
        for (const node of nodes) node.parentNode = this;
      },
    };
    page.replaceChildren(header, slot);
    return page;
  }
  const root = card.shadowRoot;
  const live = parseCard(root.innerHTML);
  root.querySelector = (s) => s === "ha-card" ? live : live.querySelector(s);
  env.document.createElement = () => ({
    set innerHTML(html) {
      const next = parseCard(html);
      this.content = { querySelector: (s) => s === "ha-card" ? next : next.querySelector(s) };
    },
  });

  const status = live.querySelector(".status");
  card._flasher("TV asleep");
  const oldTimer = card._statusTimer;
  assert.equal(status.textContent, "TV asleep");
  assert.ok(timers.has(oldTimer));

  card.setConfig({ frame: FRAME_B.media_player });
  await flush();
  assert.equal(card._frame.entry_id, FRAME_B.entry_id);
  assert.equal(card._status, "");
  assert.equal(card._statusTimer, null);
  assert.equal(timers.has(oldTimer), false);
  assert.equal(root.querySelector(".status"), status);
  assert.equal(status.textContent, "");

  card._flasher("Next");
  assert.equal(status.textContent, "Next");
  timers.get(card._statusTimer)();
  assert.equal(card._status, "");
  assert.equal(status.textContent, "");
});

test("H4: image errors use one capturing listener and coalesce index refreshes", async () => {
  const hass = hassFor();
  const timers = new Map();
  let now = 10_000;
  const { card } = await mountCard(hass, {}, { globals: {
    Date: class extends Date { static now() { return now; } },
    setTimeout(fn, ms, ...args) { const timer = Symbol(); timers.set(timer, () => fn(...args)); return timer; },
    clearTimeout(timer) { timers.delete(timer); },
  } });
  const root = card.shadowRoot;
  click(card, "all");
  card._render();
  assert.equal(root.listeners.error?.length, 1);
  assert.equal(root.listenerOptions.error, true);
  const fail = (tagName) => root.dispatch("error", { target: { tagName } });
  const reads = () => hass.calls.ws.filter(({ type }) => type === "frame_curator/index").length;
  const before = reads();
  fail("DIV");
  assert.equal(timers.size, 0);
  fail("IMG");
  fail("IMG");
  assert.equal(timers.size, 1);
  const [[timer, refresh]] = timers;
  timers.delete(timer);
  refresh();
  await flush();
  assert.equal(reads(), before + 1);
  fail("IMG");
  assert.equal(timers.size, 0, "a broken image does not cause a refresh loop");
  now += 60_001;
  fail("IMG");
  assert.equal(timers.size, 1, "an image can trigger another refresh after the cooldown");
});

for (const primary of [true, false, undefined]) {
  test(`R2-C2: empty library guidance for tag_edit=${primary}`, async () => {
    const hass = hassFor({ indexes: { entryA: index({
      items: [], tags: [], frame: { tag_edit: primary, playlist: [] },
    }) } });
    const { card } = await mountCard(hass);
    const checkGuidance = (html) => {
      assert.match(html, /No artworks yet/);
      assert.match(html, /\/media\/frame\/inbox/);
      assert.equal(/<button[^>]+data-act="process-inbox"/.test(html), primary === true);
      if (primary) {
        assert.match(html, /then press <strong>Process Inbox<\/strong>/);
        assert.doesNotMatch(html, /Developer Tools/);
      } else {
        assert.match(html, /Developer Tools → Actions.*Process inbox.*Target a frame/s);
      }
    };
    checkGuidance(card.shadowRoot.innerHTML);
    click(card, "all");
    checkGuidance(card.shadowRoot.innerHTML.split('data-panel="window"')[1]);
    click(card, "process-inbox");
    assert.deepEqual(hass.calls.services.map(({ service, target }) => [service, target]),
      primary ? [["process_inbox", { entity_id: FRAME_A.media_player }]] : []);
  });
}

test("R2-C5: rotation explains keyboard reordering before the first photo", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "rotation");
  assert.match(card.shadowRoot.innerHTML, /With a keyboard, open a photo for Play next and Move to end\.[\s\S]*data-act="open-photo"/);
});

test("R2-C9: the card uses US spelling in artwork controls", async () => {
  const registry = frameRegistry(FRAME_A, "living", "a");
  const { card } = await mountCard(hassFor({ display: registry.display, full: registry.full }));
  click(card, "builder");
  click(card, "manager-panel", { pane: "settings" });
  assert.match(card.shadowRoot.innerHTML, /Matte color/);
});

test("R2-C11: a library load error tells the user to retry", async () => {
  const { card } = await mountCard(hassFor({ indexes: { entryA: () => { throw new Error("Connection lost"); } } }));
  assert.match(card.shadowRoot.innerHTML, /Could not load the art library\. Select Retry\./);
  assert.match(card.shadowRoot.innerHTML, /data-act="retry"/);
});

test("C11: refreshing the same photo preserves its image node", async () => {
  const { card, env } = await mountCard(hassFor());
  card._openLightbox(card._index.items[0]);
  const attrs = { src: "/full/a.jpg", alt: "a" };
  const img = {
    getAttribute: (name) => attrs[name],
    setAttribute: (name, value) => { attrs[name] = value; },
  };
  let rendered;
  const fragment = { querySelector: (s) => s === "img.big" ? {
    ...img, replaceWith: (image) => { rendered = image; },
  } : null };
  env.document.createElement = () => ({ content: fragment });
  const panel = {
    querySelector: (s) => s === "img.big" ? img : null,
    setAttribute() {},
    appendChild: (content) => assert.equal(content, fragment),
  };
  card.shadowRoot.querySelector = (s) => s === ".panel.window" ? panel : null;
  assert.doesNotThrow(() => card._update(), "repaint works without replaceChildren");
  assert.equal(rendered, img);
});

test("C12: repeated gallery and photo navigation keeps bounded history", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  for (let i = 0; i < 60; i += 1) {
    tileClick(card, "b.jpg");
    click(card, "open-tag", { tag: "winter" });
  }
  let steps = 0;
  while (card._back()) steps += 1;
  assert.equal(steps, 50);
  for (let i = 0; i < steps; i += 1) assert.equal(card._forward(), true);
  assert.equal(card._view, "winter");
});

test("C12: repeated photo opens in an unchanged grid share the order snapshot", async () => {
  const { card } = await mountCard(hassFor());
  click(card, "all");
  tileClick(card, "b.jpg");
  const order = card._nav.cur.list;
  card._back();
  tileClick(card, "a.jpg");
  assert.equal(card._nav.cur.list, order);
  assert.deepEqual(order, ["a.jpg", "b.jpg", "c.jpg"]);
});

test("C13: card error text uses the Home Assistant theme", async () => {
  const { card } = await mountCard(hassFor());
  assert.match(card.shadowRoot.innerHTML, /\.warn \{ color: var\(--error-color\)/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /#e0695f/);
});

test("C14: the loading spinner respects reduced motion", async () => {
  const { card } = await mountCard(hassFor());
  assert.match(card.shadowRoot.innerHTML, /@media \(prefers-reduced-motion: reduce\)\s*\{\s*\.spinner \{ animation: none/);
});

for (const [act, data, message] of [
  ["tv", { id: "b.jpg" }, "Showing b on the Frame"],
  ["pl-next", {}, "Next"],
  ["pl-shuffle", {}, "Shuffled"],
  ["fav", { id: "b.jpg" }, "Added to favorites"],
]) {
  test(`C15: ${act} reports success only after the service resolves`, async () => {
    let finish;
    let call;
    const hass = hassFor({ service: (request) => {
      call = request;
      return new Promise((resolve) => { finish = resolve; });
    } });
    const { card } = await mountCard(hass);
    click(card, act, data);
    const pendingStatus = card._status;
    finish();
    await flush();
    assert.equal(pendingStatus, "");
    assert.equal(card._status, message);
    assert.equal(call.notifyOnError, false);
  });
}

test("C16: a nonnumeric tag count cannot inject tile markup", async () => {
  const { card } = await mountCard(hassFor({ indexes: { entryA: index({ tags: [{ tag: "sea", count: "<b>2</b>" }] }) } }));
  assert.match(card.shadowRoot.innerHTML, /<b class="tag-name">sea<\/b><span class="tag-note">0 photos<\/span>/);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /<b>2<\/b>/);
});

test("C17: evaluating the card twice does not duplicate the picker entry", () => {
  const window = {};
  const { env } = loadCard({ globals: { window } });
  loadCard({ globals: env });
  assert.equal(window.customCards.filter((c) => c.type === "frame-curator-card").length, 1);
});

test("C18: changing the title updates the card without reading the index again", async () => {
  const hass = hassFor();
  const { card } = await mountCard(hass);
  const reads = () => hass.calls.ws.filter((m) => m.type === "frame_curator/index").length;
  const before = reads();
  card.setConfig({ title: "New title" });
  await flush();
  assert.match(card.shadowRoot.innerHTML, /New title/);
  assert.equal(reads(), before);
});
