// 3.5.0: a frame is linked to the saved rotation it follows. The Current
// rotation view's header shows the state (Xmas, Xmas (edited), Unsaved rule)
// and the actions for it; Switch to and Apply tell set_rule how to link.

import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard, serviceCalls } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["sea"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["sea", "winter"] },
];

const XMAS = { id: "id-xmas", name: "Xmas", edited: false };

async function card({ saved = XMAS, rule = "winter", list = [{ id: "id-xmas", name: "Xmas", rule: "winter" }], reply, fail } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    service: () => ({ context: {}, response: { count: 2 } }),
    indexes: { entryA: makeIndex("entryA", { items: ITEMS, frame: { rule, saved, playlist: ["a.jpg", "b.jpg"], favorites: [] } }) },
  });
  hass.states[a.ids.playlist] = { state: "2", attributes: { cursor: 0, rule, saved_rotation: saved ? saved.name : null, saved_rotation_edited: !!(saved && saved.edited) } };
  const callWS = hass.callWS.bind(hass);
  hass.callWS = async (msg) => {
    if (msg.type.startsWith(`${DOMAIN}/saved_rotations/`)) {
      hass.calls.ws.push(msg);
      const op = msg.type.split("/").pop();
      if (fail && fail[op]) throw fail[op];
      if (op === "list") return JSON.parse(JSON.stringify(list));
      if (op === "save" || op === "update") return JSON.parse(JSON.stringify({ rotations: list, id: "id-xmas", followed: [], failed: [], ...(reply || {}) }));
      return list;
    }
    return callWS(msg);
  };
  const mounted = await mountCard(hass);
  mounted.card._refreshDelay = 0;
  return { ...mounted, hass, a };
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

const html = (c) => c.shadowRoot.innerHTML;
const head = (c) => (html(c).match(/<div class="panel-head whead rothead">[\s\S]*?<\/div>/) || [""])[0];
const ws = (hass, op) => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/saved_rotations/${op}`);

async function openRotation(options) {
  const mounted = await card(options);
  act(mounted.card, "rotation");
  await flush();
  return mounted;
}

test("a saved, unedited rotation: the name, and Delete", async () => {
  const { card: c } = await openRotation();
  const h = head(c);
  assert.match(h, /Current rotation · Xmas<\/strong>/);
  assert.match(h, /data-act="rot-delete"[^>]*>Delete &quot;Xmas&quot;</);
  assert.doesNotMatch(h, /rot-update|rot-save/);
  assert.match(h, /data-act="pl-next"/);
});

test("an edited rotation: Update, Save as new…, Delete", async () => {
  const { card: c } = await openRotation({ saved: { ...XMAS, edited: true } });
  const h = head(c);
  assert.match(h, /Current rotation · Xmas \(edited\)<\/strong>/);
  assert.match(h, /data-act="rot-update"[^>]*>Update &quot;Xmas&quot;</);
  assert.match(h, /data-act="rot-save-new"[^>]*>Save as new…</);
  assert.match(h, /data-act="rot-delete"[^>]*>Delete &quot;Xmas&quot;</);
  assert.ok(h.indexOf("rot-update") < h.indexOf("rot-save-new") && h.indexOf("rot-save-new") < h.indexOf("rot-delete"));
});

test("an unsaved rule: Save as… only", async () => {
  const { card: c } = await openRotation({ saved: null });
  const h = head(c);
  assert.match(h, /Current rotation · Unsaved rule<\/strong>/);
  assert.match(h, /data-act="rot-save"[^>]*>Save as…</);
  assert.doesNotMatch(h, /rot-update|rot-delete|rot-save-new/);
});

test("a saved name is escaped in the header", async () => {
  const { card: c } = await openRotation({ saved: { id: "x", name: `<b>"x"`, edited: true } });
  const h = head(c);
  assert.doesNotMatch(h, /<b>"x"/);
  assert.match(h, /Update &quot;&lt;b&gt;&quot;x&quot;&quot;</);
});

test("Switch to sends saved_link with the saved id; Apply sends keep", async () => {
  const { card: c, hass } = await card();
  act(c, "builder");
  await flush();
  act(c, "saved-switch", { name: "Xmas" });
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "set_rule")[0].data.saved_link, "id-xmas");
  act(c, "apply");
  await flush();
  const calls = serviceCalls(hass, DOMAIN, "set_rule");
  assert.equal(calls[calls.length - 1].data.saved_link, "keep");
});

test("the builder's Saved list marks the linked row current, or current (edited)", async () => {
  for (const [edited, text] of [[false, "current"], [true, "current (edited)"]]) {
    const { card: c } = await card({
      saved: { ...XMAS, edited },
      list: [{ id: "id-xmas", name: "Xmas", rule: "winter" }, { id: "id-b", name: "Beach", rule: "sea" }],
    });
    act(c, "builder");
    await flush();
    const s = (html(c).match(/<div class="saved">[\s\S]*?<!-- \/saved -->/) || [""])[0];
    const rows = s.match(/<div class="srow[\s\S]*?<\/div>/g);
    assert.equal(rows.length, 2);
    const xmas = rows.find((r) => /Xmas/.test(r));
    const beach = rows.find((r) => /Beach/.test(r));
    assert.match(xmas, new RegExp(`<span class="badge">${text.replace(/[()]/g, "\\$&")}</span>`));
    assert.doesNotMatch(beach, /badge/);
  }
});

test("Save current as… from the builder sends entry_id", async () => {
  const { card: c, hass } = await card({ saved: null });
  act(c, "builder");
  await flush();
  act(c, "saved-save");
  c._onSavedInput({ target: { value: "Fresh", classList: { contains: (x) => x === "saved-name" } } });
  act(c, "saved-ok");
  await flush();
  const [msg] = ws(hass, "save");
  assert.equal(msg.entry_id, "entryA");
  assert.equal(msg.name, "Fresh");
});

test("Update calls the update command with saved_id and entry_id, then refreshes", async () => {
  const { card: c, hass } = await openRotation({ saved: { ...XMAS, edited: true }, reply: { followed: ["Bedroom"] } });
  const before = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  act(c, "rot-update");
  await flush();
  const [msg] = ws(hass, "update");
  assert.deepEqual({ saved_id: msg.saved_id, entry_id: msg.entry_id }, { saved_id: "id-xmas", entry_id: "entryA" });
  assert.equal("id" in msg, false);
  assert.ok(hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length > before);
  assert.match(html(c), /Updated Xmas; Bedroom followed/);
});

test("Update shows a frame that did not follow", async () => {
  const { card: c } = await openRotation({
    saved: { ...XMAS, edited: true },
    reply: { failed: [{ title: "Bedroom", error: "No artwork matches that rule" }, { title: "Hall", error: "busy" }] },
  });
  act(c, "rot-update");
  await flush();
  assert.match(html(c), /Bedroom didn&#39;t follow: No artwork matches that rule/);
  assert.match(html(c), /Hall didn&#39;t follow: busy/);
});

test("Update that the backend refuses says why", async () => {
  const { card: c } = await openRotation({ saved: { ...XMAS, edited: true }, fail: { update: { code: "not_found", message: "x" } } });
  act(c, "rot-update");
  await flush();
  assert.match(html(c), /no longer exists/);
});

test("Delete from the header asks first, then deletes by name and refreshes", async () => {
  const { card: c, hass } = await openRotation();
  act(c, "rot-delete");
  assert.equal(ws(hass, "delete").length, 0);
  assert.match(html(c), /Delete the saved rotation “Xmas”\?/);
  const before = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(ws(hass, "delete").map((m) => m.name), ["Xmas"]);
  assert.ok(hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length > before);
  assert.equal(c._savedDialog, null);
});

test("Save as… from the header saves the frame's applied rule with entry_id", async () => {
  const { card: c, hass } = await openRotation({ saved: null, rule: "sea-winter, +#bbbbbbbb" });
  act(c, "rot-save");
  assert.match(html(c), /class="saved-name"/);
  c._onSavedInput({ target: { value: "Cosy", classList: { contains: (x) => x === "saved-name" } } });
  act(c, "saved-ok");
  await flush();
  const [msg] = ws(hass, "save");
  assert.equal(msg.rule, "sea-winter, +#bbbbbbbb");
  assert.equal(msg.entry_id, "entryA");
  assert.equal(msg.name, "Cosy");
  assert.equal(msg.overwrite, false);
});

test("Save as new… from the header saves the frame's rule, not the draft", async () => {
  const { card: c, hass } = await openRotation({ saved: { ...XMAS, edited: true }, rule: "sea" });
  c._ensureSelection();
  act(c, "rot-save-new");
  c._onSavedInput({ target: { value: "Other", classList: { contains: (x) => x === "saved-name" } } });
  act(c, "saved-ok");
  await flush();
  assert.equal(ws(hass, "save")[0].rule, "sea");
});

test("Save as… from the header refuses an empty applied rule, as the builder does", async () => {
  for (const rule of ["", "   "]) {
    const { card: c, hass } = await openRotation({ saved: null, rule });
    act(c, "rot-save");
    assert.doesNotMatch(html(c), /class="saved-name"/);
    c._onSavedInput({ target: { value: "Empty", classList: { contains: (x) => x === "saved-name" } } });
    act(c, "saved-ok");
    await flush();
    assert.equal(ws(hass, "save").length, 0, `rule ${JSON.stringify(rule)} must not be saved`);
    assert.match(html(c), /Nothing to save: The rotation rule is empty\./);
  }
});

test("a followed/failed reply from Save is shown", async () => {
  const { card: c } = await openRotation({ saved: null, reply: { failed: [{ title: "Bedroom", error: "boom" }] } });
  act(c, "rot-save");
  c._onSavedInput({ target: { value: "Cosy", classList: { contains: (x) => x === "saved-name" } } });
  act(c, "saved-ok");
  await flush();
  assert.match(html(c), /Bedroom didn&#39;t follow: boom/);
});

test("a change of saved_rotation or its edited flag on the Playlist sensor reloads the index", async () => {
  const { card: c, hass, a } = await card();
  c.hass = { ...hass };
  await flush();
  const count = () => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  const attrs = hass.states[a.ids.playlist].attributes;
  let before = count();
  hass.states = { ...hass.states, [a.ids.playlist]: { state: "2", attributes: { ...attrs, saved_rotation: "Renamed" } } };
  c.hass = hass;
  await flush();
  assert.equal(count(), before + 1);
  before = count();
  hass.states = { ...hass.states, [a.ids.playlist]: { state: "2", attributes: { ...attrs, saved_rotation: "Renamed", saved_rotation_edited: true } } };
  c.hass = hass;
  await flush();
  assert.equal(count(), before + 1);
});
