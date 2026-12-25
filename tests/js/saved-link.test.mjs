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
const head = (c) => (html(c).match(/<div class="panel-head whead gallery-head sized">[\s\S]*?<\/div>/) || [""])[0];
const box = (c) => (html(c).match(/<section id="manager-saved"[\s\S]*?<!-- \/saved -->/) || [""])[0];
const ws = (hass, op) => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/saved_rotations/${op}`);

async function openRotation(options) {
  const mounted = await card(options);
  act(mounted.card, "rotation");
  await flush();
  mounted.card._render(); // no nodes here: draw the saved list that arrived
  return mounted;
}

test("a saved, unedited rotation: the button says Saved, the box offers Save as…", async () => {
  const { card: c } = await openRotation();
  const h = head(c);
  assert.match(h, /<strong>Current rotation<\/strong>/);
  assert.match(h, /aria-expanded="false"><span class="saved-label">.*<span>Saved: Xmas<\/span>/);
  assert.match(h, /data-act="pl-next"/);
  assert.doesNotMatch(h, /rot-update|rot-save|rot-delete|, edited/);
  const b = box(c);
  assert.match(b, /Plays the saved rotation <b>Xmas<\/b>\./);
  assert.match(b, /data-act="rot-save"[^>]*>.*Save as…</);
  assert.match(b, /data-act="saved-delete" data-name="Xmas" aria-label="Delete Xmas"/);
  assert.doesNotMatch(b, /rot-update|Save as new/);
});

test("an edited rotation: the button says edited, the box offers Update and Save as new…", async () => {
  const { card: c } = await openRotation({ saved: { ...XMAS, edited: true }, rule: "winter, sea" });
  assert.match(head(c), /<span>Xmas<\/span><i>, edited<\/i>/);
  const b = box(c);
  assert.match(b, /Plays <b>Xmas<\/b> with unsaved changes\./);
  assert.match(b, /data-act="rot-update"[^>]*>Update Xmas</);
  assert.match(b, /data-act="rot-save"[^>]*>.*Save as new…</);
  assert.match(b, /Edited on this frame/);
  assert.ok(b.indexOf("rot-update") < b.indexOf('data-act="rot-save"'));
});

test("a rotation that is not saved: Save as… only", async () => {
  const { card: c } = await openRotation({ saved: null, rule: "sea" });
  assert.match(head(c), /<span>Not saved<\/span>/);
  const b = box(c);
  assert.match(b, /This rotation is not saved\./);
  assert.match(b, /data-act="rot-save"[^>]*>.*Save as…</);
  assert.doesNotMatch(b, /rot-update|Save as new/);
});

test("a saved name is escaped in the header", async () => {
  const { card: c } = await openRotation({ saved: { id: "x", name: `<b>"x"`, edited: true }, rule: "winter, sea" });
  const h = head(c);
  assert.doesNotMatch(h, /<b>"x"/);
  assert.match(h, /<span>&lt;b&gt;&quot;x&quot;<\/span><i>, edited<\/i>/);
  assert.match(box(c), /Update &lt;b&gt;&quot;x&quot;</);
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

test("the Saved list marks a rule that matches the frame, regardless of its link", async () => {
  for (const saved of [XMAS, { ...XMAS, edited: true }, null]) {
    const { card: c } = await card({
      saved,
      list: [{ id: "id-xmas", name: "Xmas", rule: "winter" }, { id: "id-b", name: "Beach", rule: "sea" }],
    });
    act(c, "builder");
    await flush();
    const s = (html(c).match(/<div class="saved">[\s\S]*?<!-- \/saved -->/) || [""])[0];
    const rows = s.match(/<div class="srow">[\s\S]*?<\/div>/g);
    assert.equal(rows.length, 2);
    const xmas = rows.find((r) => /Xmas/.test(r));
    const beach = rows.find((r) => /Beach/.test(r));
    assert.match(xmas, /Applied to this frame/);
    assert.doesNotMatch(beach, /Applied to this frame/);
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

test("Delete from the header asks first, then deletes by id (never by name) and refreshes", async () => {
  const { card: c, hass } = await openRotation();
  act(c, "rot-delete");
  assert.equal(ws(hass, "delete").length, 0);
  assert.match(html(c), /Delete the saved rotation “Xmas”\?/);
  const before = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  act(c, "saved-ok");
  await flush();
  const sent = ws(hass, "delete");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].saved_id, "id-xmas");
  assert.equal("name" in sent[0], false);
  assert.ok(hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length > before);
  assert.equal(c._savedDialog, null);
});

test("Delete from the builder's list deletes the id the row had when the dialog opened", async () => {
  const { card: c, hass } = await card({
    list: [{ id: "id-xmas", name: "Xmas", rule: "winter" }, { id: "id-b", name: "Beach", rule: "sea" }],
  });
  act(c, "builder");
  await flush();
  act(c, "saved-delete", { name: "Xmas" });
  // Meanwhile another dashboard renamed it and saved a new "Xmas".
  c._saved = [{ id: "id-new", name: "Xmas", rule: "x" }, { id: "id-xmas", name: "Old", rule: "winter" }];
  act(c, "saved-ok");
  await flush();
  const sent = ws(hass, "delete");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].saved_id, "id-xmas");
  assert.equal("name" in sent[0], false);
});

test("a builder row without an id can't be deleted: the list is reloaded, nothing asks or is sent", async () => {
  const { card: c, hass } = await card({ list: [{ name: "Xmas", rule: "winter" }] });
  act(c, "builder");
  await flush();
  const lists = ws(hass, "list").length;
  act(c, "saved-delete", { name: "Xmas" });
  await flush();
  assert.equal(c._savedDialog, null, "no confirmation");
  assert.doesNotMatch(html(c), /Delete the saved rotation/);
  assert.ok(ws(hass, "list").length > lists, "the list is reloaded");
  // A row the card doesn't know at all: the same.
  act(c, "saved-delete", { name: "Nowhere" });
  await flush();
  assert.equal(c._savedDialog, null);
  assert.equal(ws(hass, "delete").length, 0);
});

test("a header Delete without an id asks nothing and refreshes the frame", async () => {
  const { card: c, hass } = await openRotation({ saved: { name: "Xmas", edited: false } });
  const index = () => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  const before = index();
  act(c, "rot-delete");
  await flush();
  assert.equal(c._savedDialog, null);
  assert.ok(index() > before);
  assert.equal(ws(hass, "delete").length, 0);
});

test("a delete confirmation without an id never sends a name", async () => {
  const { card: c, hass } = await card();
  act(c, "builder");
  await flush();
  c._savedDialog = { kind: "delete", name: "Xmas", value: "", rule: "", error: "", busy: false };
  act(c, "saved-ok");
  await flush();
  assert.equal(ws(hass, "delete").length, 0);
  assert.equal(c._savedDialog, null);
});

test("every delete the card sends carries saved_id and no name", async () => {
  const { card: c, hass } = await openRotation({
    list: [{ id: "id-xmas", name: "Xmas", rule: "winter" }, { id: "id-b", name: "Beach", rule: "sea" }],
  });
  act(c, "rot-delete");
  act(c, "saved-ok");
  await flush();
  act(c, "builder");
  await flush();
  act(c, "saved-delete", { name: "Beach" });
  act(c, "saved-ok");
  await flush();
  const sent = ws(hass, "delete");
  assert.equal(sent.length, 2);
  for (const msg of sent) {
    assert.equal(typeof msg.saved_id, "string");
    assert.equal("name" in msg, false);
  }
});

test("a header Delete of a rotation that is gone says so and refreshes the frame and the list", async () => {
  const { card: c, hass } = await openRotation({ fail: { delete: { code: "not_found", message: "x" } } });
  act(c, "rot-delete");
  const index = () => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  const before = index();
  const lists = ws(hass, "list").length;
  act(c, "saved-ok");
  await flush();
  assert.match(html(c), /no longer exists/);
  assert.ok(index() > before, "the frame's index is reloaded");
  assert.ok(ws(hass, "list").length > lists, "the list is reloaded");
});

test("Update refused because the frame left the rotation says so and refreshes the index", async () => {
  const { card: c, hass } = await openRotation({
    saved: { ...XMAS, edited: true },
    fail: { update: { code: "not_linked", message: "x" } },
  });
  const before = hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  act(c, "rot-update");
  await flush();
  assert.match(html(c), /no longer on that saved rotation/);
  assert.ok(hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length > before);
});

// A shadow root that has the open Current rotation view's nodes, so
// `_update()` really takes the in-place patch path.
function patchableDom(c) {
  const ids = c._visibleIds();
  const tile = () => ({
    dataset: {},
    querySelector: (s) => (s === ".thead" || s === ".tfoot" ? { innerHTML: "" } : null),
    classList: { toggle() {} },
  });
  const tiles = ids.map(tile);
  const nodes = {
    ".panel.viewer .grid": {},
    ".panel.viewer .panel-head .count": { textContent: "" },
    ".panel.viewer .whead .saved-label": { innerHTML: "old" },
    ...(c._nowText() ? { ".panel.viewer .now-link": { textContent: "" } } : {}),
  };
  c.shadowRoot.querySelector = (s) => nodes[s] || null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.viewer .grid .tile" ? tiles : []);
  return { label: nodes[".panel.viewer .whead .saved-label"] };
}

test("a rename, edit or delete elsewhere updates the header on the in-place patch path", async () => {
  const { card: c } = await openRotation();
  const { label } = patchableDom(c);
  let renders = 0;
  const render = c._render.bind(c);
  c._render = () => { renders += 1; render(); };

  c._index.frame.saved = { id: "id-xmas", name: "Renamed", edited: false };
  c._update();
  assert.equal(renders, 0, "the patch path was taken");
  assert.match(label.innerHTML, /<span>Saved: Renamed<\/span>/);

  c._index.frame.saved = { id: "id-xmas", name: "Renamed", edited: true };
  c._index.frame.rule = "winter, sea";
  c._update();
  assert.match(label.innerHTML, /<span>Renamed<\/span><i>, edited<\/i>/);

  c._index.frame.saved = null;
  c._update();
  assert.equal(renders, 0);
  assert.match(label.innerHTML, /<span>Not saved<\/span>/);
});

test("an unchanged header is not rewritten by a patch", async () => {
  const { card: c } = await openRotation();
  const { label } = patchableDom(c);
  c._update(); // first patch writes the current header
  const node = { innerHTML: "" };
  let writes = 0;
  Object.defineProperty(node, "innerHTML", { get: () => label.innerHTML, set: (v) => { writes += 1; label.innerHTML = v; } });
  const query = c.shadowRoot.querySelector;
  c.shadowRoot.querySelector = (s) => (s === ".panel.viewer .whead .saved-label" ? node : query(s));
  c._update();
  assert.equal(writes, 0, "the label (and the focus on its button) is left alone");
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
