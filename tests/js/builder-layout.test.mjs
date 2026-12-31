// The rotation manager uses the same draft and actions as the tag galleries.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", tags: ["sea"] },
  { id: "b.jpg", title: "b", tags: ["sea", "antique-etchings"] },
  { id: "c.jpg", title: "c", tags: ["winter"] },
];

const TAGS = [
  { tag: "antique-etchings", count: 1 },
  { tag: "sea", count: 2 },
  { tag: "winter", count: 1 },
];

async function builder({ frame = {}, service, index, saved = [] } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = makeIndex("entryA", {
    items: ITEMS, tags: TAGS,
    frame: { playlist: ["a.jpg"], cursor: 0, favorites: ["c.jpg"], ...frame },
  });
  const hass = makeHass({
    display: a.display,
    full: a.full,
    states: { [a.ids.tv_window]: { state: "20", attributes: { min: 1, max: 200, step: 1 } } },
    indexes: { entryA: index ? () => index(data) : data },
    service,
  });
  const callWS = hass.callWS;
  hass.callWS = (message) => message.type === "frame_curator/saved_rotations/list"
    ? Promise.resolve(saved) : callWS(message);
  const { card } = await mountCard(hass);
  act(card, "builder");
  await flush();
  return card;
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
const pane = (c, key) => html(c).match(new RegExp(`<section id="manager-${key}"[\\s\\S]*?</section>`))?.[0] ?? "";
const tab = (c, key) => html(c).match(new RegExp(`<button[^>]*data-act="manager-panel" data-pane="${key}"[^>]*>`))?.[0] ?? "";
const action = (c, key) => html(c).match(new RegExp(`<button[^>]*data-act="${key}"[^>]*>`))?.[0] ?? "";
const status = (c) => html(c).match(/<div class="manager-status"[^>]*>(.*?)<\/div>/)?.[1] ?? "";
const css = (c) => (html(c).match(/<style>([\s\S]*?)<\/style>/) || ["", ""])[1];
const rule = (c, selector) => {
  const m = css(c).match(new RegExp(`(?:^|[}\\s])${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*\\{([^}]*)\\}`));
  return m ? m[1] : null;
};

test("no tag name in the manager opens a grid", async () => {
  const c = await builder();
  assert.equal(c._nav.cur.kind, "builder");
  const window_ = () => html(c).slice(html(c).indexOf('data-panel="window"'));
  assert.doesNotMatch(window_(), /data-act="open-tag"|data-act="open-favs"/);
  act(c, "manager-pick", { sign: "inc" });
  assert.match(window_(), /data-act="tag-pick"/);
  assert.doesNotMatch(window_(), /data-act="open-tag"|data-act="open-favs"/);
});

test("a setting's label does not stretch, so its control sits next to it", async () => {
  const c = await builder();
  const sl = rule(c, ".setting .sl");
  assert.ok(sl, ".setting .sl rule exists");
  assert.doesNotMatch(sl, /flex:\s*1\b/);
});

test("manager panels open one at a time and the active button collapses its panel", async () => {
  const c = await builder();
  const panes = ["saved", "playback", "settings"];
  for (const open of [null, ...panes, null]) {
    if (open || tab(c, "settings").includes('aria-expanded="true"')) {
      act(c, "manager-panel", { pane: open || "settings" });
    }
    for (const key of panes) {
      assert.match(tab(c, key), new RegExp(`aria-controls="manager-${key}"`));
      assert.match(tab(c, key), new RegExp(`aria-expanded="${open === key}"`));
      const section = pane(c, key);
      assert.ok(section);
      assert.equal(/\shidden\b/.test(section.split(">")[0]), open !== key);
    }
  }
});

test("row buttons name their exact tag and expose which terms are active", async () => {
  const c = await builder();
  act(c, "b-inc", { tag: "sea" });
  act(c, "b-exc", { tag: "antique-etchings" });
  const button = (name) => html(c).match(new RegExp(`<button class="tag-pick[^"]*"[^>]*data-library-tag="${name}"[^>]*>.*?</button>`))?.[0] ?? "";
  const added = '<span class="tag-note">✓ Added</span>';
  act(c, "manager-pick", { sign: "inc" });
  assert.match(button("sea"), /data-act="tag-pick" data-tag="sea"[^>]*aria-pressed="true"/);
  assert.ok(button("sea").includes(added));
  assert.match(button("antique-etchings"), /aria-pressed="false"/);
  assert.match(button("favorites"), /data-act="tag-pick" data-library-tag="favorites"[^>]*aria-pressed="false"/);
  act(c, "manager-pick", { sign: "exc" });
  assert.match(button("sea"), /aria-pressed="false"/);
  assert.match(button("antique-etchings"), /data-tag="antique-etchings"[^>]*aria-pressed="true"/);
  assert.ok(button("antique-etchings").includes(added));
});

test("tag search updates visible rows in place and keeps their name and count", async () => {
  const c = await builder();
  act(c, "manager-pick", { sign: "inc" });
  const rows = ["favorites", "antique-etchings", "sea", "winter"].map((tag) => ({
    dataset: { libraryTag: tag }, hidden: false,
  }));
  const win = { contains: () => false, querySelector: () => null,
    querySelectorAll: (s) => s === ".taglist .tag-pick" ? rows : [] };
  c.shadowRoot.querySelector = (s) => (s === ".panel.window" ? win : null);
  const field = { value: "  SEA ", classList: { contains: (name) => name === "manager-search" } };
  c.shadowRoot.dispatch("input", { target: field });
  assert.deepEqual(rows.map((row) => row.hidden), [true, true, false, true]);
  act(c, "b-inc", { tag: "sea" });
  assert.match(html(c), /class="manager-search"[^>]*value="  SEA "/);
  assert.match(html(c), /data-library-tag="winter"[^>]* hidden/);
  assert.match(html(c), /data-library-tag="sea"[^>]*><b class="tag-name">sea<\/b><span class="tag-note">✓ Added<\/span>/);
});

test("active term chips remove only their own term and Clear tags keeps the other group", async () => {
  const c = await builder();
  c._loadDraft("sea-winter+favorites, winter");
  act(c, "g-select", { i: "0" });
  assert.match(action(c, "g-select"), /data-i="0"[\s\S]*aria-selected="true"[^>]*aria-label="Group 1, 2 required · 1 excluded, 0 photos"/);
  const active = html(c).match(/<div class="condition-columns">[\s\S]*?<\/section>/)?.[0] ?? "";
  assert.match(active, /data-act="b-inc" data-tag="sea"[^>]*aria-label="Remove required tag sea"/);
  assert.match(active, /data-act="b-exc" data-tag="winter"[^>]*aria-label="Remove excluded tag winter"/);
  assert.match(active, /data-act="fav-inc"[^>]*aria-label="Remove required favorites"/);
  act(c, "b-exc", { tag: "winter" });
  assert.equal(c._draftText(), "sea+favorites, winter");
  act(c, "clear");
  assert.equal(c._draftText(), " winter", "Clear preserves the remaining group's original text");
});

test("the saved dialog gains focus and keeps its name and caret on a settings refresh", async () => {
  const c = await builder();
  act(c, "manager-panel", { pane: "saved" });
  const focus = [];
  const field = {
    value: "", classList: { contains: (name) => name === "saved-name" },
    focus(options) { focus.push(options); c.shadowRoot.activeElement = this; },
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; },
  };
  c.shadowRoot.querySelector = (selector) => selector === ".saved-name" ? field : null;
  act(c, "saved-save");
  assert.match(pane(c, "saved"), /class="saved-name"/);
  assert.deepEqual(focus, [{ preventScroll: true }]);
  field.value = "My rotation";
  field.setSelectionRange(4, 7);
  c.shadowRoot.dispatch("input", { target: field });
  c._hass.states["number.living_room_frame_cache_on_tv"].state = "30";
  c.hass = c._hass;
  assert.match(tab(c, "saved"), /aria-expanded="true"/);
  assert.match(pane(c, "saved"), /value="My rotation"/);
  assert.deepEqual([field.selectionStart, field.selectionEnd, focus.length], [4, 7, 2]);
});

test("settings refresh keeps the selected panel and trim stays out of Playback", async () => {
  const c = await builder();
  act(c, "manager-panel", { pane: "settings" });
  assert.match(pane(c, "settings"), /data-set="tv_window"[^>]*value="20"/);
  c._hass.states["number.living_room_frame_cache_on_tv"].state = "30";
  c.hass = c._hass;
  assert.match(tab(c, "settings"), /aria-expanded="true"/);
  assert.match(pane(c, "settings"), /data-set="tv_window"[^>]*value="30"/);
  assert.match(pane(c, "settings"), /data-key="trim_tv"/);
  assert.doesNotMatch(pane(c, "playback"), /data-key="trim_tv"|data-set=/);
});

test("Playback shows the current picture and position after an index refresh", async () => {
  let cursor = 0;
  const c = await builder({ frame: { playlist: ["a.jpg", "b.jpg"] }, index(data) {
    return { ...data, frame: { ...data.frame, cursor } };
  } });
  act(c, "manager-panel", { pane: "playback" });
  assert.match(pane(c, "playback"), /<img[^>]*src="\/thumb\/a.jpg"[^>]*>[\s\S]*Now showing · 1 of 2/);
  cursor = 1;
  await c._load();
  assert.match(tab(c, "playback"), /aria-expanded="true"/);
  assert.match(pane(c, "playback"), /<img[^>]*src="\/thumb\/b.jpg"[^>]*>[\s\S]*Now showing · 2 of 2/);
  for (const key of ["previous", "next", "shuffle"]) assert.match(pane(c, "playback"), new RegExp(`data-key="${key}"`));
});

test("Playback explains an empty playlist without inventing a position", async () => {
  const c = await builder({ frame: { playlist: [], cursor: -1 } });
  act(c, "manager-panel", { pane: "playback" });
  assert.match(pane(c, "playback"), /No pictures in this rotation/);
  assert.doesNotMatch(pane(c, "playback"), /Now showing|<img/);
});

test("failed Apply leaves the manager open with its draft and actionable error", async () => {
  const c = await builder({ service: () => ({ response: { error: "Frame refused rule" } }) });
  act(c, "b-inc", { tag: "sea" });
  act(c, "apply");
  await flush();
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(c._draftText(), "winter+sea");
  assert.match(html(c), /class="draft-feedback warn" role="status">Frame refused rule/);
  assert.match(html(c), /data-act="apply">Apply to rotation/);
  assert.deepEqual(c._hass.calls.services.map(({ service, data }) => [service, data]), [
    ["set_rule", { rule: "winter+sea", saved_link: "keep" }],
  ]);
});

test("Back from a photo restores the builder's tag list scroll", async () => {
  const c = await builder();
  // The fake shadow root has no DOM: give it the builder's tag list.
  const list = { scrollTop: 480 };
  c.shadowRoot.querySelector = (sel) => (sel === ".bgrid.scroll" && c._builder ? list : null);
  act(c, "open-photo", { id: "a.jpg" });
  list.scrollTop = 0; // a fresh builder DOM starts at the top
  act(c, "nav-back");
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(list.scrollTop, 480);
});

test("a builder opened again after × starts at the top of the tag list", async () => {
  const c = await builder();
  const list = { scrollTop: 480 };
  c.shadowRoot.querySelector = (sel) => (sel === ".bgrid.scroll" && c._builder ? list : null);
  act(c, "open-photo", { id: "a.jpg" });
  act(c, "nav-back");
  assert.equal(list.scrollTop, 480, "Back keeps the position");
  act(c, "close");
  act(c, "builder");
  assert.equal(c._nav.cur.kind, "builder");
  assert.equal(list.scrollTop, 0, "a fresh builder is a fresh view");
});

test("case, tag order, group order, favorite aliases and blank tabs do not create edits", async () => {
  const c = await builder({
    frame: { rule: "sea+winter-antique-etchings, faves, +#aaaaaaaa, -#bbbbbbbb" },
    saved: [{ id: "winter", name: "Winter holidays", rule: "-#BBBBBBBB, FAVORITES+#AAAAAAAA, WINTER+SEA-ANTIQUE-ETCHINGS" }],
  });
  c._loadDraft("favorites, Winter+Sea-antique-etchings, -#bbbbbbbb, +#aaaaaaaa");
  act(c, "g-add");
  assert.match(status(c), /Current Rotation · Saved as Winter holidays/);
  assert.match(pane(c, "saved"), /Applied to this frame/);
  assert.match(action(c, "apply"), /\bdisabled\b/);
  assert.match(action(c, "discard-draft"), /\bdisabled\b/);
});

test("a different picture exception enables edits even if the photo count stays the same", async () => {
  const c = await builder({
    frame: { rule: "sea, +#aaaaaaaa" },
    saved: [{ name: "My edits", rule: "#BBBBBBBB, SEA" }],
  });
  c._loadDraft("sea, +#bbbbbbbb");
  act(c, "g-select", { i: "0" });
  assert.match(status(c), /Edits match My edits/);
  assert.match(pane(c, "saved"), /Matches edits/);
  assert.doesNotMatch(action(c, "apply"), /\bdisabled\b/);
  assert.doesNotMatch(action(c, "discard-draft"), /\bdisabled\b/);
  assert.match(html(c), /Edited — not applied[\s\S]*?2 photos/);
  act(c, "discard-draft");
  assert.match(status(c), /Current Rotation isn't saved.*data-act="saved-save".*Save as…/);
  assert.match(action(c, "apply"), /\bdisabled\b/);
});

test("unmatched edits have no saved status and the compact rule summary expands", async () => {
  const c = await builder();
  act(c, "b-inc", { tag: "sea" });
  assert.equal(status(c), "");
  assert.match(action(c, "manager-summary"), /aria-expanded="false"/);
  act(c, "manager-summary");
  assert.match(action(c, "manager-summary"), /aria-expanded="true"/);
  assert.match(html(c), /Edited — not applied<\/span><b class="rule-text" id="manager-rule"><span class="rg"><span class="rt">winter<\/span> <b class="ro">\+<\/b> <span class="rt">sea<\/span><\/span><\/b><span class="summary-count"><span class="warn">no matches<\/span><\/span>/);
});

test("removing a manager group requires confirmation and preserves picture exceptions", async () => {
  const c = await builder({ frame: { rule: "sea+#aaaaaaaa, winter" } });
  act(c, "g-del");
  assert.equal(c._draftText(), "sea+#aaaaaaaa, winter");
  assert.match(html(c), /Remove group 1\?/);
  act(c, "g-cancel");
  assert.equal(c._draftText(), "sea+#aaaaaaaa, winter");
  act(c, "g-del");
  act(c, "g-confirm");
  assert.match(c._draftText(), /#aaaaaaaa, winter/);
  assert.doesNotMatch(c._draftText(), /sea/);
});

test("compact section controls keep a section selected and can return to Groups", async () => {
  const c = await builder();
  assert.match(action(c, "manager-section"), /data-pane="groups"[^>]*aria-pressed="true"/);
  act(c, "manager-section", { pane: "saved" });
  act(c, "manager-section", { pane: "saved" });
  assert.equal(c._nav.cur.pane, "saved");
  act(c, "manager-section", { pane: "groups" });
  assert.equal(c._nav.cur.pane, null);
});

test("the photo editor's favorites name opens the favorites grid, and Back returns", async () => {
  const c = await builder();
  act(c, "open-photo", { id: "c.jpg" });
  assert.match(html(c), /<button class="bt" data-act="open-favs">/);
  act(c, "open-favs");
  assert.deepEqual([c._nav.cur.kind, c._view], ["grid", c.constructor.FAV_VIEW]);
  act(c, "nav-back");
  assert.deepEqual([c._nav.cur.kind, c._lightbox.id], ["picture", "c.jpg"]);
});
