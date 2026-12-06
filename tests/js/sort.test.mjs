// 2.1.0: sort options in the All, Favorites and tag views.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, FRAME_B, frameRegistry, makeHass, makeIndex, makeStorage, mountCard } from "./helpers.mjs";

// Names chosen so name order differs from every other order. Ties on purpose:
// m and k share processed_at; p and k share last_shown.
const ITEMS = [
  { id: "m.jpg", title: "m", tags: ["sea"], processed_at: "2026-03-01T00:00:00", last_shown: "2026-05-01T00:00:00+00:00" },
  { id: "k.jpg", title: "k", tags: ["sea"], processed_at: "2026-03-01T00:00:00", last_shown: "2026-06-01T00:00:00+00:00" },
  { id: "z.jpg", title: "z", tags: ["sea"], processed_at: "2026-01-01T00:00:00", last_shown: null },
  { id: "a.jpg", title: "a", tags: [], processed_at: "2026-04-01T00:00:00" }, // no last_shown field
  { id: "p.jpg", title: "p", tags: ["sea"], processed_at: null, last_shown: "2026-06-01T00:00:00+00:00" },
  { id: "b.jpg", title: "b", tags: ["sea"], processed_at: "2026-02-01T00:00:00", last_shown: "2026-04-01T00:00:00+00:00" },
];

async function card(storage = makeStorage(), frames = [FRAME_A], items = ITEMS) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const b = frameRegistry(FRAME_B, "parents_frame", "devB");
  const hass = makeHass({
    frames,
    display: { ...a.display, ...b.display },
    full: { ...a.full, ...b.full },
    indexes: {
      entryA: makeIndex("entryA", { items, frame: { playlist: ["z.jpg", "a.jpg", "m.jpg"], cursor: 0, favorites: ["z.jpg", "b.jpg"] } }),
      entryB: makeIndex("entryB", { items, frame: { playlist: [], cursor: 0, favorites: [] } }),
    },
  });
  const config = frames.length > 1 ? { frame: FRAME_A.media_player } : {};
  const { card: c } = await mountCard(hass, config, { storage });
  return c;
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

function sortTo(c, value) {
  c._onChange({ target: { classList: { contains: (k) => k === "sort" }, value, dataset: {} } });
}

const ids = (c) => c._viewItems().map((i) => i.id);

test("All defaults to newest first; missing added time goes last", async () => {
  const c = await card();
  act(c, "all");
  assert.equal(c._sortFor(), "newest");
  // k and m tie on processed_at: name order breaks it.
  assert.deepEqual(ids(c), ["a.jpg", "k.jpg", "m.jpg", "b.jpg", "z.jpg", "p.jpg"]);
  assert.match(c.shadowRoot.innerHTML, /<select class="sort"[^>]*aria-label="Sort"/);
  assert.match(c.shadowRoot.innerHTML, /<option value="newest" selected>Newest first<\/option>/);
});

test("each sort's order, ties broken by name", async () => {
  const c = await card();
  act(c, "all");
  sortTo(c, "oldest");
  assert.deepEqual(ids(c), ["z.jpg", "b.jpg", "k.jpg", "m.jpg", "a.jpg", "p.jpg"]);
  sortTo(c, "name");
  assert.deepEqual(ids(c), ["a.jpg", "b.jpg", "k.jpg", "m.jpg", "p.jpg", "z.jpg"]);
  sortTo(c, "recent");
  // Newest showing first; k and p tie; never shown (z, and a without the field) last, by name.
  assert.deepEqual(ids(c), ["k.jpg", "p.jpg", "m.jpg", "b.jpg", "a.jpg", "z.jpg"]);
  sortTo(c, "least");
  // Never shown first (by name), then the oldest showing.
  assert.deepEqual(ids(c), ["a.jpg", "z.jpg", "b.jpg", "m.jpg", "k.jpg", "p.jpg"]);
  sortTo(c, "favs");
  // Favourites (z, b) first, each group newest first.
  assert.deepEqual(ids(c), ["b.jpg", "z.jpg", "a.jpg", "k.jpg", "m.jpg", "p.jpg"]);
  sortTo(c, "bogus");
  assert.equal(c._sortFor(), "favs", "an unknown value is ignored");
});

test("Favorites defaults to newest; tag views default to name order (their old order)", async () => {
  const c = await card();
  act(c, "favs");
  assert.equal(c._sortFor(), "newest");
  assert.deepEqual(ids(c), ["b.jpg", "z.jpg"]);
  act(c, "tag", { tag: "sea" });
  assert.equal(c._sortFor(), "name");
  assert.deepEqual(ids(c), ["b.jpg", "k.jpg", "m.jpg", "p.jpg", "z.jpg"]);
});

test("items without processed_at or last_shown (an older index) still sort", async () => {
  const bare = ITEMS.map(({ id, title, tags }) => ({ id, title, tags, processed_at: undefined }));
  const c = await card(makeStorage(), [FRAME_A], bare);
  act(c, "all");
  for (const sort of ["newest", "oldest", "recent", "least", "favs"]) {
    sortTo(c, sort);
    assert.equal(ids(c).length, 6, sort);
  }
  sortTo(c, "newest");
  assert.deepEqual(ids(c), ["a.jpg", "b.jpg", "k.jpg", "m.jpg", "p.jpg", "z.jpg"], "all missing: name order");
});

test("the choice is remembered per view kind and per frame", async () => {
  const storage = makeStorage();
  const c = await card(storage, [FRAME_A, FRAME_B]);
  act(c, "all");
  sortTo(c, "least");
  act(c, "tag", { tag: "sea" });
  sortTo(c, "recent");
  act(c, "favs");
  assert.equal(c._sortFor(), "newest", "Favorites has its own choice");
  const saved = JSON.parse(storage.getItem("frame_curator.sort.v1:entryA"));
  assert.deepEqual(saved, { all: "least", tag: "recent" });
  assert.equal(storage.getItem("frame_curator.sort.v1:entryB"), null);

  // A new card for the same frame reads it back; another tag view shares "tag".
  const again = await card(storage, [FRAME_A, FRAME_B]);
  act(again, "all");
  assert.equal(again._sortFor(), "least");
  act(again, "tag", { tag: "anything" });
  assert.equal(again._sortFor(), "recent");
});

test("Current rotation keeps play order and shows no sort control", async () => {
  const c = await card();
  act(c, "rotation");
  assert.deepEqual(ids(c), ["z.jpg", "a.jpg", "m.jpg"]);
  assert.doesNotMatch(c.shadowRoot.innerHTML, /class="sort"/);
});

test("popup previous/next follows the sort", async () => {
  const c = await card();
  act(c, "all");
  sortTo(c, "name");
  c._onClick({ target: { closest: (s) => (s === ".tile" ? { dataset: { id: "k.jpg" } } : null), classList: { contains: () => false }, dataset: {} } });
  act(c, "lb-next");
  assert.equal(c._lightbox.id, "m.jpg");
  act(c, "lb-prev");
  act(c, "lb-prev");
  assert.equal(c._lightbox.id, "b.jpg");
});

test("the sort applies to the whole list before paging", async () => {
  const many = [];
  for (let i = 0; i < 150; i += 1) {
    const day = String(1 + (i % 28)).padStart(2, "0");
    const month = String(1 + Math.floor(i / 28)).padStart(2, "0");
    many.push({ id: `img${String(i).padStart(3, "0")}.jpg`, title: `img${i}`, tags: [], processed_at: `2026-${month}-${day}T00:00:00` });
  }
  const c = await card(makeStorage(), [FRAME_A], many);
  act(c, "all");
  const html = c._grid(c._viewItems(), c._visible);
  const first = /data-id="([^"]+)"/.exec(html)[1];
  assert.equal(first, "img149.jpg", "the newest of all 150 heads page 1");
  assert.equal(c._viewItems().length, 150);
});
