// The card is pinned to one frame and reads the integration's index.

import assert from "node:assert/strict";
import test from "node:test";

import {
  DOMAIN,
  FRAME_A,
  FRAME_B,
  flush,
  frameRegistry,
  librarySyncRegistry,
  makeHass,
  makeIndex,
  makeStorage,
  mountCard,
  serviceCalls,
} from "./helpers.mjs";

function twoFrameHass(extra = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const b = frameRegistry(FRAME_B, "parents_frame", "devB");
  const lib = librarySyncRegistry();
  return {
    a,
    b,
    lib,
    hass: makeHass({
      frames: [FRAME_A, FRAME_B],
      display: { ...a.display, ...b.display, ...lib.display },
      full: { ...a.full, ...b.full, ...lib.full },
      indexes: { entryA: makeIndex("entryA"), entryB: makeIndex("entryB") },
      ...extra,
    }),
  };
}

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

test("missing frame with two frames shows config error", async () => {
  const { hass } = twoFrameHass();
  const { card } = await mountCard(hass);

  const html = card.shadowRoot.innerHTML;
  assert.match(
    html,
    /Set &quot;frame:&quot; to one of: media_player\.living_room_frame, media_player\.parents_frame/,
  );
  assert.doesNotMatch(html, /class="chip/);
  assert.doesNotMatch(html, /data-act="builder"/);
  assert.equal(hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length, 0);
});

test("configured frame picks that frame among several", async () => {
  const { hass } = twoFrameHass();
  const { card } = await mountCard(hass, { frame: "media_player.parents_frame" });

  const indexCalls = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`);
  assert.deepEqual(indexCalls.map((m) => m.entry_id), ["entryB"]);
  assert.doesNotMatch(card.shadowRoot.innerHTML, /Set (&quot;|")frame:/);
});

test("unknown frame names the loaded frames", async () => {
  const { hass } = twoFrameHass();
  const { card } = await mountCard(hass, { frame: "media_player.kitchen_frame" });

  assert.match(card.shadowRoot.innerHTML, /media_player\.kitchen_frame/);
  assert.match(card.shadowRoot.innerHTML, /media_player\.living_room_frame, media_player\.parents_frame/);
});

test("single frame needs no config", async () => {
  const { hass } = oneFrameHass();
  const { card } = await mountCard(hass);

  const indexCalls = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`);
  assert.deepEqual(indexCalls, [{ type: `${DOMAIN}/index`, entry_id: "entryA" }]);
  const html = card.shadowRoot.innerHTML;
  assert.match(html, /<h1 class="card-header">Art Library<\/h1>/);
  assert.match(html, /<span class="lbl">All<\/span><span class="c">3<\/span>/);
  assert.match(html, /<span class="lbl">Favorites<\/span><span class="c">1<\/span>/);
  // A one-item playlist still gets the chip: no 3-match minimum.
  assert.match(html, /<span class="lbl">Current Rotation<\/span><span class="c">1<\/span>/);
});

test("current rotation view lists the playlist in play order", async () => {
  const { hass } = oneFrameHass({
    indexes: { entryA: makeIndex("entryA", { frame: { playlist: ["c.jpg", "a.jpg"] } }) },
  });
  const { card } = await mountCard(hass);

  card._view = card.constructor.ROTATION_VIEW;
  assert.deepEqual(card._viewItems().map((i) => i.id), ["c.jpg", "a.jpg"]);
  card._view = card.constructor.FAV_VIEW;
  assert.deepEqual(card._viewItems().map((i) => i.id), ["c.jpg"]);
});

test("entity ids resolve from device", async () => {
  const { hass, b, lib } = twoFrameHass();
  const { card } = await mountCard(hass, { frame: "media_player.parents_frame" });

  assert.equal(card._entities.rotation_rule, b.ids.rotation_rule);
  assert.equal(card._entities.playlist, b.ids.playlist);
  assert.equal(card._entities.next, b.ids.next);
  assert.equal(card._entities.previous, b.ids.previous);
  assert.equal(card._entities.shuffle, b.ids.shuffle);
  assert.equal(card._entities.tv_window, b.ids.tv_window);
  assert.equal(card._entities.ha_window, b.ids.ha_window);
  assert.equal(card._entities.slideshow_enabled, b.ids.slideshow_enabled);
  assert.equal(card._entities.slideshow_interval, b.ids.slideshow_interval);
  assert.equal(card._entities.matte_style, b.ids.matte_style);
  assert.equal(card._entities.matte_color, b.ids.matte_color);
  assert.equal(card._entities.art_brightness, b.ids.art_brightness);
  assert.equal(card._entities.library_sync, lib.entityId);
  // One registry lookup, only for this integration's entities.
  const lookups = hass.calls.ws.filter((m) => m.type === "config/entity_registry/get_entries");
  assert.equal(lookups.length, 1);
  assert.ok(lookups[0].entity_ids.every((id) => hass.entities[id].platform === DOMAIN));
});

test("entity ids fall back to the media player's device", async () => {
  const { hass, a } = twoFrameHass({
    getEntries() {
      throw { code: "unknown_command", message: "Unknown command." };
    },
  });
  const { card } = await mountCard(hass, { frame: FRAME_A.media_player });

  assert.equal(card._entities.rotation_rule, a.ids.rotation_rule);
  assert.equal(card._entities.playlist, a.ids.playlist);
  assert.equal(card._entities.next, a.ids.next);
  // 3.1 entity IDs.
  assert.equal(card._entities.slideshow_enabled, a.ids.slideshow_enabled);
  assert.equal(card._entities.slideshow_interval, a.ids.slideshow_interval);
  assert.equal(card._entities.tv_window, a.ids.tv_window);
  assert.equal(card._entities.ha_window, a.ids.ha_window);
});

test("entity id fallback still matches the pre-3.1 entity IDs", async () => {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const old = {
    slideshow_enabled: "switch.living_room_frame_slideshow_enabled",
    slideshow_interval: "number.living_room_frame_slideshow_interval",
    tv_window: "number.living_room_frame_tv_window",
    ha_window: "number.living_room_frame_ha_window",
  };
  const display = { ...a.display };
  for (const key of Object.keys(old)) delete display[a.ids[key]];
  for (const id of Object.values(old)) display[id] = { entity_id: id, platform: DOMAIN, device_id: "devA" };
  const hass = makeHass({
    display,
    indexes: { entryA: makeIndex("entryA") },
    getEntries() {
      throw { code: "unknown_command", message: "Unknown command." };
    },
  });
  const { card } = await mountCard(hass, { frame: FRAME_A.media_player });

  for (const [key, id] of Object.entries(old)) assert.equal(card._entities[key], id, key);
});

test("apply calls set_rule and shows success", async () => {
  let applied = false;
  const before = makeIndex("entryA");
  // The reloaded playlist differs from the response count: the notice must
  // use the response, not the reload.
  const after = makeIndex("entryA", {
    frame: { rule: "summer, favorites", playlist: ["a.jpg", "c.jpg", "b.jpg"] },
  });
  const { hass } = oneFrameHass({
    service({ service }) {
      if (service !== "set_rule") return { context: {} };
      applied = true;
      return { context: {}, response: { error: null, count: 2 } };
    },
    indexes: { entryA: () => JSON.parse(JSON.stringify(applied ? after : before)) },
  });
  const { card } = await mountCard(hass);

  card._openLightbox(card._index.items[0]);
  card._groups = [
    { inc: new Set(["summer"]), exc: new Set(), fav: false, favExc: false },
    { inc: new Set(), exc: new Set(), fav: true, favExc: false },
  ];
  card._builderLoaded = true;

  await card._applyBuilder();
  await flush();

  const calls = serviceCalls(hass, DOMAIN, "set_rule");
  assert.deepEqual(calls.map((c) => [c.data, c.target, c.returnResponse]), [
    [{ rule: "summer, favorites" }, { entity_id: FRAME_A.media_player }, true],
  ]);
  assert.equal(serviceCalls(hass, "text").length, 0, "the rule entity is not written directly");
  assert.equal(serviceCalls(hass, "input_text").length, 0);
  assert.equal(hass.calls.services.filter((c) => c.service === "apply_selection").length, 0);
  assert.ok(card._lightbox, "the popup stays open");
  const html = card.shadowRoot.innerHTML;
  assert.match(html, /class="ok"[^>]*>Applied: 2 artworks in the rotation</);
  assert.doesNotMatch(html, /class="warn" style/);
});

test("apply error keeps popup with red notice", async () => {
  const { hass } = oneFrameHass({
    service({ service }) {
      if (service === "set_rule") {
        return { context: {}, response: { error: "No artwork matches the rule.", count: 0 } };
      }
      return { context: {} };
    },
  });
  const { card } = await mountCard(hass);
  card._openLightbox(card._index.items[0]);
  card._groups = [{ inc: new Set(["nothing"]), exc: new Set(), fav: false, favExc: false }];
  card._builderLoaded = true;

  await card._applyBuilder();
  await flush();

  assert.equal(serviceCalls(hass, DOMAIN, "set_rule").length, 1);
  assert.equal(serviceCalls(hass, "text").length, 0);
  assert.ok(card._lightbox, "the popup stays open");
  assert.equal(card._applyOk, "");
  assert.match(card.shadowRoot.innerHTML, /class="warn" style="margin:6px 0">No artwork matches the rule\.</);
  assert.equal(card._applying, false);
});

test("apply shows a rejected set_rule call in red", async () => {
  const { hass } = oneFrameHass({
    service({ service }) {
      if (service === "set_rule") throw { code: "service_validation_error", message: "The Samsung Frame playlist is not ready" };
      return { context: {} };
    },
  });
  const { card } = await mountCard(hass);
  card._openLightbox(card._index.items[0]);
  card._groups = [{ inc: new Set(["summer"]), exc: new Set(), fav: false, favExc: false }];
  card._builderLoaded = true;

  await card._applyBuilder();

  assert.ok(card._lightbox);
  assert.match(card.shadowRoot.innerHTML, /class="warn" style="margin:6px 0">The Samsung Frame playlist is not ready</);
});

test("favorite and send use name", async () => {
  const { hass } = oneFrameHass();
  const { card } = await mountCard(hass);
  const item = card._index.items.find((i) => i.id === "a.jpg");
  assert.equal(item.fav, false);

  card._toggleFav(item);
  card._sendToTv(item);
  await flush();

  const fav = serviceCalls(hass, DOMAIN, "toggle_favorite");
  assert.deepEqual(fav.map((c) => [c.data, c.target]), [
    [{ name: "a.jpg" }, { entity_id: FRAME_A.media_player }],
  ]);
  const show = serviceCalls(hass, DOMAIN, "show_now");
  assert.deepEqual(show.map((c) => [c.data, c.target]), [
    [{ name: "a.jpg" }, { entity_id: FRAME_A.media_player }],
  ]);
  assert.equal(serviceCalls(hass, DOMAIN, "upload_art").length, 0);
  assert.equal(item.fav, true);
  assert.match(card.shadowRoot.innerHTML, /<span class="lbl">Favorites<\/span><span class="c">2<\/span>/);
});

test("cache key includes the frame entry id", async () => {
  const storage = makeStorage();
  const { hass } = twoFrameHass();
  const { card } = await mountCard(hass, { frame: "media_player.parents_frame" }, { storage });

  assert.match(card._cacheKey(), /entryB/);
  assert.ok(storage.data.has(card._cacheKey()));
  assert.ok([...storage.data.keys()].every((key) => !key.includes("entryA")));
});

test("a cached index from before 3.4.0 (no pid, or the v2 key) is not painted", async () => {
  const storage = makeStorage();
  const { hass } = oneFrameHass();
  const { card } = await mountCard(hass, {}, { storage });
  const key = card._cacheKey();
  assert.match(key, /^frame_curator\.index\.v3:/);
  const index = JSON.parse(storage.getItem(key));
  const withPid = { ...index, items: index.items.map((item, i) => ({ ...item, pid: `0000000${i}` })) };
  const noPid = { ...index, items: index.items.map(({ pid, ...item }) => item) };

  storage.setItem(key, JSON.stringify(withPid));
  assert.ok(card._readCache(), "control: an index with pids is used");
  storage.setItem(key, JSON.stringify(noPid));
  assert.equal(card._readCache(), null, "an index without pid is not used");
  // One item without a pid is enough to refuse it.
  storage.setItem(key, JSON.stringify({ ...withPid, items: [...withPid.items, noPid.items[0]] }));
  assert.equal(card._readCache(), null);
  // The 3.3.x key is never read.
  storage.removeItem(key);
  storage.setItem(key.replace(".v3:", ".v2:"), JSON.stringify(withPid));
  assert.equal(card._readCache(), null);
});

test("old config keys are ignored", async () => {
  const { hass } = oneFrameHass();
  const { card } = await mountCard(hass, {
    rule_entity: "input_text.frame_art_rule",
    include_entity: "input_text.frame_art_include",
    exclude_entity: "input_text.frame_art_exclude",
    filter_entity: "text.living_room_frame_slideshow_filter",
    marker: "current rotation",
  });

  for (const key of ["rule_entity", "include_entity", "exclude_entity", "filter_entity", "marker"]) {
    assert.equal(card._config[key], undefined, key);
  }
  assert.match(card.shadowRoot.innerHTML, /<span class="lbl">All<\/span><span class="c">3<\/span>/);
});

test("playlist and library sync changes refresh the index", async () => {
  const { hass, a, lib } = oneFrameHass();
  hass.states[a.ids.playlist] = { state: "1", attributes: { cursor: 0, rule: "winter" } };
  hass.states[lib.entityId] = { state: "ok", attributes: { last_run: "t1", items: 3 } };
  const { card } = await mountCard(hass);
  card.hass = { ...hass };
  await flush();
  const before = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;

  card._refreshDelay = 0;
  hass.states = { ...hass.states, [a.ids.playlist]: { state: "1", attributes: { cursor: 1, rule: "winter" } } };
  card.hass = hass;
  await flush();
  const afterPlaylist = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  assert.equal(afterPlaylist, before + 1);

  hass.states = { ...hass.states, [lib.entityId]: { state: "ok", attributes: { last_run: "t2", items: 4 } } };
  card.hass = hass;
  await flush();
  assert.equal(hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length, afterPlaylist + 1);
});
