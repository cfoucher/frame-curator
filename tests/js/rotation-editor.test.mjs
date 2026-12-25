// The shared rotation editor outside Manage rotation: the tag gallery and the opened photo.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["snow", "winter"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["snow", "mountains"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["snow"] },
  { id: "d.jpg", title: "d", pid: "dddddddd", tags: ["summer"] },
];
const TAGS = ["mountains", "snow", "summer", "winter"].map((tag) => ({ tag, count: 1 }));

async function card(rule = "winter, snow+mountains") {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = { rule, favorites: [], playlist: ["a.jpg"] };
  const brightness = a.ids.art_brightness;
  const hass = makeHass({
    display: a.display, full: a.full,
    states: { [brightness]: { state: "3", attributes: { min: 0, max: 10, step: 1 } } },
    indexes: { entryA: () => makeIndex("entryA", { items: ITEMS, tags: TAGS, frame: { rule: data.rule, favorites: data.favorites, playlist: data.playlist, tag_edit: true } }) },
  });
  const { card: c } = await mountCard(hass);
  return { c, hass, data, brightness, ruleId: a.ids.rotation_rule };
}

function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}

const html = (c) => c.shadowRoot.innerHTML;
// The open window's markup, without the style block and the card behind it.
const win = (c) => html(c).slice(html(c).indexOf('data-panel="window"'));

test("a tag row is one part: the name opens the tag, + and − edit the selected group", async () => {
  const { c } = await card();
  const row = c._tagRowHtml("snow & ice", '<span class="c">7</span>', true, false);
  assert.match(row, /^<div class="brow" role="group" aria-label="snow &amp; ice" data-library-tag="snow &amp; ice">\s*<button class="bt" data-act="open-tag" data-tag="snow &amp; ice"><span class="tag-name">snow &amp; ice<\/span>\s*<span class="c">7<\/span><\/button>/);
  assert.match(row, /<button class="b inc" data-act="b-inc" data-tag="snow &amp; ice" aria-label="Require snow &amp; ice" aria-pressed="true">/);
  assert.match(row, /<button class="b " data-act="b-exc" data-tag="snow &amp; ice" aria-label="Exclude snow &amp; ice" aria-pressed="false">/);
  const favorites = c._tagRowHtml("favorites", "", false, true, { favorite: true, hidden: true });
  assert.match(favorites, /data-library-tag="favorites" hidden>\s*<button class="bt" data-act="open-favs">/);
  assert.match(favorites, /data-act="fav-exc" aria-label="Exclude favorites" aria-pressed="true"/);
  assert.doesNotMatch(favorites, /data-tag=/);
  const here = c._tagRowHtml("snow", "", false, false, { here: true });
  assert.match(here, /<span class="bt"><span class="tag-name">snow<\/span>\s*<\/span>/);
  assert.doesNotMatch(here, /open-tag/);
});

test("group tabs carry a mark only when asked, as a sign and a word", async () => {
  const { c } = await card();
  act(c, "builder");
  const marks = { groups: new Map([[1, ["snow", "mountains"]]]), blocked: new Map([[0, ["winter"]]]) };
  const plainTabs = c._managerGroupHtml(c._cur());
  assert.doesNotMatch(plainTabs, /class="match/);
  const marked = c._managerGroupHtml(c._cur(), marks, "photo");
  assert.match(marked, /aria-label="Group 1, 1 required · 0 excluded, excludes this photo">\s*<strong>Group 1 <span class="match no" aria-hidden="true">✕<span class="wide-only"> excludes this photo<\/span><\/span><\/strong>/);
  assert.match(marked, /aria-label="Group 2, 2 required · 0 excluded, has this photo">\s*<strong>Group 2 <span class="match" aria-hidden="true">✓<span class="wide-only"> has this photo<\/span><\/span><\/strong>/);
  assert.match(c._managerGroupHtml(c._cur(), marks, "tag"), /, has this tag">/);
  assert.equal(marked.replace(/, (has|excludes) this photo(?=")| <span class="match[\s\S]*?<\/span><\/span>/g, ""), plainTabs, "nothing else changes");
});

async function gallery(rule) {
  const made = await card(rule);
  act(made.c, "tag", { tag: "snow" });
  await flush();
  return made;
}

// The new group button stands in the open editor: open it first.
function addTag(c) {
  if (!c._galleryExpanded()) act(c, "gallery-expand");
  act(c, "gallery-add");
}

test("a tag gallery opens its editor above the photos with Edit rotation, and calls no service", async () => {
  const { c, hass } = await gallery();
  assert.match(html(c), /<button class="pill" data-act="gallery-expand" data-pane="rotation" aria-controls="manager-rotation" aria-expanded="false">Edit rotation/);
  assert.match(html(c), /<div class="scroll">\s*<section id="manager-rotation" class="manager-pane" aria-label="Edit rotation" hidden>\s*<div class="builder rotation-edit"><\/div>\s*<\/section>/);
  assert.match(html(c), /<div class="builder rotation-bar" hidden>\s*<div class="after-apply" role="status" data-key=""><\/div>\s*<div class="bar-draft"><\/div>\s*<\/div>/);
  assert.equal(c._builderLoaded, false, "opening alone does not load the draft");
  act(c, "gallery-expand");
  const page = html(c);
  assert.match(page, /aria-controls="manager-rotation" aria-expanded="true"/);
  assert.match(page, /<div class="membership"><p class="member in">[\s\S]*?<span>2 of 3 photos in the rotation: group 1 \(winter\), group 2 \(snow \+ mountains\)<\/span>/);
  assert.match(page, /aria-label="Group 2, 2 required · 0 excluded, has this tag">/);
  assert.match(page, /<h2>This tag<\/h2><span class="manager-hint">Edits go to group 1<\/span>/);
  assert.match(page, /<div class="taglist"><div class="brow" role="group" aria-label="snow" data-library-tag="snow">\s*<span class="bt"><span class="tag-name">snow<\/span>\s*<span class="c">3<\/span><\/span>/);
  assert.match(page, /<div class="builder rotation-bar">\s*<div class="after-apply" role="status" data-key=""><\/div>/);
  assert.match(page, /<span class="rl-label">Current rotation:<\/span><b>winter, snow\+mountains<\/b><span class="summary-count">2 photos<\/span>/);
  assert.match(page, /data-act="discard-draft" disabled>Discard all edits<\/button>\s*<button class="pill primary" data-act="apply" disabled>Apply to rotation/);
  assert.ok(page.indexOf('id="manager-rotation"') < page.indexOf('data-id="a.jpg"'), "the editor stands before the photos");
  assert.ok(page.indexOf('data-id="c.jpg"') < page.indexOf('class="builder rotation-bar"'), "the bar stands after them");
  assert.doesNotMatch(win(c), /class="gallery-edit|id="gallery-draft"|class="gchip|Clear group|summary-arrow/);
  assert.deepEqual(hass.calls.services, []);
});

test("an edit in the tag gallery shows Now, After Apply and the photos before and after", async () => {
  const { c, hass } = await gallery();
  addTag(c);
  const page = html(c);
  assert.equal(c._draftText(), "winter, snow+mountains, snow");
  assert.match(page, /<strong class="member-when">Now<\/strong> 2 of 3 photos in the rotation: group 1 \(winter\), group 2 \(snow \+ mountains\)/);
  assert.match(page, /<div class="builder rotation-bar changed">\s*<div class="after-apply" role="status" data-key="true\|All 3 photos in the rotation: group 1 \(winter\), group 2 \(snow \+ mountains\), group 3 \(snow\)">/);
  assert.match(page, /<strong class="member-when next">After Apply<\/strong> All 3 photos in the rotation: group 1 \(winter\), group 2 \(snow \+ mountains\), group 3 \(snow\)/);
  assert.match(page, /<span class="rl-label">Edited — not applied<\/span><b>winter, snow\+mountains, snow<\/b><span class="summary-count">2 → 3 photos<\/span>/);
  assert.match(page, /<h2>This tag<\/h2><span class="manager-hint">Edits go to group 3<\/span>/);
  act(c, "manager-summary");
  assert.match(html(c), /data-act="manager-summary" aria-controls="manager-rule" aria-expanded="true"/);
  assert.deepEqual(hass.calls.services, []);
});

test("All art and Favorites get no editor", async () => {
  const { c } = await card();
  for (const view of ["all", "favs"]) {
    act(c, view);
    assert.doesNotMatch(win(c), /rotation-edit|rotation-bar|gallery-expand|manager-rotation/);
    assert.equal(c._editorParts(), null);
  }
});

test("Remove group asks first in the tag gallery, and Escape cancels the question without closing", async () => {
  const { c } = await gallery();
  act(c, "gallery-expand");
  act(c, "g-del");
  assert.equal(c._draftText(), "winter, snow+mountains");
  assert.match(html(c), /Remove group 1\?/);
  const event = { key: "Escape", preventDefault() { this.stopped = true; } };
  c._onWindowKey(event);
  assert.equal(event.stopped, true);
  assert.equal(c._view, "snow", "the window stays open");
  assert.doesNotMatch(html(c), /Remove group 1\?/);
  act(c, "g-del");
  act(c, "g-select", { i: "1" });
  assert.doesNotMatch(html(c), /Remove group \d\?/, "another group drops the question");
  act(c, "g-del");
  act(c, "g-confirm");
  assert.equal(c._draftText(), "winter");
});

test("the Remove question leaves no key in the history entry, and closing the editor drops it", async () => {
  const { c } = await gallery();
  act(c, "gallery-expand");
  const entry = { ...c._nav.cur };
  act(c, "g-del");
  act(c, "g-cancel");
  assert.deepEqual(c._nav.cur, entry, "Cancel");
  act(c, "g-del");
  c._onWindowKey({ key: "Escape", preventDefault() {} });
  assert.deepEqual(c._nav.cur, entry, "Escape");
  act(c, "g-del");
  act(c, "g-select", { i: "1" });
  assert.deepEqual(c._nav.cur, entry, "another group");
  act(c, "g-del");
  act(c, "gallery-expand");
  act(c, "gallery-expand");
  assert.doesNotMatch(html(c), /Remove group \d\?/, "closed and opened again: no question");
  assert.equal("removeGroup" in c._nav.cur, false);
});

test("After Apply names the right group after an edit that leaves the rule's text as it was", async () => {
  const { c } = await gallery("winter, snow");
  act(c, "gallery-expand");   // opens on group 2: snow has its own group
  act(c, "g-select", { i: "0" });
  act(c, "clear");            // group 1 is empty now, snow is group 2
  act(c, "g-del");
  act(c, "g-confirm");        // group 1 is gone, snow is group 1; the rule's text did not change
  const after = c._editorParts().after;
  assert.match(after, /After Apply<\/strong> All 3 photos in the rotation: group 1 \(snow\)/);
  c._keptFacts = {};
  assert.equal(c._editorParts().after, after, "a kept sentence equals a fresh one");
});

test("After Apply says why Apply would refuse the draft, with the cross", async () => {
  const { c, hass } = await gallery();
  act(c, "gallery-expand");
  act(c, "g-add");
  act(c, "b-exc", { tag: "snow" });       // group 3 only excludes
  let bar = c._rotationBarHtml(c._editorParts());
  assert.match(bar, /data-key="false\|Group 3 needs at least one \+ tag or favorites\.">\s*<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span><strong class="member-when next">After Apply<\/strong> Group 3 needs at least one \+ tag or favorites\.<\/span>/);
  act(c, "discard-draft");
  act(c, "g-select", { i: "0" });
  act(c, "clear");                         // group 1 has nothing left
  assert.match(c._editorParts().after, /After Apply<\/strong> Group 1 needs at least one \+ tag or favorites\./);
  const { c: none } = await gallery("winter");
  act(none, "gallery-expand");
  act(none, "b-inc", { tag: "summer" });  // a valid rule that no photo matches
  bar = none._rotationBarHtml(none._editorParts());
  assert.match(bar, /<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span><strong class="member-when next">After Apply<\/strong> No photo matches this rule<\/span>/);
  assert.match(bar, /<span class="summary-count">1 → <span class="warn">no matches<\/span><\/span>/);
  assert.deepEqual(hass.calls.services, []);
});

test("Now says that the previous rotation keeps playing when the applied rule matches no photo", async () => {
  const { c, data } = await gallery("nosuchtag");
  act(c, "gallery-expand");
  assert.match(c._editorParts().editor, /<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span>The rule matches no photo; the previous rotation keeps playing<\/span>/);
  data.playlist = [];          // nothing plays: the usual sentence
  await c._load();
  await flush();
  assert.match(c._editorParts().editor, /<span>None of the 3 photos in the rotation<\/span>/);
});

test("without an index the bar says 0 photos, not no matches", async () => {
  const { c } = await card("winter");
  c._loadDraft("winter");
  assert.match(c._rotationDraftHtml({ changed: false }), /<span class="summary-count">1 photos<\/span>/, "winter: a.jpg");
  c._loadDraft("nosuchtag");
  assert.match(c._rotationDraftHtml({ changed: true }), /<span class="summary-count"><span class="warn">no matches<\/span><\/span>/);
  c._index = null;             // as when the index could not be read: nothing is known about matches
  assert.match(c._rotationDraftHtml({ changed: true }), /<span class="summary-count">0 photos<\/span>/);
});

test("the header of a tag gallery has one rotation button, Edit rotation, open or closed", async () => {
  const { c } = await gallery();
  for (const open of [false, true]) {
    const head = win(c).split('<div class="scroll">')[0];
    assert.equal(head.match(/data-act="gallery-expand"/g).length, 1, `one button, open: ${open}`);
    assert.match(head, new RegExp(`data-act="gallery-expand" data-pane="rotation" aria-controls="manager-rotation" aria-expanded="${open}">Edit rotation`));
    assert.doesNotMatch(head, /gallery-add|gallery-split/);
    assert.doesNotMatch(win(c), /Add to rotation/);
    act(c, "gallery-expand");
  }
});

test("Edit rotation opens and closes the editor and never changes the draft; the new group button stands beside the sentence", async () => {
  const { c, hass } = await gallery();          // snow stands only in the bigger group "snow + mountains"
  act(c, "gallery-expand");
  assert.equal(c._draftText(), "winter, snow+mountains");
  assert.equal(c._group, 0, "the tag has no group of its own: the selection stays");
  assert.match(html(c), /<div class="membership"><p class="member in">[\s\S]*?<\/p><button class="pill" data-act="gallery-add"><span aria-hidden="true">＋<\/span><span>Add<\/span> <span class="tag-name">snow<\/span> <span>as a new group<\/span><\/button><\/div>/);
  act(c, "gallery-expand");
  assert.doesNotMatch(win(c), /gallery-add/, "closed: no new group button anywhere");
  act(c, "gallery-expand");
  assert.equal(c._draftText(), "winter, snow+mountains");
  assert.deepEqual(hass.calls.services, []);
});

test("a tag with its own group opens on that group and gets no new group button", async () => {
  const { c, hass } = await gallery("winter, snow");
  act(c, "gallery-expand");
  assert.equal(c._group, 1);
  assert.equal(c._draftText(), "winter, snow");
  assert.match(html(c), /<span class="manager-hint">Edits go to group 2<\/span>/);
  assert.doesNotMatch(win(c), /gallery-add/);
  act(c, "g-select", { i: "0" });
  act(c, "gallery-expand");
  assert.equal(c._group, 0, "closing selects nothing");
  act(c, "gallery-expand");
  assert.equal(c._group, 1, "each opening selects the tag's own group");
  assert.equal(c._draftText(), "winter, snow");
  assert.deepEqual(hass.calls.services, []);
});

test("the new group button adds the tag as a group of its own, selects it and goes away", async () => {
  const { c, hass } = await gallery();          // "winter, snow+mountains": the button is there
  act(c, "gallery-expand");
  assert.match(win(c), /data-act="gallery-add"/);
  act(c, "gallery-add");
  assert.equal(c._draftText(), "winter, snow+mountains, snow");
  assert.equal(c._group, 2);
  assert.equal(c._galleryExpanded(), true);
  assert.doesNotMatch(win(c), /gallery-add/, "the tag has its own group now");
  assert.match(html(c), /After Apply<\/strong> All 3 photos in the rotation/);
  assert.deepEqual(hass.calls.services, []);
});

test("the new group button fills an empty group and keeps other edits and picture exceptions", async () => {
  const { c } = await gallery("winter, snow+mountains, -#dddddddd");
  act(c, "gallery-expand");
  act(c, "b-inc", { tag: "summer" });           // another edit, in group 1
  act(c, "g-add");                               // an empty group 3, selected
  act(c, "gallery-add");
  assert.deepEqual(c._groups.map((group) => [...group.inc].sort()), [["summer", "winter"], ["mountains", "snow"], ["snow"]],
    "the empty group got the tag: no fourth group, and the other edit stays");
  assert.equal(c._group, 2);
  assert.ok(c._pidExc.has("dddddddd"), "the picture exception stays");
  assert.doesNotMatch(win(c), /gallery-add/);
});

test("the new group button comes back when the draft loses the tag's own group", async () => {
  const { c } = await gallery();
  act(c, "gallery-expand");
  act(c, "gallery-add");
  assert.doesNotMatch(win(c), /gallery-add/);
  act(c, "discard-draft");
  assert.match(win(c), /data-act="gallery-add"/, "after Discard");
  act(c, "gallery-add");
  act(c, "g-del");
  act(c, "g-confirm");
  assert.equal(c._ownGroup("snow"), -1);
  assert.match(win(c), /data-act="gallery-add"/, "after Remove group");
});

test("the new group button escapes the tag's name", async () => {
  const { c } = await card();
  c._go({ kind: "grid", view: "ice & <snow>" });
  await flush();
  act(c, "gallery-expand");
  assert.match(win(c), /<button class="pill" data-act="gallery-add"><span aria-hidden="true">＋<\/span><span>Add<\/span> <span class="tag-name">ice &amp; &lt;snow&gt;<\/span> <span>as a new group<\/span><\/button>/);
});

test("the new group button works while an Apply runs, as + and Add group do", async () => {
  const { c } = await gallery();
  act(c, "gallery-expand");
  c._applying = true;                            // as while set_rule is on its way
  act(c, "gallery-add");
  assert.equal(c._draftText(), "winter, snow+mountains, snow");
  assert.equal(c._group, 2);
});

test("part 1: the opened photo still removes a group with one click", async () => {
  const { c } = await card();
  act(c, "all");
  c._openTile("a.jpg");
  act(c, "g-del");
  assert.equal(c._draftText().trim(), "snow+mountains");
  assert.match(html(c), /class="gchip add" data-act="g-add"/, "the photo keeps today's group buttons");
});
