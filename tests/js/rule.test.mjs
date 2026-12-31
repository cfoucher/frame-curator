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
  card._loadDraft("-neon");

  await card._applyBuilder();

  assert.equal(card._applyError, "Group 1 needs at least one + tag or favorites.");
});

// -- 3.4.0: the shared vectors (tests/fixtures/rule_vectors.json) -------------
// rules.py is checked against the same file; the card must agree on every one.

const VECTORS = JSON.parse(readFileSync(new URL("../fixtures/rule_vectors.json", import.meta.url), "utf8"));
const READABLE = JSON.parse(readFileSync(new URL("../fixtures/readable_vectors.json", import.meta.url), "utf8"));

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

const readableCard = (c) => vectorCard({ rows: [], rule: "", ...c });
const displayText = (html) => html.replace(/<[^>]+>/g, "")
  .replace(/&lt;/g, "<").replace(/&quot;/g, '"').replace(/&#13;/g, "\r").replace(/&amp;/g, "&");

for (const c of READABLE) {
  test(`readable rule: ${c.name}`, () => {
    assert.equal(readableCard(c)._readableRule(c.rule), c.readable);
  });
}

for (const c of [...VECTORS, ...READABLE]) {
  test(`readable rule parses to the same rule: ${c.name}`, () => {
    const card = readableCard(c);
    const shown = card._readableRule(c.rule);
    assert.deepEqual(card._parseRule(shown), card._parseRule(c.rule));
    assert.equal(card._readableRule(shown), shown);
  });
}

test("the displayed rule escapes term text and keeps the comma inside the group", () => {
  const card = readableCard({ known_tags: ['a<b&"', "x"] });
  const html = card._ruleHtml('a<b&"-x, x');
  assert.equal(displayText(html), 'a<b&" - x, x');
  assert.match(html, /<span class="rt">a&lt;b&amp;&quot;<\/span> <b class="ro x">-<\/b> <span class="rt x">x<\/span>,<\/span> <span class="rg">/);
});

test("the display keeps the spaces inside a term", () => {
  const card = readableCard({ known_tags: ["holiday decoration", "blue", "holiday decoration-blue"] });
  const html = card._ruleHtml("holiday   decoration-blue");
  assert.equal(displayText(html), "holiday   decoration - blue");
  assert.match(html, /<span class="rt">holiday   decoration<\/span> <b class="ro x">-<\/b> <span class="rt x">blue<\/span>/);
  const again = card._parseRule(displayText(html)).groups[0];
  assert.deepEqual([[...again.inc], [...again.exc]], [["holiday decoration"], ["blue"]]);
});

test("the display encodes carriage returns so HTML parsing does not rewrite the term", () => {
  const card = readableCard({ known_tags: ["holiday decoration", "blue"] });
  const html = card._ruleHtml("holiday\t\r\ndecoration-blue");
  assert.ok(html.includes("holiday\t&#13;\ndecoration"));
  assert.equal(displayText(html), "holiday\t\r\ndecoration - blue");
});

test("an explicit leading plus is shown; an implicit one is not added", () => {
  const card = readableCard({ known_tags: ["nature", "sky"] });
  assert.match(card._ruleHtml("+nature, sky"), /^<span class="rg"><b class="ro">\+<\/b> <span class="rt">nature<\/span>,<\/span> <span class="rg"><span class="rt">sky<\/span><\/span>$/);
});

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

// 3.4.0 (Astra round 2): the builder's draft is the rule text as typed. An
// untouched draft goes back byte-for-byte; each button edits only its own
// term. Every single edit must select exactly the pictures the old
// structural builder would have (or be refused in words, text untouched).

const emptyGroup = () => ({ inc: new Set(), exc: new Set(), fav: false, favExc: false });
const cloneGroups = (groups) => groups.map((g) => ({ inc: new Set(g.inc), exc: new Set(g.exc), fav: g.fav, favExc: g.favExc }));
const groupKey = (g) => `${[...g.inc].sort()}|${[...g.exc].sort()}|${g.fav}|${g.favExc}`;
const isEmpty = (g) => !g.inc.size && !g.exc.size && !g.fav && !g.favExc;

// The builder's structure before an edit, straight from the parser.
function structureOf(card, rule) {
  const parsed = card._parseRule(rule);
  return { groups: parsed.groups.length ? cloneGroups(parsed.groups) : [emptyGroup()], include: new Set(parsed.include), exclude: new Set(parsed.exclude) };
}

// The edits, as the pre-3.4 structural builder applied them.
const EXPECT = {
  tag(model, g, name, mode) {
    const group = model.groups[g];
    const [mine, other] = mode === "inc" ? [group.inc, group.exc] : [group.exc, group.inc];
    other.delete(name);
    if (mine.has(name)) mine.delete(name); else mine.add(name);
  },
  fav(model, g, _name, mode) {
    const group = model.groups[g];
    const [key, otherKey] = mode === "inc" ? ["fav", "favExc"] : ["favExc", "fav"];
    group[key] = !group[key];
    if (group[key]) group[otherKey] = false;
  },
  // Astra round 3 ruling: Include and Exclude each touch only their own sign;
  // the other term stays (an exclusion wins, and the card warns).
  pid(model, _g, pid, mode) {
    const mine = mode === "inc" ? model.include : model.exclude;
    if (mine.has(pid)) mine.delete(pid); else mine.add(pid);
  },
  clear(model, g) {
    model.groups[g] = emptyGroup();
  },
  del(model, g) {
    model.groups.splice(g, 1);
  },
  addThenTag(model, _g, name) {
    model.groups.push(emptyGroup());
    model.groups[model.groups.length - 1].inc.add(name);
  },
};

function editsFor(vector, structure) {
  const tags = vector.known_tags.map((t) => t.toLowerCase());
  const edits = [];
  structure.groups.forEach((_group, g) => {
    for (const tag of tags) for (const mode of ["inc", "exc"]) edits.push(["tag", g, tag, mode]);
    for (const mode of ["inc", "exc"]) edits.push(["fav", g, "favorites", mode]);
    edits.push(["clear", g]);
    if (structure.groups.length > 1) edits.push(["del", g]);
  });
  for (const pid of [...vector.rows.map((r) => r.pid), "eeeeeeee"]) {
    for (const mode of ["inc", "exc"]) edits.push(["pid", 0, pid, mode]);
  }
  if (tags.length) edits.push(["addThenTag", 0, tags[0]]);
  return edits;
}

function perform(card, [kind, g, name, mode]) {
  card._group = g;
  if (kind === "tag") return card._editTerm("tag", name, mode);
  if (kind === "fav") return card._editTerm("fav", name, mode);
  if (kind === "pid") return card._editPid(name, mode);
  if (kind === "clear") return card._clearGroup();
  if (kind === "del") return card._delGroup();
  card._addGroup();
  return card._editTerm("tag", name, "inc");
}

// What a rule text selects, with the vector's rows (picture IDs, sorted).
function pidsOfText(card, text) {
  return matchingPids(card, card._parseRule(text));
}

// What a structure selects: its non-empty groups (empty ones are not written).
function pidsOfStructure(card, model) {
  return matchingPids(card, { groups: model.groups.filter((g) => !isEmpty(g)), include: model.include, exclude: model.exclude });
}

test("rule vectors: every single edit selects what the structural builder would, or is refused untouched", () => {
  let edits = 0;
  let refused = 0;
  for (const vector of VECTORS) {
    const structure = structureOf(vectorCard(vector), vector.rule);
    for (const edit of editsFor(vector, structure)) {
      const card = vectorCard(vector);
      card._loadDraft(vector.rule);
      const before = card._ruleText();
      const expected = { groups: cloneGroups(structure.groups), include: new Set(structure.include), exclude: new Set(structure.exclude) };
      EXPECT[edit[0]](expected, edit[1], edit[2], edit[3]);
      const label = `${vector.name}: ${JSON.stringify(vector.rule)} ${edit.join(" ")} -> ${JSON.stringify(card._ruleText())}`;
      edits += 1;
      if (perform(card, edit) === false) {
        refused += 1;
        console.log(`# refused: ${label}`);
        assert.equal(card._ruleText(), before, `${label}: a refused edit leaves the text`);
        assert.match(card._applyError, /join into another hyphenated tag|contains a picture ID/, label);
        assert.match(card._applyError, /set_rule/, label);
        continue;
      }
      const text = card._draftText();
      assert.deepEqual(pidsOfText(card, text), pidsOfStructure(card, expected), label);
      const written = card._parseRule(text);
      assert.deepEqual(written.groups.map(groupKey), expected.groups.filter((g) => !isEmpty(g)).map(groupKey), label);
      assert.deepEqual([...written.include].sort(), [...expected.include].sort(), label);
      assert.deepEqual([...written.exclude].sort(), [...expected.exclude].sort(), label);
    }
  }
  console.log(`# edit round trip: ${edits} edits, ${refused} refused`);
  assert.ok(edits > 800, `${edits} edits`);
  // Only toggles of "tags" whose names hold a picture ID (#xxxxxxxx) are
  // refused: such a name cannot be written as one term.
  assert.equal(refused, 4, `${refused} of ${edits} edits refused`);
});

test("an untouched draft goes back byte-for-byte, odd spacing and case included", async () => {
  const rule = "  ART+#FFFFFFFF-deco , Faves  ";
  const card = vectorCard({ rule, known_tags: ["art", "deco", "art-deco"], rows: [] });
  card._ensureSelection();
  assert.equal(card._ruleText(), rule);
  const calls = [];
  card._frame = { entry_id: "entryA", media_player: "media_player.living_room_frame" };
  card._entities = {};
  card._load = async () => {};
  card._flasher = () => {};
  card._hass = { states: {}, entities: {}, callService: async (d, s, data) => { calls.push(data); return { response: { error: null, count: 1 } }; } };
  await card._applyBuilder();
  assert.deepEqual(calls, [{ rule, saved_link: "keep" }]);
});

test("an edit touches only its own term: the rest of the text stays as typed", () => {
  const card = vectorCard({ rule: "x", known_tags: ["art", "deco", "art-deco", "sea", "winter"], rows: [] });
  card._loadDraft("  ART+#FFFFFFFF-deco , Faves  ");
  card._group = 1;
  card._editTerm("tag", "sea", "inc");
  assert.equal(card._ruleText(), "  ART+#FFFFFFFF-deco , Faves+sea  ");
  card._editTerm("tag", "sea", "inc");
  assert.equal(card._ruleText(), "  ART+#FFFFFFFF-deco , Faves  ");
  card._group = 0;
  card._editTerm("tag", "art", "inc"); // remove ART (its spelling does not matter)
  assert.equal(card._ruleText(), "  +#FFFFFFFF-deco , Faves  ");
});

test("art+#ffffffff-deco: kept as is; removing the id moves -deco to the group's start, not art-deco", () => {
  const vector = VECTORS.find((v) => v.rule === "art+#ffffffff-deco");
  const card = vectorCard(vector);
  card._loadDraft(vector.rule);
  assert.equal(card._ruleText(), "art+#ffffffff-deco");
  assert.equal(card._editPid("ffffffff", "inc"), true);
  assert.equal(card._ruleText(), "-deco+art");
  assert.equal(card._applyError ?? "", "");
  assert.deepEqual(matchingPids(card, card._parseRule(card._ruleText())), ["aaaa1111"]);
  // Excluding it instead (round 3 ruling): the include stays, the exclusion
  // is appended and wins.
  card._loadDraft(vector.rule);
  assert.equal(card._editPid("ffffffff", "exc"), true);
  assert.equal(card._ruleText(), "art+#ffffffff-deco, -#ffffffff");
  assert.deepEqual(matchingPids(card, card._parseRule(card._ruleText())), ["aaaa1111"]);
  // The tag buttons still work there.
  card._loadDraft(vector.rule);
  assert.equal(card._editTerm("tag", "deco", "exc"), true); // remove -deco
  assert.equal(card._ruleText(), "art+#ffffffff");
});

// -- Astra round 3 ---------------------------------------------------------

const SEA = {
  rule: "x",
  known_tags: ["sea", "art", "winter"],
  rows: [{ pid: "ffffffff", tags: ["sea"], favorite: false }, { pid: "aaaaaaaa", tags: ["winter"], favorite: false }],
};

test("Include off removes only +#id: the exclusion stays and the count stays 0", () => {
  const card = vectorCard(SEA);
  card._loadDraft("sea, +#FFFFFFFF , -#ffffffff");
  assert.equal(card._previewCount(), 0);
  assert.equal(card._editPid("ffffffff", "inc"), true);
  assert.equal(card._ruleText(), "sea, -#ffffffff");
  assert.equal(card._previewCount(), 0);
  assert.deepEqual([...card._pidExc], ["ffffffff"]);
});

test("Exclude off removes only -#id: the include stays", () => {
  const card = vectorCard(SEA);
  card._loadDraft("winter, +#ffffffff, -#FFFFFFFF");
  assert.equal(card._editPid("ffffffff", "exc"), true);
  assert.equal(card._ruleText(), "winter, +#ffffffff");
  assert.deepEqual(matchingPids(card, card._parseRule(card._ruleText())), ["aaaaaaaa", "ffffffff"]);
});

test("Include on keeps an existing exclusion (it wins, with the warning); Exclude on keeps an include", () => {
  const card = vectorCard(SEA);
  card._loadDraft("winter, -#ffffffff");
  assert.equal(card._editPid("ffffffff", "inc"), true);
  assert.equal(card._ruleText(), "winter, -#ffffffff, +#ffffffff");
  assert.equal(card._previewCount(), 1, "the exclusion wins");
  assert.ok(card._pidInc.has("ffffffff") && card._pidExc.has("ffffffff"), "both: the section warns (single-photos.test.mjs)");
  card._loadDraft("winter, +#ffffffff");
  assert.equal(card._editPid("ffffffff", "exc"), true);
  assert.equal(card._ruleText(), "winter, +#ffffffff, -#ffffffff");
  assert.equal(card._previewCount(), 1);
});

test("removing +art from sea+art-art is not a join: it is applied", () => {
  const card = vectorCard({ rule: "x", known_tags: ["sea", "art", "winter"], rows: [
    { pid: "11111111", tags: ["sea"], favorite: false },
    { pid: "22222222", tags: ["sea", "art"], favorite: false },
    { pid: "33333333", tags: ["winter"], favorite: false },
  ] });
  card._loadDraft("sea+art-art, winter");
  assert.equal(card._editTerm("tag", "art", "inc"), true, card._applyError);
  assert.equal(card._applyError ?? "", "");
  // The tag is gone from the group, as the pre-3.4 builder did.
  assert.equal(card._ruleText(), "sea, winter");
  assert.deepEqual(matchingPids(card, card._parseRule(card._ruleText())), ["11111111", "22222222", "33333333"]);
});

test("a tag whose name holds a picture ID is refused before any edit, with the set_rule hint", () => {
  const card = vectorCard({ rule: "x", known_tags: ["art", "tag#deadbeef", "#12345678x"], rows: [] });
  for (const name of ["tag#deadbeef", "#12345678x"]) {
    for (const mode of ["inc", "exc"]) {
      card._loadDraft("art");
      card._applyError = "";
      assert.equal(card._editTerm("tag", name, mode), false, `${name} ${mode}`);
      assert.equal(card._ruleText(), "art");
      assert.match(card._applyError, /set_rule/);
    }
  }
});

test("an untouched draft keeps its blank comma items byte-for-byte (Astra round 4)", async () => {
  for (const rule of ["+#ffffffff,  , +#11111111", "winter, , sea", "  ", ",", "+#ffffffff,"]) {
    const card = vectorCard({ rule, known_tags: ["winter", "sea"], rows: [] });
    card._loadDraft(rule);
    assert.equal(card._draftText(), rule, JSON.stringify(rule));
    if (card._draftError()) continue;
    const calls = [];
    card._frame = { entry_id: "entryA", media_player: "media_player.living_room_frame" };
    card._load = async () => {};
    card._flasher = () => {};
    card._hass = { states: {}, entities: {}, callService: async (d, s, data) => { calls.push(data); return { response: { error: null, count: 1 } }; } };
    await card._applyBuilder();
    assert.deepEqual(calls, [{ rule, saved_link: "keep" }], JSON.stringify(rule));
  }
});

test("the first edit of an empty draft writes no leading comma", () => {
  const card = vectorCard({ rule: "x", known_tags: ["sea"], rows: [] });
  card._loadDraft("");
  card._editTerm("tag", "sea", "inc");
  assert.equal(card._ruleText(), "sea");
  card._loadDraft("");
  card._editPid("ffffffff", "inc");
  assert.equal(card._ruleText(), "+#ffffffff");
});

test("gallery Add reuses the first blank group and preserves its picture exceptions", () => {
  const card = vectorCard({ rule: "x", known_tags: ["winter", "sea", "black-and-white"], rows: [] });
  card._loadDraft("Winter, sea-#DEADBEEF");
  card._addGroup();
  card._group = 1;
  card._clearGroup();
  card._addGroup();
  assert.equal(card._addGalleryTag("black-and-white"), true);
  assert.equal(card._draftText(), "Winter, -#DEADBEEF+black-and-white");
  assert.equal(card._group, 1);
  assert.equal(card._groups.length, 3, "no new group, and the other blank stays");
});

test("gallery Add writes an independent tag group, including for future matches", () => {
  const card = vectorCard({ rule: "x", known_tags: ["winter", "black-and-white"], rows: [] });
  card._loadDraft("Winter+black-and-white, winter-black-and-white, Faves+black-and-white, winter-favorites, -#deadbeef");
  assert.equal(card._addGalleryTag("black-and-white"), true);
  assert.equal(card._draftText(),
    "Winter+black-and-white, winter-black-and-white, Faves+black-and-white, winter-favorites, -#deadbeef, black-and-white");
  assert.equal(card._group, 4);
  const future = { tags: ["black-and-white"], fav: false, pid: "eeeeeeee" };
  assert.equal(card._itemMatches(card._draft(), future), true);
  assert.equal(card._itemMatches(card._draft(), { ...future, pid: "deadbeef" }), false);
});

test("gallery Add refuses tags the parser cannot read back without partial edits", () => {
  const badTags = ["favorites", "favourites", "favorite", "favourite", "faves", "tag#deadbeef", "sea+winter", "sea,winter", "-sea"];
  for (const tag of badTags) {
    for (const blank of [false, true]) {
      const card = vectorCard({ rule: "x", known_tags: ["sea", "winter", tag], rows: [] });
      card._loadDraft("Sea, Winter-#DEADBEEF");
      if (blank) card._addGroup();
      card._group = 1;
      const before = card._draftText();
      assert.equal(card._addGalleryTag(tag), false, tag);
      assert.equal(card._draftText(), before, tag);
      assert.equal(card._group, 1, tag);
      assert.equal(card._groups.length, blank ? 3 : 2, tag);
      assert.match(card._applyError, /can't|cannot/i, tag);
    }
  }
});

test("an index refresh re-reads the draft text with the new known tags", () => {
  const rows = [
    { id: "1.jpg", pid: "11111111", tags: ["art"], fav: false },
    { id: "2.jpg", pid: "22222222", tags: ["art", "deco"], fav: false },
    { id: "3.jpg", pid: "33333333", tags: ["art-deco"], fav: false },
  ];
  const card = vectorCard({ rule: "x", known_tags: ["art", "deco"], rows: [] });
  card._writeCache = () => {};
  card._setIndex({ items: rows, tags: [{ tag: "art", count: 2 }, { tag: "deco", count: 1 }], frame: { rule: "art-deco", playlist: [], favorites: [] } });
  card._loadDraft("art-deco");
  assert.equal(card._previewCount(), 1, "art minus deco: 1.jpg");
  card._setIndex({ items: rows, tags: [{ tag: "art", count: 2 }, { tag: "deco", count: 1 }, { tag: "art-deco", count: 1 }], frame: { rule: "art-deco", playlist: [], favorites: [] } });
  // rules.py on "art-deco" with art-deco known: the tag art-deco, so 3.jpg only.
  assert.deepEqual(card._index.items.filter((i) => card._itemMatches(card._draft(), i)).map((i) => i.pid), ["33333333"]);
  assert.equal(card._previewCount(), 1);
  assert.equal(card._ruleText(), "art-deco", "the text is untouched");
});

test("removing a tag between art and -deco moves -deco to the group's start too", () => {
  const card = vectorCard({ rule: "x", known_tags: ["art", "deco", "art-deco", "sea"], rows: [] });
  card._loadDraft("art+sea-deco, winter");
  assert.equal(card._editTerm("tag", "sea", "inc"), true);
  assert.equal(card._ruleText(), "-deco+art, winter");
  const parsed = card._parseRule(card._ruleText());
  assert.deepEqual([...parsed.groups[0].inc], ["art"]);
  assert.deepEqual([...parsed.groups[0].exc], ["deco"]);
});

test("excluding a tag that would join the group's last term goes first instead", () => {
  const card = vectorCard({ rule: "x", known_tags: ["art", "deco", "art-deco"], rows: [] });
  card._loadDraft("art");
  assert.equal(card._editTerm("tag", "deco", "exc"), true);
  assert.equal(card._ruleText(), "-deco+art");
  const parsed = card._parseRule(card._ruleText());
  assert.deepEqual([...parsed.groups[0].inc], ["art"]);
  assert.deepEqual([...parsed.groups[0].exc], ["deco"]);
});

test("-x+t0+…+t7 validates at once and is applied exactly", async () => {
  const tags = ["x", ...Array.from({ length: 8 }, (_, i) => `t${i}`)];
  const known = [...tags, ...tags.flatMap((a) => tags.map((b) => `${a}-${b}`))];
  const rule = `-x+${tags.slice(1).join("+")}`;
  const card = vectorCard({ rule, known_tags: known, rows: [] });
  const started = performance.now();
  card._ensureSelection();
  assert.equal(card._draftError(), null);
  assert.equal(card._ruleText(), rule);
  assert.ok(performance.now() - started < 50, `${performance.now() - started} ms`);
});

test("a large rule validates, counts and edits in well under 50 ms", () => {
  const tags = Array.from({ length: 400 }, (_, i) => `tag-${i}`);
  const groups = Array.from({ length: 60 }, (_, g) =>
    Array.from({ length: 8 }, (_, t) => `${t ? (t % 3 ? "+" : "-") : ""}${tags[(g * 8 + t) % tags.length]}`).join(""));
  const pids = Array.from({ length: 40 }, (_, i) => `${i % 2 ? "-" : "+"}#${(0xa0000000 + i).toString(16)}`);
  const rule = [...groups, ...pids].join(", ");
  const rows = Array.from({ length: 2000 }, (_, i) => ({ pid: (0xb0000000 + i).toString(16), tags: [tags[i % 400], tags[(i * 7) % 400]], favorite: false }));
  const card = vectorCard({ rule, known_tags: tags, rows });
  let started = performance.now();
  card._ensureSelection();
  card._draftError();
  card._ruleText();
  card._previewCount();
  const load = performance.now() - started;
  started = performance.now();
  card._group = 30;
  card._editTerm("tag", "tag-399", "inc");
  card._editPid("a0000001", "inc");
  const edit = performance.now() - started;
  assert.ok(load < 50, `load, validate, count: ${load.toFixed(1)} ms`);
  assert.ok(edit < 50, `two edits: ${edit.toFixed(1)} ms`);
});

test("preview keeps favorite and picture matches beside groups that need more tags", () => {
  const rule = "  ART+#FFFFFFFF-deco , Faves , sea+winter, +#BBBBBBBB, -#BBBBBBBB, +#CCCCCCCC,  ";
  const card = vectorCard({
    rule,
    known_tags: ["art", "deco", "art-deco", "sea", "winter"],
    rows: [
      { pid: "ffffffff", tags: ["DECO"], favorite: false },
      { pid: "aaaaaaaa", tags: ["ART"], favorite: false },
      { pid: "bbbbbbbb", tags: ["ART"], favorite: true },
      { pid: "cccccccc", tags: [], favorite: false },
      { pid: "dddddddd", tags: [], favorite: true },
      { pid: "eeeeeeee", tags: ["SEA", "WINTER"], favorite: false },
      { pid: "11111111", tags: ["SEA", "SEA"], favorite: false },
      { pid: "22222222", tags: ["SEA"], favorite: false },
      { pid: "33333333", tags: ["ART", "DECO"], favorite: false },
      { pid: "44444444", tags: ["WINTER"], favorite: false },
    ],
  });
  card._ensureSelection();
  assert.equal(card._ruleText(), rule);
  assert.equal(card._draftError(), null);
  assert.equal(card._previewCount(), 5);

  assert.equal(card._editPid("ffffffff", "inc"), true);
  assert.equal(card._ruleText(), "  -deco+ART , Faves , sea+winter, +#BBBBBBBB, -#BBBBBBBB, +#CCCCCCCC,  ");
  assert.equal(card._previewCount(), 4);
  assert.equal(card._editPid("FFFFFFFF", "inc"), true);
  assert.equal(card._ruleText(), "  -deco+ART , Faves , sea+winter, +#BBBBBBBB, -#BBBBBBBB, +#CCCCCCCC,  , +#ffffffff");
  assert.equal(card._previewCount(), 5);

  card._addGroup();
  assert.equal(card._draftError(), "Group 4 needs at least one + tag or favorites.");
  assert.equal(card._previewCount(), 5);
  assert.equal(card._editTerm("tag", "winter", "inc"), true);
  assert.equal(card._ruleText(), "  -deco+ART , Faves , sea+winter, +#BBBBBBBB, -#BBBBBBBB, +#CCCCCCCC,  , +#ffffffff, winter");
  assert.equal(card._draftError(), null);
  assert.equal(card._previewCount(), 6);
});

test("removing the last group term keeps its picture and slot", () => {
  const rule = " , a+#AAAAAAAA , , -#bbbbbbbb";
  const card = vectorCard({
    rule,
    known_tags: ["a", "b"],
    rows: [
      { pid: "aaaaaaaa", tags: [], favorite: false },
      { pid: "bbbbbbbb", tags: ["a"], favorite: false },
    ],
  });
  card._ensureSelection();
  assert.equal(card._ruleText(), rule);
  assert.equal(card._previewCount(), 1);
  assert.equal(card._editTerm("tag", "a", "inc"), true);
  assert.equal(card._ruleText(), " , +#AAAAAAAA , , -#bbbbbbbb");
  assert.equal(card._draftError(), null);
  assert.equal(card._previewCount(), 1);
  assert.equal(card._editTerm("tag", "b", "inc"), true);
  assert.equal(card._ruleText(), " , +#AAAAAAAA+b , , -#bbbbbbbb");
  assert.equal(card._draftError(), null);
  assert.equal(card._previewCount(), 1);
});

test("preview checks picture exclusions first without normalizing tags for ineligible groups", () => {
  const rule = "sea+winter, +#aaaaaaaa, +#bbbbbbbb, -#BBBBBBBB, -#cccccccc";
  const card = vectorCard({
    rule,
    known_tags: ["sea", "winter"],
    rows: [
      { pid: "AAAAAAAA", tags: ["SEA"] },
      { pid: "BBBBBBBB", tags: [] },
      { pid: "CCCCCCCC", tags: [] },
      { pid: undefined, tags: ["WINTER"] },
      { pid: "dddddddd", tags: ["SEA", "WINTER"] },
      { pid: "eeeeeeee", tags: ["SEA", "SEA"] },
    ],
  });
  for (const item of card._index.items.filter((item) => item.tags.length < 2)) {
    item.tags.map = () => assert.fail("no group can use these tags");
  }
  card._ensureSelection();
  assert.equal(card._ruleText(), rule);
  // AAAAAAAA is explicitly included. dddddddd matches the only group.
  assert.equal(card._previewCount(), 2);
});

test("preview reuses all eligible groups at and above the largest tag requirement", () => {
  const rule = "sea+winter, faves";
  const card = vectorCard({
    rule,
    known_tags: ["sea", "winter"],
    rows: [
      { pid: "aaaaaaaa", tags: [], favorite: true },
      { pid: "bbbbbbbb", tags: ["SEA"], favorite: false },
      { pid: "cccccccc", tags: ["SEA", "WINTER"], favorite: false },
      { pid: "dddddddd", tags: ["SEA", "WINTER", "coast"], favorite: false },
      { pid: "eeeeeeee", tags: ["SEA", "SEA", "coast", "rain"], favorite: false },
    ],
  });
  const groups = new Map();
  const match = card._itemMatches.bind(card);
  card._itemMatches = (parsed, item) => {
    groups.set(item.tags.length, parsed.groups);
    return match(parsed, item);
  };
  card._ensureSelection();
  assert.equal(card._previewCount(), 3);
  assert.equal(groups.get(0).length, 1, "favorite-only group");
  assert.equal(groups.get(1).length, 1);
  assert.equal(groups.get(2).length, 2);
  assert.equal(groups.get(3), groups.get(2));
  assert.equal(groups.get(4), groups.get(2));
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
  card._applying = { frame: card._frame, rule: "b", echoed: false, ruleUpdates: 0 };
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

test("a full_rule that reads like a state sentinel is still the rule", () => {
  for (const full of ["none", "unknown", "unavailable", ""]) {
    const card = longCard({ attributes: { full_rule: full, full_length: full.length }, indexRule: "stale" });
    card._index.tags.push({ tag: "none", count: 1 }, { tag: "unknown", count: 1 }, { tag: "unavailable", count: 1 });
    card._hass.states[RULE_ID].state = full;
    card._ensureSelection();
    const expected = full ? [full] : [];
    assert.deepEqual(card._groups.flatMap((g) => [...g.inc]), expected, JSON.stringify(full));
  }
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
  card._applying = { frame: card._frame, rule: LONG_RULE, echoed: false, ruleUpdates: 0 };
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
