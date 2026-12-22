// 2.1.0: while the TV is asleep (its media player unavailable) the card's TV
// actions say so instead of calling; DB actions keep working.

import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard, serviceCalls } from "./helpers.mjs";

const ASLEEP = "The TV is asleep or off the network";
const HELP = `${ASLEEP}. Turn it on and check its network connection.`;

async function card(state = "unavailable", service, attributes = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const states = {
    [FRAME_A.media_player]: { entity_id: FRAME_A.media_player, state, attributes },
    [a.ids.art_brightness]: { entity_id: a.ids.art_brightness, state: state === "unavailable" ? "unavailable" : "5", attributes: {} },
  };
  const hass = makeHass({
    display: a.display,
    full: a.full,
    states,
    service,
    indexes: { entryA: makeIndex("entryA", { frame: { playlist: ["a.jpg", "b.jpg"], cursor: 0 } }) },
  });
  const { card: c } = await mountCard(hass);
  return { c, hass, ids: a.ids };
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

test("Show now, Next, Previous and the TV buttons say the TV is asleep, without calling", async () => {
  const { c, hass } = await card();
  assert.equal(c._tvAsleep(), true);
  const item = c._index.items.find((i) => i.id === "b.jpg");
  c._sendToTv(item);
  assert.equal(c._status, HELP);
  act(c, "pl-next");
  assert.equal(c._status, HELP);
  act(c, "pl-previous");
  assert.equal(c._status, HELP);
  c._press("trim_tv");
  c._press("next");
  assert.equal(c._status, HELP);
  await flush();
  assert.deepEqual(serviceCalls(hass, DOMAIN), []);
  assert.deepEqual(hass.calls.services.filter((s) => s.service === "press"), []);
});

test("a TV setting while asleep says so; a DB action still calls", async () => {
  const { c, hass, ids } = await card();
  c._entityCall("number", "set_value", { value: 3 }, ids.art_brightness, "Brightness");
  assert.equal(c._status, HELP);
  act(c, "fav", { id: "a.jpg" });
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "toggle_favorite").length, 1);
  assert.deepEqual(hass.calls.services.filter((s) => s.service === "set_value"), []);
});

// 2.1.5: with a wake path the media player stays available (off) while the
// TV sleeps; tv_reachable: false still marks it asleep.
test("an available player whose TV is not reachable counts as asleep", async () => {
  const { c, hass } = await card("off", undefined, { tv_reachable: false, connected: false });
  assert.equal(c._tvAsleep(), true);
  act(c, "pl-next");
  assert.equal(c._status, HELP);
  await flush();
  assert.deepEqual(serviceCalls(hass, DOMAIN), []);
  // Art Mode off on a reachable TV is not asleep.
  const awake = await card("off", undefined, { tv_reachable: true, connected: true });
  assert.equal(awake.c._tvAsleep(), false);
});

test("with the TV up the actions call as before, and a service error flashes its message", async () => {
  const { c, hass } = await card("on", () => {
    throw { message: ASLEEP };
  });
  assert.equal(c._tvAsleep(), false);
  c._sendToTv(c._index.items[0]);
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "show_now").length, 1);
  assert.equal(c._status, `Show now failed: ${HELP}`);
});
