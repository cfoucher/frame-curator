// Another card opens a picture or a tag grid with HA's fire-dom-event action.
// HA fires `ll-custom` (bubbles, composed) with the action config as `detail`.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, FRAME_B, flush, frameRegistry, librarySyncRegistry, loadCard, makeHass, makeIndex } from "./helpers.mjs";

function fakeWindow() {
  return {
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); },
    // One event object reaches every listener, as a composed event does.
    fire(detail) {
      const event = { type: "ll-custom", detail };
      for (const fn of [...(this.listeners["ll-custom"] || [])]) fn(event);
      return event;
    },
  };
}

const ITEMS = [
  { id: "a.jpg", title: "a", tags: ["collection-name", "all"] },
  { id: "b.jpg", title: "b", tags: ["fav"] },
  { id: "c.jpg", title: "c", tags: ["rotation"] },
  { id: "d.jpg", title: "d", tags: ["collection-name"] },
];
const TAGS = [
  { tag: "all", count: 1 },
  { tag: "collection-name", count: 2 },
  { tag: "fav", count: 1 },
  { tag: "rotation", count: 1 },
];

function hassFor({ contentId, frames = [FRAME_A], items = ITEMS, service } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const b = frameRegistry(FRAME_B, "parents_frame", "devB");
  const library = librarySyncRegistry();
  const frame = { playlist: ["c.jpg", "a.jpg", "b.jpg"], cursor: 1, favorites: [], on_tv: ["a.jpg", "b.jpg"], on_tv_ids: { "a.jpg": "MY_A", "b.jpg": "MY_B" } };
  return makeHass({
    frames,
    service,
    display: { ...a.display, ...b.display, ...library.display },
    full: { ...a.full, ...b.full, ...library.full },
    states: {
      [FRAME_A.media_player]: { entity_id: FRAME_A.media_player, state: "on", attributes: contentId ? { content_id: contentId } : {} },
      [library.entityId]: { entity_id: library.entityId, state: "idle", attributes: { items: items.length } },
    },
    indexes: {
      entryA: makeIndex("entryA", { items, tags: TAGS, frame }),
      entryB: makeIndex("entryB", { items: ITEMS, tags: TAGS, frame: { playlist: ["b.jpg"], cursor: 0 } }),
    },
  });
}

// Cards that share one class (one module), like cards on one dashboard.
async function cards(hass, configs, win = fakeWindow(), globals = {}) {
  const loaded = loadCard({ globals: { window: win, ...globals } });
  const made = [];
  for (const config of configs) {
    const card = new loaded.Card();
    card.setConfig({ type: "custom:frame-curator-card", ...config });
    card.hass = hass;
    card.connectedCallback();
    made.push(card);
  }
  await flush();
  return { win, made };
}

const action = (spec) => ({ action: "fire-dom-event", frame_curator: spec });

test("open: current opens the art on the TV (content_id through the index)", async () => {
  const { win, made: [c] } = await cards(hassFor({ contentId: "MY_B" }), [{}]);
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(c._lightbox && c._lightbox.id, "b.jpg");
  // Previous / next follow the play order.
  assert.deepEqual(c._lbList, ["c.jpg", "a.jpg", "b.jpg"]);
  c._stepLightbox(-1);
  assert.equal(c._lightbox.id, "a.jpg");
  c._stepLightbox(-1);
  assert.equal(c._lightbox.id, "c.jpg");
  assert.equal(c._stepLightbox(-1), false, "the start of the play order");
});

test("without a content_id the playlist's current item opens", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(c._lightbox.id, "a.jpg");
});

test("a wrong frame is ignored; a missing frame opens when this is the only card", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  win.fire(action({ open: "current", frame: "media_player.kitchen_frame" }));
  await flush();
  assert.equal(c._lightbox, null);
  win.fire({ action: "fire-dom-event", other: { open: "current" } });
  await flush();
  assert.equal(c._lightbox, null, "not ours without frame_curator");
  win.fire(action({ open: "current" }));
  await flush();
  assert.equal(c._lightbox.id, "a.jpg");
  c._close();
  win.fire(action({}));
  await flush();
  assert.equal(c._lightbox.id, "a.jpg", "omitting both open and gallery still opens the current picture");
});

test("two cards for the same frame: only one popup opens", async () => {
  const hass = hassFor({ contentId: "MY_B", frames: [FRAME_A, FRAME_B] });
  const { win, made } = await cards(hass, [{ frame: FRAME_A.media_player }, { frame: FRAME_A.media_player }, { frame: FRAME_B.media_player }]);
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(made.filter((c) => c._lightbox).length, 1);
  // The same action config fired again (HA reuses the object) opens again.
  made.forEach((c) => c._close());
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(made.filter((c) => c._lightbox).length, 1);
  // A missing frame with several cards is ambiguous: nothing opens.
  made.forEach((c) => c._close());
  win.fire(action({ open: "current" }));
  await flush();
  assert.equal(made.filter((c) => c._lightbox).length, 0);
});

test("the listener goes with the card", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  assert.equal(win.listeners["ll-custom"].length, 1);
  c.disconnectedCallback();
  assert.equal(win.listeners["ll-custom"].length, 0);
  c.connectedCallback();
  c.connectedCallback();
  assert.equal(win.listeners["ll-custom"].length, 1, "added once");
});

test("art that is not in the library shows a toast", async () => {
  const { win, made: [c] } = await cards(hassFor({ contentId: "MY_ONEOFF" }), [{}]);
  const fired = [];
  c.dispatchEvent = (event) => { fired.push(event); return true; };
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(c._lightbox, null);
  assert.equal(c._status, "The art on the TV is not in the library");
  assert.equal(fired.length, 1);
  assert.equal(fired[0].type, "hass-notification");
  assert.deepEqual(fired[0].detail, { message: "The art on the TV is not in the library" });
});

test("open: <name> opens one item; an unknown name shows a toast", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  win.fire(action({ open: "d.jpg" }));
  await flush();
  assert.equal(c._lightbox.id, "d.jpg");
  assert.deepEqual(c._lbList, ["d.jpg"], "outside the playlist: no stepping");
  c._close();
  win.fire(action({ open: "b.jpg" }));
  await flush();
  assert.deepEqual(c._lbList, ["c.jpg", "a.jpg", "b.jpg"], "a playlist item steps through the play order");
  c._close();
  win.fire(action({ open: "zzz <b>.jpg" }));
  await flush();
  assert.equal(c._lightbox, null);
  assert.equal(c._status, "zzz <b>.jpg is not in the library");
});

test("an index that is not loaded yet is loaded first", async () => {
  const { win, made: [c] } = await cards(hassFor({ contentId: "MY_A" }), [{}]);
  c._index = null;
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.ok(c._index);
  assert.equal(c._lightbox.id, "a.jpg");
});

const gallery = (tag, target = {}) => action({ gallery: { tag }, ...target });

function click(c, selector, dataset) {
  c.shadowRoot.dispatch("click", {
    target: {
      closest: (s) => (s === selector ? { dataset } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

const button = (c, act, extra = {}) => click(c, "button[data-act]", { act, ...extra });
// A load that reads the entity registry again, as the former Refresh button did.
const reload = (c) => { c._refreshEntities = true; c._load(); };
const tile = (c, id) => click(c, ".tile", { id });
const gridIds = (c) => [...c.shadowRoot.innerHTML.matchAll(/<div class="tile" data-id="([^"]+)"/g)].map((match) => match[1]);
const manage = (target = {}) => action({ manage: true, ...target });
const navButton = (c, name) => (c.shadowRoot.innerHTML.match(new RegExp(`<button[^>]*data-act="${name}"[^>]*>`)) || [""])[0];
const requests = [
  ["gallery", () => gallery("collection-name", { frame: FRAME_A.media_player })],
  ["open", () => action({ open: "d.jpg", frame: FRAME_A.media_player })],
  ["manage", () => manage({ frame: FRAME_A.media_player })],
];

for (const [kind, request] of requests) {
  test(`a ${kind} request opens a window whose Back arrow closes it at the first view`, async () => {
    const { win, made: [c] } = await cards(hassFor(), [{}]);
    win.fire(request());
    await flush();
    assert.equal(c._nav.cur.external, true);
    assert.deepEqual([c._nav.back, c._nav.fwd], [[], []]);
    const back = navButton(c, "nav-back");
    assert.doesNotMatch(back, /disabled/);
    assert.match(back, /title="Close this window"/);
    assert.match(back, /aria-label="Close this window"/);
    assert.match(navButton(c, "nav-fwd"), /disabled/);
    button(c, "nav-back");
    assert.deepEqual(c._nav, { back: [], fwd: [], cur: null });
    assert.doesNotMatch(c.shadowRoot.innerHTML, /class="overlay/);
  });
}

test("deeper in a requested window the arrow steps Back, and Forward restores the next view", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  win.fire(gallery("collection-name"));
  await flush();
  const root = c._nav.cur;
  tile(c, "a.jpg");
  assert.equal(c._nav.back[0], root);
  assert.equal(root.external, true);
  assert.equal("external" in c._nav.cur, false, "only the root is marked");
  assert.match(navButton(c, "nav-back"), /title="Back" aria-label="Back"/);
  button(c, "nav-back");
  assert.equal(c._nav.cur, root);
  assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
  assert.match(navButton(c, "nav-back"), /aria-label="Close this window"/);
  assert.doesNotMatch(navButton(c, "nav-fwd"), /disabled/);
  button(c, "nav-fwd");
  assert.equal(c._lightbox.id, "a.jpg");
  assert.match(navButton(c, "nav-back"), /aria-label="Back"/);
  button(c, "nav-back");
  button(c, "nav-back");
  assert.equal(c._nav.cur, null, "Back to the root, then the arrow closes");
});

test("manage opens Manage Rotation with a fresh history and leaves the draft intact", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  button(c, "all");
  tile(c, "b.jpg");
  button(c, "open-tag", { tag: "fav" });
  button(c, "nav-back");
  assert.ok(c._nav.back.length && c._nav.fwd.length, "both histories have an entry");
  c._loadDraft("all, fav");

  win.fire(manage({ frame: FRAME_A.media_player }));
  await flush();
  assert.equal(c._nav.cur.kind, "builder");
  assert.deepEqual([c._nav.back, c._nav.fwd], [[], []]);
  assert.equal(c._lightbox, null);
  assert.match(c.shadowRoot.innerHTML, /role="dialog" aria-modal="true" aria-label="Manage Rotation"/);
  assert.equal(c._draftText(), "all, fav");
  assert.deepEqual(hass.calls.services, []);
});

test("manage without a frame opens on the only card", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  win.fire(manage());
  await flush();
  assert.equal(c._nav.cur.kind, "builder");
});

test("manage ignores a wrong frame and an ambiguous request; one card answers a tap", async () => {
  const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
  const { win, made } = await cards(hass, [
    { frame: FRAME_A.media_player }, { frame: FRAME_A.media_player }, { frame: FRAME_B.media_player },
  ]);
  const before = hass.calls.ws.length;
  win.fire(manage({ frame: "media_player.kitchen_frame" }));
  win.fire(manage());
  await flush();
  assert.ok(made.every((c) => c._nav.cur === null));
  assert.ok(made.every((c) => c._status === ""), "no message");
  assert.equal(hass.calls.ws.length, before, "no load");

  const detail = manage({ frame: FRAME_A.media_player });
  win.fire(detail);
  await flush();
  assert.deepEqual(made.map((c) => c._nav.cur?.kind ?? null), ["builder", null, null]);
  made[0]._close();
  win.fire(detail); // HA can reuse the config, but each tap has its own event.
  await flush();
  assert.deepEqual(made.map((c) => c._nav.cur?.kind ?? null), ["builder", null, null]);
});

test("malformed manage requests open nothing, and never a picture", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  const invalid = [
    action({ manage: false }), action({ manage: "true" }), action({ manage: 1 }), action({ manage: null }),
    action({ manage: {} }), action([{ manage: true }]),
    manage({ open: "current" }), manage({ open: null }), manage({ gallery: { tag: "collection-name" } }),
    manage({ frame: "" }), manage({ frame: " \t " }), manage({ frame: 7 }), manage({ frame: null }),
    { ...manage(), action: "navigate" }, { frame_curator: { manage: true } },
  ];
  for (const detail of invalid) {
    win.fire(detail);
    await flush();
    assert.equal(c._nav.cur, null, JSON.stringify(detail));
    assert.equal(c._lightbox, null, JSON.stringify(detail));
    assert.equal(c._status, "", JSON.stringify(detail));
  }
});

test("manage reads an index that is not loaded yet, then opens", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  c._index = null;
  win.fire(manage({ frame: FRAME_A.media_player }));
  await flush();
  assert.ok(c._index);
  assert.equal(c._nav.cur.kind, "builder");
});

test("manage reports an index that cannot be read and opens nothing", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  c._index = null;
  const callWS = hass.callWS;
  hass.callWS = (message) => message.type === "frame_curator/index"
    ? Promise.reject(new Error("Library unavailable"))
    : callWS(message);

  win.fire(manage());
  await flush();
  assert.equal(c._nav.cur, null);
  assert.equal(c._status, "The Art Library is not loaded yet");
});

test("closing Manage Rotation returns focus to the control that asked", async () => {
  const focused = [];
  const row = { isConnected: true, getRootNode: () => ({}), focus: (options) => focused.push(options) };
  const document = {
    visibilityState: "visible", documentElement: { style: { overflow: "" } }, body: { style: { overflow: "" } },
    addEventListener() {}, removeEventListener() {},
    createElement: () => ({ innerHTML: "", content: { firstElementChild: null } }),
    activeElement: row,
  };
  const { win, made: [c] } = await cards(hassFor(), [{}], undefined, { document });
  win.fire(manage());
  await flush();
  assert.equal(c._nav.cur.kind, "builder");
  assert.deepEqual(focused, []);
  c._close();
  assert.deepEqual(focused, [{ preventScroll: true }]);
});

test("closing from the arrow returns focus to the control that asked", async () => {
  const focused = [];
  const row = { isConnected: true, getRootNode: () => ({}), focus: (options) => focused.push(options) };
  const document = {
    visibilityState: "visible", documentElement: { style: { overflow: "" } }, body: { style: { overflow: "" } },
    addEventListener() {}, removeEventListener() {},
    createElement: () => ({ innerHTML: "", content: { firstElementChild: null } }),
    activeElement: row,
  };
  const { win, made: [c] } = await cards(hassFor(), [{}], undefined, { document });
  win.fire(manage());
  await flush();
  assert.equal(c._nav.cur.kind, "builder");
  assert.deepEqual(focused, []);
  button(c, "nav-back");
  assert.deepEqual(focused, [{ preventScroll: true }]);
});

// The new group button stands in the open editor: open it first.
function addTag(c) {
  if (!c._galleryExpanded()) button(c, "gallery-expand");
  button(c, "gallery-add");
}

test("gallery opens the native tag grid with fresh history and leaves the draft intact", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  button(c, "all");
  tile(c, "b.jpg");
  button(c, "open-tag", { tag: "fav" });
  button(c, "nav-back");
  c._loadDraft("all, fav");

  win.fire(gallery(" collection-name ", { frame: FRAME_A.media_player }));
  await flush();

  assert.deepEqual(c._nav, {
    back: [], fwd: [], cur: { kind: "grid", view: "collection-name", visible: 60, scrollTop: 0, external: true },
  });
  assert.equal(c._lightbox, null);
  assert.match(c.shadowRoot.innerHTML, /<strong>collection-name<\/strong>/);
  assert.match(c.shadowRoot.innerHTML, /aria-label="Sort"/);
  assert.doesNotMatch(navButton(c, "nav-back"), /disabled/);
  assert.match(c.shadowRoot.innerHTML, /data-act="nav-fwd"[^>]* disabled/);
  assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
  assert.equal(c._draftText(), "all, fav");
  assert.equal(c._index.frame.rule, "winter");
  assert.deepEqual(hass.calls.services, []);

  tile(c, "a.jpg");
  button(c, "lb-next");
  assert.equal(c._lightbox.id, "d.jpg", "the picture follows the tag grid order");
  button(c, "nav-back");
  assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
  button(c, "nav-fwd");
  assert.equal(c._lightbox.id, "d.jpg");
  button(c, "close");
  assert.equal(c._nav.cur, null);
});

for (const [change, matches] of [
  ["a removed match", ["a.jpg"]],
  ["an added match", ["a.jpg", "b.jpg", "d.jpg"]],
]) {
  test(`a warm external gallery reads the target index for ${change}`, async () => {
    const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
    const { win, made: [c, other] } = await cards(hass, [
      { frame: FRAME_A.media_player }, { frame: FRAME_B.media_player },
    ]);
    button(c, "tag", { tag: "collection-name" });
    tile(c, "a.jpg");
    const previous = c._nav.cur;
    const before = hass.calls.ws.length;
    const { release } = delayNextWS(hass, "frame_curator/index");
    const items = ITEMS.map((item) => ({
      ...item,
      tags: [...item.tags.filter((tag) => tag !== "collection-name"),
        ...(matches.includes(item.id) ? ["collection-name"] : [])],
    }));
    win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
    await flush();
    const duringLoad = c._nav.cur;
    release(makeIndex("entryA", { items }));
    await flush();

    assert.equal(duringLoad, previous, "the action waits for the server reply");
    assert.deepEqual(gridIds(c), matches);
    assert.equal(other._nav.cur, null);
    assert.deepEqual(hass.calls.ws.slice(before), [{ type: "frame_curator/index", entry_id: "entryA" }]);
    assert.deepEqual(hass.calls.services, []);
  });
}

test("a gallery does not use an index response already on the wire at tap time", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  const before = hass.calls.ws.length;
  const callWS = hass.callWS;
  const items = [{ id: "e.jpg", title: "e", tags: ["collection-name"] }];
  hass.callWS = async (message) => {
    const result = await callWS(message);
    return message.type === "frame_curator/index" ? makeIndex("entryA", { items }) : result;
  };
  const first = delayNextWS(hass, "frame_curator/index");
  const refreshing = c._load();
  await first.requested;
  win.fire(gallery("collection-name"));
  first.release(makeIndex("entryA", { items: ITEMS }));
  await refreshing;
  await flush();

  assert.deepEqual(gridIds(c), ["e.jpg"]);
  assert.deepEqual(hass.calls.ws.slice(before), [
    { type: "frame_curator/index", entry_id: "entryA" },
    { type: "frame_curator/index", entry_id: "entryA" },
  ]);
});

for (const outcome of ["fails", "returns the wrong entry"]) {
  test(`a gallery reads again when the pre-tap index request ${outcome}`, async () => {
    const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
    const { win, made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
    const started = Promise.withResolvers();
    const prior = Promise.withResolvers();
    const callWS = hass.callWS;
    const reads = [];
    hass.callWS = async (message) => {
      if (message.type !== "frame_curator/index") return callWS(message);
      reads.push(message.entry_id);
      if (reads.length === 1) {
        started.resolve();
        return prior.promise;
      }
      return makeIndex("entryA", { items: [{ id: "e.jpg", tags: ["collection-name"] }] });
    };

    const loading = c._load();
    await started.promise;
    win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
    if (outcome === "fails") prior.reject(new Error("Earlier index failed"));
    else prior.resolve(makeIndex("entryB", { items: ITEMS }));
    await loading;
    await flush();

    assert.deepEqual(reads, ["entryA", "entryA"], "one new read follows the tap");
    assert.deepEqual(gridIds(c), ["e.jpg"]);
    assert.equal(c._status, "");
  });
}

test("rapid external gallery taps share one unsent index read and open only the newest tag", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  const before = hass.calls.ws.length;
  win.fire(gallery("collection-name"));
  win.fire(gallery("rotation"));
  await flush();
  assert.deepEqual(gridIds(c), ["c.jpg"]);
  assert.deepEqual(hass.calls.ws.slice(before), [{ type: "frame_curator/index", entry_id: "entryA" }]);
});

test("a native tag tile uses the mounted index until the next load", async () => {
  const hass = hassFor();
  const { made: [c] } = await cards(hass, [{}]);
  const before = hass.calls.ws.length;
  const callWS = hass.callWS;
  hass.callWS = async (message) => {
    const result = await callWS(message);
    return message.type === "frame_curator/index"
      ? makeIndex("entryA", { items: [ITEMS[0]] })
      : result;
  };

  button(c, "tag", { tag: "collection-name" });
  assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
  assert.deepEqual(hass.calls.ws.slice(before), []);
  reload(c);
  await flush();
  assert.deepEqual(gridIds(c), ["a.jpg"]);
  assert.deepEqual(hass.calls.ws.slice(before), [
    { type: "config/entity_registry/get_entries", entity_ids: Object.keys(hass.entities) },
    { type: "frame_curator/index", entry_id: "entryA" },
  ]);
});

for (const failure of ["unavailable", "for the wrong entry", "rejected without a message"]) {
  test(`a warm gallery retains native history if the index is ${failure}`, async () => {
    const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
    const { win, made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
    button(c, "tag", { tag: "collection-name" });
    addTag(c);
    tile(c, "a.jpg");
    const previous = c._nav.cur;
    const index = c._index;
    const callWS = hass.callWS;
    hass.callWS = async (message) => {
      if (message.type !== "frame_curator/index") return callWS(message);
      if (failure === "unavailable") throw new Error("Library unavailable");
      if (failure === "rejected without a message") return Promise.reject("");
      return makeIndex("entryB", { items: ITEMS });
    };

    win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
    await flush();
    assert.equal(c._nav.cur, previous);
    assert.equal(c._index, index, "do not replace the current index on failure");
    assert.equal(c._status, "The Art Library is not loaded yet");
    button(c, "nav-back");
    assert.equal(c._view, "collection-name");
    assert.equal(c._draftText(), "winter, collection-name");
    assert.deepEqual(hass.calls.services, []);
  });
}

test("gallery treats ordinary tag names like all, fav and rotation as tags", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  for (const [tag, id] of [["all", "a.jpg"], ["fav", "b.jpg"], ["rotation", "c.jpg"]]) {
    win.fire(gallery(tag));
    await flush();
    assert.deepEqual(gridIds(c), [id], tag);
  }
});

test("Adding a tag as a new group preserves the draft", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  win.fire(gallery("collection-name"));
  await flush();
  const entry = c._nav.cur;
  assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="gallery-add"/, "the closed editor has no new group button");

  c._loadDraft("winter+snow, -#deadbeef");
  button(c, "gallery-expand");
  assert.match(c.shadowRoot.innerHTML, /data-act="gallery-add"><span aria-hidden="true">＋<\/span><span>Add<\/span> <span class="tag-name">collection-name<\/span> <span>as a new group<\/span>/);
  button(c, "gallery-add");
  assert.equal(c._draftText(), "winter+snow, -#deadbeef, collection-name");
  assert.deepEqual(hass.calls.services, []);
  assert.equal(c._nav.cur, entry);
  assert.match(c.shadowRoot.innerHTML, /data-act="gallery-expand"[^>]*aria-expanded="true"/);
  assert.match(c.shadowRoot.innerHTML, /aria-label="Require collection-name"[^>]*aria-pressed="true"/);
  assert.match(c.shadowRoot.innerHTML, /2 photos/);
  assert.match(c.shadowRoot.innerHTML, /data-act="fav" data-id="a.jpg"/);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="fav-(inc|exc)"/);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="gallery-add"/, "the tag has its own group now");

  button(c, "g-select", { i: "0" });
  button(c, "gallery-expand");
  button(c, "gallery-expand");
  assert.equal(c._group, 1, "opening the editor selects the tag's own group");
  assert.equal(c._draftText(), "winter+snow, -#deadbeef, collection-name");
});

test("expanding a cold gallery loads the current draft and keeps the gallery in history", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  win.fire(gallery("collection-name"));
  await flush();
  assert.equal(c._builderLoaded, false, "opening alone does not load the draft");
  assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="discard-draft"/);

  button(c, "gallery-expand");
  assert.equal(c._draftText(), "winter");
  assert.match(c.shadowRoot.innerHTML, /data-act="discard-draft"[^>]*>Discard all edits/);
  button(c, "b-exc", { tag: "collection-name" });
  assert.equal(c._draftText(), "winter-collection-name");
  tile(c, "a.jpg");
  button(c, "nav-back");
  assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
  assert.match(c.shadowRoot.innerHTML, /data-act="gallery-expand"[^>]*aria-expanded="true"/);
  assert.equal(c._draftText(), "winter-collection-name");
  button(c, "gallery-expand");
  assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="discard-draft"/);
  assert.equal(c._draftText(), "winter-collection-name");
  assert.deepEqual(hass.calls.services, []);
});

test("only ordinary tag grids offer the rotation editor, including the literal tag all", async () => {
  const hass = hassFor();
  const { made: [c] } = await cards(hass, [{}]);
  for (const act of ["all", "favs", "rotation"]) {
    button(c, act);
    assert.doesNotMatch(c.shadowRoot.innerHTML, /data-act="gallery-(add|expand)"/);
  }
  button(c, "tag", { tag: "all" });
  addTag(c);
  assert.equal(c._draftText(), "winter, all");
  assert.equal(c._previewCount(), 1);
  assert.deepEqual(gridIds(c), ["a.jpg"]);
  assert.deepEqual(hass.calls.services, []);
});

test("Discard all edits restores the applied rule, including edits from other views", async () => {
  const hass = hassFor();
  const { made: [c] } = await cards(hass, [{}]);
  button(c, "builder");
  c._loadDraft("snow, +#deadbeef");
  button(c, "open-tag", { tag: "collection-name" });
  addTag(c);
  button(c, "discard-draft");
  assert.equal(c._draftText(), "winter");
  assert.equal(c._group, 0);
  button(c, "nav-back");
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(c._draftText(), "winter");
  assert.deepEqual(hass.calls.services, []);
});

test("Apply submits the draft with the saved link intact and stays in the gallery", async () => {
  let applied = false;
  const hass = hassFor({ service: () => {
    applied = true;
    return { response: { count: 2 } };
  } });
  const callWS = hass.callWS;
  hass.callWS = async (message) => {
    const result = await callWS(message);
    if (applied && message.type === "frame_curator/index") result.frame.rule = "winter, collection-name";
    return result;
  };
  const { made: [c] } = await cards(hass, [{}]);
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  button(c, "apply");
  await flush();

  assert.deepEqual(hass.calls.services, [{
    domain: "frame_curator", service: "set_rule", data: { rule: "winter, collection-name", saved_link: "keep" },
    target: { entity_id: FRAME_A.media_player }, returnResponse: true,
  }]);
  assert.equal(c._view, "collection-name");
  assert.equal(c._draftText(), "winter, collection-name");
  assert.match(c.shadowRoot.innerHTML, /Applied: 2 artworks in the rotation/);
});

test("gallery Apply shows native validation and service errors in the open panel", async () => {
  const hass = hassFor({ service: () => ({ response: { error: "Could not set the rotation" } }) });
  const { made: [c] } = await cards(hass, [{}]);
  button(c, "tag", { tag: "collection-name" });
  button(c, "gallery-expand");
  button(c, "clear");
  button(c, "b-exc", { tag: "collection-name" });
  button(c, "apply");
  assert.deepEqual(hass.calls.services, []);
  assert.match(c.shadowRoot.innerHTML, /Group 1 needs at least one \+ tag or favorites/);

  button(c, "b-inc", { tag: "collection-name" });
  button(c, "apply");
  await flush();
  assert.equal(c._draftText(), "collection-name");
  assert.match(c.shadowRoot.innerHTML, /Could not set the rotation/);
});

test("a frame reset starts a cold draft and a collapsed gallery for the new frame", async () => {
  const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
  const callWS = hass.callWS;
  hass.callWS = async (message) => {
    const result = await callWS(message);
    if (message.type === "frame_curator/index" && message.entry_id === "entryB") result.frame.rule = "rotation";
    return result;
  };
  const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  assert.equal(c._draftText(), "winter, collection-name");

  c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  await flush();
  button(c, "tag", { tag: "collection-name" });
  assert.match(c.shadowRoot.innerHTML, /data-act="gallery-expand"[^>]*aria-expanded="false"/);
  addTag(c);
  assert.equal(c._draftText(), "rotation, collection-name");
  assert.deepEqual(hass.calls.services, []);
});

test("a pending gallery Apply cannot leak feedback across a frame reset", async () => {
  const { promise, resolve } = Promise.withResolvers();
  const hass = hassFor({ frames: [FRAME_A, FRAME_B], service: () => promise });
  const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  button(c, "apply");
  button(c, "apply");
  assert.equal(hass.calls.services.length, 1);

  c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  await flush();
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  resolve({ response: { error: "Old frame error" } });
  await flush();

  assert.equal(c._index.frame.entry_id, FRAME_B.entry_id);
  assert.equal(c._draftText(), "winter, collection-name");
  assert.doesNotMatch(c.shadowRoot.innerHTML, /Applying selection|Applying…|Old frame error/);
});

for (const refresh of ["same entry", "same entry after not_found", "replacement entry", "fresh gallery after replacement"]) {
  test(`draft and history follow the resolved entry: ${refresh}`, async () => {
    const replaces = refresh.includes("replacement");
    const frames = [FRAME_A];
    const items = [{ id: "a.jpg", tags: ["winter", "rotation", "collection-name"] }];
    const hass = hassFor({ frames, items });
    if (refresh === "same entry after not_found") {
      hass.states["text.living_room_frame_rotation_rule"] = { state: "winter", attributes: { full_rule: "winter" } };
    }
    const { win, made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
    button(c, "builder");
    button(c, "open-tag", { tag: "collection-name" });
    addTag(c);
    assert.equal(c._draftText(), "winter, collection-name");
    assert.equal(c._nav.back[0].kind, "builder");

    const callWS = hass.callWS;
    if (refresh !== "same entry") {
      hass.callWS = (msg) => msg.type === "frame_curator/index"
        ? Promise.reject({ code: "not_found", message: "No loaded frame with that entry_id" })
        : callWS(msg);
      await c._load();
    }
    const entryId = replaces ? "entryA2" : FRAME_A.entry_id;
    frames[0] = { ...FRAME_A, entry_id: entryId };
    hass.callWS = async (msg) => {
      if (msg.type !== "frame_curator/index") return callWS(msg);
      assert.equal(msg.entry_id, entryId);
      return makeIndex(entryId, { items, frame: { rule: replaces ? "rotation" : "winter" } });
    };
    if (refresh === "replacement entry") {
      const { requested, release } = delayNextWS(hass, "frame_curator/index");
      const load = c._load();
      await requested;
      const showsOldWindow = c.shadowRoot.innerHTML.includes('data-panel="window"');
      release();
      await load;
      assert.equal(showsOldWindow, false, "the old window closes before the replacement index arrives");
    } else {
      await c._load();
    }
    assert.equal(c._index.frame.entry_id, entryId);

    if (!replaces) {
      button(c, "nav-back");
      assert.equal(c._nav.cur.kind, "builder");
      assert.equal(c._draftText(), "winter, collection-name");
      button(c, "nav-fwd");
      assert.equal(c._view, "collection-name");
      assert.equal(c._galleryExpanded(), true);
      return;
    }

    if (refresh === "replacement entry") assert.equal(c._nav.cur, null);
    win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
    await flush();
    button(c, "gallery-expand");
    assert.equal(c._draftText(), "rotation", "the replacement has no rule entity, so use its index");
    assert.equal(c._nav.back.length, 0);
    assert.equal(c._nav.fwd.length, 0);
    button(c, "apply");
    await flush();
    assert.deepEqual(hass.calls.services, [{
      domain: "frame_curator",
      service: "set_rule",
      data: { rule: "rotation", saved_link: "keep" },
      target: { entity_id: frames[0].media_player },
      returnResponse: true,
    }]);
  });
}

test("a pending gallery Apply cannot block or report on a replacement entry", async () => {
  const oldApply = Promise.withResolvers();
  const newApply = Promise.withResolvers();
  const frames = [FRAME_A];
  const hass = hassFor({ frames, service: ({ data }) => data.rule === "rotation" ? newApply.promise : oldApply.promise });
  const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  button(c, "apply");
  assert.equal(hass.calls.services.length, 1);

  frames[0] = { ...FRAME_A, entry_id: "entryA2" };
  const callWS = hass.callWS;
  hass.callWS = async (msg) => {
    if (msg.type !== "frame_curator/index") return callWS(msg);
    if (msg.entry_id === FRAME_A.entry_id) throw { code: "not_found", message: "No loaded frame with that entry_id" };
    return makeIndex("entryA2", { items: ITEMS, frame: { rule: "rotation" } });
  };
  await c._load();
  await c._load();
  button(c, "tag", { tag: "collection-name" });
  button(c, "gallery-expand");
  button(c, "apply");
  assert.deepEqual(hass.calls.services.map(({ data }) => data.rule), ["winter, collection-name", "rotation"]);

  oldApply.resolve({ response: { error: "Old frame error" } });
  await flush();
  assert.match(c.shadowRoot.innerHTML, /Applying/);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /Old frame error/);
  newApply.resolve({ response: { count: 1 } });
  await flush();
  assert.match(c.shadowRoot.innerHTML, /Applied: 1 artworks/);
});

test("a late favorite rollback cannot change the replacement entry's favorites", async () => {
  const favorite = Promise.withResolvers();
  const frames = [FRAME_A];
  const hass = hassFor({ frames, service: () => favorite.promise });
  const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  button(c, "tag", { tag: "collection-name" });
  button(c, "fav", { id: "a.jpg" });

  frames[0] = { ...FRAME_A, entry_id: "entryA2" };
  const callWS = hass.callWS;
  hass.callWS = async (msg) => {
    if (msg.type !== "frame_curator/index") return callWS(msg);
    if (msg.entry_id === FRAME_A.entry_id) throw { code: "not_found", message: "No loaded frame with that entry_id" };
    return makeIndex("entryA2", { items: ITEMS, frame: { favorites: ["a.jpg"] } });
  };
  await c._load();
  await c._load();
  favorite.reject(new Error("Old frame favorite failed"));
  await flush();
  button(c, "favs");
  assert.deepEqual(gridIds(c), ["a.jpg"]);
  assert.deepEqual([...c._index.frame.favorites], ["a.jpg"]);
  assert.equal(c._status, "");
});

for (const [name, discard] of [
  ["a successful Apply can still echo after the same entry recovers from not_found", false],
  ["Discard restores the recovered Apply before its entity echo", true],
]) {
  test(name, async () => {
    const ruleId = "text.living_room_frame_rotation_rule";
    const items = [{ id: "b.jpg", pid: "bbbbbbbb", tags: ["winter", "collection-name"] }];
    const hass = hassFor({ items, service: () => ({ response: { count: 1 } }) });
    hass.states[ruleId] = { state: "winter", attributes: { full_rule: "winter" } };
    const { made: [c] } = await cards(hass, [{}]);
    button(c, "tag", { tag: "collection-name" });
    addTag(c);

    let unavailable = true;
    const callWS = hass.callWS;
    hass.callWS = async (msg) => {
      if (msg.type !== "frame_curator/index") return callWS(msg);
      if (unavailable) throw { code: "not_found", message: "No loaded frame with that entry_id" };
      return makeIndex(FRAME_A.entry_id, { items, frame: { rule: "winter, collection-name" } });
    };
    const addException = () => {
      tile(c, "b.jpg");
      button(c, "pic-exclude");
      button(c, "nav-back");
    };

    const failedRead = discard ? delayNextWS(hass, "frame_curator/index") : null;
    button(c, "apply");
    if (failedRead) {
      await failedRead.requested;
      addException();
      failedRead.release();
    }
    await flush();
    assert.equal(c._frame, null);

    unavailable = false;
    await c._load();
    if (!discard) addException();
    assert.equal(c._draftText(), "winter, collection-name, -#bbbbbbbb",
      "the recovered index leaves the newer draft alone");

    if (discard) {
      assert.equal(c._index.frame.rule, "winter, collection-name");
      assert.equal(hass.states[ruleId].state, "winter");
      button(c, "discard-draft");
      assert.equal(c._draftText(), "winter, collection-name");
      assert.equal(hass.calls.services.length, 1, "Discard does not write");
    } else {
      hass.states[ruleId] = { state: "winter, collection-name", attributes: { full_rule: "winter, collection-name" } };
      c.hass = hass;
      await c._load();
      assert.equal(c._draftText(), "winter, collection-name, -#bbbbbbbb");
    }
  });
}

for (const [outcome, response, feedback] of [
  ["success", { count: 2 }, "Applied: 2 artworks in the rotation"],
  ["failure", { error: "Old frame error" }, "Old frame error"],
]) {
  test(`frame reset clears completed Apply ${outcome} feedback and its timer`, async () => {
    const statusTimers = new Set();
    const hass = hassFor({ frames: [FRAME_A, FRAME_B], service: () => ({ response }) });
    const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }], undefined, {
      setTimeout(fn, ms, ...args) {
        if (ms !== 4000) return setTimeout(fn, ms, ...args).unref();
        const timer = {};
        statusTimers.add(timer);
        return timer;
      },
      clearTimeout(timer) {
        if (!statusTimers.delete(timer)) clearTimeout(timer);
      },
    });
    button(c, "tag", { tag: "collection-name" });
    addTag(c);
    button(c, "apply");
    await flush();
    assert.equal(c._status, feedback);
    assert.equal(statusTimers.size, 1);

    c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
    await flush();

    assert.equal(c._index.frame.entry_id, FRAME_B.entry_id);
    assert.equal(statusTimers.size, 0, "reset cancels the old frame's timer");
    assert.equal(c._status, "");
    assert.ok(!c.shadowRoot.innerHTML.includes(feedback));
  });
}

test("a successful photo Apply preserves a newer gallery draft after collapse and reopen", async () => {
  const { promise, resolve } = Promise.withResolvers();
  const items = [{ ...ITEMS[0], tags: ["summer"] }, ...ITEMS.slice(1)];
  const hass = hassFor({ items, service: () => promise });
  const ruleId = "text.living_room_frame_rotation_rule";
  const ruleState = (rule) => ({ state: rule, attributes: { full_rule: rule } });
  hass.states[ruleId] = ruleState("winter");
  const callWS = hass.callWS;
  hass.callWS = async (request) => {
    const result = await callWS(request);
    if (request.type === "frame_curator/index") result.frame.rule = hass.states[ruleId].state;
    return result;
  };
  const { made: [c] } = await cards(hass, [{}]);
  button(c, "tag", { tag: "summer" });
  addTag(c);
  tile(c, "a.jpg");
  button(c, "apply");
  assert.equal(hass.calls.services[0].data.rule, "winter, summer");

  button(c, "nav-back");
  button(c, "g-del");
  button(c, "g-confirm");
  assert.equal(c._draftText(), "winter");
  hass.states[ruleId] = ruleState("winter, summer");
  c.hass = hass;
  resolve({ response: { count: 1 } });
  await flush();
  assert.equal(c._index.frame.rule, "winter, summer");

  button(c, "gallery-expand");
  button(c, "gallery-expand");
  assert.equal(c._draftText(), "winter");
});

test("Discard uses the confirmed index while the rule entity lags after Apply", async () => {
  const ruleA = "text.living_room_frame_rotation_rule";
  const ruleB = "text.parents_frame_rotation_rule";
  const ruleState = (rule) => ({ state: rule, attributes: { full_rule: rule } });
  let indexRule = "winter";
  const hass = hassFor({
    frames: [FRAME_A, FRAME_B],
    service: ({ data }) => {
      indexRule = data.rule;
      return { response: { count: 2 } };
    },
  });
  hass.states[ruleA] = ruleState("winter");
  hass.states[ruleB] = ruleState("rotation");
  const callWS = hass.callWS;
  hass.callWS = async (request) => {
    const result = await callWS(request);
    if (request.type === "frame_curator/index" && request.entry_id === FRAME_A.entry_id) result.frame.rule = indexRule;
    return result;
  };
  const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  button(c, "apply");
  await flush();
  assert.equal(c._index.frame.rule, "winter, collection-name");
  assert.equal(hass.states[ruleA].state, "winter");

  button(c, "g-del");
  button(c, "g-confirm");
  button(c, "discard-draft");
  assert.equal(c._draftText(), "winter, collection-name");

  hass.states[ruleA] = ruleState("all");
  c.hass = hass;
  addTag(c);
  button(c, "discard-draft");
  assert.equal(c._draftText(), "all", "a later entity update wins even while the index still shows the Apply");
  hass.states[ruleA] = ruleState("winter");
  c.hass = hass;
  addTag(c);
  button(c, "discard-draft");
  assert.equal(c._draftText(), "winter", "a later external return to the old rule does not revive the fallback");

  c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  await flush();
  button(c, "tag", { tag: "collection-name" });
  addTag(c);
  button(c, "discard-draft");
  assert.equal(c._draftText(), "rotation");
  assert.equal(hass.calls.services.length, 1, "discard never writes either frame");
});

async function twoApplies(initialRule, globals) {
  const ruleA = "text.living_room_frame_rotation_rule";
  const ruleB = "text.parents_frame_rotation_rule";
  const ruleState = (rule) => ({ state: rule, attributes: { full_rule: rule } });
  let indexRule = initialRule;
  const hass = hassFor({
    frames: [FRAME_A, FRAME_B],
    items: [...ITEMS, { id: "summer.jpg", title: "Summer", tags: ["summer"] }],
    service: ({ data }) => {
      indexRule = data.rule;
      return { response: { count: 1 } };
    },
  });
  hass.states[ruleA] = ruleState(initialRule);
  hass.states[ruleB] = ruleState("rotation");
  const callWS = hass.callWS;
  hass.callWS = async (request) => {
    const result = await callWS(request);
    if (request.type === "frame_curator/index" && request.entry_id === FRAME_A.entry_id) result.frame.rule = indexRule;
    return result;
  };
  const { made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }], undefined, globals);
  button(c, "tag", { tag: "collection-name" });
  button(c, "gallery-expand");
  c._loadDraft("winter, summer");
  button(c, "apply");
  await flush();
  button(c, "g-select", { i: "1" });
  button(c, "g-del");
  button(c, "g-confirm");
  button(c, "apply");
  await flush();
  assert.deepEqual(hass.calls.services.map(({ data }) => data.rule), ["winter, summer", "winter"]);
  assert.equal(c._index.frame.rule, "winter");
  assert.equal(hass.states[ruleA].state, initialRule, "neither write changed the entity fixture");
  return {
    c,
    hass,
    emit(rule, id = ruleA) {
      hass.states[id] = ruleState(rule);
      c.hass = hass;
    },
    changeIndex(rule) { indexRule = rule; },
  };
}

for (const [label, initial, updates] of [
  ["in write order", "winter", ["winter, summer", "winter"]],
  ["in reverse order", "all", ["winter", "winter, summer"]],
  ["with a repeated state first", "winter", ["winter", "winter, summer"]],
]) {
  test(`two Apply echoes ${label} preserve the newer draft and let Discard restore the confirmed rule`, async () => {
    const { c, hass, emit, changeIndex } = await twoApplies(initial);
    for (const rule of updates) {
      addTag(c);
      emit(rule);
      assert.equal(c._draftText(), "winter, collection-name", `echo ${rule} did not replace newer edits`);
      button(c, "discard-draft");
      assert.equal(c._draftText(), "winter", `Discard ignores the lag after echo ${rule}`);
    }
    changeIndex("all");
    emit("all");
    assert.equal(c._draftText(), "all", "a distinct external edit still loads");
    changeIndex("winter, summer");
    emit("winter, summer");
    assert.equal(c._draftText(), "winter, summer", "a later external edit can use a previously applied rule");
    assert.equal(hass.calls.services.length, 2);
  });
}

for (const [label, first, late] of [
  ["in write order", "winter, summer", "winter"],
  ["in reverse order", "winter", "winter, summer"],
]) {
  test(`an external edit between Apply echoes ${label} survives the late echo`, async () => {
    const { c, hass, emit, changeIndex } = await twoApplies("all");
    emit(first);
    changeIndex("snow");
    emit("snow");
    await c._load();
    assert.equal(c._index.frame.rule, "snow");
    assert.equal(c._draftText(), "snow");

    button(c, "tag", { tag: "summer" });
    addTag(c);
    assert.equal(c._draftText(), "snow, summer");
    emit(late);
    assert.equal(c._draftText(), "snow, summer", "the late echo leaves newer edits intact");
    await c._load();
    assert.equal(c._draftText(), "snow, summer", "the index still confirms snow");
    button(c, "discard-draft");
    assert.equal(c._draftText(), "snow");

    changeIndex(late);
    emit(late);
    await c._load();
    assert.equal(c._draftText(), late, "a fresh index can confirm a genuine edit to the same value");
    assert.equal(hass.calls.services.length, 2);
  });
}

test("the index can confirm an external edit matching a still-expected Apply echo", async () => {
  const { c, emit, changeIndex } = await twoApplies("winter");
  changeIndex("winter, summer");
  emit("winter, summer");
  await c._load();
  assert.equal(c._draftText(), "winter, summer");
  addTag(c);
  button(c, "discard-draft");
  assert.equal(c._draftText(), "winter, summer");
});

for (const firstEcho of ["after all three replies", "during the third Apply"]) {
  test(`repeated Apply echoes preserve a photo exception: first echo ${firstEcho}`, async () => {
    const ruleId = "text.living_room_frame_rotation_rule";
    const emit = (rule) => {
      hass.states[ruleId] = { state: rule, attributes: { full_rule: rule } };
      c.hass = hass;
    };
    let indexRule = "sea";
    const thirdApply = Promise.withResolvers();
    const items = [
      { id: "b.jpg", pid: "bbbbbbbb", tags: ["winter", "sea"] },
      { id: "c.jpg", pid: "cccccccc", tags: ["winter", "sea"] },
    ];
    const hass = hassFor({
      items,
      service: ({ data }) => {
        indexRule = data.rule;
        return hass.calls.services.length === 3 ? thirdApply.promise : { response: { count: 2 } };
      },
    });
    hass.states[ruleId] = { state: "sea", attributes: { full_rule: "sea" } };
    const callWS = hass.callWS;
    hass.callWS = (msg) => msg.type === "frame_curator/index"
      ? Promise.resolve(makeIndex(FRAME_A.entry_id, { items, frame: { rule: indexRule } }))
      : callWS(msg);
    const { made: [c] } = await cards(hass, [{}]);
    button(c, "tag", { tag: "sea" });
    button(c, "gallery-expand");
    button(c, "clear");
    button(c, "b-inc", { tag: "winter" });
    button(c, "b-inc", { tag: "sea" });
    button(c, "apply");
    await flush();
    button(c, "b-inc", { tag: "sea" });
    button(c, "apply");
    await flush();
    button(c, "b-inc", { tag: "sea" });
    button(c, "apply");
    assert.deepEqual(hass.calls.services.map(({ data }) => data.rule), ["winter+sea", "winter", "winter+sea"]);
    if (firstEcho === "during the third Apply") emit("winter+sea");
    thirdApply.resolve({ response: { count: 2 } });
    await flush();

    tile(c, "b.jpg");
    button(c, "pic-exclude");
    button(c, "nav-back");
    assert.equal(c._view, "sea");
    assert.equal(c._draftText(), "winter+sea, -#bbbbbbbb");

    const delayed = firstEcho === "during the third Apply" ? ["winter", "winter+sea"] : ["winter+sea", "winter", "winter+sea"];
    for (const rule of delayed) {
      emit(rule);
      assert.equal(c._draftText(), "winter+sea, -#bbbbbbbb", `echo ${rule} preserves the exception`);
      await c._load();
      assert.equal(c._index.frame.rule, "winter+sea");
      assert.match(c.shadowRoot.innerHTML, /data-act="open-pid" data-pid="bbbbbbbb"/);
    }

    indexRule = "winter";
    emit("winter");
    await c._load();
    assert.equal(c._draftText(), "winter", "an external edit can reuse a previous write's text");
    indexRule = "winter+sea";
    emit("winter+sea");
    await c._load();
    assert.equal(c._draftText(), "winter+sea", "repeated writes do not mask a later external edit");
  });
}

test("old Apply echoes expire and do not suppress a later external edit", async () => {
  let now = Date.now();
  const clock = class extends Date { static now() { return now; } };
  const { c, emit, changeIndex } = await twoApplies("winter", { Date: clock });
  now += 60_000;
  changeIndex("winter, summer");
  emit("winter, summer");
  assert.equal(c._draftText(), "winter, summer");
});

test("frame reset drops outstanding Apply echoes", async () => {
  const { c, emit } = await twoApplies("winter");
  c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  await flush();
  button(c, "tag", { tag: "collection-name" });
  button(c, "gallery-expand");
  emit("winter, summer", "text.parents_frame_rotation_rule");
  assert.equal(c._draftText(), "winter, summer");
});

test("malformed gallery actions never fall back to a picture or another view", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  const invalid = [
    action([{ gallery: { tag: "collection-name" } }]),
    action({ gallery: null }),
    action({ gallery: "collection-name" }),
    action({ gallery: [] }),
    action({ gallery: {} }),
    gallery(1),
    gallery(""),
    gallery(" \t "),
    gallery("\u0000all"),
    gallery("\u0000fav"),
    gallery("\u0000rotation"),
    gallery("collection-name", { open: "current" }),
    gallery("collection-name", { open: null }),
    gallery("collection-name", { frame: "" }),
    { ...gallery("collection-name"), action: "navigate" },
  ];
  for (const detail of invalid) {
    win.fire(detail);
    await flush();
    assert.equal(c._nav.cur, null, JSON.stringify(detail));
    assert.equal(c._lightbox, null, JSON.stringify(detail));
  }
});

test("an unknown gallery tag reports the missing tag and leaves the open window alone", async () => {
  const { win, made: [c] } = await cards(hassFor(), [{}]);
  button(c, "tag", { tag: "collection-name" });
  tile(c, "d.jpg");
  const picture = c._nav.cur;
  win.fire(gallery("unknown-tag"));
  await flush();
  assert.match(c._status, /unknown-tag.*not in the library/i);
  assert.equal(c._nav.cur, picture);
  assert.equal(c._lightbox.id, "d.jpg");
  assert.equal(c._nav.back.length, 1);
  assert.equal(c._nav.back.some((entry) => entry.external) || "external" in c._nav.cur, false);
  button(c, "nav-back");
  assert.match(navButton(c, "nav-back"), /disabled/);
  button(c, "nav-back");
  assert.ok(c._nav.cur, "the arrow does not close the card's own window");
});

test("a gallery targets one matching listener per tap, even while its index is cold", async () => {
  const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
  const { win, made } = await cards(hass, [
    { frame: FRAME_B.media_player }, { frame: FRAME_A.media_player }, { frame: FRAME_A.media_player },
  ]);
  const [other, first, duplicate] = made;
  first._index = null;
  duplicate._index = null;
  const before = hass.calls.ws.length;
  win.fire(gallery("collection-name"));
  win.fire(gallery("collection-name", { frame: "media_player.example" }));
  await flush();
  assert.ok(made.every((c) => c._nav.cur === null));
  assert.equal(hass.calls.ws.length, before, "unmatched and ambiguous requests start no load");

  const detail = gallery("collection-name", { frame: FRAME_A.media_player });
  win.fire(detail);
  await flush();
  assert.deepEqual(gridIds(first), ["a.jpg", "d.jpg"]);
  assert.equal(other._nav.cur, null);
  assert.equal(duplicate._nav.cur, null);
  assert.deepEqual(hass.calls.ws.slice(before), [{ type: "frame_curator/index", entry_id: "entryA" }]);
  button(first, "close");
  win.fire(detail);
  await flush();
  assert.deepEqual(gridIds(first), ["a.jpg", "d.jpg"], "a new tap can reuse the action config");
  assert.equal(duplicate._nav.cur, null);
});

test("a removed frame's card leaves the gallery tap for its replacement", async () => {
  const frames = [FRAME_A];
  const hass = hassFor({ frames });
  const config = { type: "custom:frame-curator-card", frame: FRAME_A.media_player };
  const { win, made: [removed] } = await cards(hass, [config]);
  const replacementFrame = { ...FRAME_A, entry_id: "entryA2" };
  frames[0] = replacementFrame;
  const newItem = { id: "e.jpg", title: "e", tags: ["collection-name"] };
  const callWS = hass.callWS;
  hass.callWS = async (message) => {
    if (message.type !== "frame_curator/index") return callWS(message);
    if (message.entry_id === FRAME_A.entry_id) {
      throw { code: "not_found", message: "No loaded frame with that entry_id" };
    }
    return makeIndex(replacementFrame.entry_id, { items: [newItem], tags: [{ tag: "collection-name", count: 1 }] });
  };
  await removed._load();
  const replacement = new removed.constructor();
  replacement.setConfig(config);
  replacement.hass = hass;
  replacement.connectedCallback();
  await flush();

  win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
  await flush();

  assert.deepEqual(gridIds(replacement), ["e.jpg"]);
  assert.equal(removed._nav.cur, null);
});

test("gallery reports an unavailable index without opening a window", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  c._index = null;
  const callWS = hass.callWS;
  hass.callWS = (message) => message.type === "frame_curator/index"
    ? Promise.reject(new Error("Library unavailable"))
    : callWS(message);

  win.fire(gallery("collection-name"));
  await flush();
  assert.equal(c._nav.cur, null);
  assert.equal(c._status, "The Art Library is not loaded yet");
});

test("a cold gallery request does not open on a card re-pinned during the load", async () => {
  const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
  const { win, made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  c._index = null;
  const { requested, release } = delayNextWS(hass, "frame_curator/index");

  win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
  await requested;
  c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  release();
  await flush();

  assert.equal(c._index.frame.entry_id, "entryB");
  assert.equal(c._nav.cur, null);
});

function delayNextWS(hass, type) {
  const callWS = hass.callWS;
  const { promise: requested, resolve: start } = Promise.withResolvers();
  const { promise: reply, resolve: release } = Promise.withResolvers();
  hass.callWS = async (message) => {
    if (message.type !== type) return callWS(message);
    hass.callWS = callWS;
    start();
    const response = await reply;
    const value = await callWS(message);
    return response ?? value;
  };
  return { requested, release };
}

test("a gallery tap waiting on an index cannot open after its frame disappears", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{ frame: FRAME_A.media_player }]);
  const callWS = hass.callWS;
  hass.callWS = async (message) => {
    if (message.type === "frame_curator/index") {
      throw { code: "not_found", message: "No loaded frame with that entry_id" };
    }
    return callWS(message);
  };
  const { requested, release } = delayNextWS(hass, "frame_curator/index");
  const load = c._load();
  await requested;

  win.fire(gallery("collection-name", { frame: FRAME_A.media_player }));
  release();
  await load;

  assert.equal(c._nav.cur, null);
});

test("a cold gallery joins an active load before it sends the index request", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  const before = hass.calls.ws.length;
  c._index = null;
  const { requested, release } = delayNextWS(hass, "frame_curator/index");
  const load = c._load();
  win.fire(gallery("collection-name"));
  await requested;
  release();
  await load;

  assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
  assert.deepEqual(hass.calls.ws.slice(before), [{ type: "frame_curator/index", entry_id: "entryA" }]);
});

test("a newer picture tap supersedes a gallery tap that waits for the index", async () => {
  const items = ITEMS.map((item, i) => ({ ...item, pid: `a000000${i}` }));
  const hass = hassFor({ items });
  const { win, made: [c] } = await cards(hass, [{}]);
  c._index = null;
  const { requested, release } = delayNextWS(hass, "frame_curator/index");
  const load = c._load();
  // Tap before the cache is restored, then use the cache to open a picture
  // while the gallery still waits for the live index.
  win.fire(gallery("collection-name"));
  await requested;
  win.fire(action({ open: "b.jpg" }));
  const pictureDuringLoad = c._lightbox?.id;
  release();
  await load;

  assert.equal(pictureDuringLoad, "b.jpg");
  assert.equal(c._lightbox?.id, "b.jpg");
});

for (const tag of ["collection-name", "new-tag"]) {
  test(`gallery checks ${tag} against the refreshed index instead of the cached index`, async () => {
    const hass = hassFor();
    const { win, made: [c] } = await cards(hass, [{}]);
    const { requested, release } = delayNextWS(hass, "frame_curator/index");
    const load = c._load();
    win.fire(gallery(tag));
    await requested;
    const viewDuringLoad = c._nav.cur;
    const statusDuringLoad = c._status;
    const items = ITEMS.map((item) => ({
      ...item,
      tags: item.tags.map((value) => value === "collection-name" ? "new-tag" : value),
    }));
    const tags = TAGS.map((value) => value.tag === "collection-name" ? { tag: "new-tag", count: 2 } : value);
    release(makeIndex("entryA", { items, tags }));
    await load;

    assert.equal(viewDuringLoad, null);
    assert.equal(statusDuringLoad, "");
    if (tag === "new-tag") {
      assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);
    } else {
      assert.equal(c._nav.cur, null);
      assert.match(c._status, /collection-name.*not in the library/i);
    }
  });
}

test("an untargeted gallery tap before discovery cannot follow a frame reset", async () => {
  const hass = hassFor({ frames: [FRAME_A, FRAME_B] });
  const { requested, release } = delayNextWS(hass, "frame_curator/frames");
  const { win, made: [c] } = await cards(hass, [{}]);
  await requested;
  assert.equal(c._frameEntity(), undefined);

  win.fire(gallery("collection-name"));
  c.setConfig({ type: "custom:frame-curator-card", frame: FRAME_B.media_player });
  release();
  await flush();

  assert.equal(c._index.frame.entry_id, "entryB");
  assert.equal(c._nav.cur, null);
});

const nativeMoves = [
  ["a native tag chip overrides", (c) => button(c, "tag", { tag: "fav" }), "fav"],
  ["a picture's tag button overrides", (c) => button(c, "open-tag", { tag: "all" }), "all"],
  ["Back overrides", (c) => button(c, "nav-back"), "collection-name"],
  ["the next picture overrides", (c) => button(c, "lb-next"), "d.jpg"],
  ["Close cancels", (c) => button(c, "close"), null],
];

for (const [description, move, expected] of nativeMoves) {
  test(`${description} a pending dashboard gallery tap`, async () => {
    const hass = hassFor();
    const { win, made: [c] } = await cards(hass, [{}]);
    button(c, "tag", { tag: "collection-name" });
    tile(c, "a.jpg");
    const before = hass.calls.ws.length;
    const { requested, release } = delayNextWS(hass, "frame_curator/index");
    const load = c._load();
    await requested;

    win.fire(gallery("rotation"));
    move(c);
    const where = () => c._lightbox?.id ?? c._view;
    const duringLoad = where();
    release();
    await load;

    assert.equal(duringLoad, expected, "the native action takes effect before the refresh ends");
    assert.equal(where(), expected, "the late gallery cannot replace the native action");
    assert.deepEqual(hass.calls.ws.slice(before), [{ type: "frame_curator/index", entry_id: "entryA" }],
      "the canceled gallery does not start another read");
  });
}

test("reattach does not revive a gallery tap from before disconnect", async () => {
  const hass = hassFor();
  const { win, made: [c] } = await cards(hass, [{}]);
  const { requested, release } = delayNextWS(hass, "frame_curator/index");
  const load = c._load();
  await requested;

  win.fire(gallery("collection-name"));
  c.disconnectedCallback();
  c.connectedCallback();
  release();
  await load;

  assert.equal(c._nav.cur, null);
});

function refreshClock() {
  const scheduled = new Map();
  return {
    globals: {
      setTimeout(callback, ms, ...args) {
        if (ms !== 1500) return setTimeout(callback, ms, ...args).unref();
        const timer = {};
        scheduled.set(timer, () => callback(...args));
        return timer;
      },
      clearTimeout(timer) {
        if (!scheduled.delete(timer)) clearTimeout(timer);
      },
    },
    runTimers() {
      for (const [timer, callback] of [...scheduled]) {
        scheduled.delete(timer);
        callback();
      }
    },
  };
}

for (const timing of ["before the held read finishes", "after the held read finishes"]) {
  test(`Back cancels the gallery but the library timer fires ${timing}`, async () => {
    const hass = hassFor();
    addPlaylistSensor(hass);
    const clock = refreshClock();
    const { win, made: [c] } = await cards(hass, [{}], undefined, clock.globals);
    button(c, "tag", { tag: "collection-name" });
    addTag(c);
    tile(c, "a.jpg");
    const held = delayNextWS(hass, "frame_curator/index");
    const loading = c._load();
    await held.requested;
    const indexReads = () => hass.calls.ws.filter(({ type }) => type === "frame_curator/index").length;
    const sync = () => {
      hass.states[librarySyncRegistry().entityId].attributes.items += 1;
      c.hass = hass;
    };

    sync();
    win.fire(gallery("rotation"));
    button(c, "nav-back");
    if (timing.startsWith("before")) clock.runTimers();
    held.release();
    await loading;
    if (timing.startsWith("after")) clock.runTimers();
    await flush();
    const afterBack = indexReads();

    sync();
    clock.runTimers();
    await flush();
    const afterNextSync = indexReads();

    updateCachedCount(c, hass);
    clock.runTimers();
    await flush();
    assert.deepEqual([afterBack, afterNextSync, indexReads()], [3, 4, 5]);
    assert.equal(c._view, "collection-name");
    assert.equal(c._draftText(), "winter, collection-name");
    assert.deepEqual(hass.calls.services, []);
  });
}

for (const timing of ["debounced", "queued behind an active load"]) {
  test(`reattach preserves a library sync ${timing}`, async () => {
    const hass = hassFor();
    addPlaylistSensor(hass);
    const clock = refreshClock();
    const { win, made: [c] } = await cards(hass, [{}], undefined, clock.globals);
    const before = hass.calls.ws.length;
    const indexCalls = () => hass.calls.ws.slice(before).filter(({ type }) => type === "frame_curator/index").length;
    const oldIndex = makeIndex("entryA", { items: ITEMS, tags: TAGS });
    const added = { id: "e.jpg", title: "e", tags: ["new-tag"] };
    const freshIndex = makeIndex("entryA", { items: [...ITEMS, added], tags: [...TAGS, { tag: "new-tag", count: 1 }] });
    const callWS = hass.callWS;
    hass.callWS = async (message) => {
      const result = await callWS(message);
      return message.type === "frame_curator/index" ? freshIndex : result;
    };

    let loading;
    if (timing === "queued behind an active load") {
      loading = delayNextWS(hass, "frame_curator/index");
      c._load();
      await loading.requested;
    }
    const sync = hass.states[librarySyncRegistry().entityId];
    sync.attributes.items += 1;
    c.hass = hass;
    if (loading) win.fire(gallery("collection-name"));
    c.disconnectedCallback();
    updateCachedCount(c, hass); // detached playlist updates cannot displace the library sync
    clock.runTimers();
    loading?.release(oldIndex);
    await flush();
    assert.equal(indexCalls(), loading ? 1 : 0, "no new fetch while detached");

    c.connectedCallback();
    await flush();
    assert.equal(c._nav.cur, null, "the pre-disconnect tap stays canceled");
    win.fire(gallery("new-tag"));
    await flush();
    assert.deepEqual(gridIds(c), ["e.jpg"]);
    assert.equal(c._status, "");
    assert.equal(indexCalls(), loading ? 3 : 2, "the library refresh and later tap each fetch once");
  });
}

const PLAYLIST_SENSOR = "sensor.living_room_frame_playlist";

function addPlaylistSensor(hass) {
  hass.states[PLAYLIST_SENSOR] = {
    entity_id: PLAYLIST_SENSOR, state: "3", attributes: { cached_count: 0 },
  };
}

function updateCachedCount(c, hass) {
  hass.states[PLAYLIST_SENSOR].attributes.cached_count += 1;
  c.hass = hass;
}

for (const timing of ["before disconnect", "while detached", "with the timer elapsed while detached"]) {
  test(`reattach preserves a playlist refresh ${timing}`, async () => {
    const hass = hassFor();
    addPlaylistSensor(hass);
    const clock = refreshClock();
    const { win, made: [c] } = await cards(hass, [{}], undefined, clock.globals);
    const indexCalls = () => hass.calls.ws.filter(({ type }) => type === "frame_curator/index").length;
    const callWS = hass.callWS;
    hass.callWS = async (message) => {
      const result = await callWS(message);
      if (message.type === "frame_curator/index") result.frame.cursor = 2;
      return result;
    };
    const advancePlaylist = () => {
      hass.states[PLAYLIST_SENSOR].attributes.cursor = 2;
      c.hass = hass;
    };

    if (timing !== "while detached") advancePlaylist();
    c.disconnectedCallback();
    if (timing === "while detached") advancePlaylist();
    if (timing === "with the timer elapsed while detached") clock.runTimers();
    await flush();
    assert.equal(indexCalls(), 1, "detached updates do not fetch the index");

    c.connectedCallback();
    await flush();
    assert.equal(indexCalls(), 1, "reattach keeps the playlist debounce");
    clock.runTimers();
    await flush();
    win.fire(action({ open: "current", frame: FRAME_A.media_player }));
    await flush();

    assert.equal(c._lightbox?.id, "b.jpg", "current follows the refreshed cursor without a TV content ID");
    assert.equal(indexCalls(), 2, "the playlist refresh fetches once");
  });
}

for (const timing of ["before an idle tap", "before a tap during a load", "after a tap during a load"]) {
  test(`a gallery uses the refresh queued ${timing}`, async () => {
    const hass = hassFor();
    addPlaylistSensor(hass);
    const clock = refreshClock();
    const { win, made: [c] } = await cards(hass, [{}], undefined, clock.globals);
    const before = hass.calls.ws.length;
    const oldIndex = makeIndex("entryA", { items: ITEMS, tags: TAGS });
    const added = { id: "e.jpg", title: "e", tags: ["new-tag"] };
    const freshIndex = makeIndex("entryA", { items: [...ITEMS, added], tags: [...TAGS, { tag: "new-tag", count: 1 }] });
    const callWS = hass.callWS;
    hass.callWS = async (message) => {
      const result = await callWS(message);
      return message.type === "frame_curator/index" ? freshIndex : result;
    };

    let loading;
    if (timing !== "before an idle tap") {
      loading = delayNextWS(hass, "frame_curator/index");
      c._load();
      await loading.requested;
    }
    if (timing === "after a tap during a load") win.fire(gallery("new-tag"));
    const sync = hass.states[librarySyncRegistry().entityId];
    sync.attributes.items += 1;
    c.hass = hass;
    updateCachedCount(c, hass); // a playlist update must keep the queued library refresh
    if (timing !== "after a tap during a load") win.fire(gallery("new-tag"));
    loading?.release(oldIndex);
    await flush();

    assert.deepEqual(gridIds(c), ["e.jpg"], "the tap sees the new tag without waiting for the debounce timer");
    assert.equal(c._status, "");
    clock.runTimers();
    await flush();
    const indexCalls = hass.calls.ws.slice(before).filter(({ type }) => type === "frame_curator/index");
    assert.equal(indexCalls.length, loading ? 2 : 1, "each active or queued refresh fetches exactly once");
  });
}

for (const timing of ["pending", "elapsed during frame preparation", "newer sync after dispatch"]) {
  const newerSync = timing === "newer sync after dispatch";
  test(newerSync
    ? "a library sync after the queued index request starts still refreshes the gallery"
    : `a queued load uses one post-tap read with the library timer ${timing}`, async () => {
    const hass = hassFor();
    const clock = refreshClock();
    const { win, made: [c] } = await cards(hass, [{}], undefined, clock.globals);
    const first = Promise.withResolvers();
    const firstStarted = Promise.withResolvers();
    const queued = Promise.withResolvers();
    const queuedStarted = Promise.withResolvers();
    const callWS = hass.callWS;
    const reads = [];
    const indexWithMatch = (id) => makeIndex("entryA", { items: [{ id, tags: ["new-tag"] }] });
    hass.callWS = async (request) => {
      if (request.type !== "frame_curator/index") return callWS(request);
      reads.push(request.entry_id);
      if (reads.length === 1) {
        firstStarted.resolve();
        return first.promise;
      }
      if (reads.length === 2) {
        queuedStarted.resolve();
        return queued.promise;
      }
      if (!newerSync) throw new Error("Unexpected duplicate index read");
      return indexWithMatch("f.jpg");
    };
    const sync = () => {
      hass.states[librarySyncRegistry().entityId].attributes.items += 1;
      c.hass = hass;
    };

    reload(c);
    await firstStarted.promise;
    reload(c);
    let resolving;
    if (timing === "elapsed during frame preparation") {
      c._entitiesFor = null;
      resolving = delayNextWS(hass, "config/entity_registry/get_entries");
    }
    sync();
    win.fire(gallery("new-tag"));
    first.resolve(makeIndex("entryA", { items: ITEMS, tags: TAGS }));
    if (resolving) {
      await resolving.requested;
      clock.runTimers();
      resolving.release();
    }
    await queuedStarted.promise;
    if (newerSync) sync();
    queued.resolve(indexWithMatch("e.jpg"));
    await flush();
    clock.runTimers();
    await flush();

    assert.deepEqual(reads, newerSync ? ["entryA", "entryA", "entryA"] : ["entryA", "entryA"],
      "only a sync after the queued read starts needs another request");
    assert.deepEqual(gridIds(c), [newerSync ? "f.jpg" : "e.jpg"]);
    assert.equal(c._status, "");
    assert.deepEqual(hass.calls.services, []);
  });
}

for (const debounce of ["pending", "elapsed"]) {
  test(`a gallery opens after one index reply with playlist debounce ${debounce}`, async () => {
    const hass = hassFor();
    addPlaylistSensor(hass);
    const clock = refreshClock();
    const { win, made: [c] } = await cards(hass, [{}], undefined, clock.globals);
    const before = hass.calls.ws.length;
    const callWS = hass.callWS;
    let updatesLeft = 6;
    hass.callWS = async (message) => {
      const reply = await callWS(message);
      if (message.type === "frame_curator/index" && updatesLeft > 0) {
        updatesLeft -= 1;
        updateCachedCount(c, hass);
        if (debounce === "elapsed") clock.runTimers();
      }
      return reply;
    };
    const indexCalls = () => hass.calls.ws.slice(before).filter(({ type }) => type === "frame_curator/index").length;

    const load = c._load();
    win.fire(gallery("collection-name"));
    await load;
    await flush();

    assert.equal(indexCalls(), 1, "playlist count updates do not delay the gallery with more fetches");
    assert.deepEqual(gridIds(c), ["a.jpg", "d.jpg"]);

    for (let i = 0; i < 5; i += 1) updateCachedCount(c, hass);
    updatesLeft = 0;
    clock.runTimers();
    await flush();
    assert.equal(indexCalls(), 2, "the background refresh still runs once after debounce");
  });
}
