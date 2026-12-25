// Why a rule plays a photo, as data and as a sentence. No DOM.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

export async function card(overrides = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: () => makeIndex("entryA", overrides) } });
  return (await mountCard(hass)).card;
}

const plain = (m) => ({ ...m, groups: [...m.groups], blocked: [...m.blocked] });
const PHOTO = { pid: "DEADBEEF", tags: ["Winter", "snow"], fav: true };

test("_membership names the groups that have a photo and the tags that keep it out", async () => {
  const c = await card();
  const of = (rule, item = PHOTO) => plain(c._membership(c._parseRule(rule), item));
  assert.deepEqual(of("winter, snow+mountains, snow-winter, favorites"),
    { in: true, included: false, excluded: false, groups: [[0, ["winter"]], [3, ["favorites"]]], blocked: [[2, ["winter"]]] });
  assert.deepEqual(of("summer"), { in: false, included: false, excluded: false, groups: [], blocked: [] });
  assert.deepEqual(of("snow-winter"), { in: false, included: false, excluded: false, groups: [], blocked: [[0, ["winter"]]] });
  assert.deepEqual(of("summer, +#deadbeef"), { in: true, included: true, excluded: false, groups: [], blocked: [] });
  assert.deepEqual(of("winter, +#deadbeef, -#deadbeef"), { in: false, included: true, excluded: true, groups: [[0, ["winter"]]], blocked: [] });
  assert.deepEqual(of("snow-favorites"), { in: false, included: false, excluded: false, groups: [], blocked: [[0, ["favorites"]]] });
  // A group without a required tag is still being built: it neither has nor excludes the photo.
  const building = { groups: [{ inc: new Set(), exc: new Set(["winter"]), fav: false, favExc: false }], include: new Set(), exclude: new Set() };
  assert.deepEqual(plain(c._membership(building, PHOTO)), { in: false, included: false, excluded: false, groups: [], blocked: [] });
  assert.equal(c._membership(c._parseRule("winter"), { tags: ["winter"] }).in, true, "an item without a picture ID");
});

test("_membership agrees with the rule check that counts the rotation", async () => {
  const c = await card();
  const items = [PHOTO, { pid: "aaaaaaaa", tags: [], fav: false }, { pid: "bbbbbbbb", tags: ["snow", "mountains"], fav: false }, { tags: ["summer"], fav: true }];
  for (const rule of ["winter", "snow+mountains, favorites", "snow-winter", "-favorites+snow", "summer, +#aaaaaaaa", "snow, -#bbbbbbbb", "+#deadbeef"]) {
    const parsed = c._parseRule(rule);
    for (const item of items) assert.equal(c._membership(parsed, item).in, c._itemMatches(parsed, item), `${rule} / ${item.pid}`);
  }
});

test("_membershipText says each state in one sentence", async () => {
  const c = await card();
  const text = (rule, item = PHOTO) => c._membershipText(c._membership(c._parseRule(rule), item));
  assert.equal(text("winter, lake, snow+winter"), "In the rotation: group 1 (winter), group 3 (snow + winter)");
  assert.equal(text("summer, +#deadbeef"), "In the rotation: this photo is included");
  assert.equal(text("winter, +#deadbeef"), "In the rotation: this photo is included, group 1 (winter)");
  assert.equal(text("summer"), "Not in the rotation: no group matches this photo");
  assert.equal(text("winter-snow"), "Not in the rotation: excluded by snow in group 1");
  assert.equal(text("winter, -#deadbeef"), "Not in the rotation: this photo is excluded");
});

test("_membershipHtml marks the state with a sign and a word, and labels Now and After Apply", async () => {
  const c = await card();
  assert.match(c._membershipHtml("In the rotation: a <b>", true, ""), /^<p class="member in"><span class="member-mark" aria-hidden="true">✓<\/span>\s*<span>In the rotation: a &lt;b&gt;<\/span><\/p>$/);
  assert.match(c._membershipHtml("x", false, "Now"), /<p class="member"><span class="member-mark" aria-hidden="true">✕<\/span>\s*<span><strong class="member-when">Now<\/strong> x<\/span>/);
  assert.match(c._membershipHtml("x", true, "After Apply"), /<strong class="member-when next">After Apply<\/strong> x/);
});

const SNOW = [
  { pid: "aaaaaaaa", tags: ["snow", "winter"], fav: false },
  { pid: "bbbbbbbb", tags: ["snow", "mountains"], fav: false },
  { pid: "cccccccc", tags: ["snow"], fav: false },
];

test("_tagSentence counts the photos of a tag that play, and says through which groups", async () => {
  const c = await card();
  const of = (rule, items = SNOW) => c._tagSentence(c._parseRule(rule), items);
  assert.deepEqual(of("winter, lake, snow+mountains"), { text: "2 of 3 photos in the rotation: group 1 (winter), group 3 (snow + mountains)", in: true });
  assert.deepEqual(of("snow"), { text: "All 3 photos in the rotation: group 1 (snow)", in: true });
  assert.deepEqual(of("summer"), { text: "None of the 3 photos in the rotation", in: false });
  assert.deepEqual(of("summer, +#cccccccc"), { text: "1 of 3 photos in the rotation: 1 included one by one", in: true });
  assert.deepEqual(of("winter, +#cccccccc, -#aaaaaaaa"), { text: "1 of 3 photos in the rotation: 1 included one by one", in: true });
  const many = [{ pid: "eeeeeeee", tags: ["snow", "a", "b", "c", "d"], fav: false }, ...SNOW];
  assert.equal(of("snow, a, b, c, d", many).text, "All 4 photos in the rotation: group 1 (snow), group 2 (a), group 3 (b), 2 more");
  assert.equal(of("snow", SNOW.slice(0, 1)).text, "Its only photo is in the rotation: group 1 (snow)");
  assert.equal(of("summer", SNOW.slice(0, 1)).text, "Its only photo is not in the rotation");
  assert.deepEqual(of("snow", []), { text: "No photo has this tag", in: false });
});

test("_kept computes a fact again only when a part of its key changed", async () => {
  const c = await card();
  let made = 0;
  const index = {};
  const get = (key) => c._kept("now", key, () => { made += 1; return { made }; });
  const first = get([index, 1, "winter"]);
  assert.equal(get([index, 1, "winter"]), first);
  assert.equal(made, 1);
  assert.notEqual(get([index, 1, "winter, snow"]), first);
  assert.notEqual(get([{}, 1, "winter, snow"]).made, 2, "a new index object");
  assert.equal(made, 3);
  c._kept("next", [index], () => 7);
  assert.equal(get([{}, 1, "winter, snow"]).made, 4, "slots do not share a value");
});

test("_previewCount counts any parsed rule, by default the draft", async () => {
  const c = await card({ frame: { rule: "winter" } });
  c._loadDraft("summer");
  assert.equal(c._previewCount(), 1);
  assert.equal(c._previewCount(c._parseRule("winter, summer")), 2);
  assert.equal(c._previewCount(c._parseRule("")), 0);
});
