// The playlist view, the popup's playlist actions and the ⚙ settings panel.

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

function oneFrameHass(extra = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const lib = librarySyncRegistry();
  return {
    a,
    lib,
    hass: makeHass({
      frames: [FRAME_A],
      display: { ...a.display, ...lib.display },
      full: { ...a.full, ...lib.full },
      indexes: { entryA: makeIndex("entryA") },
      ...extra,
    }),
  };
}

// A click on a button carrying data-act (and optional data-* fields).
function click(card, act, dataset = {}) {
  const button = { dataset: { act, ...dataset } };
  card._onClick({
    target: {
      closest: (selector) => (selector === "button[data-act]" ? button : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

// A drag event whose target sits inside the playlist tile at `pos`.
function tileEvent(card, pos, extra = {}) {
  const name = card._playlist()[pos];
  const tile = { dataset: { pos: String(pos), name } };
  const handle = { dataset: {} };
  return {
    target: {
      closest: (selector) => (selector === ".ptile" ? tile : selector === ".handle" ? handle : null),
    },
    preventDefault() {},
    dataTransfer: { setData() {}, effectAllowed: "", dropEffect: "" },
    ...extra,
  };
}

const PLAYLIST_ITEMS = [
  { id: "a.jpg", title: "a", tags: ["summer"], cached: true },
  { id: "b.jpg", title: "b", tags: ["winter"], cached: false },
  { id: "c.jpg", title: "c <i>", tags: ["snow"], cached: true },
  { id: "d.jpg", title: "d", tags: ["snow"], cached: false },
];

test("playlist view shows play order and current marker", async () => {
  const { hass } = oneFrameHass({
    indexes: {
      entryA: makeIndex("entryA", {
        items: PLAYLIST_ITEMS,
        frame: { playlist: ["c.jpg", "a.jpg", "b.jpg"], cursor: 1, on_tv: ["a.jpg"] },
      }),
    },
  });
  const { card } = await mountCard(hass);

  click(card, "rotation");
  const html = card.shadowRoot.innerHTML;
  const tiles = [...html.matchAll(/<div class="tile ptile([^"]*)" data-id="([^"]+)" data-pos="(\d+)"/g)];
  assert.deepEqual(tiles.map((m) => [m[2], m[3]]), [["c.jpg", "0"], ["a.jpg", "1"], ["b.jpg", "2"]]);
  assert.deepEqual(tiles.map((m) => m[1]), ["", "", ""]);
  // One status chip: a.jpg is on the TV (Cached TV wins over cached), c.jpg
  // is cached on HA only, b.jpg is neither. Now marks the current item only.
  const tileHtml = Object.fromEntries(
    html.split('<div class="tile ptile').slice(1).map((chunk) => [chunk.match(/data-id="([^"]+)"/)[1], chunk]),
  );
  assert.match(tileHtml["a.jpg"], /class="badge tv"[^>]*>Cached TV</);
  assert.doesNotMatch(tileHtml["a.jpg"], /Cached HA/);
  assert.match(tileHtml["c.jpg"], /class="badge cached"[^>]*>Cached HA</);
  assert.doesNotMatch(tileHtml["c.jpg"], /Cached TV/);
  assert.doesNotMatch(tileHtml["b.jpg"], /class="badge (tv|cached)"/);
  assert.doesNotMatch(html, />on TV<|>cached</);
  assert.match(tileHtml["a.jpg"], /class="badge now">Now</);
  assert.doesNotMatch(tileHtml["c.jpg"], /badge now/);
  // Layout: top row pos · Now · handle; bottom row ♡ · chip · ▣.
  assert.match(tileHtml["a.jpg"], /<div class="thead">\s*<span class="pos">2<\/span>\s*<span class="tmid"><span class="badge now">Now<\/span><\/span>\s*<span class="handle"/);
  assert.match(tileHtml["a.jpg"], /<div class="tfoot"><button class="ov fav[^]*?<\/button><span class="tmid"><span class="badge tv"[^>]*>Cached TV<\/span><\/span><button class="ov tv"/);
  // Titles are escaped.
  assert.match(html, /c &lt;i&gt;/);
  assert.doesNotMatch(html, /c <i>/);
  // Header buttons.
  assert.match(html, /data-act="pl-previous"/);
  assert.match(html, /data-act="pl-next"/);
  assert.match(html, /data-act="pl-shuffle"/);
});

test("library views use the same status chips", async () => {
  const { hass } = oneFrameHass({
    indexes: {
      entryA: makeIndex("entryA", {
        items: PLAYLIST_ITEMS,
        frame: { playlist: ["c.jpg", "a.jpg"], cursor: 1, on_tv: ["a.jpg", "b.jpg"] },
      }),
    },
  });
  const { card } = await mountCard(hass);
  click(card, "all");
  const html = card.shadowRoot.innerHTML;
  const tileHtml = Object.fromEntries(
    html.split('<div class="tile" ').slice(1).map((chunk) => [chunk.match(/data-id="([^"]+)"/)[1], chunk]),
  );
  // b.jpg is on the TV though not cached on HA; d.jpg is neither.
  assert.match(tileHtml["a.jpg"], />Cached TV</);
  assert.match(tileHtml["b.jpg"], />Cached TV</);
  assert.match(tileHtml["c.jpg"], />Cached HA</);
  assert.doesNotMatch(tileHtml["d.jpg"], /class="badge (tv|cached)"/);
  // Now marks the playlist item at the cursor (a.jpg).
  assert.match(tileHtml["a.jpg"], /class="badge now">Now</);
  assert.doesNotMatch(tileHtml["c.jpg"], /badge now/);
  assert.match(tileHtml["d.jpg"], /<div class="tfoot"><button class="ov fav/);
});

test("next previous shuffle buttons call services", async () => {
  const { hass } = oneFrameHass();
  const { card } = await mountCard(hass);
  click(card, "rotation");

  click(card, "pl-previous");
  click(card, "pl-next");
  click(card, "pl-shuffle");
  await flush();

  const ours = hass.calls.services.filter((c) => c.domain === DOMAIN);
  assert.deepEqual(ours.map((c) => [c.service, c.data, c.target]), [
    ["playlist_previous", {}, { entity_id: FRAME_A.media_player }],
    ["playlist_next", {}, { entity_id: FRAME_A.media_player }],
    ["playlist_shuffle", {}, { entity_id: FRAME_A.media_player }],
  ]);
});

test("drop calls playlist_move with the photo it was dropped on", async () => {
  const names = Array.from({ length: 130 }, (_, i) => `p${String(i).padStart(3, "0")}.jpg`);
  const { hass } = oneFrameHass({
    indexes: {
      entryA: makeIndex("entryA", {
        items: names.map((id) => ({ id, title: id, tags: [] })),
        frame: { playlist: names, cursor: 0, on_tv: [] },
      }),
    },
  });
  const { card } = await mountCard(hass);
  click(card, "rotation");
  // The first page holds 60; the second page renders absolute positions.
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-pos="75"/);
  click(card, "more");
  assert.match(card.shadowRoot.innerHTML, /data-pos="75"/);

  card._onDragStart(tileEvent(card, 3));
  card._onDrop(tileEvent(card, 75));
  await flush();

  const moves = serviceCalls(hass, DOMAIN, "playlist_move");
  assert.deepEqual(moves.map((c) => [c.data, c.target]), [
    [{ name: "p003.jpg", place_of: "p075.jpg" }, { entity_id: FRAME_A.media_player }],
  ]);
  // The local order follows at once.
  assert.equal(card._playlist()[75], "p003.jpg");

  // Touch: pointer down on a handle, pointer up over another tile.
  const before = card._playlist().slice();
  card._onPointerDown({ ...tileEvent(card, 10), pointerType: "touch", clientX: 1, clientY: 1 });
  card.shadowRoot.elementFromPoint = () => tileEvent(card, 2).target;
  card._onPointerUp({ pointerType: "touch", clientX: 5, clientY: 5, preventDefault() {} });
  await flush();
  assert.deepEqual(serviceCalls(hass, DOMAIN, "playlist_move").at(-1).data, { name: before[10], place_of: before[2] });

  // A drop onto the dragged tile itself does nothing.
  const count = serviceCalls(hass, DOMAIN, "playlist_move").length;
  card._onDragStart(tileEvent(card, 4));
  card._onDrop(tileEvent(card, 4));
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "playlist_move").length, count);
});

test("play next and move to end call services", async () => {
  const { hass } = oneFrameHass({
    indexes: {
      entryA: makeIndex("entryA", {
        frame: { playlist: ["b.jpg", "c.jpg"], cursor: 0, on_tv: ["b.jpg"] },
      }),
    },
  });
  const { card } = await mountCard(hass);
  const member = card._index.items.find((i) => i.id === "c.jpg");
  const outsider = card._index.items.find((i) => i.id === "a.jpg");

  card._lightbox = member;
  const memberHtml = card._lightboxHtml();
  assert.match(memberHtml, /data-act="pl-play-next" data-id="c\.jpg"/);
  assert.match(memberHtml, /data-act="pl-to-end" data-id="c\.jpg"/);
  assert.match(memberHtml, /data-act="tv" data-id="c\.jpg" title="Show now" aria-label="Show now">/);
  card._lightbox = outsider;
  const outsiderHtml = card._lightboxHtml();
  assert.doesNotMatch(outsiderHtml, /pl-play-next/);
  assert.doesNotMatch(outsiderHtml, /pl-to-end/);
  assert.match(outsiderHtml, /data-act="tv" data-id="a\.jpg"/);
  card._lightbox = null;

  click(card, "pl-play-next", { id: "c.jpg" });
  click(card, "pl-to-end", { id: "c.jpg" });
  click(card, "tv", { id: "c.jpg" });
  await flush();

  const ours = hass.calls.services.filter((c) => c.domain === DOMAIN);
  assert.deepEqual(ours.map((c) => [c.service, c.data, c.target]), [
    ["playlist_play_next", { name: "c.jpg" }, { entity_id: FRAME_A.media_player }],
    ["playlist_move_to_end", { name: "c.jpg" }, { entity_id: FRAME_A.media_player }],
    ["show_now", { name: "c.jpg" }, { entity_id: FRAME_A.media_player }],
  ]);
});

test("settings panel binds to resolved entities", async () => {
  const { hass, a } = oneFrameHass();
  hass.states[a.ids.slideshow_enabled] = { state: "on", attributes: {} };
  hass.states[a.ids.slideshow_interval] = { state: "45", attributes: { min: 1, max: 1440, step: 1 } };
  hass.states[a.ids.matte_style] = { state: "none", attributes: { options: ["none", "modern <x>"] } };
  hass.states[a.ids.matte_color] = { state: "black", attributes: { options: ["black", "warm"] } };
  hass.states[a.ids.art_brightness] = { state: "5", attributes: { min: 1, max: 10, step: 1 } };
  hass.states[a.ids.tv_window] = { state: "20", attributes: { min: 1, max: 200, step: 1 } };
  hass.states[a.ids.ha_window] = { state: "50", attributes: { min: 0, max: 500, step: 1 } };
  hass.states[a.ids.trim_tv] = { state: "unknown", attributes: {} };
  const { card } = await mountCard(hass);

  click(card, "builder");
  let html = card.shadowRoot.innerHTML;
  assert.match(html, /<input type="checkbox" role="switch" data-set="slideshow_enabled" checked/);
  assert.match(html, /<input type="number" data-set="slideshow_interval"[^>]*value="45"/);
  assert.match(html, /data-set="matte_style"[^>]*>.*<option value="none" selected>none<\/option>/s);
  assert.match(html, /<option value="modern &lt;x&gt;">modern &lt;x&gt;<\/option>/);
  assert.match(html, /data-set="matte_color"/);
  assert.match(html, /data-set="art_brightness"[^>]*value="5"/);
  assert.match(html, /data-set="tv_window"[^>]*value="20"/);
  assert.match(html, /data-set="ha_window"[^>]*value="50"/);
  assert.match(html, /data-act="press" data-key="trim_tv"/);

  const change = (key, props) => card._onChange({ target: { dataset: { set: key }, ...props } });
  change("slideshow_enabled", { type: "checkbox", checked: false });
  change("slideshow_interval", { type: "number", value: "240" });
  change("matte_style", { tagName: "SELECT", value: "modern <x>" });
  change("matte_color", { tagName: "SELECT", value: "warm" });
  change("art_brightness", { type: "range", value: "7" });
  change("tv_window", { type: "number", value: "30" });
  change("ha_window", { type: "number", value: "60" });
  click(card, "press", { key: "trim_tv" });
  await flush();

  const calls = hass.calls.services.filter((c) => c.domain !== DOMAIN);
  assert.deepEqual(calls.map((c) => [c.domain, c.service, c.data, c.target]), [
    ["switch", "turn_off", {}, { entity_id: a.ids.slideshow_enabled }],
    ["number", "set_value", { value: 240 }, { entity_id: a.ids.slideshow_interval }],
    ["select", "select_option", { option: "modern <x>" }, { entity_id: a.ids.matte_style }],
    ["select", "select_option", { option: "warm" }, { entity_id: a.ids.matte_color }],
    ["number", "set_value", { value: 7 }, { entity_id: a.ids.art_brightness }],
    ["number", "set_value", { value: 30 }, { entity_id: a.ids.tv_window }],
    ["number", "set_value", { value: 60 }, { entity_id: a.ids.ha_window }],
    ["button", "press", {}, { entity_id: a.ids.trim_tv }],
  ]);

  // Live: a state change re-renders the open panel.
  hass.states = { ...hass.states, [a.ids.slideshow_enabled]: { state: "off", attributes: {} } };
  card.hass = hass;
  html = card.shadowRoot.innerHTML;
  assert.match(html, /<input type="checkbox" role="switch" data-set="slideshow_enabled" >/);
});

test("settings do not re-render while editing", async () => {
  const { hass, a } = oneFrameHass();
  hass.states[a.ids.tv_window] = { state: "20", attributes: { min: 1, max: 200, step: 1 } };
  hass.states[a.ids.ha_window] = { state: "50", attributes: { min: 0, max: 500, step: 1 } };
  const { card } = await mountCard(hass);
  click(card, "builder");
  assert.match(card.shadowRoot.innerHTML, /data-set="tv_window"[^>]*value="20"/);

  // The user is typing in tv_window when hass changes ha_window.
  const editing = { dataset: { set: "tv_window" }, type: "number", value: "3" };
  card.shadowRoot.activeElement = editing;
  hass.states = { ...hass.states, [a.ids.ha_window]: { state: "70", attributes: { min: 0, max: 500, step: 1 } } };
  card.hass = hass;
  assert.match(card.shadowRoot.innerHTML, /data-set="ha_window"[^>]*value="50"/, "no re-render while editing");

  // Focus moving to another settings control keeps waiting.
  card._settingsEditDone({ type: "focusout", target: editing, relatedTarget: { dataset: { set: "ha_window" } } });
  assert.match(card.shadowRoot.innerHTML, /data-set="ha_window"[^>]*value="50"/);

  // The edit's change catches up.
  card._onChange({ type: "change", target: editing });
  card._settingsEditDone({ type: "change", target: editing });
  assert.match(card.shadowRoot.innerHTML, /data-set="ha_window"[^>]*value="70"/);

  // Leaving the control (blur) also catches up.
  card.shadowRoot.activeElement = editing;
  hass.states = { ...hass.states, [a.ids.ha_window]: { state: "80", attributes: { min: 0, max: 500, step: 1 } } };
  card.hass = hass;
  assert.match(card.shadowRoot.innerHTML, /data-set="ha_window"[^>]*value="70"/);
  card.shadowRoot.activeElement = null;
  card._settingsEditDone({ type: "focusout", target: editing, relatedTarget: null });
  assert.match(card.shadowRoot.innerHTML, /data-set="ha_window"[^>]*value="80"/);

  // Not editing: live as before. The playlist buttons are part of the signature.
  const sig = card._settingsSignature();
  for (const key of ["previous", "next", "shuffle", "trim_tv"]) assert.match(sig, new RegExp(`(^|\\|)${key}:`));
});

test("not_found re-resolves the frame", async () => {
  const moved = { ...FRAME_A, entry_id: "entryA2" };
  const { hass } = oneFrameHass({ indexes: { entryA2: makeIndex("entryA2") } });
  const { card } = await mountCard(hass);
  // entryA is gone (the frame was re-added under a new entry).
  assert.ok(card._error);
  assert.equal(card._frame, null);
  assert.equal(card._frames, null);
  assert.equal(card._entitiesFor, null);

  hass.frames = [moved];
  const original = hass.callWS.bind(hass);
  hass.callWS = async (msg) => (msg.type === `${DOMAIN}/frames` ? (hass.calls.ws.push(msg), [moved]) : original(msg));
  card._retryAt = 0;
  card.hass = hass;
  await flush();

  const indexCalls = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`);
  assert.equal(indexCalls.at(-1).entry_id, "entryA2");
  assert.equal(card._error, null);
  assert.equal(card._frame.entry_id, "entryA2");
});

test("config error retries with backoff", async () => {
  let frames = [];
  const { hass } = oneFrameHass();
  const original = hass.callWS.bind(hass);
  hass.callWS = async (msg) => {
    if (msg.type === `${DOMAIN}/frames`) {
      hass.calls.ws.push(msg);
      return frames;
    }
    return original(msg);
  };
  const frameCalls = () => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/frames`).length;
  const { card } = await mountCard(hass);
  assert.match(card.shadowRoot.innerHTML, /No Frame Curator frame is loaded\..*Settings → Devices &amp; services/);
  const first = frameCalls();
  const delay = () => card._retryAt - Date.now();
  assert.ok(delay() > 1000 && delay() <= 2000, `first delay ${delay()}`);

  // Before the delay: no retry.
  card.hass = hass;
  await flush();
  assert.equal(frameCalls(), first);

  // Delays grow 2 s, 5 s, 15 s, 30 s, then 60 s.
  const seen = [];
  for (let i = 0; i < 5; i += 1) {
    card._retryAt = 0;
    card.hass = hass;
    await flush();
    seen.push(Math.round(delay() / 1000));
  }
  assert.deepEqual(seen, [5, 15, 30, 60, 60]);
  assert.equal(frameCalls(), first + 5);

  // The frame loads after the card: the next retry pins it.
  frames = [FRAME_A];
  card._retryAt = 0;
  card.hass = hass;
  await flush();
  assert.equal(card._configError, null);
  assert.ok(card._index);
  assert.match(card.shadowRoot.innerHTML, /<span class="lbl">All<\/span><span class="c">3<\/span>/);
});

test("failed favourite reverts", async () => {
  const { hass } = oneFrameHass({
    service({ service }) {
      if (service === "toggle_favorite") throw { code: "home_assistant_error", message: "boom" };
      return { context: {} };
    },
  });
  const { card } = await mountCard(hass);
  const item = card._index.items.find((i) => i.id === "a.jpg");

  card._toggleFav(item);
  assert.equal(item.fav, true);
  await flush();

  assert.equal(item.fav, false);
  assert.deepEqual(card._index.frame.favorites, ["c.jpg"]);
  const html = card.shadowRoot.innerHTML;
  assert.match(html, /<span class="lbl">Favorites<\/span><span class="c">1<\/span>/);
  assert.match(html, /Favorite failed: boom/);
});

test("group without a plus tag names the rule error with a period", async () => {
  const { hass } = oneFrameHass();
  const { card } = await mountCard(hass);
  card._loadDraft("-snow");
  await card._applyBuilder();
  assert.equal(card._applyError, "Group 1 needs at least one + tag or favorites.");
  assert.equal(typeof card._escText, "undefined");
});
