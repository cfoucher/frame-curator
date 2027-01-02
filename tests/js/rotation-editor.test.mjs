// The shared rotation editor outside Manage rotation: the tag gallery and the opened photo.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard, viewDom } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["snow", "winter"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["snow", "mountains"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["snow"] },
  { id: "d.jpg", title: "d", pid: "dddddddd", tags: ["summer"] },
];
const TAGS = ["mountains", "snow", "summer", "winter"].map((tag) => ({ tag, count: 1 }));

async function card(rule = "winter, snow+mountains", options = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const data = { rule, favorites: [], playlist: ["a.jpg"] };
  const brightness = a.ids.art_brightness;
  const hass = makeHass({
    display: a.display, full: a.full,
    states: { [brightness]: { state: "3", attributes: { min: 0, max: 10, step: 1 } } },
    indexes: { entryA: () => makeIndex("entryA", { items: ITEMS, tags: TAGS, frame: { rule: data.rule, favorites: data.favorites, playlist: data.playlist, tag_edit: true } }) },
  });
  const { card: c } = await mountCard(hass, {}, options);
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
  const favorites = c._tagRowHtml("favorites", "", false, true, { favorite: true });
  assert.match(favorites, /data-library-tag="favorites">\s*<button class="bt" data-act="open-favs">/);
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
  assert.match(marked, /aria-label="Group 1, 1 required · 0 excluded, 1 photo, excludes this photo" title="winter">\s*<strong>Group 1 <span class="match no" aria-hidden="true">✕<span class="wide-only"> excludes this photo<\/span><\/span><\/strong>/);
  assert.match(marked, /aria-label="Group 2, 2 required · 0 excluded, 1 photo, has this photo" title="snow \+ mountains">\s*<strong>Group 2 <span class="match" aria-hidden="true">✓<span class="wide-only"> has this photo<\/span><\/span><\/strong>/);
  assert.match(c._managerGroupHtml(c._cur(), marks, "tag"), /, has this tag" title="[^"]*">/);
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
  assert.match(page, /aria-label="Group 2, 2 required · 0 excluded, 1 photo, has this tag" title="snow \+ mountains">/);
  assert.match(page, /<h2>This tag<\/h2><span class="manager-hint">Edits go to group 1<\/span>/);
  assert.match(page, /<div class="taglist"><div class="brow" role="group" aria-label="snow" data-library-tag="snow">\s*<span class="bt"><span class="tag-name">snow<\/span>\s*<span class="c">3<\/span><\/span>/);
  assert.match(page, /<div class="builder rotation-bar">\s*<div class="after-apply" role="status" data-key=""><\/div>/);
  assert.match(page, /<span class="rl-label">Current Rotation:<\/span><b class="rule-text" id="manager-rule"><span class="rg"><span class="rt">winter<\/span>,<\/span> <span class="rg"><span class="rt">snow<\/span> <b class="ro">\+<\/b> <span class="rt">mountains<\/span><\/span><\/b><span class="summary-count">2 photos<\/span>/);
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
  assert.match(page, /<span class="rl-label">Edited — not applied<\/span><b class="rule-text" id="manager-rule"><span class="rg"><span class="rt">winter<\/span>,<\/span> <span class="rg"><span class="rt">snow<\/span> <b class="ro">\+<\/b> <span class="rt">mountains<\/span>,<\/span> <span class="rg"><span class="rt">snow<\/span><\/span><\/b><span class="summary-count">2 → 3 photos<\/span>/);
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
  assert.match(c._rotationDraftHtml({ changed: false }), /<span class="summary-count">1 photo<\/span>/, "winter: a.jpg");
  c._loadDraft("nosuchtag");
  assert.match(c._rotationDraftHtml({ changed: true }), /<span class="summary-count"><span class="warn">no matches<\/span><\/span>/);
  c._index = null;             // as when the index could not be read: nothing is known about matches
  assert.match(c._rotationDraftHtml({ changed: true }), /<span class="summary-count">0 photos<\/span>/);
});

test("the header of a tag gallery has Add to rotation, then Edit rotation, open or closed", async () => {
  const { c } = await gallery();
  for (const open of [false, true]) {
    const head = win(c).split('<div class="scroll">')[0];
    assert.equal(head.match(/data-act="gallery-expand"/g).length, 1, `one button, open: ${open}`);
    assert.match(head, new RegExp(`<button class="pill" data-act="gallery-rotate">Add to rotation</button><button class="pill" data-act="gallery-expand" data-pane="rotation" aria-controls="manager-rotation" aria-expanded="${open}">Edit rotation`));
    assert.doesNotMatch(head, /gallery-add|gallery-split/);
    act(c, "gallery-expand");
  }
});

test("Add to rotation applies the tag as a group of its own in one tap", async () => {
  const { c, hass } = await gallery();            // "winter, snow+mountains"
  act(c, "gallery-rotate");
  await flush();
  await flush();
  const calls = hass.calls.services.filter((call) => call.service === "set_rule" || call[1] === "set_rule");
  assert.equal(calls.length, 1, JSON.stringify(hass.calls.services));
  assert.match(JSON.stringify(calls[0]), /"rule":"winter, snow\+mountains, snow"/);
  assert.match(JSON.stringify(calls[0]), /"saved_link":"keep"/);
});

test("Add to rotation reads In rotation when the tag already plays on its own", async () => {
  const { c, hass } = await gallery("winter, snow");
  assert.match(win(c), /<button class="pill" data-act="gallery-rotate" disabled>In rotation<\/button>/);
  act(c, "gallery-rotate");
  await flush();
  assert.deepEqual(hass.calls.services, []);
});

test("Add to rotation stays off while the draft has edits, so it never applies them", async () => {
  const { c, hass } = await gallery();
  act(c, "gallery-expand");
  act(c, "b-inc", { tag: "summer" });
  assert.equal(c._quickAddState().disabled, true);
  assert.equal(c._quickAddState().title, "Apply or discard your rotation edits first");
  act(c, "gallery-rotate");
  await flush();
  assert.deepEqual(hass.calls.services, []);
  act(c, "discard-draft");
  assert.equal(c._quickAddState().disabled, false);
});

test("a name that can't be one rule term gets no Add to rotation", async () => {
  const { c } = await card();
  c._go({ kind: "grid", view: "a, b" });
  await flush();
  assert.doesNotMatch(win(c), /gallery-rotate/);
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

// The open tag gallery, or the opened photo, as the nodes an edit may write.
// Everything else is the text of the opening render: a write to it counts as
// a full render. With a photo open (c._lightbox) it is the photo's window.
function editorWindow(c) {
  const photo = !!c._lightbox;
  const page = () => (photo ? c._lightboxHtml() : c._gridHtml());
  const opened = c._editorParts();
  const { dom, parse } = photo ? { dom: {}, parse() {} } : viewDom(c);
  parse();
  const view = photo ? { one: () => null, all: () => [] } : { one: c.shadowRoot.querySelector, all: c.shadowRoot.querySelectorAll };
  const text = c.shadowRoot.innerHTML;
  const slot = (first, wrote = () => {}) => {
    const node = { html: first, writes: 0, dataset: {} };
    Object.defineProperty(node, "innerHTML", { get: () => node.html, set(value) { node.html = value; node.writes += 1; wrote(value); } });
    return node;
  };
  const button = (dataset = {}) => {
    // Not in the three-dot menu: _restoreManagerButton asks for ".manager-overflow" first.
    const el = { dataset, focused: 0, off: false, textContent: "", closest: (s) => (s === ".manager-overflow" ? null : el), focus() { el.focused += 1; c.shadowRoot.activeElement = el; } };
    // As in a browser: a button that is disabled while it has the focus loses the focus.
    Object.defineProperty(el, "disabled", { get: () => el.off, set(value) { el.off = !!value; if (el.off && c.shadowRoot.activeElement === el) c.shadowRoot.activeElement = null; } });
    return el;
  };
  // The feedback line below Discard and Apply: new markup brings a new node.
  const feedback = (markup) => {
    const found = markup.match(/class="(draft-feedback[^"]*)" role="status">([^<]*)</);
    return found ? { className: found[1], textContent: found[2], replaceWith(node) { w.feedback = node; } } : null;
  };
  const classes = new Set(opened.changed ? ["changed"] : []);
  const w = { dom, page, full: 0, controls: [], strip: { scrollLeft: 0 }, tab: button({ act: "g-select", i: "0" }), cancel: button({ act: "g-cancel" }),
    apply: button({ act: "apply" }), discard: button({ act: "discard-draft" }), button };
  w.feedback = feedback(opened.draft);
  // The section "Single photos" inside the editor: new markup brings a new node.
  const singles = (markup) => {
    const found = markup.match(/<section class="singles"[\s\S]*?<\/section>/);
    return found ? { html: found[0], isEqualNode: (other) => other.html === found[0], replaceWith(node) { w.singles = node; } } : null;
  };
  w.singles = singles(opened.editor);
  w.edit = Object.assign(slot(opened.editor, (markup) => {
    if (c.shadowRoot.activeElement === w.menu) c.shadowRoot.activeElement = null;
    w.singles = singles(markup);
    w.strip.scrollLeft = 0;     // new group tabs start at their left end
  }), { querySelector: (s) => ({ ".group-strip": w.strip, ".manager-overflow summary": w.menu, ".singles": w.singles })[s] || null });
  w.menu = { focused: 0, matches: (s) => s === ".rotation-edit summary", closest: () => null, focus() { w.menu.focused += 1; c.shadowRoot.activeElement = w.menu; } };
  w.after = slot(opened.after);
  w.after.dataset.key = opened.afterKey;
  // A repaint brings a new box for the opened rule text: it starts at its top.
  w.preview = { hidden: false, scrollTop: 0 };
  w.draft = slot(opened.draft, (markup) => { w.feedback = feedback(markup); w.preview = { hidden: false, scrollTop: 0 }; });
  // What the bar holds; _patchManagerApply reads the same nodes through ".builder .rotation-draft".
  const inBar = (s) => ({ ".rule-text": w.preview, ".after-apply": w.after, ".bar-draft": w.draft, ".draft-feedback": w.feedback, '[data-act="apply"]': w.apply, '[data-act="discard-draft"]': w.discard })[s] || null;
  w.bar = { hidden: !opened.open, classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) }, querySelector: inBar };
  const mine = { ".rotation-edit": w.edit, ".rotation-bar": w.bar, ".builder .rotation-draft": { querySelector: inBar }, '.builder [data-act="apply"]': w.apply,
    '.builder [role="tab"][aria-selected="true"]': w.tab, '[data-act="g-cancel"]': w.cancel, ".group-strip": w.strip };
  Object.defineProperty(mine, ".builder .rule-text", { get: () => w.preview });
  if (photo) {
    // The window's own node: a refresh paints into it. A write to it counts as a full render.
    w.window = { className: "", setAttribute() {}, contains: () => false, querySelector: () => null, querySelectorAll: () => [] };
    Object.defineProperty(w.window, "innerHTML", { get: () => "", set() { w.full += 1; } });
    mine[".panel.window"] = w.window;
  } else {
    w.pane = { hidden: !opened.open, offsetHeight: 430 };
    w.toggle = { expanded: String(opened.open), setAttribute(name, value) { if (name === "aria-expanded") w.toggle.expanded = value; } };
    dom.scroll.querySelector = (s) => (s === ".manager-pane" ? w.pane : null);
    // Add to rotation stands in the header: an edit patches it in place.
    w.quick = { textContent: "", disabled: false, title: "", removeAttribute(name) { if (name === "title") w.quick.title = ""; } };
    Object.assign(mine, { "#manager-rotation": w.pane, '[data-act="gallery-expand"]': w.toggle, '[data-act="gallery-rotate"]': w.quick });
  }
  c.shadowRoot.querySelector = (s) => mine[s] || view.one(s);
  c.shadowRoot.querySelectorAll = (s) => (s.startsWith(".builder button[data-act]") ? w.controls : view.all(s));
  Object.defineProperty(c.shadowRoot, "innerHTML", { configurable: true, get: () => text, set() { w.full += 1; } });
  w.shown = () => ({ open: !w.bar.hidden, changed: classes.has("changed"), editor: w.edit.html, after: w.after.html, afterKey: w.after.dataset.key, draft: w.draft.html,
    ...(photo ? {} : { pane: !w.pane.hidden, expanded: w.toggle.expanded }) });
  w.writes = () => w.edit.writes + w.after.writes + w.draft.writes;
  w.outside = outside(page(), opened);
  return w;
}

// A full render without the parts an edit writes: what must never go stale.
const outside = (page, parts) => [parts.editor, parts.after, parts.draft]
  .reduce((rest, part) => (part ? rest.replace(part, "") : rest), page)
  .replace(/ aria-expanded="\w+"| hidden(?=[ >])| disabled(?=[ >])| changed(?=")| data-key="[^"]*"| title="Apply or discard your rotation edits first"/g, "");

function same(c, w) {
  const parts = c._editorParts();
  assert.deepEqual(w.shown(), { open: parts.open, changed: parts.changed, editor: parts.editor, after: parts.after, afterKey: parts.afterKey, draft: parts.draft,
    ...(c._lightbox ? {} : { pane: parts.open, expanded: String(parts.open) }) }, "each part shows what a full render shows");
  assert.equal(outside(w.page(), parts), w.outside, "the window around the parts is as it was opened");
  const quick = c._quickAddState();
  if (w.quick && quick && w.quick.textContent) {
    assert.deepEqual({ label: w.quick.textContent, disabled: w.quick.disabled, title: w.quick.title }, quick, "Add to rotation shows what a full render shows");
  }
  assert.equal(w.full, 0, "neither the card nor the photos were built again");
}

test("an edit in the tag gallery repaints the editor and the bar, and shows what a full render shows", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  let grids = 0;
  const grid = c._grid.bind(c);
  c._grid = (...args) => { grids += 1; return grid(...args); };
  const step = (name, dataset) => {
    grids = 0;
    act(c, name, dataset);
    assert.equal(grids, 0, `${name} builds no photo`);
    same(c, w);
  };
  step("gallery-expand");
  step("b-inc", { tag: "snow" });
  assert.match(w.edit.html, /aria-label="Group 1, 2 required · 0 excluded, 1 photo, has this tag"/);
  assert.match(w.after.html, /After Apply<\/strong> 2 of 3 photos in the rotation: group 1 \(winter \+ snow\), group 2 \(snow \+ mountains\)/);
  step("b-exc", { tag: "snow" });
  step("g-add");
  step("g-select", { i: "0" });
  step("manager-summary");
  step("g-del");
  assert.match(w.edit.html, /Remove group 1\?/);
  step("g-cancel");
  step("clear");
  step("fav-inc");
  assert.match(w.edit.html, /data-act="fav-inc"/, "a favorites condition shows in the group");
  step("fav-inc");
  step("discard-draft");
  step("gallery-add");
  step("gallery-expand");
  assert.deepEqual([w.pane.hidden, w.bar.hidden, w.edit.html], [true, true, ""]);
});

test("the After Apply line is one live region: it is written only when its sentence changes", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  addTag(c);
  assert.equal(w.after.writes, 1);
  act(c, "manager-summary");
  act(c, "g-select", { i: "0" });
  assert.equal(w.after.writes, 1, "the same sentence is not written again");
  act(c, "discard-draft");
  assert.deepEqual([w.after.writes, w.after.html, w.after.dataset.key], [2, "", ""]);
});

test("the feedback line stays one node: an edit, a refused edit and a rejected Apply write into it", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  act(c, "gallery-expand");
  const line = w.feedback;
  act(c, "b-inc", { tag: "snow" });
  assert.equal(w.feedback, line, "an edit puts the same node back");
  act(c, "b-inc", { tag: "snow#deadbeef" });   // a tag name with a picture ID: the edit is refused
  assert.equal(w.feedback, line);
  assert.equal(line.className, "draft-feedback warn");
  assert.match(line.textContent, /contains a picture ID/);
  act(c, "b-exc", { tag: "winter" });
  assert.deepEqual([w.feedback, line.textContent], [line, ""], "the next edit clears the message in the same node");
  act(c, "clear");                              // group 1 has nothing left: Apply refuses it without a call
  const before = w.writes();
  act(c, "apply");
  assert.equal(w.feedback, line);
  assert.match(line.textContent, /Group 1 needs at least one \+ tag or favorites/);
  assert.equal(line.className, "draft-feedback warn");
  assert.equal(w.writes(), before, "a rejected Apply replaces no part");
  assert.equal(w.full, 0);
});

test("a repaint keeps the scroll position of the group tabs in a tag gallery", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  act(c, "gallery-expand");
  Object.assign(w.strip, { clientWidth: 300, scrollLeft: 702 });
  c._captureScrolls();
  w.strip.scrollLeft = 0;      // as after the window's markup was written again
  c._afterWindow();
  assert.equal(w.strip.scrollLeft, 702, "the whole window");
  act(c, "b-inc", { tag: "snow" });
  assert.equal(w.strip.scrollLeft, 702, "an edit");
});

test("a repaint keeps the scroll position of the opened rule text in a tag gallery", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  act(c, "gallery-expand");
  act(c, "manager-summary");
  w.preview.scrollTop = 80;
  act(c, "b-inc", { tag: "snow" });
  assert.equal(w.preview.scrollTop, 80, "an edit");
  c._captureScrolls();
  w.preview.scrollTop = 0;     // as after the window's markup was written again
  c._afterWindow();
  assert.equal(w.preview.scrollTop, 80, "the whole window");
});

test("a repaint keeps the focus on the three-dot menu in a tag gallery", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  act(c, "gallery-expand");
  c.shadowRoot.activeElement = w.menu;
  c._renderDraftControls();
  assert.equal(w.menu.focused, 1);
  assert.equal(c.shadowRoot.activeElement, w.menu);
  assert.equal(w.full, 0);
});

test("an index refresh and a rule change from outside repaint the editor in place; another entity repaints nothing", async () => {
  const { c, hass, data, brightness, ruleId } = await gallery();
  const w = editorWindow(c);
  act(c, "gallery-expand");
  act(c, "g-del");
  w.controls = [w.cancel];        // the repainted editor has the same Cancel button again
  w.cancel.focus();
  data.favorites = ["d.jpg"];     // a new index; d.jpg is not in this gallery, so no tile changes
  await c._load();
  await flush();
  same(c, w);
  assert.match(w.edit.html, /Remove group 1\?/, "the open question survives a refresh");
  assert.equal(c.shadowRoot.activeElement, w.cancel);
  act(c, "g-cancel");
  const writes = w.writes();
  c.hass = { ...hass, states: { ...hass.states, [brightness]: { state: "4", attributes: { min: 0, max: 10, step: 1 } } } };
  assert.equal(w.writes(), writes, "a frame setting is not shown here");
  hass.states[ruleId] = { state: "summer", attributes: { full_rule: "summer" } };
  c.hass = hass;
  same(c, w);
  assert.match(w.edit.html, /None of the 3 photos in the rotation/);
  assert.equal(c._draftText(), "summer");
});

test("the tag sentence is computed once per change of the rule, the draft or the index", async () => {
  const { c, hass, data, ruleId } = await gallery();
  let calls = 0;
  const membership = c._membership.bind(c);
  c._membership = (...args) => { calls += 1; return membership(...args); };
  const during = async (run) => { calls = 0; await run(); return calls; };
  const N = 3;
  assert.equal(await during(() => act(c, "gallery-expand")), N, "Now; the draft equals the rule");
  assert.equal(await during(() => act(c, "manager-summary")), 0);
  assert.equal(await during(() => act(c, "g-add")), 0, "an empty group is no edit");
  assert.equal(await during(() => act(c, "b-inc", { tag: "snow" })), N, "After Apply; Now is kept");
  assert.equal(await during(() => act(c, "g-select", { i: "0" })), 0);
  assert.equal(await during(() => c._render()), 0, "a repaint of other parts");
  assert.equal(await during(() => c._flasher("Next", 1)), 0, "a status message");
  data.favorites = ["d.jpg"];
  assert.equal(await during(() => c._load()), 2 * N, "a new index: Now and After Apply");
  assert.equal(await during(() => act(c, "fav", { id: "c.jpg" })), 2 * N, "a favorite can change a group");
  hass.states[ruleId] = { state: "summer", attributes: { full_rule: "summer" } };
  assert.equal(await during(() => { c.hass = hass; }), N, "a new applied rule: Now; the draft follows it");
});

test("saved photo tags change the counts and both lines at once, before the library refresh", async () => {
  const { c, hass } = await gallery();
  const count = () => c._rotationDraftHtml().match(/class="summary-count">([^<]*)</)[1];
  act(c, "gallery-expand");
  act(c, "b-exc", { tag: "summer" });   // an edit, so both lines show
  const before = c._editorParts();
  assert.match(before.editor, /2 of 3 photos in the rotation/);
  assert.match(before.after, /2 of 3 photos in the rotation/);
  assert.match(before.draft, /class="summary-count">2 → 2 photos</);
  const index = c._index;
  const photo = index.items.find((item) => item.id === "a.jpg");
  hass.callService = async (domain, service, data) => ({ response: { name: data.name, tags: data.remove ? ["snow"] : ["snow", "winter"] } });
  c._openLightbox(photo);
  act(c, "photo-tag-edit");
  await flush();
  act(c, "photo-tag-remove", { tag: "winter" });
  act(c, "photo-tag-save");
  await flush();
  assert.deepEqual([...photo.tags], ["snow"]);
  assert.equal(c._index, index, "no refresh yet");
  assert.equal(count(), "1 photo", "the bar of Manage rotation");
  act(c, "nav-back");
  const parts = c._editorParts();
  assert.match(parts.editor, /1 of 3 photos in the rotation/, "now");
  assert.match(parts.after, /1 of 3 photos in the rotation/, "after Apply");
  assert.match(parts.draft, /class="summary-count">1 → 1 photo</);
  c.disconnectedCallback();
});

test("opening the editor goes to the top of the page, closing it shows the same photos again", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  const page = w.dom.scroll;
  page.scrollTop = 600;
  act(c, "gallery-expand");
  assert.equal(page.scrollTop, 0);
  act(c, "gallery-expand");
  assert.equal(page.scrollTop, 600, "closed from the editor: back to where the user was");
  assert.equal("galleryFrom" in c._nav.cur, false, "the history entry keeps no leftover key");
  act(c, "gallery-expand");
  page.scrollTop = 900;
  act(c, "gallery-expand");
  assert.equal(page.scrollTop, 900 - 430 - 12, "closed from the photos: the same photos stay in view");
  act(c, "gallery-expand");
  page.scrollTop = 200;
  act(c, "gallery-add");
  assert.equal(page.scrollTop, 200, "the new group button does not move the page");
  act(c, "b-exc", { tag: "snow" });
  assert.equal(page.scrollTop, 200, "an edit does not move the page");
});

test("the focus is never lost: Discard, Apply, Remove group, Cancel and Escape end on the selected group tab", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  const press = (name, dataset) => {
    const el = w.button({ act: name, ...dataset });
    c.shadowRoot.activeElement = el;
    w.controls = [];            // after the repaint the pressed button is gone or disabled
    w.tab.focused = 0;
    act(c, name, dataset);
    return el;
  };
  act(c, "gallery-expand");
  press("gallery-add");
  assert.equal(c.shadowRoot.activeElement, w.tab, "the new group button goes away with its click: the selected group tab gets the focus");
  assert.equal(c._group, 2, "and that tab is the new group");
  press("discard-draft");
  assert.equal(c.shadowRoot.activeElement, w.tab, "Discard");
  press("g-del");
  assert.equal(c.shadowRoot.activeElement, w.cancel, "the question takes the focus");
  press("g-cancel");
  assert.equal(c.shadowRoot.activeElement, w.tab, "Cancel");
  act(c, "g-del");
  c.shadowRoot.activeElement = w.cancel;
  c._onWindowKey({ key: "Escape", preventDefault() {} });
  assert.equal(c.shadowRoot.activeElement, w.tab, "Escape");
  act(c, "g-del");
  press("g-confirm");
  assert.equal(c.shadowRoot.activeElement, w.tab, "Remove group");
  assert.equal(c._draftText().trim(), "snow+mountains");
  const plus = w.button({ act: "b-inc", tag: "snow" });
  c.shadowRoot.activeElement = plus;
  w.controls = [w.button({ act: "b-inc", tag: "snow" })];
  act(c, "b-inc", { tag: "snow" });
  assert.equal(c.shadowRoot.activeElement, w.controls[0], "+ keeps the focus on the same control");
});

test("after a successful Apply in the tag gallery the focus goes to the selected group tab", async () => {
  const { c, hass } = await gallery();
  hass.callService = async () => ({ response: { count: 3 } });
  const w = editorWindow(c);
  addTag(c);
  c.shadowRoot.activeElement = w.apply;
  act(c, "apply");
  assert.equal(c.shadowRoot.activeElement, null, "Apply is disabled while it runs: the focus is dropped, as in a browser");
  await flush();
  assert.equal(c.shadowRoot.activeElement, w.tab);
});

test("after a rejected Apply the focus goes back to Apply; a focus that moved elsewhere is left alone", async () => {
  const { c, hass } = await gallery();
  hass.callService = async () => ({ response: { error: "The Samsung Frame playlist is not ready" } });
  const w = editorWindow(c);
  addTag(c);
  c.shadowRoot.activeElement = w.apply;
  act(c, "apply");
  await flush();
  assert.equal(c.shadowRoot.activeElement, w.apply, "Apply can be pressed again");
  assert.equal(w.feedback.textContent, "The Samsung Frame playlist is not ready");
  const other = w.button({ act: "b-inc", tag: "snow" });
  c.shadowRoot.activeElement = w.apply;
  act(c, "apply");
  c.shadowRoot.activeElement = other;       // the user moved on while Apply ran
  await flush();
  assert.equal(c.shadowRoot.activeElement, other);
  assert.equal(w.apply.focused, 1, "Apply was focused once, by the first rejection");
});

test("after Apply a focus on the window itself moves on: to the selected tab, or back to Apply", async () => {
  const { c } = await gallery();
  const w = editorWindow(c);
  addTag(c);
  // An answer that comes at once: the repaint finds Apply disabled and puts the focus on the window.
  const panel = { dataset: {} };
  c._windowNode = () => panel;
  c.shadowRoot.activeElement = panel;
  c._focusAfterApply(true);
  assert.equal(c.shadowRoot.activeElement, w.tab, "success");
  c.shadowRoot.activeElement = panel;
  c._focusAfterApply(false);
  assert.equal(c.shadowRoot.activeElement, w.apply, "an error");
  const other = w.button({ act: "b-inc", tag: "snow" });
  c.shadowRoot.activeElement = other;
  c._focusAfterApply(true);
  assert.equal(c.shadowRoot.activeElement, other, "a control that the user chose keeps the focus");
});

const css = (c) => html(c).match(/<style>([\s\S]*?)<\/style>/)[1];

test("the editor outside Manage rotation has its styles, and the old tag panel has none left", async () => {
  const { c } = await card();
  const style = css(c);
  for (const rule of [".rotation-bar {", ".rotation-bar.changed {", ".scroll > #manager-rotation {", ".scroll:has(> #manager-rotation) { overflow-anchor: none; }",
    ".membership {", ".member-mark {", ".match {", ".builder .rotation-draft {", ".rule-caret {"]) assert.ok(style.includes(rule), rule);
  assert.doesNotMatch(style, /\.gallery-edit|\.gallery-tag|\.gallery-draft|\.summary-arrow|\.photo-apply|\.builder > \.rotation-draft|\.gallery-split:has\(\[aria-expanded\]\)/);
  assert.doesNotMatch(style, /\.scroll(?::has\()?\s*> \.manager-pane/, "Saved, Playback and Settings of Manage rotation are panes in a .scroll too");
  assert.doesNotMatch(style, /\.builder \.exboth/, "the warning is no child of the bar's grid: it stands with the single photos");
});

test("the Edit rotation button has the header's height, and on a phone it fills its row at 44 px", async () => {
  const { c } = await card();
  const style = css(c);
  for (const rule of [".sized > .pill { flex: none; height: var(--fab-header-h); font-size: inherit; display: inline-flex; align-items: center; justify-content: center; gap: 6px; }",
    ".sized > .pill > .caret { margin: 0; }"]) assert.ok(style.includes(rule), rule);
  assert.match(style, /@media \(max-width: 600px\) \{(?:(?!@media)[\s\S])*?\.sized > \.pill \{ order: 3; flex: 1 1 auto; height: 44px; \}/, "the phone rule stands in a phone block");
  const coarse = style.split("@media (pointer: coarse)")[1].split(".missing {")[0];
  assert.doesNotMatch(coarse, /\.sized > \.pill/, "and not in the part where R2-C1 forbids a 44 px size");
});

test("the new group button stands beside the sentence, gets a row of its own on a phone, and only its tag name is cut", async () => {
  const { c } = await card();
  const style = css(c);
  for (const rule of [".membership:has(> .pill) .member { flex: 0 1 auto; }",
    ".membership > .pill { display: inline-flex; align-items: center; justify-content: center; gap: 5px; max-width: 100%; box-sizing: border-box; white-space: nowrap; }",
    ".tag-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }"]) assert.ok(style.includes(rule), rule);
  assert.match(style, /\.builder \.manager-pane \{ margin: 0; padding: 0; border: 0; \}(?:(?!@media)[\s\S])*?\.membership > \.pill \{ flex: 1 0 100%; min-height: 44px; \}/, "in the phone block: a row of its own, 44 px high");
  assert.match(style, /\.sized > \.pill \{ order: 3; flex: 1 1 auto; height: 44px; \}\s*\.sized > \[data-pane="rotation"\] \{ flex-basis: 100%; \}/, "on a phone Edit rotation fills its header row");
  const coarse = style.split("@media (pointer: coarse)")[1].split(".missing {")[0];
  assert.doesNotMatch(coarse, /\.membership > \.pill|\.sized > \[data-pane/, "and neither rule stands in the part that R2-C1 reads");
});

test("on a phone the + of the group tabs stays at the right edge", async () => {
  const { c } = await card();
  const always = css(c).replace(/@media[^{]*\{(?:[^{}]|\{[^{}]*\})*\}/g, "");
  assert.match(always, /\.group-strip \{[^}]*flex: 0 1 auto; min-width: 0; overflow-x: auto/);
  assert.match(always, /\.group-add \{[^}]*flex: none/);
});

test("the selected tab scrolls clear of the fade at the end of the strip", async () => {
  const { c } = await card();
  const strip = { scrollLeft: 0, getBoundingClientRect: () => ({ left: 0, right: 300 }) };
  const tab = { closest: () => strip, getBoundingClientRect: () => ({ left: 220, right: 290 }), focus() {} };
  c.shadowRoot.querySelector = (s) => (s === '.group-tab[aria-selected="true"]' ? tab : null);
  c._revealManagerTab();
  assert.equal(strip.scrollLeft, 290 - (300 - 36));
});

test("an edit that leaves the single photos as they are keeps the section's node; x and Undo bring a new one", async () => {
  const { c } = await gallery("winter, snow+mountains, -#dddddddd");
  const w = editorWindow(c);
  act(c, "gallery-expand");
  const first = w.singles;
  assert.match(first.html, /data-act="pid-exc" data-pid="dddddddd"/);
  for (const [name, dataset] of [["b-inc", { tag: "snow" }], ["g-add", {}], ["g-select", { i: "0" }], ["manager-summary", {}], ["discard-draft", {}]]) {
    act(c, name, dataset);
    assert.equal(w.singles, first, `${name} keeps the node, so its pictures are not loaded again`);
    same(c, w);
  }
  act(c, "pid-exc", { pid: "dddddddd" });
  assert.notEqual(w.singles, first, "x brings a new node");
  assert.match(w.singles.html, /class="single removed pending"/);
  same(c, w);
  const removed = w.singles;
  act(c, "pid-exc", { pid: "dddddddd" });
  assert.notEqual(w.singles, removed, "Undo brings a new node");
  assert.equal(w.singles.html, first.html, "with the markup of the beginning");
  same(c, w);
  act(c, "gallery-expand");
  assert.equal(w.singles, null, "a closed editor has no section");
  assert.equal(w.full, 0);
});

test("the focus stays on a single photo's button through x and Undo, and goes to the selected group tab when the photo goes away", async () => {
  const { c } = await gallery("winter, snow+mountains, -#dddddddd");
  const w = editorWindow(c);
  act(c, "gallery-expand");
  const press = (name, dataset, after) => {
    c.shadowRoot.activeElement = w.button({ act: name, ...dataset });
    w.controls = after;          // the buttons that the repainted editor has
    w.tab.focused = 0;
    act(c, name, dataset);
  };
  const undo = w.button({ act: "pid-exc", pid: "dddddddd" });
  press("pid-exc", { pid: "dddddddd" }, [undo]);
  assert.equal(c.shadowRoot.activeElement, undo, "x: the button at the same place is Undo now");
  const x = w.button({ act: "pid-exc", pid: "dddddddd" });
  press("pid-exc", { pid: "dddddddd" }, [x]);
  assert.equal(c.shadowRoot.activeElement, x, "Undo: the button at the same place is x again");
  c._editPid("cccccccc", "exc");  // a photo that is not applied
  press("pid-exc", { pid: "cccccccc" }, [x]);
  assert.equal(c.shadowRoot.activeElement, w.tab, "the photo went away: the selected group tab");
  const fewer = w.button({ act: "singles-more", kind: "exc" });
  press("singles-more", { kind: "exc" }, [fewer]);
  assert.equal(c.shadowRoot.activeElement, fewer, "Show all: the button with the same act and row keeps the focus");
});

test("a photo opens on the first group that has it, else on the first that excludes it, else the selection stays", async () => {
  const { c } = await card("summer, snow-winter, snow+mountains");
  act(c, "all");
  c._openTile("b.jpg");
  assert.equal(c._group, 1, "b has snow and mountains: group 2 comes before group 3");
  act(c, "nav-back");
  act(c, "g-select", { i: "0" });
  c._openTile("a.jpg");
  assert.equal(c._group, 1, "a is kept out of group 2 by winter, and no group has it");
  act(c, "nav-back");
  act(c, "g-select", { i: "2" });
  c._openTile("d.jpg");
  assert.equal(c._group, 0, "d is in group 1");
  const { c: other } = await card("winter, snow+mountains");
  act(other, "all");
  act(other, "g-select", { i: "1" });
  other._openTile("d.jpg");
  assert.equal(other._group, 1, "no group has or excludes d: the selection stays");
});

async function photo(id = "a.jpg", rule, options) {
  const made = await card(rule, options);
  act(made.c, "all");
  made.c._openTile(id);
  await flush();
  return made;
}

test("the photo's actions stand in its header, each with a name", async () => {
  const { c, hass } = await photo("a.jpg");
  const head = html(c).match(/<div class="panel-head whead gallery-head sized photo-head">[\s\S]*?<button class="close"/)[0];
  assert.match(head, /<div class="photo-title"><strong class="ttl">a<\/strong>\s*<span class="pid" title="Picture ID">#aaaaaaaa<\/span><span class="lbpos">\d+ \/ 4<\/span><\/div>/);
  const order = ["tv", "pl-play-next", "pl-to-end", "fav", "photo-tag-edit"].map((name) => head.indexOf(`data-act="${name}"`));
  assert.deepEqual(order, [...order].sort((x, y) => x - y), "Show now, Play next, Move to end, Favorite, Edit tags");
  assert.ok(order.every((at) => at > 0));
  assert.match(head, /<span class="gallery-split"><button data-act="tv" data-id="a\.jpg" title="Show now" aria-label="Show now"><svg[\s\S]*?<span class="long">Show now<\/span><\/button><\/span>\s*<span class="gallery-split"><button data-act="pl-play-next"[\s\S]*?<button data-act="pl-to-end"[\s\S]*?<\/span>/);
  assert.match(head, /<button class="pill" data-act="fav" data-id="a\.jpg" title="Favorite" aria-label="Favorite">/);
  assert.match(head, /<button class="pill" data-act="photo-tag-edit" data-pane="tags" aria-controls="manager-tags" aria-expanded="false">Edit tags/);
  c._openTile("b.jpg");
  const other = html(c);
  assert.match(other, /<span class="gallery-split solo"><button data-act="tv" data-id="b\.jpg"/, "alone, Show now keeps its text on a phone");
  assert.doesNotMatch(other, /pl-play-next|pl-to-end/);
  assert.doesNotMatch(html(c).split('<div class="scroll">')[1], /data-act="(tv|fav|photo-tag-edit|pl-play-next)"/, "no second copy below the photo");
  assert.deepEqual(hass.calls.services, [], "opening a photo calls no service");
});

test("Edit tags opens a box between the header and the photo", async () => {
  const { c } = await photo("a.jpg");
  c._photoTags = { name: "a.jpg", input: "", tags: new Set(["snow", "winter"]), original: new Set(["snow", "winter"]) };
  const page = c._lightboxHtml();
  assert.match(page, /aria-controls="manager-tags" aria-expanded="true">Edit tags/);
  assert.match(page, /<\/div>\s*<section id="manager-tags" class="manager-pane" aria-label="Edit tags">\s*<form class="photo-tag-editor" id="photo-tag-editor" aria-label="Edit photo tags">/);
  assert.ok(page.indexOf('id="manager-tags"') < page.indexOf('<div class="scroll">'));
  assert.match(page, /<div class="edit-tags" role="group" aria-label="Photo tags">\s*<button type="button" class="term-chip" data-act="photo-tag-remove"\s+data-tag="snow" aria-label="Remove snow">snow <span aria-hidden="true">×<\/span><\/button>/);
  assert.match(page, /<div class="edit-fields"><label for="photo-tag-input">New tag<\/label>[\s\S]*?<button type="submit" class="pill">Add tag<\/button>\s*<div class="edit-end"><button type="button" class="pill" data-act="photo-tag-cancel">Cancel<\/button>\s*<button type="button" class="pill primary" data-act="photo-tag-save">Save tags<\/button><\/div><\/div>/);
  c._photoTags = null;
  assert.doesNotMatch(c._lightboxHtml(), /id="manager-tags"/);
});

test("a photo that left the library shows its header with close and the text only", async () => {
  const { c } = await photo("a.jpg");
  c._lightbox = { ...c._lightbox, missing: true };
  const page = c._lightboxHtml();
  assert.match(page, /a\.jpg is no longer in the library\./);
  assert.doesNotMatch(page, /data-act="(tv|fav|photo-tag-edit|apply|g-add)"/);
});

test("below the photo: the sentence, Include and Exclude, the groups, the photo's tags, the bar", async () => {
  const { c } = await photo("a.jpg");
  const page = html(c).split('<div class="scroll">')[1];
  const at = ['class="lbstage"', 'class="builder rotation-edit photo-rotation"', 'class="membership"', 'class="this-photo"', 'class="manager-group"', "<h2>Tags of this photo</h2>", 'class="builder rotation-bar"']
    .map((part) => page.indexOf(part));
  assert.deepEqual(at, [...at].sort((x, y) => x - y));
  assert.ok(at.every((place) => place >= 0), JSON.stringify(at));
  assert.match(page, /<p class="member in">[\s\S]*?<span>In the rotation: group 1 \(winter\)<\/span>/);
  assert.match(page, /<div class="this-photo" role="group" aria-label="This photo"><span>This photo<\/span>\s*<button class="pill" data-act="pic-include"[^>]*>＋ Include<\/button>\s*<button class="pill" data-act="pic-exclude"[^>]*>− Exclude<\/button><\/div>/);
  assert.match(page, /aria-label="Group 1, 1 required · 0 excluded, 1 photo, has this photo"/);
  assert.match(page, /<span class="manager-hint">Edits go to group 1<\/span>/);
  const rows = [...page.matchAll(/data-library-tag="([^"]*)"/g)].map((m) => m[1]);
  assert.deepEqual(rows, ["favorites", "snow", "winter"], "favorites first, then the photo's tags in their order");
  assert.match(page, /data-library-tag="winter">\s*<button class="bt" data-act="open-tag" data-tag="winter"><span class="tag-name">winter<\/span>\s*<span class="match">✓ group 1<\/span><\/button>/);
  assert.match(page, /data-library-tag="favorites">\s*<button class="bt" data-act="open-favs">/);
  assert.match(page, /data-act="apply" disabled>Apply to rotation/, "Apply is off without an edit");
  assert.doesNotMatch(win(c), /gchip|tchip|tlabel|class="tb"|light-groups|class="ruleline"/);
});

test("the bar below a photo stays inside the editor: it never covers the photo or its crop buttons", async () => {
  const { c } = await photo("c.jpg");
  c._index.frame = { ...c._index.frame, fit: "smart", crop_edit: true };
  Object.assign(c._lightbox, { width: 2000, height: 3000, crop: { kind: "blur" } });
  act(c, "g-add");
  act(c, "b-inc", { tag: "snow" });
  const scroll = win(c).split('<div class="scroll">')[1];
  // A sticky bar cannot leave its parent, so the parent must start below the photo and end with the bar.
  const at = ['class="lbstage"', 'class="cropnote"', 'data-act="crop-whole"', '<div class="photo-editor"><div class="builder rotation-edit photo-rotation">', '<div class="builder rotation-bar changed">'].map((part) => scroll.indexOf(part));
  assert.ok(at.every((place, i) => place > (at[i - 1] ?? -1)), JSON.stringify(at));
  const inside = scroll.slice(at[3], at[4]);
  assert.equal(inside.match(/<div\b/g).length - inside.match(/<\/div>/g).length, 1, "only .photo-editor is open where the bar starts");
});

test("the sentence under the photo says what is, the bar says what will be", async () => {
  const { c, hass } = await photo("c.jpg");
  assert.match(html(c), /<p class="member">[\s\S]*?<span>Not in the rotation: no group matches this photo<\/span>/);
  act(c, "g-add");
  act(c, "b-inc", { tag: "snow" });
  const page = html(c);
  assert.match(page, /<strong class="member-when">Now<\/strong> Not in the rotation: no group matches this photo/);
  assert.match(page, /<div class="builder rotation-bar changed">\s*<div class="after-apply" role="status" data-key="true\|In the rotation: group 3 \(snow\)">/);
  assert.match(page, /<span class="summary-count">2 → 3 photos<\/span>/);
  assert.match(page, /aria-label="Group 3, 1 required · 0 excluded, 3 photos, has this photo"/, "the marks follow the draft");
  act(c, "pic-exclude");
  assert.match(html(c), /After Apply<\/strong> Not in the rotation: this photo is excluded/);
  assert.match(html(c), /<button class="pill on" data-act="pic-exclude"[^>]*>✓ Excluded/);
  const { c: kept } = await photo("a.jpg");
  act(kept, "b-exc", { tag: "snow" });
  assert.match(html(kept), /data-library-tag="snow">(?:(?!data-library-tag)[\s\S])*?<span class="match no">✕ group 1<\/span>/);
  assert.match(html(kept), /aria-label="Group 1, 1 required · 1 excluded, 0 photos, excludes this photo"/);
  assert.deepEqual(hass.calls.services, []);
});

test("Remove group asks first below a photo, and Escape cancels the question without closing", async () => {
  const { c } = await photo("a.jpg");
  act(c, "g-del");
  assert.equal(c._draftText(), "winter, snow+mountains");
  assert.match(html(c), /Remove group 1\?/);
  c._onWindowKey({ key: "Escape", preventDefault() {} });
  assert.ok(c._lightbox, "the photo stays open");
  assert.doesNotMatch(html(c), /Remove group 1\?/);
  act(c, "g-del");
  act(c, "g-confirm");
  assert.equal(c._draftText().trim(), "snow+mountains");
});

test("the Remove question does not follow to the next photo, and a new photo shows its selected tab", async () => {
  const { c } = await photo("a.jpg");
  let reveals = 0;
  c._revealManagerTab = () => { reveals += 1; };
  c._render();
  assert.equal(reveals, 0, "the same photo again: the tabs stay where they are");
  act(c, "g-del");
  assert.match(c._lightboxHtml(), /Remove group 1\?/);
  reveals = 0;                 // an edit may reveal the tab too; count the step alone
  assert.ok(c._stepLightbox(1) || c._stepLightbox(-1));
  assert.notEqual(c._lightbox.id, "a.jpg");
  assert.doesNotMatch(c._lightboxHtml(), /Remove group \d\?/);
  assert.equal("removeGroup" in c._nav.cur, false);
  assert.equal(reveals, 1, "the new photo's window brings the selected tab into view");
});

test("below a photo, After Apply names the right group after an edit that leaves the rule's text as it was", async () => {
  const { c } = await photo("c.jpg", "winter, snow");
  act(c, "g-select", { i: "0" });   // the photo opened on group 2, the one that has it
  act(c, "clear");                  // group 1 is empty now, snow is group 2
  act(c, "g-del");
  act(c, "g-confirm");              // group 1 is gone, snow is group 1; the rule's text did not change
  const parts = c._editorParts();
  assert.match(parts.after, /After Apply<\/strong> In the rotation: group 1 \(snow\)/);
  assert.match(parts.editor, /aria-label="Group 1, 1 required · 0 excluded, 3 photos, has this photo"/);
  c._keptFacts = {};
  assert.deepEqual(c._editorParts(), parts, "kept facts equal fresh ones");
});

test("below a photo, After Apply says why Apply would refuse the draft, with the cross", async () => {
  const { c } = await photo("a.jpg");
  act(c, "g-add");
  act(c, "b-exc", { tag: "snow" });       // group 3 only excludes
  assert.match(c._editorParts().after, /<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span><strong class="member-when next">After Apply<\/strong> Group 3 needs at least one \+ tag or favorites\.<\/span>/);
  act(c, "discard-draft");
  act(c, "g-select", { i: "0" });
  act(c, "clear");                         // group 1 has nothing left
  assert.match(c._editorParts().after, /After Apply<\/strong> Group 1 needs at least one \+ tag or favorites\./);
  const { c: none } = await photo("a.jpg", "winter");
  act(none, "b-inc", { tag: "summer" });  // a valid rule that no photo matches
  const parts = none._editorParts();
  assert.match(parts.after, /<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span><strong class="member-when next">After Apply<\/strong> No photo matches this rule<\/span>/);
  assert.match(parts.draft, /<span class="summary-count">1 → <span class="warn">no matches<\/span><\/span>/);
});

test("below a photo, Now says that the previous rotation keeps playing when the applied rule matches no photo", async () => {
  const { c, data } = await photo("a.jpg", "nosuchtag");
  assert.match(c._editorParts().editor, /<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span>The rule matches no photo; the previous rotation keeps playing<\/span>/);
  data.playlist = [];          // nothing plays: the usual sentence
  await c._load();
  await flush();
  assert.match(c._editorParts().editor, /<span>Not in the rotation: no group matches this photo<\/span>/);
});

test("an edit below a photo repaints the editor and the bar, never the photo", async () => {
  const { c } = await photo("a.jpg");
  const w = editorWindow(c);
  let paints = 0;
  const paint = c._paintWindow.bind(c);
  c._paintWindow = (...args) => { paints += 1; return paint(...args); };
  for (const [name, dataset] of [["b-inc", { tag: "snow" }], ["b-exc", { tag: "winter" }], ["fav-inc", {}], ["pic-include", {}], ["pic-exclude", {}],
    ["g-add", {}], ["g-select", { i: "0" }], ["manager-summary", {}], ["g-del", {}], ["g-cancel", {}], ["clear", {}], ["discard-draft", {}]]) {
    act(c, name, dataset);
    same(c, w);
    assert.equal(paints, 0, `${name} leaves the photo element alone`);
  }
});

test("a rule change from outside repaints the editor in place; an index refresh keeps the photo element; a frame setting repaints nothing", async () => {
  const { c, hass, data, brightness, ruleId } = await photo("a.jpg");
  const w = editorWindow(c);
  const writes = w.writes();
  c.hass = { ...hass, states: { ...hass.states, [brightness]: { state: "4", attributes: { min: 0, max: 10, step: 1 } } } };
  assert.equal(w.writes(), writes);
  hass.states[ruleId] = { state: "summer", attributes: { full_rule: "summer" } };
  c.hass = hass;
  same(c, w);
  assert.match(w.edit.html, /Not in the rotation: no group matches this photo/);
  // A refresh paints the window's contents into the window's node, as today;
  // _replaceWindowMarkup keeps the image element.
  const paints = [];
  c._replaceWindowMarkup = (container, markup) => paints.push([container, markup === c._windowInner()]);
  data.favorites = ["a.jpg"];
  await c._load();
  await flush();
  assert.ok(paints.length > 0);
  assert.ok(paints.every(([container, current]) => container === w.window && current), "each paint writes the current window into the window's node");
  assert.equal(w.full, 0, "the card behind the window is not built again");
});

test("the photo's sentence is computed once per change of the rule, the draft, the index or the photo's tags", async () => {
  const { c, hass, ruleId } = await photo("a.jpg");
  let calls = 0;
  const membership = c._membership.bind(c);
  c._membership = (...args) => { calls += 1; return membership(...args); };
  const during = async (run) => { calls = 0; await run(); return calls; };
  assert.equal(await during(() => c._render()), 0, "both are kept from the opening");
  assert.equal(await during(() => act(c, "b-inc", { tag: "snow" })), 1, "After Apply; Now is kept while the draft changes");
  assert.equal(await during(() => act(c, "g-select", { i: "1" })), 0);
  assert.equal(await during(() => act(c, "manager-summary")), 0);
  assert.equal(await during(() => act(c, "crop-start")), 0, "another part of the window");
  assert.equal(await during(() => c._stepLightbox(1)), 2, "another photo");
  assert.equal(await during(() => c._load()), 2, "a new index");
  assert.equal(await during(() => { c._lightbox.tags = [...c._lightbox.tags, "summer"]; c._paintWindow(true); }), 2, "tags saved in the tag editor");
  hass.states[ruleId] = { state: "summer", attributes: { full_rule: "summer" } };
  assert.equal(await during(() => { c.hass = hass; }), 2, "a new applied rule, and the draft follows it");
});

test("below a photo the focus ends on the selected group tab after Discard, Remove group, Cancel and Escape", async () => {
  const { c } = await photo("a.jpg");
  const w = editorWindow(c);
  const press = (name) => { c.shadowRoot.activeElement = w.button({ act: name }); w.controls = []; act(c, name); };
  act(c, "b-inc", { tag: "snow" });
  press("discard-draft");
  assert.equal(c.shadowRoot.activeElement, w.tab, "Discard");
  press("g-del");
  assert.equal(c.shadowRoot.activeElement, w.cancel);
  press("g-cancel");
  assert.equal(c.shadowRoot.activeElement, w.tab, "Cancel");
  act(c, "g-del");
  c.shadowRoot.activeElement = w.cancel;
  c._onWindowKey({ key: "Escape", preventDefault() {} });
  assert.equal(c.shadowRoot.activeElement, w.tab, "Escape");
  act(c, "g-del");
  press("g-confirm");
  assert.equal(c.shadowRoot.activeElement, w.tab, "Remove group");
});

test("below a photo, a successful Apply moves the focus to the selected group tab", async () => {
  const { c, hass } = await photo("a.jpg");
  hass.callService = async () => ({ response: { count: 3 } });
  const w = editorWindow(c);
  act(c, "b-inc", { tag: "snow" });
  c.shadowRoot.activeElement = w.apply;
  act(c, "apply");
  assert.equal(c.shadowRoot.activeElement, null, "Apply is disabled while it runs");
  await flush();
  assert.equal(c.shadowRoot.activeElement, w.tab);
});

test("below a photo, an Apply that is answered at once still moves the focus to the selected group tab", async () => {
  const { c, hass } = await photo("a.jpg");
  hass.callService = async () => ({ response: { count: 3 } });
  const w = editorWindow(c);
  act(c, "b-inc", { tag: "snow" });
  c.shadowRoot.activeElement = w.apply;
  act(c, "apply");
  c.shadowRoot.activeElement = w.window;    // as in a browser: the repaint left the focus on the window itself
  await flush();
  assert.equal(c.shadowRoot.activeElement, w.tab);
});

test("an arrow key on a group tab changes the group, not the photo", async () => {
  const { c } = await photo("a.jpg");
  const before = c._lightbox.id;
  const tab = { dataset: { i: "0" }, closest: (s) => (s === '.group-tabs [role="tab"]' ? tab : null) };
  c._onManagerTabKey({ key: "ArrowRight", target: tab, preventDefault() {} });
  assert.deepEqual([c._group, c._lightbox.id], [1, before]);
});

test("the editor is not repainted in place while the window still shows another photo", async () => {
  const { c } = await photo("a.jpg");
  const w = editorWindow(c);
  c._lightbox = c._index.items.find((item) => item.id === "b.jpg");
  assert.equal(c._patchRotationEditor(), false);
  assert.equal(w.writes(), 0);
});

test("below a photo, x and Undo of a single photo and Exclude repaint the editor only, and another edit keeps the section's node", async () => {
  const { c } = await photo("a.jpg", "winter, snow+mountains, -#dddddddd");
  const w = editorWindow(c);
  let paints = 0;
  const paint = c._paintWindow.bind(c);
  c._paintWindow = (...args) => { paints += 1; return paint(...args); };
  const first = w.singles;
  assert.match(first.html, /data-act="pid-exc" data-pid="dddddddd"/);
  act(c, "b-inc", { tag: "snow" });
  assert.equal(w.singles, first, "an edit of a group keeps the node");
  for (const name of ["pid-exc", "pid-exc"]) {     // x, then Undo
    act(c, name, { pid: "dddddddd" });
    same(c, w);
  }
  act(c, "pic-exclude");
  assert.match(w.singles.html, /<div class="single pending own">[\s\S]*?<code>#aaaaaaaa<\/code><small>this photo · not applied<\/small>/);
  same(c, w);
  assert.equal(paints, 0, "the photo element is left alone");
});

// The window of an opened photo with measures, as on a 600 px high page: the
// bar is 75 px high with Discard and Apply at its bottom, and `row` is where
// the Include row ends in the page.
function measured(c, { row = 588, scrollTop = 0 } = {}) {
  const w = editorWindow(c);
  const page = { scrollTop, getBoundingClientRect: () => ({ top: 0, bottom: 600 }),
    querySelector: (s) => (s === ".membership" ? { getBoundingClientRect: () => ({ top: row - 52 - page.scrollTop, bottom: row - page.scrollTop }) } : null) };
  const lift = () => parseFloat(style["--bar-lift"] ?? "0");
  const style = { setProperty(name, value) { style[name] = value; }, removeProperty(name) { delete style[name]; } };
  const box = (left, right) => ({ getBoundingClientRect: () => ({ left, right, top: 560 - lift(), bottom: 600 - lift() }) });
  const buttons = { discard: box(1212, 1325), apply: box(1333, 1449) };
  Object.assign(w.bar, { isConnected: true, style, closest: (s) => (s === ".scroll" ? page : null), querySelectorAll: () => Object.values(buttons) });
  w.bar.classList.contains = (name) => name === "changed" && w.shown().changed;
  Object.defineProperty(w.bar, "offsetHeight", { get: () => 75 + lift() });
  const find = c.shadowRoot.querySelector;
  c.shadowRoot.querySelector = (s) => (s === ".photo-editor > .rotation-bar:not(.changed)" ? (w.shown().changed ? null : w.bar)
    : s === ".photo-editor > .rotation-bar" ? w.bar : find(s));
  // No place: pressed with a key. The browser then sends the middle of the button.
  const click = (name, at, dataset = {}) => c._onClick({ detail: at ? 1 : 0, clientX: at?.[0] ?? 1321, clientY: at?.[1] ?? 568,
    target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
  const over = ([x, y]) => Object.keys(buttons).find((name) => { const b = buttons[name].getBoundingClientRect(); return x >= b.left && x <= b.right && y >= b.top && y <= b.bottom; });
  return { w, page, click, over, lift, clear: () => 600 - 75 - lift() - (row - page.scrollTop) };
}

test("the first edit below a photo scrolls just enough for the sentence, its buttons and Apply", async () => {
  for (const [how, at] of [["with a key", null], ["with a click beside Discard and Apply", [400, 570]]]) {
    const { c } = await photo("c.jpg");
    const m = measured(c);
    m.click("pic-include", at);
    assert.equal(m.page.scrollTop, 63, how);
    assert.equal(m.clear(), 0, "the row ends where the bar starts");
    assert.equal(m.lift(), 0, "no empty place without need");
  }
  const { c } = await photo("c.jpg");
  const m = measured(c, { row: 300, scrollTop: 20 });
  m.click("pic-include", null);
  assert.equal(m.page.scrollTop, 20, "no scroll if the row stands above the bar already");
});

test("a second click at the same place never hits Discard or Apply when the bar appears below a photo", async () => {
  for (const act of ["pic-include", "pic-exclude"]) for (const x of [1282, 1321, 1329, 1360, 1376, 1445]) for (const y of [549, 560, 568, 580, 599]) {
    const { c } = await photo("c.jpg");
    const m = measured(c);
    m.click(act, [x, y]);
    for (const [dx, dy] of [[0, 0], [-8, 0], [8, 0], [0, -8], [0, 8]]) assert.equal(m.over([x + dx, Math.min(599, y + dy)]), undefined, `${act} at ${x}, ${y}`);
    assert.equal(m.clear(), 0, "the row still stands above the higher bar");
  }
  // A tag's + low in the window, on a phone: no scroll, the buttons stand higher.
  const { c } = await photo("c.jpg");
  const m = measured(c, { row: 200 });
  m.click("b-inc", [1400, 580], { tag: "snow" });
  assert.equal(m.page.scrollTop, 0);
  assert.equal(m.over([1400, 580]), undefined);
});

test("only the first edit scrolls: no later edit, no refresh and no photo opened with edits", async () => {
  const { c } = await photo("c.jpg");
  const m = measured(c);
  m.click("pic-include", [1400, 568]);
  assert.equal(m.lift(), 44);
  assert.equal(m.page.scrollTop, 107);
  m.page.scrollTop = 5;                               // the user looks at the photo again
  m.click("pic-exclude", [1400, 460]);
  m.click("g-add", [1400, 568]);
  assert.equal(m.page.scrollTop, 5, "later edits");
  assert.equal(m.lift(), 44, "Discard and Apply keep their place");
  c._patchRotationEditor();
  assert.equal(m.page.scrollTop, 5, "a refresh");
  assert.match(c._lightboxHtml(), /<div class="builder rotation-bar changed" style="--bar-lift: 44px">/, "a new window keeps the place of the buttons too");
  m.click("discard-draft", null);
  m.click("pic-include", null);
  assert.equal(m.page.scrollTop, 63, "the bar appears again, now with a key");
  assert.equal(m.lift(), 0);

  c._openTile("a.jpg");
  const next = measured(c);
  assert.equal(next.w.shown().changed, true, "opened with an edit");
  next.click("pic-include", [1400, 568]);
  assert.equal(next.page.scrollTop, 0);
  assert.doesNotMatch(c._lightboxHtml(), /--bar-lift/);
});

test("a step to another photo drops the empty place below Discard and Apply", async () => {
  for (const by of [1, -1]) {
    const { c } = await photo("b.jpg");
    const m = measured(c);
    m.click("pic-include", [1400, 568]);
    assert.match(c._lightboxHtml(), /rotation-bar changed" style="--bar-lift: 44px">/);
    c._stepLightbox(by);
    assert.notEqual(c._lightbox.id, "b.jpg");
    assert.match(c._lightboxHtml(), /<div class="builder rotation-bar changed">/, "the edit stays, the empty place goes");
  }
});

// The empty place belongs to the edit that made the bar appear (#77).
const NO_LIFT = /<div class="builder rotation-bar changed">/;

test("Discard drops the empty place, and an edit in the view of a tag does not bring it back", async () => {
  const { c } = await photo("c.jpg");
  const { querySelector } = c.shadowRoot;
  const m = measured(c);
  m.click("pic-include", [1400, 568]);
  assert.equal(m.lift(), 44);
  m.click("discard-draft", null);
  assert.equal(m.lift(), 0, "gone from the bar that is shown");
  assert.equal(c._nav.cur.barLift, undefined);
  c.shadowRoot.querySelector = querySelector; // the measured photo is not shown any more
  act(c, "open-tag", { tag: "snow" });
  addTag(c);
  act(c, "nav-back");
  assert.equal(c._lightbox.id, "c.jpg");
  assert.match(c._lightboxHtml(), NO_LIFT);
});

test("Apply drops the empty place", async () => {
  const { c, data } = await photo("c.jpg");
  const m = measured(c);
  m.click("pic-include", [1400, 568]);
  assert.equal(m.lift(), 44);
  data.rule = c._ruleText();
  act(c, "apply");
  assert.equal(m.lift(), 44, "Apply stays where it was pressed until the rule is applied");
  await flush();
  assert.equal(c._rotationComparison().changed, false);
  assert.equal(m.lift(), 0);
  assert.equal(c._nav.cur.barLift, undefined);
});

test("Back to a photo with an edit shows no empty place", async () => {
  const { c } = await photo("c.jpg");
  measured(c).click("pic-include", [1400, 568]);
  assert.equal(c._nav.cur.barLift, 44);
  act(c, "open-tag", { tag: "snow" });
  act(c, "nav-back");
  assert.match(c._lightboxHtml(), NO_LIFT);
});

test("a full repaint without an edit drops the empty place", async () => {
  const { c } = await photo("c.jpg");
  const applied = c._ruleText();
  measured(c).click("pic-include", [1400, 568]);
  const edited = c._ruleText();
  assert.match(c._lightboxHtml(), /--bar-lift: 44px/, "the same edit keeps it");
  c._loadDraft(applied);
  assert.doesNotMatch(c._lightboxHtml(), /--bar-lift/);
  c._loadDraft(edited);
  assert.match(c._lightboxHtml(), NO_LIFT, "a later edit does not bring it back");
});

test("a card that leaves the page drops the empty place: it does not see a resize", async () => {
  const { c } = await photo("c.jpg");
  const m = measured(c);
  m.click("pic-include", [1400, 568]);
  assert.equal(m.lift(), 44);
  c.disconnectedCallback();
  assert.equal(m.lift(), 0);
  assert.match(c._lightboxHtml(), NO_LIFT);
});

test("a resize drops the empty place, and only while the window is open", async () => {
  const listeners = new Set();
  const window = {
    addEventListener(type, fn) { if (type === "resize") listeners.add(fn); },
    removeEventListener(type, fn) { if (type === "resize") listeners.delete(fn); },
  };
  const { c } = await photo("c.jpg", undefined, { globals: { window } });
  const m = measured(c);
  m.click("pic-include", [1400, 568]);
  assert.equal(m.lift(), 44);
  assert.equal(listeners.size, 1);
  for (const fn of listeners) fn({ type: "resize" });
  assert.equal(m.lift(), 0);
  assert.match(c._lightboxHtml(), NO_LIFT, "a repaint does not bring it back");
  act(c, "close");
  assert.equal(listeners.size, 0);
});

test("an edit in the view of a tag scrolls nothing", async () => {
  const { c } = await gallery();
  act(c, "gallery-expand");
  act(c, "b-inc", { tag: "snow" });
  assert.equal(c._nav.cur.barLift, undefined);
  assert.doesNotMatch(html(c).slice(html(c).indexOf('data-panel="window"')), /--bar-lift/);
});

test("a photo opened from Single photos selects its group, as from the grid", async () => {
  const { c } = await card("winter, snow+mountains, -#dddddddd, +#bbbbbbbb");
  act(c, "builder");
  assert.equal(c._group, 0);
  act(c, "open-pid", { pid: "bbbbbbbb" });
  assert.equal(c._lightbox.id, "b.jpg");
  assert.equal(c._group, 1, "group 2 has the photo");
  act(c, "nav-back");
  assert.equal(c._group, 0, "Back restores the manager's group");
  act(c, "g-select", { i: "1" });
  act(c, "open-pid", { pid: "dddddddd" });
  assert.equal(c._group, 1, "no group has d: the selection stays");
  const blocked = (await card("winter, snow-mountains, +#bbbbbbbb")).c;
  act(blocked, "builder");
  act(blocked, "open-pid", { pid: "bbbbbbbb" });
  assert.equal(blocked._group, 1, "group 2 keeps the photo out");
});

test("the photo's name is escaped in the header", async () => {
  const { c } = await card();
  c._index.items[0].name = '<img src=x onerror="x()"> & "a"';
  act(c, "all");
  c._openTile("a.jpg");
  assert.match(win(c), /<strong class="ttl">&lt;img src=x onerror=&quot;x\(\)&quot;&gt; &amp; &quot;a&quot;<\/strong>/);
  assert.doesNotMatch(win(c), /<img src=x/);
});

test("the photo leaves room for the note, and more for the crop buttons, on a desktop and a phone", async () => {
  const style = css((await card()).c);
  const room = (selector) => [...style.matchAll(new RegExp(`\\n *\\.panel\\.window\\.light \\.scroll${selector} \\{[^}]*--photo-h: max\\((180px|56\\.25cqw), 100cqh - (\\d+)px\\); \\}`, "g"))].map((m) => [m[1], Number(m[2])]);
  const plain = room("");
  const crop = room(":has\\(\\.croprow\\)");
  assert.deepEqual(plain.map(([least]) => least), ["180px", "56.25cqw"]);
  assert.deepEqual(crop.map(([least]) => least), ["180px", "56.25cqw"]);
  crop.forEach(([, px], i) => assert.ok(px - plain[i][1] >= 48, `${px} px: a row of buttons and its margin`));
});

test("the photo's styles: stacked editor, sticky bar, centered tag box, and no rule of the old controls", async () => {
  const { c } = await card();
  const style = css(c);
  for (const rule of [".photo-rotation {", ".light .rotation-bar.changed { position: sticky; bottom: 0; padding-bottom: var(--bar-lift, 0px);",
    "margin-bottom: -12px; padding-bottom: calc(12px + var(--bar-lift, 0px)); }", ".this-photo {", ".photo-tag-editor { text-align: center;",
    ".edit-tags {", ".edit-fields {", ".edit-end {", ".photo-head .photo-title {", ".manager-pane .pill.primary {", ".photo-head .solo .long { display: inline; }"]) assert.ok(style.includes(rule), rule);
  const phone = style.slice(style.indexOf(".photo-head .photo-title strong { flex: 0 1 auto; }")).split("@media (max-width: 600px)")[1];
  assert.match(phone, /\.photo-head \.photo-title strong \{ flex: 1 0 100%; white-space: normal; overflow-wrap: anywhere; \}/, "a long name wraps on a phone; on a desktop it is cut");
  assert.doesNotMatch(style, /\.gchip|\.tchip|\.tlabel|\.tb\b|\.light-groups|\.ruleline|\.groups \{|\n\s*\.tags \{|78vh|:has\(\.gallery-split \+/);
});
