// 3.4.0 saved rotations in the card: the Saved section of the rotation
// builder lists this Home Assistant's saved rules, saves the current one
// under a name (asking before it overwrites), switches the frame to a saved
// rule through set_rule, renames and deletes (after a confirmation). Names
// are entered in an in-card dialog; Escape there cancels the dialog.

import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard, serviceCalls } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["sea"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["sea", "winter"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["winter"] },
];

// A long rule (> 255 characters) with 30 picture exceptions.
const LONG_RULE = ["winter", "sea-snow", ...Array.from({ length: 15 }, (_, i) => `+#${(0xa0000000 + i).toString(16)}`),
  ...Array.from({ length: 15 }, (_, i) => `-#${(0xb0000000 + i).toString(16)}`)].join(", ");

// A fake of the backend's store (saved_rotations.py): sorted case-insensitively,
// names unique ignoring case, 1-40 characters after trimming.
function fakeStore(initial = []) {
  let items = initial.map((x) => ({ id: `id-${x.name}`, ...x }));
  let counter = 0;
  const sorted = () => [...items].sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
  const bare = (list) => list.map(({ name, rule }) => ({ name, rule }));
  const find = (name) => items.find((x) => x.name.toLowerCase() === String(name).trim().toLowerCase());
  const clean = (name) => {
    const t = String(name).trim();
    if (t.length < 1 || t.length > 40) throw { code: "name_invalid", message: "A name must be 1 to 40 characters long" };
    return t;
  };
  return {
    // Without ids, to compare names and rules.
    get items() { return bare(sorted()); },
    get full() { return sorted(); },
    failNext: null,
    // What the backend says about the frames that followed or did not.
    followed: [],
    failed: [],
    handle(msg) {
      if (this.failNext) {
        const err = this.failNext;
        this.failNext = null;
        throw err;
      }
      const op = msg.type.split("/").pop();
      if (op === "list") return sorted();
      if (op === "save") {
        const name = clean(msg.name);
        const old = find(name);
        if (old && !msg.overwrite) throw { code: "name_exists", message: "exists" };
        items = items.filter((x) => x !== old);
        counter += 1;
        const id = old ? old.id : `new-${counter}`;
        items.push({ id, name, rule: msg.rule });
        return { rotations: sorted(), id, followed: this.followed, failed: this.failed };
      }
      if (op === "update") {
        const old = items.find((x) => x.id === msg.saved_id);
        if (!old) throw { code: "not_found", message: "No saved rotation" };
        return { rotations: sorted(), id: old.id, followed: this.followed, failed: this.failed };
      }
      if (op === "rename") {
        const old = msg.saved_id !== undefined ? items.find((x) => x.id === msg.saved_id) : find(msg.name);
        if (!old) throw { code: "not_found", message: "No saved rotation" };
        const name = clean(msg.new_name);
        const clash = find(name);
        if (clash && clash !== old) throw { code: "name_exists", message: "exists" };
        old.name = name;
        return sorted();
      }
      if (op === "delete") {
        // 3.5.0: the card deletes by id; a name still works.
        const old = msg.saved_id !== undefined ? items.find((x) => x.id === msg.saved_id) : find(msg.name);
        if (!old) throw { code: "not_found", message: "No saved rotation" };
        items = items.filter((x) => x !== old);
        return sorted();
      }
      throw { code: "unknown_command", message: msg.type };
    },
  };
}

async function card({ rule = "winter", saved = [], service, delayedEntity = false } = {}) {
  const store = fakeStore(saved);
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  let indexRule = rule;
  const ruleState = (value) => ({ state: value, attributes: { full_rule: value } });
  const hass = makeHass({
    display: a.display,
    full: a.full,
    states: delayedEntity ? { [a.ids.rotation_rule]: ruleState(rule) } : {},
    service: service || (({ service, data }) => {
      if (delayedEntity && service === "set_rule") indexRule = data.rule;
      return { context: {}, response: { count: 2 } };
    }),
    indexes: {
      entryA: () => makeIndex("entryA", { items: ITEMS, frame: { rule: indexRule, playlist: ["b.jpg", "c.jpg"], favorites: [] } }),
    },
  });
  const callWS = hass.callWS.bind(hass);
  hass.callWS = async (msg) => {
    if (msg.type.startsWith(`${DOMAIN}/saved_rotations/`)) {
      hass.calls.ws.push(msg);
      return JSON.parse(JSON.stringify(store.handle(msg)));
    }
    return callWS(msg);
  };
  const mounted = await mountCard(hass);
  return {
    ...mounted, hass, store,
    emit(value) { hass.states[a.ids.rotation_rule] = ruleState(value); mounted.card.hass = hass; },
    changeIndex(value) { indexRule = value; },
  };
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

// The new group button stands in the open editor: open it first.
function addTag(c) {
  if (!c._galleryExpanded()) act(c, "gallery-expand");
  act(c, "gallery-add");
}

// Typing in the dialog's name field.
function type(c, value) {
  c._onSavedInput({ target: { value, classList: { contains: (cls) => cls === "saved-name" } } });
}

const nameField = { tagName: "INPUT", classList: { contains: (cls) => cls === "saved-name" } };

function keyEvent(name, path = [nameField]) {
  return {
    key: name,
    target: path[0],
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {},
    composedPath: () => path,
  };
}

const savedWs = (hass, op) => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/saved_rotations/${op}`);
const html = (c) => c.shadowRoot.innerHTML;
const section = (c) => (html(c).match(/<div class="saved">[\s\S]*?<!-- \/saved -->/) || [""])[0];

async function openBuilder(options) {
  const mounted = await card(options);
  act(mounted.card, "builder");
  await flush();
  return mounted;
}

function holdNextIndex(hass) {
  const original = hass.callWS;
  const started = Promise.withResolvers();
  const release = Promise.withResolvers();
  hass.callWS = async (request) => {
    if (request.type !== `${DOMAIN}/index`) return original(request);
    hass.callWS = original;
    const index = await original(request);
    started.resolve();
    await release.promise;
    return index;
  };
  return { started: started.promise, release: release.resolve };
}

test("the builder lists the saved rotations, each with Apply, Rename and Delete", async () => {
  const { card: c, hass } = await openBuilder({ saved: [{ name: "Winter only", rule: "winter" }, { name: "beach", rule: "sea" }] });
  assert.equal(savedWs(hass, "list").length, 1);
  const s = section(c);
  assert.match(s, /Saved rotations/);
  assert.match(s, /data-act="saved-save"[^>]*>.*Save as…</);
  // Sorted as the backend sends them: beach, then Winter only.
  assert.ok(s.indexOf("beach") < s.indexOf("Winter only"));
  for (const name of ["beach", "Winter only"]) {
    for (const op of ["switch", "rename", "delete"]) {
      assert.match(s, new RegExp(`data-act="saved-${op}" data-name="${name}"`), `${op} ${name}`);
    }
  }
});

test("an empty list says so", async () => {
  const { card: c } = await openBuilder();
  assert.match(section(c), /No saved rotations yet/);
});

test("names are escaped", async () => {
  const { card: c } = await openBuilder({ saved: [{ name: `<b>"x"`, rule: "winter" }] });
  const s = section(c);
  assert.doesNotMatch(s, /<b>"x"/);
  assert.match(s, /&lt;b&gt;&quot;x&quot;/);
});

test("the list is fetched again each time the builder opens (two frames share it)", async () => {
  const { card: c, hass } = await openBuilder();
  act(c, "close");
  act(c, "builder");
  await flush();
  assert.equal(savedWs(hass, "list").length, 2);
});

test("Save as… asks for a name in the card and saves the displayed rule", async () => {
  const { card: c, hass, store } = await openBuilder({ rule: "winter, +#aaaaaaaa" });
  act(c, "saved-save");
  assert.match(section(c), /<input[^>]*class="saved-name"/);
  type(c, "  Cosy  ");
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(savedWs(hass, "save").map(({ name, rule, overwrite }) => ({ name, rule, overwrite })),
    [{ name: "Cosy", rule: "winter, +#aaaaaaaa", overwrite: false }]);
  assert.deepEqual(store.items, [{ name: "Cosy", rule: "winter, +#aaaaaaaa" }]);
  assert.equal(c._savedDialog, null);
  assert.match(section(c), /data-act="saved-switch" data-name="Cosy"/);
  assert.doesNotMatch(section(c), /class="saved-name"/);
});

test("Enter in the name field saves", async () => {
  const { card: c, hass } = await openBuilder();
  act(c, "saved-save");
  type(c, "Quick");
  const event = keyEvent("Enter");
  c._onSavedKey(event);
  await flush();
  assert.equal(event.defaultPrevented, true);
  assert.equal(savedWs(hass, "save").length, 1);
});

test("an existing name asks before it overwrites; Replace overwrites", async () => {
  const { card: c, hass, store } = await openBuilder({ rule: "sea", saved: [{ name: "Mine", rule: "winter" }] });
  act(c, "saved-save");
  type(c, "mine");
  act(c, "saved-ok");
  await flush();
  assert.equal(store.items[0].rule, "winter", "not overwritten without asking");
  assert.equal(c._savedDialog.kind, "overwrite");
  assert.match(section(c), /already/);
  assert.match(section(c), /data-act="saved-ok"[^>]*>Replace</);
  act(c, "saved-ok");
  await flush();
  const saves = savedWs(hass, "save");
  assert.equal(saves.length, 2);
  assert.equal(saves[1].overwrite, true);
  assert.equal(saves[1].follow_origin, false);
  assert.equal(saves[1].rule, "sea");
  assert.deepEqual(store.items, [{ name: "mine", rule: "sea" }]);
  assert.equal(c._savedDialog, null);
});

test("a delayed Replace prompt leaves focus in an external dialog", async () => {
  const { card: c, hass } = await openBuilder({ saved: [{ name: "Mine", rule: "sea" }] });
  const callWS = hass.callWS;
  let complete;
  hass.callWS = (msg) => msg.type === `${DOMAIN}/saved_rotations/save`
    ? new Promise((resolve) => { complete = () => resolve(callWS(msg)); })
    : callWS(msg);
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  const root = c.shadowRoot;
  const replace = { focus() { root.activeElement = this; } };
  const panel = { contains: (node) => node === replace, querySelector: () => null };
  root.querySelector = (s) => ({
    ".panel.window": panel,
    '.sdialog button[data-act="saved-ok"]': replace,
  })[s] ?? null;
  root.activeElement = null;
  complete();
  await flush();
  assert.equal(c._savedDialog.kind, "overwrite");
  assert.equal(root.activeElement, null);
});

test("Replace retains its original frame ID if the frame disappears before confirmation", async () => {
  const { card: c, hass } = await openBuilder({ saved: [{ name: "Mine", rule: "winter" }] });
  act(c, "b-inc", { tag: "sea" });
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  await flush();
  assert.equal(c._savedDialog.kind, "overwrite");
  const callWS = hass.callWS;
  hass.callWS = async (message) => {
    if (message.type === `${DOMAIN}/index`) throw { code: "not_found" };
    return callWS(message);
  };
  await c._load();
  assert.equal(c._frame, null);
  act(c, "saved-ok");
  await flush();
  const overwrite = savedWs(hass, "save")[1];
  assert.equal(overwrite.entry_id, "entryA");
  assert.equal(overwrite.follow_origin, false);
});

test("an index rule change refreshes the open editor's saved matches", async () => {
  const { card: c, store, changeIndex } = await openBuilder({ saved: [{ name: "Mine", rule: "winter" }] });
  store.handle({ type: `${DOMAIN}/saved_rotations/save`, name: "Mine", overwrite: true, rule: "sea" });
  changeIndex("sea");
  await c._load();
  await flush();
  assert.equal(c._saved[0].rule, "sea");
  assert.match(section(c), /Applied to this frame/);
});

test("a saved list that started before a rule change is refreshed after it returns", async () => {
  const { card: c, hass, store, changeIndex } = await openBuilder({ saved: [{ name: "Mine", rule: "winter" }] });
  const callWS = hass.callWS;
  const started = Promise.withResolvers();
  const release = Promise.withResolvers();
  hass.callWS = async (message) => {
    const reply = await callWS(message);
    if (message.type !== `${DOMAIN}/saved_rotations/list`) return reply;
    hass.callWS = callWS;
    started.resolve();
    await release.promise;
    return reply;
  };
  const pending = c._loadSaved();
  await started.promise;
  store.handle({ type: `${DOMAIN}/saved_rotations/save`, name: "Mine", overwrite: true, rule: "sea" });
  changeIndex("sea");
  await c._load();
  release.resolve();
  await pending;
  await flush();
  assert.equal(c._saved[0].rule, "sea");
  assert.match(section(c), /Applied to this frame/);
});

test("stale Apply to frame refreshes the list after the server refuses it", async () => {
  const { card: c, store, hass } = await openBuilder({
    saved: [{ name: "Mine", rule: "sea" }],
    service: () => ({ response: { error: "The saved rotation changed. Review it and apply again." } }),
  });
  store.handle({ type: `${DOMAIN}/saved_rotations/save`, name: "Mine", overwrite: true, rule: "winter" });
  act(c, "saved-switch", { name: "Mine" });
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "set_rule")[0].data.verify_saved_rule, true);
  assert.equal(c._saved[0].rule, "winter");
  assert.match(section(c), /The saved rotation changed/);
});

test("Cancel on the overwrite question keeps the old rule", async () => {
  const { card: c, hass, store } = await openBuilder({ rule: "sea", saved: [{ name: "Mine", rule: "winter" }] });
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  await flush();
  act(c, "saved-cancel");
  assert.equal(c._savedDialog, null);
  assert.equal(savedWs(hass, "save").length, 1);
  assert.equal(store.items[0].rule, "winter");
});

for (const stage of ["Save", "Replace"]) {
  test(`Discard cancels the pending ${stage} when the Saved panel is hidden`, async () => {
    const { card: c, hass, store } = await openBuilder({ saved: [{ name: "Mine", rule: "sea" }] });
    act(c, "b-inc", { tag: "snow" });
    act(c, "saved-save");
    type(c, "Mine");
    if (stage === "Replace") {
      act(c, "saved-ok");
      await flush();
      assert.match(section(c), />Replace</);
    }
    act(c, "manager-panel", { pane: "playback" });
    act(c, "discard-draft");
    act(c, "manager-panel", { pane: "saved" });
    act(c, "saved-ok");
    await flush();
    assert.equal(c._draftText(), "winter");
    assert.doesNotMatch(section(c), /role="dialog"/);
    assert.deepEqual(store.items, [{ name: "Mine", rule: "sea" }]);
    assert.equal(savedWs(hass, "save").length, stage === "Replace" ? 1 : 0);
  });
}

test("a draft change after Save prompts for fresh confirmation without saving the original draft", async () => {
  const { card: c, hass, store } = await openBuilder();
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "b-inc", { tag: "snow" });
  act(c, "saved-ok");
  await flush();
  assert.equal(savedWs(hass, "save").length, 0);
  assert.match(section(c), /The rules changed/);
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(store.items, [{ name: "Mine", rule: "winter+snow" }]);
});

test("Replace asks again when an external rule changes the shared draft", async () => {
  const { card: c, hass, store, emit } = await openBuilder({ saved: [{ name: "Mine", rule: "sea" }], delayedEntity: true });
  act(c, "b-inc", { tag: "snow" });
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  await flush();
  assert.match(section(c), />Replace</);
  act(c, "manager-panel", { pane: "playback" });
  emit("summer");
  act(c, "manager-panel", { pane: "saved" });
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(store.items, [{ name: "Mine", rule: "sea" }]);
  assert.deepEqual(savedWs(hass, "save").map(({ rule, overwrite }) => [rule, overwrite]), [["winter+snow", false]]);
  act(c, "saved-ok");
  await flush();
  assert.match(section(c), />Replace</);
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(store.items, [{ name: "Mine", rule: "summer" }]);
});

for (const stage of ["Save", "Replace"]) {
  test(`${stage} validates an empty group even when the draft text stays the same`, async () => {
    const { card: c, hass, store } = await openBuilder({ saved: [{ name: "Mine", rule: "sea" }] });
    act(c, "b-inc", { tag: "snow" });
    act(c, "saved-save");
    type(c, "Mine");
    if (stage === "Replace") {
      act(c, "saved-ok");
      await flush();
      assert.match(section(c), />Replace</);
    }
    act(c, "g-add");
    assert.equal(c._draftText(), "winter+snow");
    act(c, "saved-ok");
    await flush();
    assert.equal(savedWs(hass, "save").length, stage === "Replace" ? 1 : 0);
    assert.deepEqual(store.items, [{ name: "Mine", rule: "sea" }]);
    assert.match(section(c), /Nothing to save: Group 2/);
  });
}

test("a new Save after gallery edits requires its own Replace confirmation", async () => {
  const { card: c, store } = await openBuilder({ saved: [{ name: "Mine", rule: "sea" }] });
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  await flush();
  act(c, "open-tag", { tag: "sea" });
  addTag(c);
  act(c, "nav-back");
  assert.doesNotMatch(section(c), />Replace</);
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  await flush();
  assert.equal(store.items[0].rule, "sea");
  assert.match(section(c), />Replace</);
  act(c, "saved-ok");
  await flush();
  assert.equal(store.items[0].rule, "winter, sea");
});

test("a name that is empty or too long is refused in the card, in words", async () => {
  const { card: c, hass } = await openBuilder();
  act(c, "saved-save");
  type(c, "   ");
  act(c, "saved-ok");
  await flush();
  assert.equal(savedWs(hass, "save").length, 0);
  assert.match(section(c), /A name needs 1 to 40 characters/);
  type(c, "x".repeat(41));
  act(c, "saved-ok");
  await flush();
  assert.equal(savedWs(hass, "save").length, 0);
  assert.match(section(c), /A name needs 1 to 40 characters/);
});

test("an empty draft cannot be saved", async () => {
  const { card: c, hass } = await openBuilder();
  act(c, "clear");
  act(c, "saved-save");
  assert.equal(c._savedDialog, null);
  assert.match(section(c), /Nothing to save/);
  assert.equal(savedWs(hass, "save").length, 0);
});

test("Escape in the name field cancels the dialog and does not navigate", async () => {
  const { card: c, hass } = await openBuilder();
  act(c, "saved-save");
  type(c, "half");
  const fromField = keyEvent("Escape");
  c._onSavedKey(fromField);
  assert.equal(fromField.defaultPrevented, true);
  assert.equal(c._savedDialog, null);
  assert.equal(c._nav.cur.kind, "builder");
  // The document handler then sees a handled key and leaves the window.
  c._onWindowKey(fromField);
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(savedWs(hass, "save").length, 0);
});

test("Escape outside a field while a dialog is open cancels it instead of going Back", async () => {
  const { card: c } = await openBuilder({ saved: [{ name: "x", rule: "sea" }] });
  act(c, "saved-delete", { name: "x" });
  const event = keyEvent("Escape", [{ tagName: "BUTTON", classList: { contains: () => false } }]);
  c._onWindowKey(event);
  assert.equal(event.defaultPrevented, true);
  assert.equal(c._savedDialog, null);
  assert.equal(c._nav.cur.kind, "builder");
  // With no dialog, Escape is Back again (the builder was the first view).
  c._onWindowKey(keyEvent("Escape", []));
  assert.equal(c._nav.cur, null);
});

test("the typed name survives a re-render", async () => {
  const { card: c } = await openBuilder();
  act(c, "saved-save");
  type(c, "keep me");
  c._render();
  assert.match(section(c), /class="saved-name"[^>]*value="keep me"/);
});

test("Switch to calls set_rule with the exact saved rule, then refreshes and loads it into the builder", async () => {
  const { card: c, hass } = await openBuilder({ rule: "winter", saved: [{ name: "Beach", rule: "sea-winter, +#cccccccc" }] });
  const indexCalls = () => hass.calls.ws.filter((m) => m.type === `${DOMAIN}/index`).length;
  assert.match(section(c), /title="sea - winter, \+ #cccccccc"/);
  assert.match(section(c), /<span class="saved-status">[^]*?<span class="rt x">winter<\/span>/);
  const before = indexCalls();
  act(c, "saved-switch", { name: "Beach" });
  await flush();
  const calls = serviceCalls(hass, DOMAIN, "set_rule");
  assert.equal(calls.length, 1);
  assert.deepEqual(calls[0].data, { rule: "sea-winter, +#cccccccc", saved_link: "id-Beach", verify_saved_rule: true });
  assert.deepEqual(calls[0].target, { entity_id: FRAME_A.media_player });
  assert.equal(calls[0].returnResponse, true);
  assert.ok(indexCalls() > before, "the index is refreshed");
  assert.equal(c._nav.cur.kind, "builder", "the builder stays open");
  assert.equal(c._ruleText(), "sea-winter, +#cccccccc");
  assert.match(html(c), /Switched to Beach/);
});

test("Switch to sends a long rule (> 255 characters, 30 exceptions) byte-for-byte", async () => {
  assert.ok(LONG_RULE.length > 255);
  const { card: c, hass } = await openBuilder({ saved: [{ name: "Long", rule: LONG_RULE }] });
  act(c, "saved-switch", { name: "Long" });
  await flush();
  const calls = serviceCalls(hass, DOMAIN, "set_rule");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].data.rule, LONG_RULE);
});

test("Discard restores a switched rule immediately after its index confirms it", async () => {
  const { card: c, emit } = await openBuilder({ saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true });
  act(c, "saved-switch", { name: "Summer" });
  await flush();
  assert.equal(c._index.frame.rule, "summer");
  assert.equal(c._draftText(), "summer");
  act(c, "discard-draft");
  assert.equal(c._draftText(), "summer");
  act(c, "b-inc", { tag: "sea" });
  emit("summer");
  assert.equal(c._draftText(), "summer+sea", "the switch's echo keeps a later draft edit");
});

for (const [order, echoes] of [
  ["write order", ["winter+snow", "summer"]],
  ["reverse order", ["summer", "winter+snow"]],
]) {
  test(`a Switch after Apply survives their delayed rule echoes in ${order}`, async () => {
    const { card: c, emit, changeIndex } = await openBuilder({ saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true });
    act(c, "b-inc", { tag: "snow" });
    act(c, "apply");
    await flush();
    act(c, "builder");
    act(c, "saved-switch", { name: "Summer" });
    await flush();
    for (const echo of echoes) {
      act(c, "b-inc", { tag: "sea" });
      emit(echo);
      assert.equal(c._draftText(), "summer+sea");
      act(c, "discard-draft");
      assert.equal(c._draftText(), "summer");
    }
    changeIndex("sea");
    emit("sea");
    act(c, "discard-draft");
    assert.equal(c._draftText(), "sea", "a different external edit takes precedence");
  });
}

test("an external edit between Apply and Switch echoes is not undone by the late Switch", async () => {
  const { card: c, emit, changeIndex } = await openBuilder({ saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true });
  act(c, "b-inc", { tag: "snow" });
  act(c, "apply");
  await flush();
  act(c, "builder");
  act(c, "saved-switch", { name: "Summer" });
  await flush();
  emit("winter+snow");
  changeIndex("sea");
  emit("sea");
  act(c, "b-inc", { tag: "snow" });
  emit("summer");
  await c._load();
  assert.equal(c._draftText(), "sea+snow");
  act(c, "discard-draft");
  assert.equal(c._draftText(), "sea");
  changeIndex("summer");
  await c._load();
  assert.equal(c._draftText(), "summer", "a fresh index can confirm a genuine edit that uses the same rule as the echo");
});

test("a Switch response does not replace an external rule received while the service is pending", async () => {
  let reply;
  const { card: c, emit, changeIndex } = await openBuilder({
    saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
    service: () => new Promise((resolve) => { reply = resolve; }),
  });
  act(c, "saved-switch", { name: "Summer" });
  changeIndex("sea");
  emit("sea");
  reply({ response: { count: 2 } });
  await flush();
  assert.equal(c._draftText(), "sea");
  emit("summer");
  await c._load();
  act(c, "discard-draft");
  assert.equal(c._draftText(), "sea");
});

for (const confirmed of ["summer", "sea"]) {
  test(`Switch reconciles its early echo when the index confirms ${confirmed}`, async () => {
    let reply;
    const { card: c, emit, changeIndex } = await openBuilder({
      saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
      service: () => new Promise((resolve) => { reply = resolve; }),
    });
    act(c, "saved-switch", { name: "Summer" });
    changeIndex("sea");
    emit("sea");
    await c._load();
    assert.equal(c._draftText(), "sea");
    emit("summer");
    assert.equal(c._draftText(), "sea", "wait for confirmation before accepting the echo");
    changeIndex(confirmed);
    reply({ response: { count: 2 } });
    await flush();
    assert.equal(c._index.frame.rule, confirmed);
    act(c, "discard-draft");
    assert.equal(c._draftText(), confirmed);
  });
}

test("confirming Winter after Summer keeps a tag added to the displayed Winter draft", async () => {
  const { card: c, hass, emit } = await openBuilder({
    saved: [{ name: "Summer", rule: "summer" }, { name: "Winter", rule: "winter" }], delayedEntity: true,
  });
  act(c, "saved-switch", { name: "Summer" });
  await flush();
  emit("summer");
  const index = holdNextIndex(hass);
  act(c, "saved-switch", { name: "Winter" });
  emit("winter");
  await index.started;
  assert.equal(c._draftText(), "winter", "the switch shows Winter before the index reply");
  act(c, "b-inc", { tag: "snow" });
  assert.equal(c._draftText(), "winter+snow");
  index.release();
  await flush();
  assert.equal(c._index.frame.rule, "winter");
  assert.equal(c._draftText(), "winter+snow");
  act(c, "discard-draft");
  assert.equal(c._draftText(), "winter");
});

for (const edit of ["Require and a blank group", "a blank group only"]) {
  for (const view of ["gallery", "manager on Back"]) {
    test(`Switch preserves ${edit} from the gallery with the reply in the ${view}`, async () => {
      const service = Promise.withResolvers();
      const { card: c, hass, emit, changeIndex } = await openBuilder({
        saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
        service: () => service.promise,
      });
      act(c, "saved-switch", { name: "Summer" });
      act(c, "open-tag", { tag: "sea" });
      act(c, "gallery-expand");
      if (edit.startsWith("Require")) act(c, "b-inc", { tag: "sea" });
      act(c, "g-add");
      const draft = edit.startsWith("Require") ? "winter+sea" : "winter";
      assert.equal(c._draftText(), draft);
      assert.equal(c._groups.length, 2);
      if (view === "manager on Back") act(c, "nav-back");

      changeIndex("summer");
      const index = holdNextIndex(hass);
      service.resolve({ response: { count: 2 } });
      await index.started;
      const firstLoad = [c._draftText(), c._groups.length];
      index.release();
      await flush();
      assert.deepEqual(firstLoad, [draft, 2], "the Switch first load preserves gallery edits");
      assert.equal(c._index.frame.rule, "summer");
      assert.equal(c._draftText(), draft);
      assert.equal(c._groups.length, 2);
      if (view === "gallery") act(c, "nav-back");
      assert.equal(c._nav.cur.kind, "builder");
      assert.equal(c._draftText(), draft);
      assert.equal(c._groups.length, 2);

      act(c, "discard-draft");
      assert.equal(c._draftText(), "summer", "Discard restores the confirmed rule before its entity echo");
      assert.equal(c._groups.length, 1);
      emit("summer");
      act(c, "nav-fwd");
      assert.equal(c._view, "sea");
      assert.equal(c._draftText(), "summer");
      assert.equal(serviceCalls(hass, DOMAIN, "set_rule").length, 1);
    });
  }
}

for (const edit of ["before the service reply", "during the index read"]) {
  test(`confirming a Switch after an external update keeps edits made ${edit}`, async () => {
    const service = Promise.withResolvers();
    const { card: c, hass, emit, changeIndex } = await openBuilder({
      saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
      service: () => service.promise,
    });
    act(c, "saved-switch", { name: "Summer" });
    changeIndex("sea");
    emit("sea");
    await c._load();
    if (edit === "before the service reply") act(c, "b-inc", { tag: "snow" });
    emit("summer");
    changeIndex("summer");
    const index = holdNextIndex(hass);
    service.resolve({ response: { count: 2 } });
    await index.started;
    if (edit === "during the index read") {
      act(c, "g-add");
      assert.equal(c._draftText(), "sea", "a blank group does not change the serialized text");
    }
    index.release();
    await flush();
    assert.equal(c._index.frame.rule, "summer");
    if (edit === "during the index read") {
      assert.equal(c._draftText(), "sea");
      assert.equal(c._groups.length, 2, "the new blank group survives confirmation");
    } else {
      assert.equal(c._draftText(), "sea+snow");
    }
    act(c, "discard-draft");
    assert.equal(c._draftText(), "summer");
  });
}

test("a Switch echo during the index read needs a fresh read without replacing later draft edits", async () => {
  const service = Promise.withResolvers();
  const { card: c, hass, emit, changeIndex } = await openBuilder({
    saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
    service: () => service.promise,
  });
  act(c, "saved-switch", { name: "Summer" });
  changeIndex("sea");
  emit("sea");
  await c._load();
  const index = holdNextIndex(hass);
  service.resolve({ response: { count: 2 } });
  await index.started;
  act(c, "b-inc", { tag: "snow" });
  changeIndex("summer");
  emit("summer");
  c._refreshDelay = 1;
  index.release();
  await flush();
  assert.equal(c._index.frame.rule, "summer", "the reply started before the echo still showed sea");
  assert.equal(c._draftText(), "sea+snow");
  act(c, "discard-draft");
  assert.equal(c._draftText(), "summer");
});

for (const phase of ["before the index read", "during the index read", "after Switch settles"]) {
  for (const confirmed of ["summer", "sea"]) {
    test(`Switch leaves the dirty draft intact when its echo arrives ${phase} and the index confirms ${confirmed}`, async () => {
      const service = Promise.withResolvers();
      const { card: c, hass, emit, changeIndex } = await openBuilder({
        saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
        service: () => service.promise,
      });
      act(c, "saved-switch", { name: "Summer" });
      changeIndex("sea");
      emit("sea");
      await c._load();
      act(c, "b-inc", { tag: "snow" });
      act(c, "g-add");
      const inFlight = phase === "during the index read" ? holdNextIndex(hass) : null;
      if (!inFlight) changeIndex(confirmed);
      if (phase === "before the index read") emit("summer");
      service.resolve({ response: { count: 2 } });
      if (inFlight) {
        await inFlight.started;
        changeIndex(confirmed);
        emit("summer");
        inFlight.release();
      }
      await flush();
      assert.equal(c._index.frame.rule, confirmed);
      assert.equal(c._draftText(), "sea+snow");
      assert.equal(c._groups.length, 2);
      if (phase === "after Switch settles") {
        c._refreshDelay = 1;
        emit("summer");
        await flush(); // exercise any automatic refresh before a manual one
      }
      await c._load();
      assert.equal(c._draftText(), "sea+snow");
      assert.equal(c._groups.length, 2);
      act(c, "discard-draft");
      assert.equal(c._draftText(), confirmed);
    });
  }
}

test("Discard before a delayed Switch echo uses the index-confirmed rule", async () => {
  const service = Promise.withResolvers();
  const { card: c, emit, changeIndex } = await openBuilder({
    saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
    service: () => service.promise,
  });
  act(c, "saved-switch", { name: "Summer" });
  changeIndex("sea");
  emit("sea");
  await c._load();
  act(c, "b-inc", { tag: "snow" });
  act(c, "g-add");
  changeIndex("summer");
  service.resolve({ response: { count: 2 } });
  await flush();
  assert.equal(c._index.frame.rule, "summer");
  assert.equal(c._draftText(), "sea+snow");
  assert.equal(c._groups.length, 2);
  act(c, "discard-draft");
  assert.equal(c._draftText(), "summer", "Discard must not depend on delivery of the entity echo");
  emit("summer");
  await c._load();
  assert.equal(c._draftText(), "summer");
  assert.equal(c._groups.length, 1);
});

test("Apply also confirms the applied rule without replacing edits made after an external update", async () => {
  const service = Promise.withResolvers();
  const { card: c, emit, changeIndex } = await openBuilder({
    delayedEntity: true,
    service: () => service.promise,
  });
  act(c, "open-tag", { tag: "sea" });
  act(c, "gallery-expand");
  act(c, "clear");
  act(c, "b-inc", { tag: "summer" });
  act(c, "apply");
  changeIndex("sea");
  emit("sea");
  await c._load();
  act(c, "b-inc", { tag: "snow" });
  act(c, "g-add");
  changeIndex("summer");
  service.resolve({ response: { count: 2 } });
  await flush();
  assert.equal(c._index.frame.rule, "summer");
  assert.equal(c._draftText(), "sea+snow");
  assert.equal(c._groups.length, 2);
  act(c, "discard-draft");
  assert.equal(c._draftText(), "summer");
});

for (const phase of ["during the index read", "after Switch settles"]) {
  test(`an independent external edit ${phase} supersedes a Switch and survives its late echo`, async () => {
    const service = Promise.withResolvers();
    const { card: c, hass, emit, changeIndex } = await openBuilder({
      saved: [{ name: "Summer", rule: "summer" }], delayedEntity: true,
      service: () => service.promise,
    });
    act(c, "saved-switch", { name: "Summer" });
    changeIndex("summer");
    const inFlight = phase === "during the index read" ? holdNextIndex(hass) : null;
    service.resolve({ response: { count: 2 } });
    if (inFlight) await inFlight.started;
    else await flush();
    act(c, "b-inc", { tag: "snow" });
    act(c, "g-add");
    changeIndex("sea");
    emit("sea");
    assert.equal(c._draftText(), "sea", "the genuine external edit replaces the old draft");
    if (inFlight) inFlight.release();
    await flush();
    act(c, "b-inc", { tag: "snow" });
    emit("summer");
    await c._load();
    assert.equal(c._draftText(), "sea+snow");
    act(c, "discard-draft");
    assert.equal(c._draftText(), "sea");
  });
}

test("an Apply rejection re-enables the Switch buttons rendered by an intervening settings update", async () => {
  let reply;
  const { card: c, hass } = await openBuilder({
    saved: [{ name: "Mine", rule: "sea" }, { name: "Summer", rule: "summer" }],
    service: () => new Promise((resolve) => { reply = resolve; }),
  });
  act(c, "manager-panel", { pane: "saved" });
  act(c, "b-inc", { tag: "snow" });
  act(c, "apply");
  hass.states["number.living_room_frame_cache_on_tv"] = { state: "21", attributes: {} };
  c.hass = hass;
  assert.match(html(c), /data-set="tv_window"[^>]*value="21"/);
  const buttons = [...section(c).matchAll(/<button[^>]*data-act="saved-switch"[^>]*>/g)]
    .map(([tag]) => ({ disabled: tag.includes(" disabled") }));
  assert.deepEqual(buttons.map(({ disabled }) => disabled), [true, true]);
  const feedback = { textContent: "" };
  const apply = { disabled: true };
  const discard = { disabled: true };
  const draft = { querySelector: (sel) => ({
    '.draft-feedback': feedback,
    '[data-act="apply"]': apply,
    '[data-act="discard-draft"]': discard,
  })[sel] };
  const status = {};
  c.shadowRoot.querySelector = (sel) => ({
    ".builder .rotation-draft": draft,
    ".status": status,
  })[sel] || null;
  c.shadowRoot.querySelectorAll = (sel) => sel === '#manager-saved [data-act="saved-switch"]' ? buttons : [];
  reply({ response: { error: "Frame refused rule" } });
  await flush();
  assert.equal(feedback.textContent, "Frame refused rule");
  assert.deepEqual([apply.disabled, discard.disabled, ...buttons.map(({ disabled }) => disabled)], [false, false, false, false]);
});

test("Save as… saves a long editor rule whole", async () => {
  const { card: c, hass } = await openBuilder({ rule: LONG_RULE });
  act(c, "saved-save");
  type(c, "Long");
  act(c, "saved-ok");
  await flush();
  const saved = savedWs(hass, "save")[0].rule;
  assert.ok(saved.length > 255);
  assert.equal(saved, c._ruleText());
  assert.equal((saved.match(/#/g) || []).length, 30);
});

test("a refused switch shows set_rule's error and leaves the draft alone", async () => {
  const { card: c, hass } = await openBuilder({
    rule: "winter",
    saved: [{ name: "Bad", rule: "nothing-matches" }],
    service: () => ({ context: {}, response: { error: "No artwork matches that rule" } }),
  });
  act(c, "saved-switch", { name: "Bad" });
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "set_rule").length, 1);
  assert.match(section(c), /No artwork matches that rule/);
  assert.equal(c._ruleText(), "winter");
});

test("Rename asks for the new name, prefilled, and renames", async () => {
  const { card: c, hass, store } = await openBuilder({ saved: [{ name: "Old", rule: "sea" }] });
  act(c, "saved-rename", { name: "Old" });
  assert.match(section(c), /class="saved-name"[^>]*value="Old"/);
  type(c, "New");
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(savedWs(hass, "rename"), [
    { type: `${DOMAIN}/saved_rotations/rename`, saved_id: "id-Old", new_name: "New" },
  ]);
  assert.deepEqual(store.items, [{ name: "New", rule: "sea" }]);
  assert.equal(c._savedDialog, null);
});

for (const removed of [false, true]) {
  test(`Rename leaves a replacement alone after the original was ${removed ? "deleted" : "renamed"}`, async () => {
    const { card: c, hass, store } = await openBuilder({ saved: [{ name: "Old", rule: "sea" }] });
    act(c, "saved-rename", { name: "Old" });
    type(c, "New");
    if (removed) {
      store.handle({ type: `${DOMAIN}/saved_rotations/delete`, saved_id: "id-Old" });
    } else {
      store.handle({ type: `${DOMAIN}/saved_rotations/rename`, saved_id: "id-Old", new_name: "Elsewhere" });
    }
    store.handle({ type: `${DOMAIN}/saved_rotations/save`, name: "Old", rule: "winter" });
    act(c, "saved-ok");
    await flush();

    assert.deepEqual(store.full, [
      ...(removed ? [] : [{ id: "id-Old", name: "New", rule: "sea" }]),
      { id: "new-1", name: "Old", rule: "winter" },
    ]);
    if (removed) {
      assert.match(section(c), /That saved rotation no longer exists/);
      assert.equal(savedWs(hass, "list").length, 2, "reloads the stale list");
    }
    assert.equal(c._savedDialog, null);
  });
}

test("Rename refreshes instead of opening a dialog for a row with no ID", async () => {
  const { card: c, hass } = await openBuilder({ saved: [{ id: "", name: "Old", rule: "sea" }] });
  act(c, "saved-rename", { name: "Old" });
  await flush();
  assert.equal(c._savedDialog, null);
  assert.equal(savedWs(hass, "rename").length, 0);
  assert.equal(savedWs(hass, "list").length, 2);
});

test("Rename onto another saved name says so in words and keeps the dialog", async () => {
  const { card: c } = await openBuilder({ saved: [{ name: "A", rule: "sea" }, { name: "B", rule: "winter" }] });
  act(c, "saved-rename", { name: "A" });
  type(c, "b");
  act(c, "saved-ok");
  await flush();
  assert.equal(c._savedDialog.kind, "rename");
  assert.match(section(c), /Another saved rotation is already called that/);
});

test("Delete asks first; Delete in the question deletes", async () => {
  const { card: c, hass, store } = await openBuilder({ saved: [{ name: "Gone", rule: "sea" }, { name: "Stay", rule: "winter" }] });
  act(c, "saved-delete", { name: "Gone" });
  assert.equal(savedWs(hass, "delete").length, 0, "not before the confirmation");
  assert.match(section(c), /Delete the saved rotation “Gone”\?/);
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(savedWs(hass, "delete").map((m) => [m.saved_id, m.name]), [["id-Gone", undefined]]);
  assert.deepEqual(store.items.map((x) => x.name), ["Stay"]);
  assert.doesNotMatch(section(c), /data-name="Gone"/);
});

test("Cancel on the delete question deletes nothing", async () => {
  const { card: c, hass } = await openBuilder({ saved: [{ name: "Gone", rule: "sea" }] });
  act(c, "saved-delete", { name: "Gone" });
  act(c, "saved-cancel");
  assert.equal(savedWs(hass, "delete").length, 0);
  assert.equal(c._savedDialog, null);
});

test("error codes are worded for people", async () => {
  const { card: c, store } = await openBuilder({ saved: [{ name: "X", rule: "sea" }] });
  const cases = [
    [{ code: "not_loaded", message: "The library is not loaded" }, /The Art Library is not ready yet/],
    [{ code: "not_found", message: "No saved rotation" }, /That saved rotation no longer exists/],
    [{ code: "unknown_command", message: "frame_curator/saved_rotations/delete" }, /update Frame Curator/i],
    [{ code: "write_failed", message: "The saved rotations could not be written" }, /couldn&#39;t save the change[^<]*nothing was changed[^<]*log/i],
  ];
  for (const [err, text] of cases) {
    act(c, "saved-delete", { name: "X" });
    store.failNext = err;
    act(c, "saved-ok");
    await flush();
    assert.match(section(c), text, err.code);
  }
});

test("a save that could not be written keeps the dialog's list as it was and says so", async () => {
  const { card: c, store } = await openBuilder({ saved: [{ name: "Kept", rule: "sea" }] });
  act(c, "saved-save");
  type(c, "New");
  store.failNext = { code: "write_failed", message: "The saved rotations could not be written" };
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(c._saved.map((x) => x.name), ["Kept"]);
  assert.match(section(c), /Couldn&#39;t save the change/);
  assert.doesNotMatch(section(c), /Saved as New/);
});

test("a list that cannot be loaded says why", async () => {
  const store = fakeStore();
  store.failNext = { code: "not_loaded", message: "The library is not loaded" };
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const callWS = hass.callWS.bind(hass);
  hass.callWS = async (msg) => (msg.type.startsWith(`${DOMAIN}/saved_rotations/`) ? store.handle(msg) : callWS(msg));
  const { card: c } = await mountCard(hass);
  act(c, "builder");
  await flush();
  assert.match(section(c), /The Art Library is not ready yet/);
});

for (const outcome of ["rejects", "returns an old list"]) {
  test(`the replacement entry loads Saved when the first request ${outcome}`, async () => {
    const oldList = Promise.withResolvers();
    const currentList = Promise.withResolvers();
    const frames = [FRAME_A];
    const indexes = { entryA: makeIndex("entryA"), entryA2: makeIndex("entryA2") };
    const hass = makeHass({ frames, indexes });
    const callWS = hass.callWS;
    let lists = 0;
    hass.callWS = (msg) => {
      if (msg.type !== `${DOMAIN}/saved_rotations/list`) return callWS(msg);
      lists += 1;
      return lists === 1 ? oldList.promise : currentList.promise;
    };
    const { card: c } = await mountCard(hass, { frame: FRAME_A.media_player });
    act(c, "builder");
    act(c, "manager-panel", { pane: "saved" });
    assert.equal(lists, 1);
    assert.match(section(c), /Loading…/);

    delete indexes.entryA;
    frames[0] = { ...FRAME_A, entry_id: "entryA2" };
    await c._load();
    await c._load();
    assert.equal(c._index.frame.entry_id, "entryA2");
    act(c, "builder");
    act(c, "manager-panel", { pane: "saved" });
    if (outcome === "rejects") oldList.reject(new Error("Old request failed"));
    else oldList.resolve([{ id: "old", name: "Old list", rule: "sea" }]);
    await flush();

    assert.equal(lists, 2, "the replacement issues its own request");
    assert.match(section(c), /Loading…/);
    assert.doesNotMatch(section(c), /Old request failed|Old list/);
    currentList.resolve([{ id: "current", name: "Current list", rule: "winter" }]);
    await flush();
    assert.match(section(c), /data-name="Current list"/);
    assert.doesNotMatch(section(c), /Loading…|Old request failed|Old list/);
  });
}

// A shadow root whose dialog OK button can take the focus.
function focusableOk(c) {
  const focused = [];
  const ok = { tagName: "BUTTON", dataset: { act: "saved-ok" }, classList: { contains: () => false },
    focus(options) { focused.push(options); c.shadowRoot.activeElement = ok; } };
  c.shadowRoot.querySelector = (sel) => (/saved-ok/.test(sel) ? ok : null);
  return { ok, focused };
}

test("the delete confirmation takes the focus on Delete; Escape from there cancels", async () => {
  const { card: c, hass } = await openBuilder({ saved: [{ name: "Gone", rule: "sea" }] });
  const { ok, focused } = focusableOk(c);
  act(c, "saved-delete", { name: "Gone" });
  assert.equal(focused.length, 1, "the primary button has the focus, so Enter presses it");
  assert.equal(c.shadowRoot.activeElement, ok);
  // A re-render keeps it there.
  c._render();
  assert.equal(focused.length, 2);
  const event = keyEvent("Escape", [ok]);
  c.shadowRoot.dispatch("keydown", event);
  assert.equal(event.defaultPrevented, true);
  assert.equal(c._savedDialog, null);
  assert.equal(c._nav.cur.kind, "builder", "Escape cancelled the dialog, not the view");
  assert.equal(savedWs(hass, "delete").length, 0);
});

test("the overwrite question takes the focus on Replace", async () => {
  const { card: c } = await openBuilder({ rule: "sea", saved: [{ name: "Mine", rule: "winter" }] });
  const { focused } = focusableOk(c);
  act(c, "saved-save");
  type(c, "Mine");
  act(c, "saved-ok");
  await flush();
  assert.equal(c._savedDialog.kind, "overwrite");
  assert.ok(focused.length >= 1, "Replace has the focus");
});

test("a list request that started before a newer save reply does not overwrite it", async () => {
  const { card: c, hass, store } = await openBuilder({ saved: [{ name: "Old", rule: "sea" }] });
  // Hold the next list reply: it carries the list from before the save.
  const inner = hass.callWS;
  let release;
  hass.callWS = async (msg) => {
    if (msg.type.endsWith("/saved_rotations/list")) {
      const stale = JSON.parse(JSON.stringify(store.items));
      await new Promise((resolve) => { release = resolve; });
      return stale;
    }
    return inner(msg);
  };
  const listing = c._loadSaved();
  await flush();
  act(c, "saved-save");
  type(c, "New");
  act(c, "saved-ok");
  await flush();
  assert.deepEqual(c._saved.map((x) => x.name), ["New", "Old"]);
  release();
  await listing;
  await flush();
  assert.deepEqual(c._saved.map((x) => x.name), ["New", "Old"], "the stale list was dropped");
  assert.match(section(c), /data-name="New"/);
});

test("a list reply still lands when nothing newer arrived", async () => {
  const { card: c, store } = await openBuilder({ saved: [{ name: "Old", rule: "sea" }] });
  store.handle({ type: `${DOMAIN}/saved_rotations/save`, name: "Elsewhere", rule: "winter" });
  await c._loadSaved();
  assert.deepEqual(c._saved.map((x) => x.name), ["Elsewhere", "Old"]);
});

test("Rename and Delete are disabled while a Switch to runs", async () => {
  let finish;
  const { card: c, hass } = await openBuilder({
    saved: [{ name: "Beach", rule: "sea" }],
    service: () => new Promise((resolve) => { finish = () => resolve({ context: {}, response: { count: 2 } }); }),
  });
  act(c, "saved-switch", { name: "Beach" });
  await flush();
  const s = section(c);
  for (const op of ["switch", "rename", "delete"]) {
    assert.match(s, new RegExp(`data-act="saved-${op}" data-name="Beach"[^>]* disabled`), op);
  }
  act(c, "saved-rename", { name: "Beach" });
  act(c, "saved-delete", { name: "Beach" });
  assert.equal(c._savedDialog, null, "no dialog opens while switching");
  finish();
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "set_rule").length, 1);
  assert.doesNotMatch(section(c), /data-act="saved-rename" data-name="Beach" disabled/);
  act(c, "saved-delete", { name: "Beach" });
  assert.equal(c._savedDialog.kind, "delete");
});

test("after a long-rule Switch to, the single photos and the count are right", async () => {
  const stale = (prefix, base) => Array.from({ length: 14 }, (_, i) => `${prefix}#${(base + i).toString(16)}`);
  // In the builder's own order (includes, then excludes, each sorted), so the
  // draft reads back unchanged.
  const rule = ["winter", ...stale("+", 0xa0000000), "+#aaaaaaaa", ...stale("-", 0xb0000000), "-#cccccccc"].join(", ");
  assert.ok(rule.length > 255);
  const { card: c } = await openBuilder({ rule: "sea", saved: [{ name: "Long", rule }] });
  act(c, "saved-switch", { name: "Long" });
  await flush();
  act(c, "manager-scope", { scope: "all" });
  const out = html(c);
  const section = (out.match(/<section class="singles"[^>]*>[\s\S]*?<\/section>/) || [""])[0];
  const [, included = "", excluded = ""] = section.split(/<div class="singles-row (?:inc|exc)">/);
  for (const [row, known] of [[included, "aaaaaaaa"], [excluded, "cccccccc"]]) {
    assert.match(row, /<span class="c">15<\/span>/);
    // Closed: five photos, and the rest behind Show all.
    assert.equal((row.match(/<div class="single[ "]/g) || []).length, 5);
    assert.match(row, /aria-expanded="false">Show all 15<\/button>/);
    // The last photo of the rule comes first: it is the one that is in the library.
    assert.match(row, new RegExp(`^(?:(?!<div class="single[ "])[\\s\\S])*<div class="single[^>]*><button class="single-open" data-act="open-pid" data-pid="${known}"`));
    assert.equal((row.match(/<small>not in library/g) || []).length, 4);
  }
  // winter (b, c) + a - c = a, b.
  assert.match(out, /class="rule-line"[\s\S]*?<span class="summary-count">2 photos<\/span>/);
  assert.equal(c._previewCount(), 2);
  assert.equal(c._ruleText(), rule);
});

test("the rule in a row's title and the name in the dialogs are escaped", async () => {
  const name = `<b>"x"`;
  const rule = `sea, x"><img src=y onerror=alert(1)>`;
  const { card: c } = await openBuilder({ saved: [{ name, rule }] });
  let s = section(c);
  assert.doesNotMatch(s, /<img src=y/);
  assert.match(s, /title="sea, x&quot;&gt;&lt;img src=y onerror=alert\(1\)&gt;"/);
  act(c, "saved-delete", { name });
  s = section(c);
  assert.match(s, /Delete the saved rotation “&lt;b&gt;&quot;x&quot;”\?/);
  assert.doesNotMatch(s, /<b>"x"/);
  act(c, "saved-cancel");
  act(c, "saved-rename", { name });
  s = section(c);
  assert.match(s, /Rename “&lt;b&gt;&quot;x&quot;” to/);
  assert.match(s, /class="saved-name"[^>]*value="&lt;b&gt;&quot;x&quot;"/);
  assert.doesNotMatch(s, /<b>"x"/);
});

test("a long rule's tooltip is cut but its status holds the last term", async () => {
  const { card: c } = await openBuilder({ saved: [{ name: "Long", rule: LONG_RULE }, { name: "Short", rule: "sea" }] });
  const titles = [...section(c).matchAll(/<div class="saved-description" title="([^"]*)">/g)].map((m) => m[1]);
  assert.equal(titles.length, 2);
  const readable = LONG_RULE.replace("sea-snow", "sea - snow").replaceAll("+#", "+ #").replaceAll("-#", "- #");
  assert.equal(titles[0], `${readable.slice(0, 200)}…`);
  assert.equal(titles[1], "sea");
  assert.match(section(c), /<span class="saved-status">[^]*?<span class="rt x">#b000000e<\/span><\/span><\/span>/);
});

test("leaving the builder closes an open dialog", async () => {
  const { card: c } = await openBuilder({ saved: [{ name: "x", rule: "sea" }] });
  act(c, "saved-save");
  act(c, "close");
  act(c, "builder");
  await flush();
  assert.equal(c._savedDialog, null);
  assert.doesNotMatch(section(c), /class="saved-name"/);
});
