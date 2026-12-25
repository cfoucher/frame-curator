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
