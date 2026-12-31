// The section "Single photos": the photos that a rotation includes or excludes
// one by one, in Manage rotation, in a tag gallery and below an opened photo.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

// 40 photos p0.jpg to p39.jpg with the picture IDs a0000000 to a0000027. The first three have the tag snow.
const pid = (i) => (0xa0000000 + i).toString(16);
const ITEMS = Array.from({ length: 40 }, (_, i) => ({ id: `p${i}.jpg`, title: `p${i}`, pid: pid(i), tags: [i < 3 ? "snow" : "summer"] }));
const TAGS = [{ tag: "snow", count: 3 }, { tag: "summer", count: 37 }];
// "-#a0000005, -#a0000006, …": `count` terms, from photo `from` on.
const terms = (sign, from, count) => Array.from({ length: count }, (_, i) => `${sign}#${pid(from + i)}`).join(", ");

async function card(rule = "snow", items = ITEMS) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display, full: a.full,
    indexes: { entryA: () => makeIndex("entryA", { items, tags: TAGS, frame: { rule, favorites: [], playlist: ["p0.jpg"] } }) },
  });
  const { card: c } = await mountCard(hass);
  return { c, hass };
}

function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}

async function manager(rule, items) {
  const made = await card(rule, items);
  act(made.c, "builder");
  await flush();
  act(made.c, "manager-scope", { scope: "all" });
  return made;
}

async function gallery(rule, items) {
  const made = await card(rule, items);
  act(made.c, "tag", { tag: "snow" });
  await flush();
  act(made.c, "gallery-expand");
  return made;
}

// All three show the same section. The opened photo is in no row here.
const HOSTS = [["Manage rotation", manager], ["a tag gallery", gallery], ["an opened photo", (rule, items) => photo("p0.jpg", rule, "all", items)]];

const html = (c) => c.shadowRoot.innerHTML;
// The open window's markup, without the style block and the card behind it.
const win = (c) => html(c).slice(html(c).indexOf('data-panel="window"'));
// The section as the window shows it, one of its rows, and what a row holds.
const section = (c) => (win(c).match(/<section class="singles"[^>]*>[\s\S]*?<\/section>/) || [""])[0];
const row = (c, kind) => (section(c).split(`<div class="singles-row ${kind}">`)[1] || "").split(/<div class="singles-row|<div class="warn exboth"|<\/section>/)[0];
// Each photo of a row: its ID, its state classes and its note.
const photos = (c, kind) => [...row(c, kind).matchAll(/<div class="single((?: [a-z]+)*)">[\s\S]*?<code>#(\w+)<\/code>(?:<small>([^<]*)<\/small>)?/g)]
  .map(([, state, id, note = ""]) => [id, state.trim(), note]);
const ids = (c, kind) => photos(c, kind).map(([id]) => id);
const count = (c, kind) => Number(row(c, kind).match(/<span class="c">(\d+)<\/span>/)?.[1]);
const more = (c, kind) => (row(c, kind).match(/<button class="pill singles-more[^>]*>[^<]*<\/button>/) || [""])[0];
const warnings = (c) => win(c).split("is both included and excluded").length - 1;

for (const [where, open] of HOSTS) {
  test(`${where}: without a single photo the section is in the markup, hidden and empty`, async () => {
    const { c } = await open("snow");
    assert.equal(section(c), '<section class="singles" aria-label="Single photos" hidden></section>');
    assert.doesNotMatch(win(c), /class="singles-head"|class="singles-row/);
  });

  test(`${where}: one excluded photo shows below the group box, with its count, picture, ID and x, and the rule line stays closed`, async () => {
    const { c, hass } = await open(`snow, -#${pid(5)}`);
    const page = win(c);
    assert.match(section(c), /^<section class="singles" aria-label="Single photos"><div class="singles-head"><h2>Single photos<\/h2><small class="manager-hint">For the whole rotation<\/small><\/div><div class="singles-row exc">/);
    assert.equal(row(c, "inc"), "", "no Included row without an included photo");
    assert.match(row(c, "exc"), /^<h3>Excluded <span class="c">1<\/span><small>never play<\/small><\/h3>\s*<div class="singles-list" role="group" aria-label="Excluded photos">/);
    assert.match(row(c, "exc"), new RegExp(`<div class="single"><button class="single-open" data-act="open-pid" data-pid="${pid(5)}" title="p5" aria-label="Open photo ${pid(5)}">`
      + `<img src="/thumb/p5\\.jpg" alt=""><span class="single-id"><code>#${pid(5)}</code></span></button>`
      + `<button class="single-x" data-act="pid-exc" data-pid="${pid(5)}" title="Remove" aria-label="Remove photo ${pid(5)} from Excluded"><span aria-hidden="true">×</span></button></div>`));
    assert.deepEqual(photos(c, "exc"), [[pid(5), "", ""]]);
    // Outside the group box: after it and before the tags. The manager has no tags
    // there any more (they open from "+ Add"): its photos follow the section.
    const next = where === "Manage rotation" ? 'class="grid manager-grid"' : 'class="manager-find"';
    const at = ['<div class="manager-group">', '<section class="singles"', next].map((part) => page.indexOf(part));
    assert.ok(at.every((place) => place >= 0), JSON.stringify(at));
    assert.deepEqual(at, [...at].sort((x, y) => x - y));
    assert.doesNotMatch(c._managerGroupHtml(c._cur()), /class="singles"/, "the group box does not hold it");
    assert.match(page, /aria-controls="manager-rule" aria-expanded="false"/, "the rule line is closed");
    assert.deepEqual(hass.calls.services, []);
  });

  test(`${where}: x keeps an applied photo as removed, with Undo; Undo brings back the state without an edit`, async () => {
    const { c, hass } = await open(`snow, -#${pid(5)}, -#${pid(6)}`);
    const before = section(c);
    assert.match(win(c), /data-act="apply" disabled/);
    act(c, "pid-exc", { pid: pid(5) });
    assert.deepEqual(photos(c, "exc"), [[pid(6), "", ""], [pid(5), "removed pending", "removed"]], "it stays at its place");
    assert.equal(count(c, "exc"), 1, "the count is the draft's");
    assert.match(row(c, "exc"), new RegExp(`<button class="single-x" data-act="pid-exc" data-pid="${pid(5)}" title="Undo" aria-label="Undo: keep photo ${pid(5)} in Excluded"><svg`));
    assert.match(row(c, "exc"), new RegExp(`aria-label="Open photo ${pid(5)}, removed"`));
    assert.equal(c._pidExc.has(pid(5)), false);
    assert.doesNotMatch(win(c), /data-act="apply" disabled/, "Apply is on");
    assert.match(win(c), /Edited — not applied/);
    act(c, "pid-exc", { pid: pid(5) });
    assert.equal(section(c), before, "Undo: the section is as it was");
    assert.match(win(c), /data-act="apply" disabled/, "and no edit is left");
    assert.doesNotMatch(win(c), /Edited — not applied/);
    assert.deepEqual(hass.calls.services, []);
  });

  test(`${where}: a photo that is not applied yet says so, and its x takes it away`, async () => {
    const { c, hass } = await open(`snow, -#${pid(5)}`);
    c._editPid(pid(7), "exc");
    c._editPid(pid(8), "inc");
    c._renderDraftControls();
    assert.deepEqual(photos(c, "exc"), [[pid(7), "pending", "not applied"], [pid(5), "", ""]]);
    assert.deepEqual(photos(c, "inc"), [[pid(8), "pending", "not applied"]]);
    assert.match(row(c, "inc"), /^<h3>Included <span class="c">1<\/span><small>always play<\/small><\/h3>/);
    assert.ok(section(c).indexOf('class="singles-row inc"') < section(c).indexOf('class="singles-row exc"'), "Included comes first");
    act(c, "pid-exc", { pid: pid(7) });
    assert.deepEqual(photos(c, "exc"), [[pid(5), "", ""]]);
    act(c, "pid-inc", { pid: pid(8) });
    assert.equal(row(c, "inc"), "", "the Included row goes with its last photo");
    assert.match(win(c), /data-act="apply" disabled/, "no edit is left");
    assert.deepEqual(hass.calls.services, []);
  });

  test(`${where}: the newest photo comes first, and x and Undo move nothing`, async () => {
    const { c } = await open(`snow, ${terms("-", 5, 3)}`);        // applied: 5, 6, 7
    for (const i of [9, 8]) c._editPid(pid(i), "exc");            // added: 9, then 8
    c._renderDraftControls();
    const order = [8, 9, 7, 6, 5].map(pid);
    assert.deepEqual(ids(c, "exc"), order);
    for (const i of [6, 6, 7, 5, 7, 5]) {                         // x and Undo
      act(c, "pid-exc", { pid: pid(i) });
      assert.deepEqual(ids(c, "exc"), order);
    }
    act(c, "pid-exc", { pid: pid(9) });
    assert.deepEqual(ids(c, "exc"), [8, 7, 6, 5].map(pid), "only a photo that was never applied leaves");
  });

  test(`${where}: 4, 5, 6, 7 and 30 photos: what shows, Show all and Show fewer`, async () => {
    for (const [n, shown, button] of [[4, 4, ""], [5, 5, " phone-only"], [6, 6, " phone-only"], [7, 5, ""], [30, 5, ""]]) {
      const { c } = await open(`snow, ${terms("-", 5, n)}`);
      assert.equal(count(c, "exc"), n);
      assert.equal(ids(c, "exc").length, shown, `${n} photos: ${shown} in the markup`);
      assert.equal(/<div class="singles-list cut"/.test(row(c, "exc")), n > 4, `${n} photos: a phone shows three of them`);
      if (n < 5) {
        assert.equal(more(c, "exc"), "", "4 photos: no button");
        continue;
      }
      const start = `<button class="pill singles-more${button}" data-act="singles-more" data-kind="exc"`;
      assert.equal(more(c, "exc"), `${start} aria-expanded="false">Show all ${n}</button>`);
      act(c, "singles-more", { kind: "exc" });
      assert.equal(ids(c, "exc").length, n, "open: all of them");
      assert.doesNotMatch(row(c, "exc"), /singles-list cut/);
      assert.equal(more(c, "exc"), `${start} aria-expanded="true">Show fewer</button>`);
      act(c, "singles-more", { kind: "exc" });
      assert.equal(ids(c, "exc").length, shown, "closed again");
    }
  });

  test(`${where}: each row opens by itself, the window entry remembers it, and a closed row leaves no key`, async () => {
    const { c } = await open(`snow, ${terms("+", 0, 7)}, ${terms("-", 10, 7)}`);
    assert.equal("singles" in c._nav.cur, false);
    act(c, "singles-more", { kind: "exc" });
    assert.deepEqual([ids(c, "inc").length, ids(c, "exc").length], [5, 7]);
    assert.deepEqual(c._nav.cur.singles, { exc: true });
    c._render();
    assert.equal(ids(c, "exc").length, 7, "another repaint keeps it open");
    act(c, "singles-more", { kind: "inc" });
    assert.deepEqual([ids(c, "inc").length, ids(c, "exc").length], [7, 7]);
    act(c, "singles-more", { kind: "exc" });
    assert.deepEqual(c._nav.cur.singles, { inc: true });
    act(c, "singles-more", { kind: "inc" });
    assert.equal("singles" in c._nav.cur, false, "the entry keeps no leftover key");
  });

  test(`${where}: a photo that is not in the library says so and has no link; its x works`, async () => {
    const { c } = await open(`snow, -#${pid(5)}, -#deadbeef`);
    assert.deepEqual(photos(c, "exc"), [["deadbeef", "", "not in library"], [pid(5), "", ""]]);
    assert.match(row(c, "exc"), /<div class="single"><span class="single-open"><span class="noimg" aria-hidden="true">\?<\/span><span class="single-id"><code>#deadbeef<\/code><small>not in library<\/small><\/span><\/span><button class="single-x" data-act="pid-exc" data-pid="deadbeef" title="Remove" aria-label="Remove photo deadbeef from Excluded">/);
    assert.doesNotMatch(row(c, "exc"), /data-act="open-pid" data-pid="deadbeef"/);
    act(c, "pid-exc", { pid: "deadbeef" });
    assert.deepEqual(photos(c, "exc"), [["deadbeef", "removed pending", "not in library · removed"], [pid(5), "", ""]]);
  });

  test(`${where}: a photo in both rows shows in both, with one warning in the section and none in the bar`, async () => {
    const { c } = await open(`snow, +#${pid(5)}, -#${pid(5)}, -#${pid(6)}`);
    assert.deepEqual(ids(c, "inc"), [pid(5)]);
    assert.deepEqual(ids(c, "exc"), [pid(6), pid(5)]);
    assert.ok(section(c).endsWith(`<div class="warn exboth">#${pid(5)} is both included and excluded; the exclusion wins.</div></section>`), "below the rows, without a style attribute");
    assert.equal(warnings(c), 1, "once in the window");
    act(c, "manager-summary");
    assert.equal(warnings(c), 1, "also with the rule line open");
    act(c, "pid-inc", { pid: pid(5) });
    assert.equal(warnings(c), 0, "x on one side ends it");
  });

  test(`${where}: the opened rule line holds only the text of the rule`, async () => {
    const { c } = await open(`snow, +#${pid(8)}, -#${pid(5)}`);
    act(c, "manager-summary");
    const raw = `snow, +#${pid(8)}, -#${pid(5)}`;
    const opened = win(c).match(/<b class="rule-text" id="manager-rule">([\s\S]*?)<\/b><span class="summary-count">/)[1];
    assert.equal(opened.replace(/<[^>]+>/g, ""), `snow, + #${pid(8)}, - #${pid(5)}`);
    assert.match(opened, /<b class="ro x">-<\/b> <span class="rt x">#[\da-f]{8}<\/span>/);
    assert.equal(c._ruleText(), raw, "Apply and Save still get the raw text");
    assert.equal(win(c).split('id="manager-rule"').length - 1, 1, "the rule text is in the window once");
    assert.doesNotMatch(win(c), /class="exrow|class="pidchip/);
  });

  test(`${where}: a click on the picture opens the photo, and Back returns to the section`, async () => {
    const { c, hass } = await open(`snow, -#${pid(5)}`);
    const { kind } = c._nav.cur;
    const before = c._lightbox?.id;
    assert.match(section(c), new RegExp(`<button class="single-open" data-act="open-pid" data-pid="${pid(5)}"`));
    act(c, "open-pid", { pid: pid(5) });
    assert.equal(c._lightbox.id, "p5.jpg");
    act(c, "nav-back");
    assert.equal(c._nav.cur.kind, kind);
    assert.equal(c._lightbox?.id, before);
    assert.deepEqual(ids(c, "exc"), [pid(5)]);
    assert.deepEqual(hass.calls.services, []);
  });
}

test("without a loaded index a single photo is an empty box: no picture, no link and no words", async () => {
  const { c } = await manager(`snow, -#${pid(5)}`);
  c._index = null;             // as when the index could not be read
  const out = c._singlePhotosHtml();
  assert.match(out, new RegExp(`<div class="single[^"]*"><span class="single-open"><span class="noimg" aria-hidden="true"></span><span class="single-id"><code>#${pid(5)}</code>`));
  assert.match(out, new RegExp(`data-act="pid-exc" data-pid="${pid(5)}"`), "the x is there");
  assert.doesNotMatch(out, /not in library|open-pid|<img/);
});

test("a name and a file name with special characters is escaped in the section", async () => {
  const { c } = await manager("snow, -#b0000000", [...ITEMS, { id: 'a&<b>".jpg', title: 'c&<b>"', pid: "b0000000", tags: [] }]);
  assert.match(row(c, "exc"), /title="c&amp;&lt;b&gt;&quot;" aria-label="Open photo b0000000"><img src="\/thumb\/a&amp;&lt;b&gt;&quot;\.jpg" alt="">/);
  assert.doesNotMatch(section(c), /<b>/);
});

// A guard: it passes before this task too. It fails if this task changes what the photo shows.
const css = (c) => html(c).match(/<style>([\s\S]*?)<\/style>/)[1];

test("the section's styles: a gap between its rows, one column on a phone, and buttons of 44 px", async () => {
  const { c } = await card();
  const style = css(c);
  for (const rule of [".singles { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; margin-bottom: 18px; }", ".singles[hidden] { display: none; }",
    ".singles-row { display: grid; grid-template-columns: 116px minmax(0, 1fr); gap: 8px 12px; }", ".singles-list { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }",
    ".singles .singles-more.phone-only { display: none; }", ".singles .exboth { text-align: start; }"]) assert.ok(style.includes(rule), rule);
  assert.match(style, /\.single-open \{[^}]*min-height: 44px;/);
  assert.match(style, /\.single-x \{[^}]*width: 44px; min-height: 44px;/);
  assert.match(style, /\.single :is\(img, \.noimg\) \{[^}]*height: 44px;/, "with its frame a photo is 46 px high, as a tag row");
  // On a phone: the rules of the block that puts the tag list into one column, up to the end of that block.
  const phone = style.match(/\.taglist, \.sgrid \{ grid-template-columns: minmax\(0, 1fr\); \}((?:\s*[^{}]+\{[^{}]*\})*?)\s*\}/)[1];
  for (const rule of [".singles-row { grid-template-columns: minmax(0, 1fr); gap: 4px; }", ".singles-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; }",
    ".singles-list.cut .single:nth-child(n+4) { display: none; }", ".singles .singles-more.phone-only { display: block; }"]) assert.ok(phone.includes(rule), rule);
  assert.match(style, /\.builder \.manager-pane \{ margin: 0; padding: 0; border: 0; \}(?:(?!@media)[\s\S])*?\.singles \{ margin-bottom: 12px; \}\s*\.singles-head h2 \{ font-size: 19px; \}/);
  // Every rule of the section: nothing forced, no sibling combinator, and none in the part that R2-C1 reads.
  const mine = style.match(/[^{}]*\.single[^{}]*\{[^{}]*\}/g).join("\n");
  assert.doesNotMatch(mine, /!important/);
  assert.doesNotMatch(mine.replace(/\{[^{}]*\}/g, "").replace(/:nth-child\([^)]*\)/g, ""), /[+~]/, "no sibling combinator");
  const coarse = style.split("@media (pointer: coarse)")[1].split(".missing {")[0];
  assert.doesNotMatch(coarse, /\.single/);
});

async function photo(id, rule, from = "all", items = ITEMS) {
  const made = await card(rule, items);
  act(made.c, from, from === "tag" ? { tag: "snow" } : {});
  await flush();
  made.c._openTile(id);
  await flush();
  return made;
}

const HIDDEN = '<section class="singles" aria-label="Single photos" hidden></section>';

test("below a photo, the section stands between the group box and the photo's tags, and the opened photo comes first, as this photo and without a link", async () => {
  const { c } = await photo("p6.jpg", `snow, ${terms("-", 5, 3)}`);          // excluded: 5, 6, 7; the photo is 6
  const page = win(c);
  const at = ['<div class="manager-group">', '<section class="singles"', "<h2>Tags of this photo</h2>"].map((part) => page.indexOf(part));
  assert.ok(at.every((place) => place >= 0), JSON.stringify(at));
  assert.deepEqual(at, [...at].sort((x, y) => x - y));
  assert.deepEqual(photos(c, "exc"), [[pid(6), "own", "this photo"], [pid(7), "", ""], [pid(5), "", ""]]);
  assert.match(row(c, "exc"), new RegExp(`<div class="single own"><span class="single-open" title="p6"><img src="/thumb/p6\\.jpg" alt=""><span class="single-id"><code>#${pid(6)}</code><small>this photo</small></span></span>`
    + `<button class="single-x" data-act="pid-exc" data-pid="${pid(6)}" title="Remove"`));
  assert.doesNotMatch(row(c, "exc"), new RegExp(`data-act="open-pid" data-pid="${pid(6)}"`));
  assert.match(row(c, "exc"), new RegExp(`data-act="open-pid" data-pid="${pid(7)}"`), "the other photos keep their link");
  const { c: other } = await photo("p0.jpg", `snow, ${terms("-", 5, 3)}`);   // a photo that is in no row
  assert.deepEqual(photos(other, "exc"), [[pid(7), "", ""], [pid(6), "", ""], [pid(5), "", ""]]);
  assert.doesNotMatch(section(other), /this photo|class="single[^"]* own"/);
});

test("below a photo, Exclude and the x of the photo's own chip are one switch", async () => {
  const on = (c) => /<button class="pill on" data-act="pic-exclude"[^>]*>✓ Excluded/.test(win(c));
  const { c, hass } = await photo("p6.jpg", "snow");                          // not excluded
  assert.equal(section(c), HIDDEN);
  act(c, "pic-exclude");
  assert.deepEqual(photos(c, "exc"), [[pid(6), "pending own", "this photo · not applied"]]);
  assert.equal(on(c), true);
  act(c, "pid-exc", { pid: pid(6) });                                         // the x of the chip
  assert.equal(section(c), HIDDEN, "the x takes the photo out again");
  assert.equal(on(c), false, "and Exclude is off");
  const { c: was } = await photo("p6.jpg", `snow, -#${pid(6)}`);              // excluded and applied
  const state = () => [photos(was, "exc"), on(was), was._pidExc.has(pid(6))];
  const start = state();
  assert.deepEqual(start, [[[pid(6), "own", "this photo"]], true, true]);
  act(was, "pic-exclude");                                                    // a second click on Excluded
  const off = state();
  assert.deepEqual(off, [[[pid(6), "removed pending own", "this photo · removed"]], false, false]);
  act(was, "pic-exclude");
  assert.deepEqual(state(), start, "Exclude again");
  act(was, "pid-exc", { pid: pid(6) });                                       // the same with the x of the chip
  assert.deepEqual(state(), off, "the x does what the second click on Excluded does");
  act(was, "pid-exc", { pid: pid(6) });                                       // Undo
  assert.deepEqual(state(), start, "and Undo does what Exclude does");
  assert.deepEqual(hass.calls.services, []);
});

test("below a photo, Include and the x of the photo's own chip are one switch", async () => {
  const on = (c) => /<button class="pill on" data-act="pic-include"[^>]*>/.test(win(c));
  const { c } = await photo("p6.jpg", "snow");
  act(c, "pic-include");
  assert.deepEqual(photos(c, "inc"), [[pid(6), "pending own", "this photo · not applied"]]);
  assert.equal(on(c), true);
  act(c, "pid-inc", { pid: pid(6) });
  assert.equal(section(c), HIDDEN);
  assert.equal(on(c), false);
});

test("below a photo, stepping to the next photo moves the mark", async () => {
  // The three photos with the tag snow are excluded; the photo opens from that tag's gallery.
  const { c } = await photo("p1.jpg", `summer, ${terms("-", 0, 3)}`, "tag");
  assert.deepEqual(photos(c, "exc")[0], [pid(1), "own", "this photo"]);
  assert.ok(c._stepLightbox(1) || c._stepLightbox(-1));
  c._render();
  const now = String(c._lightbox.pid);
  assert.notEqual(now, pid(1));
  assert.deepEqual(photos(c, "exc").filter(([, state]) => state === "own").map(([id]) => id), [now], "only the photo that is open now has the mark");
  assert.equal(ids(c, "exc")[0], now, "and it comes first");
  assert.match(row(c, "exc"), new RegExp(`data-act="open-pid" data-pid="${pid(1)}"`), "the photo before has its link again");
  assert.equal(ids(c, "exc").length, 3);
});

test("the chip rows of the old rule line are gone from the code and from the styles", async () => {
  const { c } = await card();
  assert.equal(c._exceptionRowsHtml, undefined);
  const style = css(c);
  assert.doesNotMatch(style, /\.exrow|\.pidchip/);
  assert.ok(style.includes(".single.own { outline: 2px solid var(--secondary-text-color); outline-offset: -1px; }"));
  assert.ok(style.includes(".exboth { color: var(--error-color); font-size: 12px; text-align: center; }"), "the warning of the section still uses the base's rule");
});
