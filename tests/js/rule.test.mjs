// The card parses rules exactly like rules.py, and follows the rule entity.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { loadCard } from "./helpers.mjs";

function parser(known) {
  const { Card } = loadCard();
  const card = new Card();
  card._config = {};
  card._index = { items: [], tags: [...known].map((tag) => ({ tag, count: 1 })) };
  return (rule) =>
    card._parseRule(rule).groups.map((g) => ({
      include: [...g.inc],
      exclude: [...g.exc],
      favorite: g.fav,
      favorite_excluded: g.favExc,
    }));
}

function group(include, exclude = [], favorite = false, favorite_excluded = false) {
  return { include, exclude, favorite, favorite_excluded };
}

// The cases of tests/test_rules.py, plus the longest-join edge cases.
const PARITY = [
  ["black-and-white+portrait", ["black-and-white", "portrait"], [group(["black-and-white", "portrait"])]],
  ["christmas-neon-puppy", ["christmas", "neon", "puppy"], [group(["christmas"], ["neon", "puppy"])]],
  ["sci-fi-neon", ["sci-fi", "neon"], [group(["sci-fi"], ["neon"])]],
  ["winter, favorites", ["winter"], [group(["winter"]), group([], [], true)]],
  ["-neon", ["neon"], [group([], ["neon"])]],
  ["  ", [], []],
  ["winter-neon, favorites", ["winter", "neon"], [group(["winter"], ["neon"]), group([], [], true)]],
  ["winter-favourites", ["winter"], [group(["winter"], [], false, true)]],
  ["winter-neon", ["winter", "neon"], [group(["winter"], ["neon"])]],
  ["  Snowy   Peaks + PORTRAIT ", [], [group(["snowy peaks", "portrait"])]],
  ["black-and-white-neon", ["black-and-white", "neon"], [group(["black-and-white"], ["neon"])]],
  ["black-and-white", ["black-and", "black-and-white"], [group(["black-and-white"])]],
  ["Sci-Fi+faves", ["sci-fi"], [group(["sci-fi"], [], true)]],
  ["a-b-c", ["a"], [group(["a"], ["b", "c"])]],
];

test("rule parser parity", () => {
  for (const [rule, known, expected] of PARITY) {
    assert.deepEqual(parser(known)(rule), expected, rule);
  }
});

test("rule matching parity", () => {
  const { Card } = loadCard();
  const card = new Card();
  card._config = {};
  card._index = { items: [], tags: [{ tag: "winter", count: 1 }, { tag: "neon", count: 1 }] };
  const matches = (rule, tags, fav) =>
    card._parseRule(rule).groups.some((g) => card._groupMatches(g, tags, fav));

  assert.equal(matches("winter, favorites", ["summer"], true), true);
  assert.equal(matches("winter, favorites", ["summer"], false), false);
  assert.equal(matches("winter-favourites", ["winter"], false), true);
  assert.equal(matches("winter-favourites", ["winter"], true), false);
  assert.equal(matches("winter-neon", ["winter"], false), true);
  assert.equal(matches("winter-neon", ["winter", "neon"], false), false);
});

test("apply rejects an exclude-only group like validate_groups", async () => {
  const { Card } = loadCard();
  const card = new Card();
  card._config = {};
  card._render = () => {};
  card._index = { items: [], tags: [{ tag: "neon", count: 1 }] };
  card._groups = card._parseRule("-neon").groups;

  await card._applyBuilder();

  assert.equal(card._applyError, "Group 1 needs at least one + tag or favorites.");
});

// -- 3.4.0: the shared vectors (tests/fixtures/rule_vectors.json) -------------
// rules.py is checked against the same file; the card must agree on every one.

const VECTORS = JSON.parse(readFileSync(new URL("../fixtures/rule_vectors.json", import.meta.url), "utf8"));

function vectorCard(vector) {
  const { Card } = loadCard();
  const card = new Card();
  card._config = {};
  card._render = () => {};
  card._index = {
    items: vector.rows.map((row) => ({ id: `${row.pid}.jpg`, pid: row.pid, tags: row.tags, fav: row.favorite })),
    tags: vector.known_tags.map((tag) => ({ tag, count: 1 })),
    frame: { rule: vector.rule, playlist: [], favorites: [] },
  };
  return card;
}

test("the shared rule vectors are all there", () => {
  assert.ok(VECTORS.length >= 30, `${VECTORS.length} vectors`);
});

// The pids of the index items a parsed rule puts in the rotation, through the
// card's own matcher (_itemMatches).
const matchingPids = (card, parsed) =>
  card._index.items.filter((item) => card._itemMatches(parsed, item)).map((item) => item.pid).sort();

test("rule vectors: the parser, validation and matching agree with rules.py", () => {
  for (const vector of VECTORS) {
    const card = vectorCard(vector);
    const parsed = card._parseRule(vector.rule);
    assert.ok(parsed.include instanceof Set && parsed.exclude instanceof Set, vector.name);
    assert.equal(card._validateRule(parsed), vector.error, `${vector.name}: error`);
    if (vector.error === null) {
      assert.deepEqual(matchingPids(card, parsed), [...vector.expected_pids].sort(), `${vector.name}: pictures`);
    }
  }
});

test("the matcher helper is test-only: the card has no _matchingPids", () => {
  const { Card } = loadCard();
  assert.equal(typeof Card.prototype._matchingPids, "undefined");
});

// Loading a rule into the builder and writing it back must not change which
// pictures it selects: parse -> serialize -> parse gives the same picture IDs.
function roundTrip(vector) {
  const card = vectorCard(vector);
  card._loadDraft(vector.rule);
  const text = card._ruleText();
  const before = matchingPids(card, card._parseRule(vector.rule));
  const after = matchingPids(card, card._parseRule(text));
  return { card, text, before, after };
}

test("rule vectors: parse, serialize and parse again select the same pictures", () => {
  for (const vector of VECTORS) {
    if (vector.error !== null) continue;
    const { text, before, after } = roundTrip(vector);
    assert.deepEqual(after, before, `${vector.name}: ${JSON.stringify(vector.rule)} -> ${JSON.stringify(text)}`);
  }
});

const ART_DECO = {
  rule: "art+#ffffffff-deco",
  known_tags: ["art", "deco", "art-deco"],
  rows: [
    { pid: "aaaa1111", tags: ["art"], favorite: false },
    { pid: "bbbb2222", tags: ["art-deco"], favorite: false },
    { pid: "cccc3333", tags: ["art", "deco"], favorite: false },
    { pid: "ffffffff", tags: [], favorite: false },
  ],
};

test("moving an exception out of a group never joins its neighbours into a known tag", () => {
  const { text, before, after } = roundTrip(ART_DECO);
  assert.deepEqual(before, ["aaaa1111", "ffffffff"]);
  assert.deepEqual(after, before, text);
  assert.doesNotMatch(text, /art-deco/);
});

test("a group built in the builder whose terms would join is written so they don't", () => {
  const card = vectorCard({ ...ART_DECO, rule: "summer" });
  card._loadDraft("");
  card._groups = [{ inc: new Set(["art"]), exc: new Set(["deco"]), fav: false, favExc: false }];
  const text = card._ruleText();
  assert.deepEqual(matchingPids(card, card._parseRule(text)), ["aaaa1111"], text);
});

test("excludes that would join each other are kept apart too", () => {
  const card = vectorCard({
    ...ART_DECO,
    known_tags: ["art", "deco", "nouveau", "deco-nouveau", "art-deco"],
    rows: [...ART_DECO.rows, { pid: "dddd4444", tags: ["art", "deco-nouveau"], favorite: false }],
  });
  card._loadDraft("");
  card._groups = [{ inc: new Set(["art"]), exc: new Set(["deco", "nouveau"]), fav: false, favExc: false }];
  const text = card._ruleText();
  const parsed = card._parseRule(text);
  assert.deepEqual([...parsed.groups[0].exc].sort(), ["deco", "nouveau"], text);
  assert.deepEqual([...parsed.groups[0].inc], ["art"], text);
});

test("a group that cannot be written without changing its meaning is refused in words", () => {
  // a, -b, -c: whichever order, some neighbours join into a known tag.
  const card = vectorCard({ rule: "x", known_tags: ["a", "b", "c", "a-b", "a-c", "b-c", "c-b"], rows: [] });
  card._loadDraft("");
  card._groups = [{ inc: new Set(["a"]), exc: new Set(["b", "c"]), fav: false, favExc: false }];
  const error = card._draftError();
  assert.match(String(error), /can't be written|cannot be written/i);
});

test("rule vectors: the builder loaded from each rule counts and validates the same", () => {
  for (const vector of VECTORS) {
    const card = vectorCard(vector);
    card._ensureSelection();
    assert.equal(card._draftError(), vector.error, `${vector.name}: Apply's error`);
    if (vector.error === null) {
      assert.equal(card._previewCount(), vector.expected_pids.length, `${vector.name}: count`);
    }
  }
});

// Ported from the v40 harness: the first sighting of the rule never triggers a
// refresh; a later outside edit does, and reloads the builder's selection.
function guardCard() {
  const { Card } = loadCard();
  const card = new Card();
  card._config = { title: "Frame Curator" };
  card._frame = { entry_id: "entryA", media_player: "media_player.living_room_frame" };
  card._entities = { rotation_rule: "text.living_room_frame_rotation_rule" };
  card._index = { items: [], tags: [], frame: { playlist: [], favorites: [] } };
  const counts = { rendered: 0, ensured: 0, scheduled: 0 };
  card._render = () => { counts.rendered += 1; };
  card._ensureSelection = () => { counts.ensured += 1; };
  card._scheduleRefresh = () => { counts.scheduled += 1; };
  card._load = async () => {};
  return { card, counts };
}

const ruleHass = (state) => ({
  states: state === undefined ? {} : { "text.living_room_frame_rotation_rule": { state } },
  entities: {},
  callWS: async () => [],
  callService: async () => ({}),
});

test("first rule sighting does not refresh", () => {
  const { card, counts } = guardCard();
  card.hass = ruleHass("a");
  assert.equal(counts.scheduled, 0);
  assert.equal(card._lastRule, "a");
});

test("outside rule edit with builder open reloads the selection", () => {
  const { card, counts } = guardCard();
  card.hass = ruleHass("a");
  card._builder = true;
  card._builderLoaded = true;
  card.hass = ruleHass("a, b");
  assert.equal(counts.scheduled, 1);
  assert.equal(counts.ensured, 1);
  assert.equal(card._builderLoaded, false);
});

test("rule entity appearing late is a first sighting", () => {
  const { card, counts } = guardCard();
  card._builder = true;
  card.hass = ruleHass(undefined);
  assert.equal(card._lastRule, null);
  card.hass = ruleHass("a");
  assert.equal(card._lastRule, "a");
  assert.equal(counts.scheduled, 0);
});

test("the card's own write does not refresh twice", () => {
  const { card, counts } = guardCard();
  card.hass = ruleHass("a");
  card._lastWrittenRule = "b";
  card.hass = ruleHass("b");
  assert.equal(counts.scheduled, 0);
});

// -- 3.4.0: rules longer than 255 characters ---------------------------------
// The text entity shortens such a rule (254 characters + "…") and carries the
// whole rule in its full_rule attribute; the card must never use the cut one.

const TAGS = Array.from({ length: 30 }, (_, i) => `landscape-tag-${String(i).padStart(2, "0")}`);
const LONG_RULE = TAGS.join(", ");
const SHORTENED = `${LONG_RULE.slice(0, 254)}…`;
const RULE_ID = "text.living_room_frame_rotation_rule";

function longCard({ attributes, indexRule = LONG_RULE } = {}) {
  const { Card } = loadCard();
  const card = new Card();
  card._config = {};
  card._render = () => {};
  card._entities = { rotation_rule: RULE_ID };
  card._index = {
    items: [],
    tags: TAGS.map((tag) => ({ tag, count: 1 })),
    frame: { rule: indexRule, playlist: [], favorites: [] },
  };
  card._hass = {
    states: { [RULE_ID]: { state: SHORTENED, attributes: attributes || {} } },
    entities: {},
  };
  return card;
}

const includes = (card) => card._groups.map((g) => [...g.inc].join("+"));

test("the long rule is really long", () => {
  assert.ok(LONG_RULE.length > 255);
  assert.equal(SHORTENED.length, 255);
});

test("builder loads the full_rule attribute, not the shortened state", () => {
  const card = longCard({
    attributes: { full_rule: LONG_RULE, full_length: LONG_RULE.length },
    indexRule: "stale",
  });
  card._ensureSelection();
  assert.deepEqual(includes(card), TAGS);
  assert.equal(card._ruleText(), LONG_RULE);
});

test("full_rule is trusted even when the rule itself ends in a literal …", () => {
  const tail = "and so on…";
  const rule = `${LONG_RULE}, ${tail}`;
  assert.ok(rule.length > 255 && rule.endsWith("…"));
  const card = longCard({ attributes: { full_rule: rule, full_length: rule.length }, indexRule: "stale" });
  card._index.tags.push({ tag: tail, count: 1 });
  card._ensureSelection();
  assert.deepEqual(includes(card), [...TAGS, tail]);
});

test("a shortened state without full_rule falls back to the index rule", () => {
  const card = longCard({ attributes: {} });
  card._ensureSelection();
  assert.deepEqual(includes(card), TAGS);
});

test("a short rule still comes from the entity state", () => {
  const card = longCard({ indexRule: "stale" });
  card._hass.states[RULE_ID] = { state: TAGS[0], attributes: { full_rule: TAGS[0], full_length: TAGS[0].length } };
  card._ensureSelection();
  assert.deepEqual(includes(card), [TAGS[0]]);
});

test("the card's own long write does not refresh: it compares the full rule", () => {
  const { card, counts } = guardCard();
  const long = (state, full) => ({
    states: { [RULE_ID]: { state, attributes: { full_rule: full, full_length: full.length } } },
    entities: {},
    callWS: async () => [],
    callService: async () => ({}),
  });
  card.hass = long("a", "a");
  card._lastWrittenRule = LONG_RULE;
  card.hass = long(SHORTENED, LONG_RULE);
  assert.equal(counts.scheduled, 0);
  assert.equal(card._lastRule, LONG_RULE);
  // An outside edit that changes only the cut-off tail still counts.
  card.hass = long(SHORTENED, `${LONG_RULE}, extra`);
  assert.equal(counts.scheduled, 1);
});

test("apply sends a rule longer than 255 characters through set_rule", async () => {
  const card = longCard({ attributes: { full_rule: LONG_RULE } });
  card._ensureSelection();
  const calls = [];
  card._frame = { entry_id: "entryA", media_player: "media_player.living_room_frame" };
  card._load = async () => {};
  card._flasher = () => {};
  card._hass.callService = async (domain, service, data, target) => {
    calls.push({ domain, service, data, target });
    return { response: { error: null, count: 30 } };
  };
  await card._applyBuilder();
  assert.equal(card._applyError, "");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].service, "set_rule");
  assert.equal(calls[0].data.rule, LONG_RULE);
});
