// 3.4.0 picture exceptions in the card: the picture view's #id with Include
// and Exclude, the Single photos section, the chip rows under a picture's rule, and Apply.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard, serviceCalls } from "./helpers.mjs";

const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["sea"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["sea", "winter"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["winter"] },
  { id: "d.jpg", title: "d", pid: "dddddddd", tags: ["summer"] },
];
const TAGS = [
  { tag: "sea", count: 2 },
  { tag: "summer", count: 1 },
  { tag: "winter", count: 2 },
];

async function card(rule = "winter", { service } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    service,
    indexes: { entryA: makeIndex("entryA", { items: ITEMS, tags: TAGS, frame: { rule, playlist: ["b.jpg", "c.jpg"], favorites: [] } }) },
  });
  const mounted = await mountCard(hass);
  return { ...mounted, hass };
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

function tileClick(c, id) {
  c._onClick({
    target: {
      closest: (s) => (s === ".tile" ? { dataset: { id } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

const button = (html, name) => (html.match(new RegExp(`<button[^>]*data-act="${name}"[^>]*>[^<]*</button>`)) || [""])[0];
const windowHtml = (c) => c.shadowRoot.innerHTML;

test("the picture view shows the picture's #id", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "d.jpg");
  assert.match(windowHtml(c), /class="pid"[^>]*>#dddddddd</);
});

test("Include toggles the picture's pid in the draft; it reads Included while on", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "d.jpg");
  let html = windowHtml(c);
  assert.doesNotMatch(button(html, "pic-include"), /Included/);
  assert.match(button(html, "pic-include"), /Include/);

  act(c, "pic-include");
  assert.deepEqual([...c._pidInc], ["dddddddd"]);
  html = windowHtml(c);
  assert.match(button(html, "pic-include"), /class="pill on"[^>]*>[^<]*Included/);
  assert.match(c._ruleText(), /^winter, \+#dddddddd$/);

  act(c, "pic-include"); // again: removed
  assert.deepEqual([...c._pidInc], []);
  assert.doesNotMatch(button(windowHtml(c), "pic-include"), /Included/);
  assert.equal(c._ruleText(), "winter");
});

test("Exclude toggles only the pid's -#id; an include stays, and the exclusion wins", async () => {
  const { card: c } = await card();
  act(c, "all");
  tileClick(c, "b.jpg");
  act(c, "pic-include");
  act(c, "pic-exclude");
  assert.deepEqual([...c._pidInc], ["bbbbbbbb"]);
  assert.deepEqual([...c._pidExc], ["bbbbbbbb"]);
  assert.match(button(windowHtml(c), "pic-exclude"), /class="pill on"[^>]*>[^<]*Excluded/);
  assert.equal(c._ruleText(), "winter, +#bbbbbbbb, -#bbbbbbbb");
  assert.match(windowHtml(c), /#bbbbbbbb is both included and excluded; the exclusion wins/);
  act(c, "pic-exclude");
  assert.deepEqual([...c._pidExc], []);
  assert.deepEqual([...c._pidInc], ["bbbbbbbb"]);
  assert.equal(c._ruleText(), "winter, +#bbbbbbbb");
});

test("the buttons start from the frame's rule: an excluded picture reads Excluded", async () => {
  const { card: c } = await card("winter, -#cccccccc");
  act(c, "all");
  tileClick(c, "c.jpg");
  assert.match(button(windowHtml(c), "pic-exclude"), /Excluded/);
});

test("a picture opened from a chip (not a tile) also starts from the frame's rule", async () => {
  const { card: c } = await card("winter, +#aaaaaaaa, -#cccccccc");
  c._builderLoaded = false;
  c._go({ kind: "picture", id: "c.jpg", list: ["c.jpg"] });
  assert.match(button(windowHtml(c), "pic-exclude"), /Excluded/);
});

test("single photos show in their section in the builder, and as chip rows under the rule in the picture view; a stale pid is missing", async () => {
  const { card: c } = await card("winter, +#aaaaaaaa, +#eeeeeeee, -#cccccccc");
  act(c, "builder");
  const section = (windowHtml(c).match(/<section class="singles"[^>]*>[\s\S]*?<\/section>/) || [""])[0];
  const [, inc = "", exc = ""] = section.split(/<div class="singles-row (?:inc|exc)">/);
  assert.match(inc, /^<h3>Included <span class="c">2<\/span>/);
  assert.match(inc, /<button class="single-open" data-act="open-pid" data-pid="aaaaaaaa"[^>]*>[\s\S]*?#aaaaaaaa/);
  // Not in the index: shown as missing, not a link.
  assert.match(inc, /<span class="single-open"><span class="noimg" aria-hidden="true">\?<\/span><span class="single-id"><code>#eeeeeeee<\/code><small>not in library<\/small>/);
  assert.doesNotMatch(inc, /data-act="open-pid" data-pid="eeeeeeee"/);
  assert.match(exc, /^<h3>Excluded <span class="c">1<\/span>/);
  assert.match(exc, /data-act="open-pid" data-pid="cccccccc"/);
  assert.doesNotMatch(windowHtml(c), /class="exrow/, "the builder has no chip rows any more");
  // Part 1: the picture view keeps its chip rows below the rule.
  tileClick(c, "b.jpg");
  const html = c._lightboxHtml();
  const included = (html.match(/<div class="exrow inc">[\s\S]*?<\/div>/) || [""])[0];
  const excluded = (html.match(/<div class="exrow exc">[\s\S]*?<\/div>/) || [""])[0];
  assert.match(included, /Included/);
  assert.match(included, /<button class="pidchip"[^>]*data-act="open-pid" data-pid="aaaaaaaa"[^>]*>[\s\S]*?#aaaaaaaa/);
  assert.match(included, /<span class="pidchip missing"[^>]*>#eeeeeeee/);
  assert.doesNotMatch(included, /data-pid="eeeeeeee"/);
  assert.match(excluded, /Excluded/);
  assert.match(excluded, /data-act="open-pid" data-pid="cccccccc"/);
});

test("without a single photo the section is hidden", async () => {
  const { card: c } = await card("winter");
  act(c, "builder");
  assert.match(windowHtml(c), /<section class="singles" aria-label="Single photos" hidden><\/section>/);
  assert.doesNotMatch(windowHtml(c), /class="exrow|class="singles-row/);
});

test("a chip opens its picture as the next view; a missing one does nothing", async () => {
  const { card: c } = await card("winter, +#aaaaaaaa, -#eeeeeeee");
  act(c, "builder");
  act(c, "open-pid", { pid: "aaaaaaaa" });
  assert.deepEqual(c._nav.cur, { kind: "picture", id: "a.jpg", list: ["a.jpg"] });
  assert.deepEqual(c._nav.back, [{ kind: "builder", scrollTop: 0 }]);
  assert.equal(c._lightbox.id, "a.jpg");
  act(c, "open-pid", { pid: "eeeeeeee" });
  assert.equal(c._nav.cur.id, "a.jpg");
  assert.equal(c._nav.back.length, 1);
});

test("a pid both included and excluded shows a warning (the exclusion wins)", async () => {
  const { card: c } = await card("winter, +#bbbbbbbb, -#bbbbbbbb");
  act(c, "builder");
  assert.match(windowHtml(c), /class="warn exboth"[^>]*>[^<]*#bbbbbbbb is both included and excluded/);
  assert.equal(c._previewCount(), 1, "only c.jpg: the exclusion wins");
});

test("Apply sends the rule as written, with a new exception appended as its own item", async () => {
  const responses = [];
  const service = ({ service: name, data }) => {
    responses.push(data);
    return { response: { error: null, count: 3 } };
  };
  // Written inside a group and out of order: kept exactly as typed (3.4.0).
  const { card: c, hass } = await card("-#cccccccc, winter+#dddddddd", { service });
  act(c, "all");
  tileClick(c, "a.jpg");
  act(c, "pic-include");
  act(c, "apply");
  await new Promise((resolve) => setTimeout(resolve, 0));
  const calls = serviceCalls(hass, "frame_curator", "set_rule");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].data.rule, "-#cccccccc, winter+#dddddddd, +#aaaaaaaa");
  assert.equal(c._applyError, "");
});

test("Apply: only included pictures is valid; only excluded ones gives rules.py's error", async () => {
  const service = () => ({ response: { error: null, count: 1 } });
  const { card: c, hass } = await card("winter", { service });
  act(c, "builder");
  act(c, "clear");
  c._editPid("aaaaaaaa", "inc");
  assert.equal(c._draftError(), null);
  c._editPid("bbbbbbbb", "exc");
  c._editPid("aaaaaaaa", "inc");
  assert.equal(c._ruleText().trim(), "-#bbbbbbbb");
  await c._applyBuilder();
  assert.equal(
    c._applyError,
    "The rotation rule only excludes pictures; add a + tag, favorites or an included picture.",
  );
  assert.equal(serviceCalls(hass, "frame_curator", "set_rule").length, 0);
  c._editPid("bbbbbbbb", "exc");
  assert.equal(c._draftError(), "The rotation rule is empty.");
});
