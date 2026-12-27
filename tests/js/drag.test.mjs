// Playlist drag to reorder, driven the way a browser drives it.
//
// The events reach the card's shadow-root listeners, in the order and under
// the rules of the HTML drag-and-drop processing model:
//   * mouse: pointerdown, dragstart, then pointercancel at the source (HTML
//     DnD step 10: starting a drag suppresses the pointer stream);
//   * dragenter must be cancelled, or the drop target leaves the card;
//   * drop fires only when the last dragover was cancelled (preventDefault),
//     otherwise the browser shows "no drop" and only dragend fires.

import assert from "node:assert/strict";
import test from "node:test";

import {
  DOMAIN,
  FRAME_A,
  flush,
  frameRegistry,
  librarySyncRegistry,
  makeHass,
  makeIndex,
  mountCard,
  serviceCalls,
} from "./helpers.mjs";

const NAMES = ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"];

async function playlistCard(extra = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const lib = librarySyncRegistry();
  const hass = makeHass({
    frames: [FRAME_A],
    display: { ...a.display, ...lib.display },
    full: { ...a.full, ...lib.full },
    indexes: {
      entryA: makeIndex("entryA", {
        items: NAMES.map((id) => ({ id, title: id, tags: [] })),
        frame: { playlist: NAMES.slice(), cursor: 0, on_tv: [] },
      }),
    },
    ...extra,
  });
  const { card } = await mountCard(hass);
  card._onClick({
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act: "rotation" } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
  return { card, hass };
}

// A target inside the playlist tile drawn at `pos` (the image, or the ⠿ handle).
function inTile(card, pos, { handle = false, name = card._playlist()[pos] } = {}) {
  const tile = { dataset: { pos: String(pos), name } };
  return {
    closest: (s) => (s === ".ptile" ? tile : s === ".handle" ? (handle ? {} : null) : null),
  };
}

class FakeDataTransfer {
  constructor() {
    this.data = {};
    this.effectAllowed = "uninitialized";
    this.dropEffect = "none";
  }
  setData(type, value) {
    this.data[type] = value;
  }
  getData(type) {
    return this.data[type] || "";
  }
  get types() {
    return Object.keys(this.data);
  }
}

function makeEvent(target, extra = {}) {
  return {
    target,
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    ...extra,
  };
}

// Drag the tile at `from` onto the tile at `to` with a mouse, as a browser
// would. `during` runs after the drag has started (e.g. a hass update).
function mouseDrag(card, from, to, during = () => {}) {
  const root = card.shadowRoot;
  const dataTransfer = new FakeDataTransfer();
  const source = inTile(card, from);
  root.dispatch("pointerdown", makeEvent(source, { pointerType: "mouse", clientX: 0, clientY: 0 }));
  const start = root.dispatch("dragstart", makeEvent(source, { dataTransfer }));
  if (start.defaultPrevented) return { dropped: false, reason: "dragstart cancelled" };
  // HTML DnD processing model step 10.
  root.dispatch("pointercancel", makeEvent(source, { pointerType: "mouse" }));
  during();
  const target = inTile(card, to);
  const enter = root.dispatch("dragenter", makeEvent(target, { dataTransfer }));
  if (!enter.defaultPrevented) {
    root.dispatch("dragend", makeEvent(source, { dataTransfer }));
    return { dropped: false, reason: "dragenter not cancelled" };
  }
  let over;
  for (let i = 0; i < 3; i += 1) {
    over = root.dispatch("dragover", makeEvent(target, { dataTransfer }));
  }
  let dropped = false;
  if (over.defaultPrevented && dataTransfer.dropEffect !== "none") {
    root.dispatch("drop", makeEvent(target, { dataTransfer }));
    dropped = true;
  }
  root.dispatch("dragend", makeEvent(source, { dataTransfer }));
  return { dropped, reason: dropped ? "" : "last dragover not cancelled", dataTransfer };
}

test("mouse drag survives the pointercancel that starts every HTML5 drag", async () => {
  const { card, hass } = await playlistCard();

  const result = mouseDrag(card, 1, 3);
  await flush();

  assert.equal(result.dropped, true, result.reason);
  assert.ok(result.dataTransfer.getData("text/plain"), "Firefox needs setData in dragstart");
  assert.deepEqual(
    serviceCalls(hass, DOMAIN, "playlist_move").map((c) => c.data),
    [{ name: "b.jpg", place_of: "d.jpg" }],
  );
  assert.deepEqual(card._playlist(), ["a.jpg", "c.jpg", "d.jpg", "b.jpg", "e.jpg"]);
  assert.equal(card._drag, null);
});

test("a re-render during the drag waits until the drop", async () => {
  const { card, hass } = await playlistCard();
  const before = card.shadowRoot.innerHTML;

  const result = mouseDrag(card, 0, 2, () => {
    // A fill upload moves the playlist sensor; the card re-renders.
    card._index.frame.on_tv = ["a.jpg"];
    card._render();
    assert.equal(card.shadowRoot.innerHTML, before, "the drag source stays in the DOM");
  });
  await flush();

  assert.equal(result.dropped, true, result.reason);
  assert.deepEqual(serviceCalls(hass, DOMAIN, "playlist_move").at(-1).data, { name: "a.jpg", place_of: "c.jpg" });
  assert.notEqual(card.shadowRoot.innerHTML, before, "the deferred render ran");
});

test("a cancelled drag (dropped outside) re-renders and clears the drag", async () => {
  const { card, hass } = await playlistCard();
  const root = card.shadowRoot;
  const dataTransfer = new FakeDataTransfer();
  root.dispatch("dragstart", makeEvent(inTile(card, 0), { dataTransfer }));
  card._render();
  root.dispatch("dragend", makeEvent(inTile(card, 0), { dataTransfer }));
  await flush();
  assert.equal(card._drag, null);
  assert.equal(serviceCalls(hass, DOMAIN, "playlist_move").length, 0);
});

test("touch drag from the handle moves with pointer events", async () => {
  const { card, hass } = await playlistCard();
  const root = card.shadowRoot;

  const down = root.dispatch(
    "pointerdown",
    makeEvent(inTile(card, 4, { handle: true }), { pointerType: "touch", clientX: 1, clientY: 1 }),
  );
  assert.equal(down.defaultPrevented, true, "the handle stops the page from scrolling");
  root.elementFromPoint = () => inTile(card, 0);
  root.dispatch("pointerup", makeEvent(null, { pointerType: "touch", clientX: 5, clientY: 5 }));
  await flush();

  assert.deepEqual(
    serviceCalls(hass, DOMAIN, "playlist_move").map((c) => c.data),
    [{ name: "e.jpg", place_of: "a.jpg" }],
  );
  assert.equal(card._drag, null);

  // A cancelled touch drag clears the drag and moves nothing.
  root.dispatch(
    "pointerdown",
    makeEvent(inTile(card, 2, { handle: true }), { pointerType: "touch", clientX: 1, clientY: 1 }),
  );
  root.dispatch("pointercancel", makeEvent(null, { pointerType: "touch" }));
  assert.equal(card._drag, null);
  root.dispatch("pointerup", makeEvent(null, { pointerType: "touch", clientX: 5, clientY: 5 }));
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "playlist_move").length, 1);
});

// The tiles on the screen are from NAMES; the index is newer.
async function dropAfterChange(kind, from, to, playlist, options = {}) {
  const { card, hass } = await playlistCard(options);
  const root = card.shadowRoot;
  const tile = (pos, extra) => inTile(card, pos, { name: NAMES[pos], ...extra });
  const mouse = kind === "mouse";
  root.dispatch(mouse ? "dragstart" : "pointerdown", makeEvent(tile(from, { handle: !mouse }),
    mouse ? { dataTransfer: new FakeDataTransfer() } : { pointerType: "touch", clientX: 1, clientY: 1 }));
  Object.assign(card._index.frame, { playlist: playlist.slice(), cursor: 0 });
  card._render();
  root.elementFromPoint = () => tile(to);
  root.dispatch(mouse ? "drop" : "pointerup", makeEvent(mouse ? tile(to) : null,
    mouse ? { dataTransfer: new FakeDataTransfer() } : { pointerType: "touch", clientX: 5, clientY: 5 }));
  const shown = card._playlist().slice();
  await flush();
  return { card, shown, moves: serviceCalls(hass, DOMAIN, "playlist_move").map((c) => c.data) };
}

for (const kind of ["mouse", "touch"]) {
  test(`${kind}: a photo takes the place of the photo it was dropped on, also in a newer order`, async () => {
    const { shown, moves, card } = await dropAfterChange(kind, 0, 3, ["b.jpg", "a.jpg", "d.jpg", "e.jpg"]);
    assert.deepEqual(moves, [{ name: "a.jpg", place_of: "d.jpg" }]);
    assert.deepEqual(shown, ["b.jpg", "d.jpg", "a.jpg", "e.jpg"]);
    assert.equal(card._status, "Moved to position 3");
  });

  test(`${kind}: a drop on a photo that left the playlist moves nothing and says so`, async () => {
    const left = ["a.jpg", "b.jpg", "c.jpg", "e.jpg"];
    const { shown, moves, card } = await dropAfterChange(kind, 0, 3, left, {
      service: async ({ service }) => {
        if (service === "playlist_move") throw new Error("'d.jpg' is not in the playlist");
        return { context: {} };
      },
    });
    assert.deepEqual(moves, [{ name: "a.jpg", place_of: "d.jpg" }]);
    assert.deepEqual(shown, left);
    assert.match(card._status, /^Move failed: 'd\.jpg' is not in the playlist/);
  });
}
