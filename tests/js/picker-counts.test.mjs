// The counts of all tags of Manage Rotation, and the count line of a group.
import assert from "node:assert/strict";
import test from "node:test";
import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

// 60 photos with a fixed pattern of five tags, favorites and picture IDs.
const NAMES = ["a", "b", "c", "d", "e"];
const pid = (i) => (0xa0000000 + i).toString(16);
const ITEMS = Array.from({ length: 60 }, (_, i) => ({ id: `p${i}.jpg`, title: `p${i}`, pid: pid(i),
  tags: NAMES.filter((_, j) => (i * (j + 3) + j) % (j + 2) === 0) }));
const FAVORITES = ITEMS.filter((_, i) => i % 4 === 1).map((item) => item.id);
const tagList = (...names) => names.map((tag) => ({ tag, count: 1 }));

async function card(rule, { items = ITEMS, tags = tagList(...NAMES), favorites = FAVORITES } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    indexes: { entryA: () => makeIndex("entryA", { items, tags, frame: { rule, favorites, playlist: ["p0.jpg"] } }) } });
  const { card: c } = await mountCard(hass);
  return { c, hass };
}
function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}

// What a real edit gives, without leaving it in the draft.
function edited(c, key, sign) {
  const items = c._items, group = c._group;
  const fav = key === c.constructor.FAV_VIEW;
  const taken = c._editTerm(fav ? "fav" : "tag", fav ? "favorites" : key, sign);
  const count = taken ? c._groupCounts()[group] : null;
  c._items = items; c._syncDraft(); c._group = group; c._applyError = "";
  return count;
}

function assertEveryCount(c, group, names = NAMES) {
  for (const sign of ["inc", "exc"]) {
    const { now, after } = c._pickerCounts(sign);
    assert.equal(now, c._groupCounts()[group]);
    const terms = c._cur();
    for (const key of [...names, c.constructor.FAV_VIEW]) {
      const on = key === c.constructor.FAV_VIEW ? (sign === "inc" ? terms.fav : terms.favExc) : terms[sign].has(key);
      if (on) { assert.equal(after.has(key), false, `${String(key)} is in the section`); continue; }
      assert.equal(after.get(key), edited(c, key, sign), `${sign} ${String(key)}`);
    }
  }
}

const RULES = [
  ["required and excluded tags", "a-b", 0],
  ["favorites required", "favorites+a", 0],
  ["favorites excluded", "a-favorites", 0],
  // Every favorite of the fixture has an odd number and `a` an even one, so
  // the two above share no photo. `b` and favorites do.
  ["favorites required, with shared photos", "favorites+b", 0],
  ["favorites excluded, with shared photos", "b-favorites", 0],
  ["the second group", "a, b-c+d", 1],
  ["only excluded tags", "a, -c", 1],
  ["photos excluded by hand", `a-b, -#${pid(0)}, -#${pid(6)}`, 0],
  // Several terms on both sides: each can move over to the other section.
  ["several terms on both sides", "a+b-c-d-favorites", 0],
  ["favorites required and several excluded", "favorites+b-c-d", 0],
];

for (const [name, rule, group] of RULES) {
  test(`the count of every tag equals a real edit: ${name}`, async () => {
    const { c } = await card(rule);
    act(c, "builder");
    act(c, "g-select", { i: String(group) });
    assertEveryCount(c, group);
  });
}

test("the count of every tag equals a real edit: a new empty group", async () => {
  const { c } = await card("a");
  act(c, "builder");
  act(c, "g-add");
  assert.equal(c._group, 1);
  assertEveryCount(c, 1);
});

test("a tag is counted under its lower-case name, once per photo", async () => {
  const items = [
    { id: "p0.jpg", title: "p0", pid: pid(0), tags: ["Snow", "snow", "Winter"] },
    { id: "p1.jpg", title: "p1", pid: pid(1), tags: ["WINTER"] },
  ];
  const { c } = await card("winter", { items, tags: tagList("Snow", "Winter"), favorites: [] });
  act(c, "builder");
  const fav = c.constructor.FAV_VIEW;
  assert.deepEqual(Object.fromEntries(c._pickerCounts("inc").after), { snow: 1, [fav]: 0 });
  // winter is required: excluding it moves it over, and no required tag is left.
  assert.deepEqual(Object.fromEntries(c._pickerCounts("exc").after), { snow: 1, winter: 0, [fav]: 2 });
});

// One photo with "Snow" and "snow", two without a picture ID.
const SNOW = [["Snow", "snow", "Winter"], ["Snow", "Winter"], ["snow"], ["Winter", "Sea"], ["Sea", "Winter", "snow"], ["Sea"]]
  .map((tags, i) => ({ id: `p${i}.jpg`, title: `p${i}`, ...(i === 2 || i === 3 ? {} : { pid: pid(i) }), tags }));
const SNOW_LIBRARY = { items: SNOW, tags: tagList("Snow", "snow", "Winter", "Sea"), favorites: ["p0.jpg", "p3.jpg"] };

test("the count of every tag equals a real edit: one name in two cases, photos without a picture ID", async () => {
  const hand = `-#${pid(4)}`;
  for (const rule of ["winter-snow", "snow-winter", `winter+sea-snow-favorites, ${hand}`, `favorites+snow-sea, ${hand}`, "snow+winter", "-snow"]) {
    const { c } = await card(rule, SNOW_LIBRARY);
    act(c, "builder");
    assertEveryCount(c, 0, ["snow", "winter", "sea"]);
  }
  // Snow moves over: the two winter photos that only it keeps out.
  const { c } = await card("winter-snow", SNOW_LIBRARY);
  act(c, "builder");
  assert.equal(c._pickerCounts("inc").after.get("snow"), 3);
});

test("the counts come from one pass over the photos, also for the terms that move over", async () => {
  for (const [rule, sign] of [["a-b-c-d-favorites", "inc"], ["a+b+c+favorites", "exc"]]) {
    const { c } = await card(rule);
    act(c, "builder");
    let calls = 0;
    const matches = c._groupMatches.bind(c);
    c._groupMatches = (...args) => { calls += 1; return matches(...args); };
    c._pickerCounts(sign);
    assert.ok(calls > 0 && calls <= ITEMS.length, `${sign}: ${calls} calls`);
    const first = calls;
    c._pickerCounts(sign);
    assert.equal(calls, first, "the second call makes none");
  }
});

test("with no required term left, a term that moves over gives 0", async () => {
  for (const [rule, key] of [["a-b", "a"], ["favorites-b", null]]) {
    const { c } = await card(rule);
    act(c, "builder");
    assert.equal(c._pickerCounts("exc").after.get(key ?? c.constructor.FAV_VIEW), 0, rule);
  }
});

test("the counts follow an edit, a change of favorites and a change of group", async () => {
  const { c } = await card("a, b");
  act(c, "builder");
  const fav = c.constructor.FAV_VIEW;
  const first = c._pickerCounts("inc");
  assert.equal(c._pickerCounts("inc"), first, "kept between repaints");
  const has = (item, ...names) => names.every((name) => item.tags.includes(name));
  act(c, "b-inc", { tag: "c" });
  assert.equal(c._pickerCounts("inc").now, ITEMS.filter((item) => has(item, "a", "c")).length);
  act(c, "g-select", { i: "1" });
  assert.equal(c._pickerCounts("inc").now, ITEMS.filter((item) => has(item, "b")).length);
  const favorite = ITEMS.filter((item) => has(item, "b") && FAVORITES.includes(item.id)).length;
  assert.equal(c._pickerCounts("inc").after.get(fav), favorite);
  for (const item of c._index.items) item.fav = false;
  c._favRev = (c._favRev || 0) + 1;
  assert.equal(c._pickerCounts("inc").after.get(fav), 0);
});

// rule, its group, and what the line must say. `n` counts the fixture's photos.
const n = (keep) => ITEMS.filter((item, i) => keep(item.tags, FAVORITES.includes(item.id), i)).length;
const LINES = [
  ["a-b", 0, `${n((t) => t.includes("a"))} have a − ${n((t) => t.includes("a") && t.includes("b"))} with an excluded tag = <b>${n((t) => t.includes("a") && !t.includes("b"))} photos</b>`],
  ["favorites+b", 0, `${n((t, fav) => fav && t.includes("b"))} have every required tag = <b>${n((t, fav) => fav && t.includes("b"))} photos</b>`],
  ["b-favorites", 0, `${n((t) => t.includes("b"))} have b − ${n((t, fav) => fav && t.includes("b"))} with an excluded tag = <b>${n((t, fav) => !fav && t.includes("b"))} photos</b>`],
  // A part that takes no photo away is not named.
  ["a-favorites", 0, `${n((t) => t.includes("a"))} have a = <b>${n((t) => t.includes("a"))} photos</b>`],
  ["favorites", 0, `${FAVORITES.length} are favorites = <b>${FAVORITES.length} photos</b>`],
  [`a-b, -#${pid(0)}, -#${pid(6)}`, 0,
    // By hand counts only photos that no excluded tag has taken already.
    `${n((t) => t.includes("a"))} have a − ${n((t) => t.includes("a") && t.includes("b"))} with an excluded tag − ${n((t, fav, i) => (i === 0 || i === 6) && t.includes("a") && !t.includes("b"))} excluded by hand = <b>${n((t, fav, i) => i !== 0 && i !== 6 && t.includes("a") && !t.includes("b"))} photos</b>`],
  ["a, -c", 1, "Add a required tag to give this group photos."],
];

test("the count line adds up", async () => {
  for (const [name, rule, group] of [...RULES, ["favorites only", "favorites", 0]]) {
    const { c } = await card(rule);
    act(c, "builder");
    act(c, "g-select", { i: String(group) });
    const m = c._groupMath();
    assert.equal(m.required - m.lost - m.hand, m.left, name);
    assert.equal(m.left, c._groupCounts()[group], name);
  }
  for (const [rule, group, line] of LINES) {
    const { c } = await card(rule);
    act(c, "builder");
    act(c, "g-select", { i: String(group) });
    assert.equal(c._groupMath().html, line, rule);
  }
});

test("the count line names each part that takes photos away", async () => {
  const byHand = ITEMS.findIndex((item) => item.tags.includes("a") && !item.tags.includes("b"));
  const { c } = await card(`a-b, -#${pid(byHand)}`);
  act(c, "builder");
  assert.match(c._groupMath().html, /^\d+ have a − \d+ with an excluded tag − 1 excluded by hand = <b>\d+ photos<\/b>$/);
  const both = await card("a+c");
  act(both.c, "builder");
  assert.match(both.c._groupMath().html, /have every required tag/);
});

test("the count line is made once per draft and group", async () => {
  const { c } = await card("a, b");
  act(c, "builder");
  const first = c._groupMath();
  assert.equal(c._groupMath(), first);
  act(c, "g-select", { i: "1" });
  assert.equal(c._groupMath().left, ITEMS.filter((item) => item.tags.includes("b")).length);
});

test("one favorite is singular; with a required tag, favorites is a required tag like the others", async () => {
  const items = [{ id: "p0.jpg", title: "p0", pid: pid(0), tags: ["a"] }];
  for (const [rule, line] of [["favorites", "1 is a favorite = <b>1 photo</b>"], ["favorites+a", "1 has every required tag = <b>1 photo</b>"]]) {
    const { c } = await card(rule, { items, tags: tagList("a"), favorites: ["p0.jpg"] });
    act(c, "builder");
    assert.equal(c._groupMath().html, line, rule);
  }
});

test("one photo is singular, and the tag is escaped", async () => {
  const tag = "snow & ice";
  for (const [name, escaped] of [["a", "a"], [tag, "snow &amp; ice"]]) {
    const items = [{ id: "p0.jpg", title: "p0", pid: pid(0), tags: [name] }];
    const { c } = await card(name, { items, tags: tagList(name), favorites: [] });
    act(c, "builder");
    assert.equal(c._groupMath().html, `1 has ${escaped} = <b>1 photo</b>`);
    assert.equal(c._photoCount(1), "1 photo");
    assert.equal(c._photoCount(0), "0 photos");
  }
});

test("without a term in the other section, no photo is looked at for a term that moves over", async () => {
  for (const [rule, sign, looked] of [["a", "inc", false], ["a", "exc", true], ["a-b", "inc", true], ["-a", "exc", false],
    ["a-favorites", "inc", true], ["favorites", "exc", true]]) {
    const { c } = await card(rule);
    act(c, "builder");
    let calls = 0;
    const failed = c._onlyFailed.bind(c);
    c._onlyFailed = (...args) => { calls += 1; return failed(...args); };
    c._pickerCounts(sign);
    assert.equal(calls > 0, looked, `${rule} ${sign}: ${calls} calls`);
  }
});
