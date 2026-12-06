// 2.1.0: another card opens this card's photo popup with HA's fire-dom-event
// action. HA fires `ll-custom` (bubbles, composed) with the action config as
// `detail`: { action: "fire-dom-event", frame_curator: { open, frame } }.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, FRAME_B, flush, frameRegistry, loadCard, makeHass, makeIndex } from "./helpers.mjs";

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
  { id: "a.jpg", title: "a", tags: [] },
  { id: "b.jpg", title: "b", tags: [] },
  { id: "c.jpg", title: "c", tags: [] },
  { id: "d.jpg", title: "d", tags: [] },
];

function hassFor({ contentId, frames = [FRAME_A] } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const b = frameRegistry(FRAME_B, "parents_frame", "devB");
  const frame = { playlist: ["c.jpg", "a.jpg", "b.jpg"], cursor: 1, favorites: [], on_tv: ["a.jpg", "b.jpg"], on_tv_ids: { "a.jpg": "MY_A", "b.jpg": "MY_B" } };
  return makeHass({
    frames,
    display: { ...a.display, ...b.display },
    full: { ...a.full, ...b.full },
    states: {
      [FRAME_A.media_player]: { entity_id: FRAME_A.media_player, state: "on", attributes: contentId ? { content_id: contentId } : {} },
    },
    indexes: {
      entryA: makeIndex("entryA", { items: ITEMS, frame }),
      entryB: makeIndex("entryB", { items: ITEMS, frame: { playlist: [], cursor: 0 } }),
    },
  });
}

// Cards that share one class (one module), like cards on one dashboard.
async function cards(hass, configs, win = fakeWindow()) {
  const loaded = loadCard({ globals: { window: win } });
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
});

test("two cards for the same frame: only one popup opens", async () => {
  const hass = hassFor({ contentId: "MY_B", frames: [FRAME_A, FRAME_B] });
  const { win, made } = await cards(hass, [{ frame: FRAME_A.media_player }, { frame: FRAME_A.media_player }, { frame: FRAME_B.media_player }]);
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(made.filter((c) => c._lightbox).length, 1);
  // The same action config fired again (HA reuses the object) opens again.
  made.forEach((c) => c._closeLightbox());
  win.fire(action({ open: "current", frame: FRAME_A.media_player }));
  await flush();
  assert.equal(made.filter((c) => c._lightbox).length, 1);
  // A missing frame with several cards is ambiguous: nothing opens.
  made.forEach((c) => c._closeLightbox());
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
  c._closeLightbox();
  win.fire(action({ open: "b.jpg" }));
  await flush();
  assert.deepEqual(c._lbList, ["c.jpg", "a.jpg", "b.jpg"], "a playlist item steps through the play order");
  c._closeLightbox();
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
