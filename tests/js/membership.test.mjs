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
