// Card header: one shared height, one row on wide cards, two
// rows on narrow cards (a container query on the card, not the viewport).
// Layout cannot be measured in node; these tests pin structure and CSS.

import assert from "node:assert/strict";
import test from "node:test";

import { FRAME_A, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

async function mounted(title = "Art") {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const { card } = await mountCard(hass, { title });
  return card;
}

function head(html) {
  const match = html.match(/<div class="head">([^]*?)<\/div>\s*<div class="lib">/);
  assert.ok(match, "the head is followed by the tag library");
  return match[1];
}

// The CSS rule body for an exact selector, outside or inside the container query.
function rule(css, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`(?:^|[}\\s])${escaped}\\s*\\{([^}]*)\\}`));
  return match ? match[1] : null;
}

// 2.1.0: the title is its own line above the header row, in the ha-card
// header style; the row holds views, search and settings.
test("the title sits on its own line above the header row; default 'Art Library'", async () => {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full, indexes: { entryA: makeIndex("entryA") } });
  const { card } = await mountCard(hass);
  const html = card.shadowRoot.innerHTML;
  assert.match(html, /<ha-card>\s*<h1 class="card-header">Art Library<\/h1>\s*<div class="head">/);
  assert.doesNotMatch(head(html), /card-header|class="title"/, "not in the header row");
  const css = rule(html, ".card-header");
  assert.ok(css, "card-header rule");
  assert.match(css, /font-size:\s*var\(--ha-card-header-font-size,\s*[^;]+\)/);
  assert.match(css, /color:\s*var\(--ha-card-header-color,\s*var\(--primary-text-color\)\)/);
  assert.match(css, /font-weight:\s*var\(--ha-font-weight-normal,\s*400\)/);
  assert.match(css, /padding:\s*0 4px 12px/);
  assert.match(css, /margin:\s*0/);
});

test("title: overrides the default; an empty or null title removes the line", async () => {
  assert.match((await mounted("Gallery")).shadowRoot.innerHTML, /<h1 class="card-header">Gallery<\/h1>/);
  for (const title of ["", null]) {
    const html = (await mounted(title)).shadowRoot.innerHTML;
    assert.doesNotMatch(html, /card-header">/, `title ${JSON.stringify(title)}`);
    assert.match(html, /<ha-card>\s*<div class="head">/, "no empty gap above the controls");
  }
});

const query = (css, condition) =>
  css.match(new RegExp(`@container fab-card \\(${condition}\\) \\{([^]*?)\\n\\s*\\}\\n`))?.[1] ?? null;

test("header items come in order: views, search, settings; there is no Refresh button", async () => {
  const card = await mounted();
  const html = card.shadowRoot.innerHTML;
  assert.match(
    head(html),
    /^\s*<div class="views" role="group" aria-label="View">\s*<button class="chip [^"]*" data-act="all"><span class="lbl">All<\/span><span class="c">\d+<\/span><\/button>\s*<button class="chip [^"]*" data-act="favs"><span class="lbl">Favorites<\/span><span class="c">\d+<\/span><\/button>\s*<button class="chip marker [^"]*" data-act="rotation"><span class="lbl">Current Rotation<\/span><span class="c">\d+<\/span><\/button>\s*<\/div>\s*<input class="search"[^>]*><button class="search-clear" data-act="clear-tag-filter"[^>]*>×<\/button>\s*<button class="hbtn" data-act="builder"[^>]*><svg[^]*?<\/svg><\/button>\s*$/,
  );
  assert.doesNotMatch(html, /data-act="refresh"|aria-label="Refresh"|grid-area:\s*ref\b/);
  const lib = html.slice(html.indexOf('<div class="lib">'));
  assert.doesNotMatch(lib.split('<div class="taglist')[0], /data-act="(all|favs|rotation|builder|refresh)"/);
});

test("the title is escaped and the header has one round button", async () => {
  const card = await mounted("A <b>&");
  const h = head(card.shadowRoot.innerHTML);
  assert.match(card.shadowRoot.innerHTML, /<h1 class="card-header">A &lt;b&gt;&amp;<\/h1>/);
  assert.equal([...h.matchAll(/<button class="hbtn"/g)].length, 1);
  assert.match(h, /data-act="builder" title="Settings" aria-label="Settings"/);
});

test("the three view buttons are one joined control", async () => {
  const css = (await mounted()).shadowRoot.innerHTML;
  const group = rule(css, ".head .views");
  for (const decl of [/display:\s*flex/, /border:\s*1px solid var\(--divider-color\)/, /border-radius:\s*999px/,
    /overflow:\s*hidden/, /background:\s*var\(--card-background-color\)/]) {
    assert.match(group, decl);
  }
  assert.doesNotMatch(group, /gap:/);
  const part = rule(css, ".views .chip");
  assert.match(part, /border:\s*0;/);
  assert.doesNotMatch(part, /border-left:/);
  assert.match(part, /border-radius:\s*0/);
  assert.match(rule(css, ".views .chip + .chip") || "", /box-shadow:\s*inset 1px 0 var\(--divider-color\)/);
  assert.match(rule(css, ".views .chip:focus-visible"), /outline:\s*2px solid currentColor;\s*outline-offset:\s*-3px/);
  assert.match(rule(css, ".chip.active"), /background:\s*var\(--primary-color\)/);
});

test("phone view buttons are taller than search and gear, which keep their height", async () => {
  const css = (await mounted()).shadowRoot.innerHTML;
  assert.match(rule(css, ":host"), /--fab-header-h:\s*40px/);
  assert.match(rule(css, ".head"), /--fab-header-h:\s*32px/);
  const phone = query(css, "max-width: 480px");
  assert.match(phone, /\.head \{ --fab-header-h: 30px; \}/);
  assert.match(rule(phone, ".head .views") || "", /height:\s*36px/);
  assert.equal(rule(phone, ".head .search"), null);
  assert.equal(rule(phone, ".head .hbtn"), null);
  for (const selector of [".head .views", ".head .search", ".head .hbtn"]) {
    assert.match(rule(css, selector), /height:\s*var\(--fab-header-h\)/, `${selector} uses the shared height`);
  }
  assert.match(rule(css, ".head .views"), /box-sizing:\s*border-box/);
  assert.match(rule(css, ".views .chip"), /height:\s*100%/);
  assert.match(rule(css, ".head .hbtn"), /width:\s*var\(--fab-header-h\)/);
  assert.match(rule(css, ".head .hbtn"), /border-radius:\s*50%/);
  assert.match(rule(css, ".head .hbtn svg"), /width:\s*18px;\s*height:\s*18px/);
  const read = (body, prop) => body.match(new RegExp(`(?:^|;)\\s*${prop}:\\s*([^;]+)`))?.[1];
  for (const prop of ["border-radius", "border"]) {
    assert.equal(read(rule(css, ".head .views"), prop), read(rule(css, ".head .search"), prop), prop);
  }
  assert.match(rule(css, ".head"), /align-items:\s*center/);
  assert.match(rule(css, ".head"), /gap:\s*var\(--fab-header-gap\)/);
});

test("the header fills the card: two rows when narrow, one with a capped view group when wide", async () => {
  const css = (await mounted()).shadowRoot.innerHTML;
  // The container is ha-card, not the host: the popup is outside ha-card.
  assert.match(rule(css, "ha-card"), /container-type:\s*inline-size/);
  assert.match(rule(css, "ha-card"), /container-name:\s*fab-card/);
  // A margin that a theme gives ha-card stays inside the host, as with a container there.
  assert.match(rule(css, ":host"), /display:\s*flow-root/);
  const narrow = rule(css, ".head");
  assert.match(narrow, /display:\s*grid/);
  assert.match(narrow, /grid-template-areas:\s*"views views"\s*"search cfg"/);
  assert.match(narrow, /grid-template-columns:\s*minmax\(0, 1fr\) auto/);
  assert.match(rule(css, ".views .chip"), /flex:\s*1 1 auto/);
  assert.doesNotMatch(rule(css, ".head .views"), /flex-wrap:\s*wrap/);
  const wide = query(css, "min-width: 672px");
  assert.ok(wide, "one row from 672px inside the card");
  assert.match(wide, /grid-template-areas:\s*"views search cfg"/);
  assert.match(wide, /grid-template-columns:\s*minmax\(0, 438px\) minmax\(140px, 1fr\) auto/);
  assert.match(wide, /\.head \.views \{ margin-right: 6px; \}/);
  assert.match(wide, /\.views \.chip \{ flex: 1 1 0; \}/);
  assert.match(rule(css, ":host"), /--fab-header-gap:\s*8px/);
  assert.doesNotMatch(css, /@container fab-card \(min-width: 694px\)|"search cfg ref"|"views search cfg ref"/);
  assert.equal(rule(css, '.head [data-act="refresh"]'), null);
  for (const [selector, area] of [[".head .views", "views"], [".head .search", "search"], ['.head [data-act="builder"]', "cfg"]]) {
    assert.match(rule(css, selector) || "", new RegExp(`grid-area:\\s*${area}`), selector);
  }
});

test("label and count stay inline with readable text and side padding on a phone", async () => {
  const css = (await mounted()).shadowRoot.innerHTML;
  const chip = rule(css, ".views .chip");
  assert.match(chip, /display:\s*inline-flex/);
  assert.match(chip, /white-space:\s*nowrap/);
  assert.match(chip, /justify-content:\s*center/);
  assert.doesNotMatch(css, /\.views \.chip[^{}]*\{[^}]*(flex-direction|flex-wrap|white-space:\s*normal)/);
  assert.doesNotMatch(css, /\.views \.chip \.(lbl|c)[^{}]*\{[^}]*display:\s*block/);
  assert.match(chip, /padding:\s*0 6px/);
  assert.match(chip, /font-family:\s*inherit/);
  assert.match(chip, /font-size:\s*\.78125rem/);
  assert.match(rule(css, ".views .chip .c"), /font-size:\s*1em/);
  assert.match(rule(css, ".views .chip .c"), /margin-left:\s*5px/);
  assert.match(rule(css, ".head .search"), /font-size:\s*1rem/);
  const phone = query(css, "max-width: 480px");
  assert.match(rule(phone, ".views .chip") || "", /font-size:\s*max\(12px, \.75rem\)/);
  assert.doesNotMatch(rule(phone, ".views .chip") || "", /padding:\s*0 2px|letter-spacing/);
  assert.match(phone, /\.views \.chip \.c \{ margin-left: 3px; \}/);
  const tight = query(css, "max-width: 300px");
  assert.match(rule(tight || "", ".views .chip") || "", /padding:\s*0 4px;\s*font-size:\s*max\(11px, \.6875rem\)/);
});

test("the phone tag controls preserve one-line labels and let the sort group share the scope row", async () => {
  const html = (await mounted()).shadowRoot.innerHTML;
  assert.match(html, /<div class="picker-bar lib-bar"><span class="picker-which"[^]*?<\/span><span class="picker-order"/);
  const phone = [...html.matchAll(/@container fab-card \(max-width: 480px\) \{([^]*?)\n\s*\}\n/g)]
    .map(([, css]) => css).join("\n");
  assert.match(rule(phone, ".lib .lib-bar") || "", /column-gap:\s*6px/);
  assert.match(rule(phone, ".lib .picker-order") || "", /margin-inline-start:\s*auto/);
  assert.match(rule(phone, ".lib .picker-bar :is(.picker-which, .picker-order)") || "", /flex:\s*none/);
  assert.match(rule(phone, ".lib .picker-bar :is(.picker-which, .picker-order) button") || "", /white-space:\s*nowrap/);
  assert.match(rule(html, ".picker-bar"), /flex-wrap:\s*wrap/);
});

test("header controls keep working; a 'refresh' action does nothing", async () => {
  const card = await mounted();
  const click = (act) => card._onClick({
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
  click("favs");
  assert.match(head(card.shadowRoot.innerHTML), /class="chip active" data-act="favs"/);
  click("builder");
  assert.equal(card._builder, true);
  let loads = 0;
  card._load = () => { loads += 1; };
  click("refresh");
  assert.equal(loads, 0);
  // The filter keeps its class, so the live tag filter still finds it
  // (2.1.3: an empty filter renders no value attribute).
  assert.match(head(card.shadowRoot.innerHTML), /<input class="search" type="search" placeholder="Search 4 tags…" aria-label="Search tags">/);
});

test("narrow pills: the label ellipsizes in its own span, the count stays", async () => {
  const card = await mounted();
  const h = head(card.shadowRoot.innerHTML);
  for (const label of ["All", "Favorites", "Current Rotation"]) {
    assert.match(h, new RegExp(`<span class="lbl">${label}</span><span class="c">\\d+</span></button>`));
  }
  const css = card.shadowRoot.innerHTML;
  const lbl = rule(css, ".views .chip .lbl");
  assert.ok(lbl, "label rule");
  for (const decl of [/overflow:\s*hidden/, /text-overflow:\s*ellipsis/, /white-space:\s*nowrap/, /min-width:\s*0/]) {
    assert.match(lbl, decl);
  }
  assert.match(rule(css, ".views .chip .c"), /flex:\s*0 0 auto/);
});
