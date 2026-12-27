// Card header (2.0.3): one shared height, one row on wide cards, two neat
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
  const match = html.match(/<div class="head">([^]*?)<\/div>\s*<div class="chips">/);
  assert.ok(match, "the head is followed by the tag chip row");
  return match[1];
}

// The CSS rule body for an exact selector, outside or inside the container query.
function rule(css, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = css.match(new RegExp(`(?:^|[}\\s])${escaped}\\s*\\{([^}]*)\\}`));
  return match ? match[1] : null;
}

// 2.1.0: the title is its own line above the header row, in the ha-card
// header style; the row holds pills, filter, settings, refresh.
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

test("header items come in order: pills, filter, settings, refresh", async () => {
  const card = await mounted();
  const h = head(card.shadowRoot.innerHTML);
  assert.match(
    h,
    /^\s*<div class="views">\s*<button class="chip [^"]*" data-act="all"><span class="lbl">All<\/span><span class="c">\d+<\/span><\/button>\s*<button class="chip [^"]*" data-act="favs"><span class="lbl">Favorites<\/span><span class="c">\d+<\/span><\/button>\s*<button class="chip marker [^"]*" data-act="rotation"><span class="lbl">Current Rotation<\/span><span class="c">\d+<\/span><\/button>\s*<\/div>\s*<input class="search"[^>]*><button class="search-clear" data-act="clear-tag-filter"[^>]*>×<\/button>\s*<button class="hbtn" data-act="builder"[^>]*><svg[^]*?<\/svg><\/button>\s*<button class="hbtn" data-act="refresh"[^>]*><svg[^]*?<\/svg><\/button>\s*$/,
  );
  // The tag row no longer holds the view chips or the tools.
  const html = card.shadowRoot.innerHTML;
  const tagRow = html.slice(html.indexOf('<div class="chips">'));
  assert.doesNotMatch(tagRow.slice(0, tagRow.indexOf("</div>")), /data-act="(all|favs|rotation|builder|refresh)"/);
});

test("the title is escaped and both icons are the same size", async () => {
  const card = await mounted("A <b>&");
  const h = head(card.shadowRoot.innerHTML);
  assert.match(card.shadowRoot.innerHTML, /<h1 class="card-header">A &lt;b&gt;&amp;<\/h1>/);
  const sizes = [...h.matchAll(/<svg[^>]*width="(\d+)" height="(\d+)"/g)].map((m) => `${m[1]}x${m[2]}`);
  assert.equal(sizes.length, 2);
  assert.equal(sizes[0], sizes[1]);
  assert.match(h, /data-act="builder" title="Settings" aria-label="Settings"/);
  assert.match(h, /data-act="refresh" title="Refresh" aria-label="Refresh"/);
});

test("one shared height variable sizes the pills, filter and buttons", async () => {
  const css = (await mounted()).shadowRoot.innerHTML;
  assert.match(rule(css, ":host") || "", /--fab-header-h:\s*\d+px/);
  for (const selector of [".views .chip", ".head .search", ".head .hbtn"]) {
    const body = rule(css, selector);
    assert.ok(body, `rule for ${selector}`);
    assert.match(body, /height:\s*var\(--fab-header-h\)/, `${selector} uses the shared height`);
  }
  // Round buttons of that height; the filter looks like a pill.
  assert.match(rule(css, ".head .hbtn"), /width:\s*var\(--fab-header-h\)/);
  assert.match(rule(css, ".head .hbtn"), /border-radius:\s*50%/);
  const search = rule(css, ".head .search");
  const pill = rule(css, ".views .chip");
  for (const prop of ["border-radius", "font-size", "border"]) {
    const read = (body) => (body.match(new RegExp(`(?:^|;)\\s*${prop}:\\s*([^;]+)`)) || [])[1];
    const pillValue = read(pill) || read(rule(css, ".chip"));
    assert.equal(read(search), pillValue, `filter ${prop} matches the pills`);
  }
  // One gap and one centre line.
  assert.match(rule(css, ".head"), /align-items:\s*center/);
  assert.match(rule(css, ".head"), /gap:\s*var\(--fab-header-gap\)/);
  assert.match(rule(css, ".head .views"), /gap:\s*var\(--fab-header-gap\)/);
});

test("narrow: two rows by grid areas; wide: one row via a container query", async () => {
  const css = (await mounted()).shadowRoot.innerHTML;
  // The container is ha-card, not the host: the popup is outside ha-card.
  assert.match(rule(css, "ha-card"), /container-type:\s*inline-size/);
  assert.match(rule(css, "ha-card"), /container-name:\s*fab-card/);
  // A margin that a theme gives ha-card stays inside the host, as with a container there.
  assert.match(rule(css, ":host"), /display:\s*flow-root/);
  // Default (narrow): row 1 filter, settings, refresh; row 2 the pills.
  const narrow = rule(css, ".head");
  assert.match(narrow, /display:\s*grid/);
  assert.match(narrow, /grid-template-areas:\s*"search cfg ref"\s*"views views views"/);
  assert.match(narrow, /grid-template-columns:\s*1fr auto auto/);
  // Narrow: the pills share the row (grow to fill it, sized to their text).
  assert.match(rule(css, ".views .chip"), /flex:\s*1 1 auto/);
  // Wide: pills left, the filter fills, then settings and refresh. 694px
  // inside ha-card, a card of 720px: pills ~450 (4-digit counts) + filter
  // >= 140 + two 40px buttons + three 8px gaps.
  const wide = css.match(/@container fab-card \(min-width: (\d+)px\) \{([^]*?)\n\s*\}\n/);
  assert.ok(wide, "wide container query");
  assert.equal(Number(wide[1]), 694);
  assert.match(wide[2], /grid-template-areas:\s*"views search cfg ref"/);
  assert.match(wide[2], /grid-template-columns:\s*auto minmax\(140px, 1fr\) auto auto/);
  assert.match(wide[2], /\.views \.chip \{[^}]*flex:\s*0 0 auto/);
  // Very narrow: smaller pills rather than a third row.
  const tiny = css.match(/@container fab-card \(max-width: (\d+)px\) \{([^]*?)\n\s*\}\n/);
  assert.ok(tiny && Number(tiny[1]) <= 334);
  assert.match(tiny[2], /\.views \.chip \{[^}]*padding/);
  assert.doesNotMatch(rule(css, ".head .views"), /flex-wrap:\s*wrap/);
  // Grid areas are assigned.
  for (const [selector, area] of [[".head .views", "views"], [".head .search", "search"], ['.head [data-act="builder"]', "cfg"], ['.head [data-act="refresh"]', "ref"]]) {
    assert.match(rule(css, selector) || "", new RegExp(`grid-area:\\s*${area}`), selector);
  }
});

test("header controls keep working", async () => {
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
  assert.equal(loads, 1);
  // The filter keeps its class, so the live tag filter still finds it
  // (2.1.3: an empty filter renders no value attribute).
  assert.match(head(card.shadowRoot.innerHTML), /<input class="search" type="search" placeholder="Filter tags" aria-label="Filter tags">/);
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
