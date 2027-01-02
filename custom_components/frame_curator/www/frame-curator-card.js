// Frame Curator dashboard card. Pin it with `frame: media_player.<frame>` when multiple frames are loaded.
// The HA display registry lists entities but does not include their unique IDs.
// One `config/entity_registry/get_entries` call supplies `<entry_id>_<suffix>`,
// which links each entity to its frame entry. If that lookup fails, match
// default entity-ID endings on the media player's device.

const DOMAIN = "frame_curator";

// Unique-ID suffixes (after "<entry_id>_") of the frame entities the card uses.
const FRAME_ENTITY_SUFFIXES = [
  "rotation_rule",
  "next",
  "previous",
  "shuffle",
  "trim_tv",
  "tv_window",
  "ha_window",
  "playlist",
  "slideshow_enabled",
  "slideshow_interval",
  "matte_style",
  "matte_color",
  "art_brightness",
];
// Fallback entity-ID endings only. The unique-ID suffixes above did not change.
const ENTITY_ID_ENDINGS = {
  slideshow_enabled: ["switch", "rotation"],
  slideshow_interval: ["number", "rotation_interval"],
  tv_window: ["number", "cache_on_tv"],
  ha_window: ["number", "cache_in_ha"],
};
const LIBRARY_SYNC_SUFFIX = "_library_sync";

// Keys of the helper-based card (v40 and earlier); ignored without a warning.
const LEGACY_CONFIG_KEYS = [
  "rule_entity",
  "include_entity",
  "exclude_entity",
  "filter_entity",
  "marker",
  "tv_entity",
  "index_url",
  "index_service",
  "view_button",
  "library_entity",
];

const EMPTY_STATES = ["", "unknown", "unavailable", "none"];
// saved_rotations.py NAME_MAX: a saved rotation's name, after trimming.
const SAVED_NAME_MAX = 40;
// A saved row's tooltip shows at most this much of its rule, then "…".
const SAVED_TITLE_MAX = 200;
const ICON_TRASH = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 6h16M9 6V3h6v3M7 6l1 15h8l1-15M10 10v7m4-7v7"/></svg>';
const ICON_RENAME = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 16-1 5 5-1L20 8l-4-4L4 16zm9-9 4 4"/></svg>';
// A failed load (config error or index error) retries on later hass updates
// after these delays; the last one repeats.
const RETRY_DELAYS = [2000, 5000, 15000, 30000, 60000];
// Multiple successful Apply calls can precede their rule entity updates.
const RULE_ECHO_MS = 30000;
const RULE_ECHO_LIMIT = 8;
const HISTORY_LIMIT = 50;
const INDEX_CACHE_PREFIX = "frame_curator.index.v3:";
const INDEX_CACHE_LIMIT = 1_500_000; // characters per frame
const ENTITY_RETRY_MS = 1000;
const ENTITY_LOOKUP_TIMEOUT_MS = 5000;
const CROP_CONFIRM_MS = 10000;
const IMAGE_REFRESH_COOLDOWN_MS = 60000;
const FOCUSABLE = "button, input, select, textarea, a[href], summary, [tabindex]";
// Frame settings: unique-ID suffix, label, kind, section and optional unit.
const SETTINGS = [
  ["slideshow_enabled", "Enabled", "switch", "Rotation"],
  ["slideshow_interval", "Interval", "number", "Rotation", "min"],
  ["matte_style", "Matte style", "select", "Display"],
  ["matte_color", "Matte color", "select", "Display"],
  ["art_brightness", "Brightness", "number", "Display"],
  ["tv_window", "On TV", "number", "Cache", "photos"],
  ["ha_window", "In Home Assistant", "number", "Cache", "photos"],
];
// Rotation interval presets (minutes, label) for frame-curator-interval-row.
const INTERVAL_PRESETS = [
  [15, "15 min"],
  [30, "30 min"],
  [60, "1 h"],
  [120, "2 h"],
  [240, "4 h"],
  [360, "6 h"],
  [720, "12 h"],
  [1440, "24 h"],
];
const FAV_WORDS = ["favorites", "favourites", "favorite", "favourite", "faves"];
// rules.py's validation texts, word for word (the shared vectors check them).
const ERROR_EMPTY = "The rotation rule is empty.";
const ERROR_ONLY_EXCLUDES =
  "The rotation rule only excludes pictures; add a + tag, favorites or an included picture.";
const errorGroup = (n) => `Group ${n} needs at least one + tag or favorites.`;
// A tag name with a picture ID in it ("tag#deadbeef") cannot be one term.
const TAG_WITH_ID = /#[0-9a-fA-F]{8}/;
const ERROR_TAG_HAS_ID =
  "This tag's name contains a picture ID (# and 8 hex characters), so the builder can't write it as a tag. "
  + "Set the rule with the frame_curator.set_rule action instead.";
// An edit that would make neighbouring terms read differently (3.4.0).
const ERROR_EDIT_JOINS =
  "Can't make that change here: the terms around it would join into another hyphenated tag. "
  + "Set the rule with the frame_curator.set_rule action instead.";
// A picture exception term: "#" + exactly 8 hex digits (rules.py _PICTURE_ID).
const PICTURE_ID = /^#([0-9a-fA-F]{8})$/;
// 3.4.0 whitespace policy, the same as rules.py: around items and terms,
// strip Unicode whitespace (Python's str.isspace set) and the zero-width
// characters U+200B, U+200C, U+200D, U+2060 and U+FEFF; inside a tag name,
// a run of whitespace is one space.
const RULE_WS = "\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000";
const RULE_ZW = "\\u200b\\u200c\\u200d\\u2060\\ufeff";
const RULE_EDGE = new RegExp(`^[${RULE_WS}${RULE_ZW}]+|[${RULE_WS}${RULE_ZW}]+$`, "g");
const RULE_EDGE_START = new RegExp(`^[${RULE_WS}${RULE_ZW}]+`);
const RULE_EDGE_END = new RegExp(`[${RULE_WS}${RULE_ZW}]+$`);
const RULE_WS_RUN = new RegExp(`[${RULE_WS}]+`, "g");
const ruleTrim = (text) => String(text ?? "").replace(RULE_EDGE, "");
// rules.py normalize_tag.
const ruleTag = (text) => ruleTrim(text).replace(RULE_WS_RUN, " ").toLowerCase();
const emptyRuleGroup = () => ({ inc: new Set(), exc: new Set(), fav: false, favExc: false });
const groupIsEmpty = (group) => !group.inc.size && !group.exc.size && !group.fav && !group.favExc;
// A group that requires this tag and nothing else.
const isOwnGroup = (group, tag) => group.inc.size === 1 && group.inc.has(tag)
  && !group.exc.size && !group.fav && !group.favExc;
const exceptionId = (term) => {
  const match = PICTURE_ID.exec(ruleTrim(term));
  return match ? match[1].toLowerCase() : null;
};

const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
// HTML parsing normalizes literal CR to LF. Keep CR bytes within a term.
const escapeRuleText = (text) => escapeHtml(text).replace(/\r/g, "&#13;");

// Restore the stored separators and whitespace only for a whole-rule copy.
function copyStoredRule(event, element, rule) {
  if (!element || !rule || !event.clipboardData || event.defaultPrevented) return;
  const root = element.getRootNode();
  const selection = root.getSelection?.() ?? element.ownerDocument.getSelection?.();
  if (selection?.rangeCount !== 1 || selection.isCollapsed) return;
  let range;
  try {
    range = selection.getComposedRanges?.({ shadowRoots: [root] })?.[0];
  } catch {
    // Older Safari accepts a different argument shape. Try the regular range.
  }
  if (!range && selection.rangeCount === 1) range = selection.getRangeAt(0);
  if (!range || !element.contains(range.startContainer)) return;
  // Browsers can select spaces where innerText has breaks between groups.
  const normalise = (text) => text.replace(/\s+/g, " ").trimEnd();
  const rendered = normalise(element.innerText);
  if (!rendered || normalise(selection.toString()) !== rendered) return;
  if (!element.contains(range.endContainer)) {
    if (range.endContainer.getRootNode() !== root) return;
    // A paragraph selection can stop just inside the next element. Make sure
    // none of that element's text supplied part of the apparent rule.
    const after = element.ownerDocument.createRange();
    after.setStartAfter(element);
    after.setEnd(range.endContainer, range.endOffset);
    if (/\S/.test(after.toString())) return;
  }
  try {
    event.clipboardData.setData("text/plain", rule);
  } catch {
    return; // Keep the browser's native copy if the write fails.
  }
  event.preventDefault();
}

// The readable format uses bare hyphens inside a tag and spaced operators
// between terms. Keep the separators as text in the display.
function ruleDisplayHtml(readable) {
  if (!readable) return "";
  const term = (text, op) => `<span class="rt${op === "-" ? " x" : ""}">${escapeRuleText(text)}</span>`;
  const operator = (op) => `<b class="ro${op === "-" ? " x" : ""}">${op}</b>`;
  const groups = readable.split(", ");
  return groups.map((group, index) => {
    const leading = /^[+-] /.test(group) ? group[0] : "";
    const [first, ...rest] = (leading ? group.slice(2) : group).split(/ ([+-]) /);
    let html = (leading ? `${operator(leading)} ` : "") + term(first, leading);
    for (let i = 0; i < rest.length; i += 2) {
      html += ` ${operator(rest[i])} ${term(rest[i + 1], rest[i])}`;
    }
    return `<span class="rg">${html}${index + 1 < groups.length ? "," : ""}</span>`;
  }).join(" ");
}

const RULE_DISPLAY_STYLE = `
        .rt { white-space: pre; }
        .ro { font-weight: 800; }
        :is(.rt, .ro).x { color: var(--rotation-red); }
`;

const TILE_OUT = `<em class="tile-out">Excluded</em>`;

const ICON_BACK_SVG = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="M20,11V13H8L13.5,18.5L12.08,19.92L4.16,12L12.08,4.08L13.5,5.5L8,11H20Z"/></svg>';
const ICON_FORWARD_SVG = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="M4,11V13H16L10.5,18.5L11.92,19.92L19.84,12L11.92,4.08L10.5,5.5L16,11H4Z"/></svg>';
const ICON_CLOSE_SVG = '<svg viewBox="5 5 14 14" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M19,6.41L17.59,5L12,10.59L6.41,5L5,6.41L10.59,12L5,17.59L6.41,19L12,13.41L17.59,19L19,17.59L13.41,12L19,6.41Z"/></svg>';

const DIALOG_CHROME_CSS = `
        .overlay { position: fixed; inset: 0; background: rgba(0,0,0,.65); z-index: 9999;
          display: flex; align-items: center; justify-content: center; padding: 16px;
          overscroll-behavior: contain; }
        .overlay .panel, .overlay .scroll { overscroll-behavior: contain; }
        .panel { background: var(--card-background-color); color: var(--primary-text-color);
          border-radius: 12px; padding-block: 12px; padding-inline: 0; }
        /* One fixed size so the window never resizes between views. */
        .panel.window { box-sizing: border-box; width: min(1500px, 97vw); height: 90vh; height: 90dvh; max-height: none; display: flex; flex-direction: column; overflow: hidden; }
        .panel-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px;
          padding: 4px var(--dlg-pad, 8px) 8px; border-bottom: 1px solid var(--divider-color); z-index: 2; }
        .panel-head strong { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .whead { flex: 0 0 auto; }
        .navb { flex: 0 0 auto; box-sizing: border-box; width: 36px; height: 36px; padding: 0; border: 1px solid var(--divider-color); border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
        .navb:hover { background: var(--secondary-background-color); }
        .navb[disabled] { opacity: .35; cursor: default; background: var(--card-background-color); }
        .navb svg, .close svg { pointer-events: none; }
        .close { border: 0; background: transparent; color: var(--primary-text-color); font-size: 18px;
          cursor: pointer; padding: 4px 8px; border-radius: 8px; }
        .close:hover { background: var(--secondary-background-color); }
        .scroll { flex: 1 1 auto; min-height: 0; overflow: auto;
          scrollbar-gutter: stable both-edges; padding-inline: max(0px, calc(var(--dlg-pad, 8px) - var(--dlg-sbw, 0px))); }
        .panel.window > .manager-pane { scrollbar-gutter: stable both-edges; }
        .heading { flex: 100 1 0; display: flex; align-items: baseline; gap: 0 8px; min-width: 0; }
        .heading:has(+ .playing) { flex: 0 1 auto; }
        .heading strong { flex: 0 1 auto; }
        .whead .close { display: inline-flex; align-items: center; justify-content: center; min-width: 36px; min-height: 36px; }
        .sized > .pill { flex: none; height: var(--fab-header-h); font-size: inherit; display: inline-flex; align-items: center; justify-content: center; gap: 6px; }
        .sized > .pill > .caret { margin: 0; }
        @media (max-width: 600px) {
          /* Align the controls with the content and extend their tap areas. */
          .panel-head.sized { gap: 12px 8px; margin: 0; padding: 0 var(--dlg-pad, 8px) 12px; }
          .heading, .heading:has(+ .playing) { flex: 1 1 calc(100% - 132px); flex-wrap: wrap; }
          .playing { order: 2; flex: 1 0 100%; justify-content: space-between; }
          .playing > :only-child { margin-inline-start: auto; }
          .playing .pill { height: 44px; }
          .sized .long { display: none; }
          .sized :is(.navb, .close, .psize button) { position: relative; }
          .sized :is(.navb, .close, .psize button)::after { content: ""; position: absolute; inset: -5px; }
          .sized .psize button::after { inset-inline: 0; }
          .sized .close { order: 1; justify-content: end; width: 36px; height: 36px; padding: 0; }
          .sized .gallery-split { order: 3; flex: 1 1 auto; }
          .sized .gallery-split button { flex: 1 1 auto; min-height: 44px; }
          .sized > .pill { order: 3; flex: 1 1 auto; height: 44px; }
          .sized > [data-pane="rotation"] { flex-basis: 100%; }
          .sized .psize { order: 4; flex: 1 1 auto; height: 44px; }
          .sized .psize button { flex: 1 1 0; min-width: 44px; }
          .sized .sort { order: 5; flex: 2 1 120px; height: 44px; min-width: 0; max-width: none; }
          .sized ~ .scroll { padding-top: 12px; }
        }
`;

const DIALOG_STYLE = `<style>${DIALOG_CHROME_CSS}
        .overlay { z-index: 9998; }
        .overlay.bare { background: transparent; }
</style>`;

const dialogScrollbarWidths = new WeakMap();

function popupGapForScrollbar(sbw) {
  const width = Math.max(0, sbw || 0);
  const totalInset = Math.max(8, width + 2);
  return { sbw: width, scrollerPad: totalInset - width, totalInset };
}

function applyDialogInset(panel) {
  if (!panel?.style?.setProperty) return;
  const doc = panel.ownerDocument ?? document;
  let width = dialogScrollbarWidths.get(doc);
  if (width === undefined) {
    // Measure a single gutter. A dialog scroller reserves two by design.
    const probe = doc.createElement("div");
    probe.style.cssText = "position:fixed;top:-9999px;width:50px;height:50px;overflow-y:scroll;overflow-x:hidden";
    doc.documentElement.append(probe);
    width = probe.offsetWidth - probe.clientWidth;
    probe.remove();
    dialogScrollbarWidths.set(doc, width);
  }
  const { sbw, totalInset } = popupGapForScrollbar(width);
  panel.style.setProperty("--dlg-sbw", `${sbw}px`);
  panel.style.setProperty("--dlg-pad", `${totalInset}px`);
}

const pageScrollLocks = new WeakMap();

function restorePageScroll(win, y) {
  if (y !== null && win?.scrollY !== y) win?.scrollTo?.(0, y);
}

function acquirePageScrollLock(doc, win) {
  const style = doc?.documentElement?.style;
  if (!style) return;
  const existing = pageScrollLocks.get(doc);
  if (existing) {
    existing.count += 1;
    return;
  }
  // Lock only <html>. HA sets body height to 100%; locking it clips the page.
  const scrollY = Number.isFinite(win?.scrollY) ? win.scrollY : null;
  pageScrollLocks.set(doc, { count: 1, overflow: style.overflow, gutter: style.scrollbarGutter, scrollY });
  style.scrollbarGutter = "stable";
  style.overflow = "hidden";
  restorePageScroll(win, scrollY);
}

function releasePageScrollLock(doc, win) {
  const lock = doc && pageScrollLocks.get(doc);
  if (!lock || --lock.count) return;
  pageScrollLocks.delete(doc);
  const style = doc.documentElement.style;
  style.overflow = lock.overflow;
  style.scrollbarGutter = lock.gutter || "";
  restorePageScroll(win, lock.scrollY);
}

const CARD_STYLE = `
      <style>
        :host { display: flow-root; --fab-header-h: 40px; --fab-header-gap: 8px; }
        /* The container is ha-card, never the host: before Chrome 129, Firefox 133
           and Safari 18.4 a container also holds the "position: fixed" window. */
        ha-card { padding: 12px; container-type: inline-size; container-name: fab-card; }
        /* 2.1.0: the title is its own line, in HA's card header style (theme
           variables with HA's defaults as fallbacks). The 12px card padding
           plus 4px gives the header's 16px inset. */
        .card-header { margin: 0; padding: 0 4px 12px; color: var(--ha-card-header-color, var(--primary-text-color)); font-family: var(--ha-card-header-font-family, inherit); font-size: var(--ha-card-header-font-size, var(--ha-font-size-2xl, 24px)); font-weight: var(--ha-font-weight-normal, 400); line-height: var(--ha-line-height-expanded, 1.5); letter-spacing: -0.012em; }
        /* The joined views fill the first row on narrow cards. Search and
           settings use the second row. Windows keep the host's 40px height. */
        .head { --fab-header-h: 32px; display: grid; grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: "views views" "search cfg"; align-items: center; gap: var(--fab-header-gap); margin-bottom: 10px; }
        .head .views { grid-area: views; display: flex; box-sizing: border-box; height: var(--fab-header-h); min-width: 0; border: 1px solid var(--divider-color); border-radius: 999px; overflow: hidden; background: var(--card-background-color); }
        .views .chip { flex: 1 1 auto; min-width: 0; box-sizing: border-box; height: 100%; display: inline-flex; align-items: center; justify-content: center; padding: 0 6px; border: 0; border-radius: 0; font-family: inherit; font-size: .78125rem; font-weight: 500; white-space: nowrap; overflow: hidden; }
        /* Keep the divider out of the flex sizing so all wide parts are equal. */
        .views .chip + .chip { box-shadow: inset 1px 0 var(--divider-color); }
        /* The group clips anything outside its border. Draw the focus ring inside. */
        .views .chip:focus-visible { outline: 2px solid currentColor; outline-offset: -3px; }
        .views .chip .lbl { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
        .views .chip .c { flex: 0 0 auto; font-size: 1em; margin-left: 5px; }
        .head .search { grid-area: search; min-width: 0; width: 100%; box-sizing: border-box; height: var(--fab-header-h); padding: 0 36px 0 16px; border: 1px solid var(--divider-color); border-radius: 999px; font-size: 1rem; background: var(--card-background-color); color: var(--primary-text-color); }
        /* 2.1.3: one clear button in every browser, over the input's right end. */
        .head .search::-webkit-search-cancel-button { -webkit-appearance: none; appearance: none; }
        .head .search-clear { grid-area: search; justify-self: end; align-self: center; z-index: 1; width: 28px; height: 28px; margin-right: 6px; padding: 0; border: 0; border-radius: 50%; background: transparent; color: var(--secondary-text-color); font-size: 18px; line-height: 28px; cursor: pointer; }
        .head .search-clear:hover { background: var(--secondary-background-color); }
        .head .search-clear[hidden] { display: none; }
        .head .hbtn { box-sizing: border-box; width: var(--fab-header-h); height: var(--fab-header-h); padding: 0; border: 1px solid var(--divider-color); border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
        .head .hbtn:hover { background: var(--secondary-background-color); }
        .head .hbtn svg { pointer-events: none; width: 18px; height: 18px; }
        .head [data-act="builder"] { grid-area: cfg; }
        /* At 672px inside ha-card, the 438px track less its 6px margin
           caps the group at 432px. The margin and grid gap give 14px. */
        @container fab-card (min-width: 672px) {
          .head { grid-template-columns: minmax(0, 438px) minmax(140px, 1fr) auto; grid-template-areas: "views search cfg"; }
          .head .views { margin-right: 6px; }
          .views .chip { flex: 1 1 0; }
        }
        @container fab-card (max-width: 480px) {
          .head { --fab-header-h: 30px; }
          .head .views { height: 36px; }
          .views .chip { font-size: max(12px, .75rem); }
          .views .chip .c { margin-left: 3px; }
        }
        @container fab-card (max-width: 300px) {
          .views .chip { padding: 0 4px; font-size: max(11px, .6875rem); }
        }
        .muted { color: var(--secondary-text-color); font-size: 12px; }
        .pad { padding: 18px 4px; }
        .loading { display: flex; align-items: center; justify-content: center; gap: 10px;
          padding: 22px 4px; color: var(--secondary-text-color); font-size: 13px; }
        .spinner { width: 20px; height: 20px; border-radius: 50%; display: inline-block;
          border: 2.5px solid var(--divider-color); border-top-color: var(--primary-color);
          animation: fa-spin 0.9s linear infinite; }
        @keyframes fa-spin { to { transform: rotate(360deg); } }
        @media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
        .lib { margin-bottom: 10px; }
        .lib-bar { padding: 0 0 8px; }
        .lib .taglist { grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 6px; }
        .lib .tag-pick { scroll-margin-top: calc(var(--header-height, 56px) + 8px); }
        .lib .taglist .tag-pick:not([hidden]) { display: grid; align-content: center; justify-content: stretch; gap: 0;
          grid-template-columns: minmax(0, 1fr); min-height: 46px; height: max(46px, 3.25em); line-height: 1.25; contain-intrinsic-size: auto 40px; }
        .lib .tag-pick.active { outline: 2px solid var(--rotation-blue); outline-offset: -2px; }
        .lib .tag-note { overflow: hidden; text-overflow: ellipsis; }
        .lib-in { font-style: normal; color: var(--rotation-blue); }
        .lib .tag-pick.rule-inc { border-color: var(--rotation-blue); background: var(--rotation-blue-tint); }
        .lib .tag-pick.rule-exc { border-color: var(--rotation-red); background: var(--rotation-red-tint); }
        .lib .tag-pick.rule-missing { cursor: default; }
        .lib .taglist .tag-pick:is(.rule-inc, .rule-exc):not([hidden]) { min-height: max(68px, 4.25em); height: auto;
          content-visibility: visible; }
        .lib .tag-pick:is(.rule-inc, .rule-exc) .tag-note { white-space: normal; overflow-wrap: anywhere; }
        .lib-rule-labels { display: block; }
        .lib-rule-inc { font-style: normal; color: var(--rotation-blue); }
        .lib-rule-exc { font-style: normal; color: var(--rotation-red); }
        .lib-dir { font-style: normal; margin-left: 4px; }
        .lib-empty[hidden] { display: none; }
        @container fab-card (max-width: 1000px) { .lib .picker-letters { display: none; } }
        @container fab-card (max-width: 480px) {
          .lib .taglist { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          .lib .lib-bar { column-gap: 6px; }
          .lib .picker-bar :is(.picker-which, .picker-order) { flex: none; }
          .lib .picker-bar :is(.picker-which, .picker-order) button { min-height: 38px; padding: 0 4px;
            font-size: 11px; white-space: nowrap; }
          .lib .picker-order { margin-inline-start: auto; }
        }
        .chip { border: 1px solid var(--divider-color); background: var(--card-background-color);
          color: var(--primary-text-color); border-radius: 999px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
        .chip.active { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .chip .c { opacity: .65; font-size: 11px; margin-left: 3px; }
        .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 8px; }
        .tile { position: relative; border-radius: 8px; overflow: hidden; background: var(--secondary-background-color); cursor: pointer; }
        .tile img { display: block; width: 100%; aspect-ratio: 1 / 1; object-fit: cover; }
        .tile-open { position: absolute; inset: 0; background: none; border: 0; padding: 0; pointer-events: none; }
        .tile-open:focus { outline: 3px solid var(--primary-color); outline-offset: -3px; }
        .ov { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%; padding: 0;
          border: 0; background: rgba(0,0,0,.55); color: #fff; font-size: 15px; line-height: 1; cursor: pointer; }
        .ov.fav.on { color: #ff5a7a; }
        .thead, .tfoot { position: absolute; left: 4px; right: 4px; display: flex; align-items: center;
          justify-content: space-between; gap: 3px; pointer-events: none; }
        .thead { top: 4px; }
        .tfoot { bottom: 4px; container-type: inline-size; }
        .thead > *, .tfoot > * { pointer-events: auto; }
        .tmid { flex: 1 1 auto; min-width: 0; display: flex; justify-content: center; pointer-events: none; }
        .badge { padding: 1px 5px; border-radius: 999px; font-size: 10px; line-height: 14px; white-space: nowrap;
          overflow: hidden; text-overflow: ellipsis; max-width: 100%; background: rgba(0,0,0,.6); color: #fff; }
        .badge.now { background: var(--primary-color); color: var(--text-primary-color); }
        .badge.tv { background: #2e7d32; }
        /* "Cached TV" and "Cached HA" do not fit between the buttons of a small tile. */
        @container (max-width: 124px) {
          .badge.tv, .badge.cached { font-size: 0; }
          .badge.tv::after { content: "TV"; font-size: 10px; }
          .badge.cached::after { content: "HA"; font-size: 10px; }
        }
        .pageend { display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 10px 0 2px; text-align: center; }
        .sentinel { height: 1px; }
        .more { margin-top: 10px; width: 100%; padding: 8px; border-radius: 8px; cursor: pointer;
          border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
        /* The photo leaves room for its note and the sentence below it. */
        .panel.window.light .scroll { text-align: center; container-type: size; --photo-h: max(180px, 100cqh - 84px); }
        .panel.window.light .scroll:has(.croprow) { --photo-h: max(180px, 100cqh - 132px); }
        .panel-head .sort { box-sizing: border-box; height: var(--fab-header-h); max-width: 46%; padding: 0 12px; border: 1px solid var(--divider-color); border-radius: 999px; font-size: 1rem; background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
        .big { max-width: 100%; max-height: var(--photo-h); border-radius: 8px; cursor: default; object-fit: contain; }
        /* 2.0.4 smart crop: the 16:9 window over the photo; outside it is dimmed. */
        .cropbox { position: relative; margin: 0 auto; width: min(100%, calc(var(--photo-h) * var(--crop-ratio))); aspect-ratio: var(--crop-ratio); overflow: hidden; border-radius: 8px; }
        .cropbox .big { display: block; width: 100%; height: 100%; max-height: none; border-radius: 0; object-fit: fill; }
        .cropwin { position: absolute; box-sizing: border-box; border: 2px solid #fff; box-shadow: 0 0 0 9999px rgba(0,0,0,.5); cursor: grab; touch-action: pinch-zoom; }
        .cropwin:focus-visible { outline: 3px solid var(--primary-color); }
        .cropwin.ro { cursor: default; pointer-events: none; }
        /* 2.1.0: previous / next beside the photo; 48 px tap targets. */
        .lbstage { position: relative; }
        .lbnav { position: absolute; top: 50%; transform: translateY(-50%); z-index: 2; width: 48px; height: 48px; border-radius: 50%; border: 0; padding: 0; background: rgba(0,0,0,.5); color: #fff; font-size: 32px; line-height: 44px; cursor: pointer; }
        .lbnav.prev { left: 4px; }
        .lbnav.next { right: 4px; }
        .lbnav[disabled] { opacity: .25; cursor: default; }
        .lbpos { margin-left: 10px; font-size: 13px; color: var(--secondary-text-color); white-space: nowrap; }
        .cropnote { font-size: 12px; color: var(--secondary-text-color); margin: 6px 0 0; }
        .croprow { margin-top: 6px; }
        .row { display: flex; gap: 8px; justify-content: center; margin: 10px 0 6px; }
        .pill { padding: 8px 14px; border-radius: 999px; cursor: pointer; border: 1px solid var(--divider-color);
          background: var(--card-background-color); color: var(--primary-text-color); }
        .pill.small { padding: 5px 10px; font-size: 12px; }
        .pill.on { border-color: var(--primary-color); color: var(--primary-color); }
        .pill[disabled] { opacity: 0.55; cursor: default; }
        .photo-tag-editor { text-align: center; font-size: 14px; }
        .edit-tags { display: flex; flex-wrap: wrap; justify-content: center; gap: 8px; max-height: 192px; overflow: auto; margin-bottom: 12px; }
        .edit-fields { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; max-width: 380px; margin: 0 auto; }
        .edit-fields > :is(label, .edit-end) { grid-column: 1 / -1; }
        .edit-end { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 8px; }
        .photo-tag-editor .pill { max-width: 100%; overflow-wrap: anywhere; }
        .photo-tag-editor input { box-sizing: border-box; width: 100%; min-width: 0; padding: 6px;
          border: 1px solid var(--divider-color); border-radius: 4px;
          background: var(--card-background-color); color: var(--primary-text-color); font: inherit; }
        .photo-tag-editor :focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
        .missing.gone { aspect-ratio: auto; padding: 48px 12px; font-size: 14px; }
        .status { flex: 0 0 auto; font-size: 12px; color: var(--primary-color); }
        .status:not(:empty) { min-height: 16px; margin-top: 8px; }
        .warn { color: var(--error-color); }
        .ok { color: var(--success-color, #43a047); }
        .exboth { color: var(--error-color); font-size: 12px; text-align: center; }
        .brow { display: flex; align-items: center; gap: 6px; font-size: 12px; }
        .brow .c { color: var(--secondary-text-color); font-size: 11px; }
        .b { width: 22px; height: 22px; border-radius: 6px; border: 1px solid var(--divider-color);
          background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; line-height: 1; }
        .b.inc { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .b.exc { background: #b3261e; color: #fff; border-color: #b3261e; }
        .gallery-head { flex-wrap: wrap; }
        .heading .count { flex: none; }
        .playing { flex: 100 1 0; display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 14px; }
        .playing .pill { display: inline-flex; align-items: center; gap: 6px; min-width: 0; max-width: 300px; height: var(--fab-header-h); padding: 0 12px; }
        .saved-label { display: flex; align-items: center; min-width: 0; white-space: nowrap; }
        .saved-label > * { flex: none; font-style: normal; }
        .saved-label > span { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
        /* The line of the title's size keeps "now 8" on the baseline of the count. */
        .now-at { flex: none; font-size: 14px; margin-inline-end: 4px; }
        .now-at > * { font-size: 12px; }
        .now-at > .muted { margin-inline: -4px 2px; }
        .now-link { position: relative; padding: 0; border: 0; background: none; color: var(--rotation-blue); font-family: inherit; text-decoration: underline; cursor: pointer; }
        .now-link::after { content: ""; position: absolute; inset: 50% -8px auto; height: 44px; translate: 0 -50%; }
        .now-link:focus-visible { outline: 2px solid var(--rotation-blue); outline-offset: 3px; border-radius: 2px; }
        .sr { position: absolute; width: 1px; height: 1px; margin: 0; overflow: hidden; clip-path: inset(50%); }
        .caret { flex: none; vertical-align: middle; }
        .pill > .caret { margin-inline-start: 6px; }
        .playing .caret { margin: 0; }
        [aria-expanded="true"] > .caret { rotate: 180deg; }
        .gallery-split { display: inline-flex; }
        .gallery-split button { background: var(--primary-color); color: var(--text-primary-color);
          display: inline-flex; align-items: center; justify-content: center; gap: 6px; min-width: 44px; min-height: 40px;
          border: 0; padding: 0 12px; font: inherit; cursor: pointer; }
        .gallery-split button:first-child { border-start-start-radius: 999px; border-end-start-radius: 999px; }
        .gallery-split button:last-child { border-start-end-radius: 999px; border-end-end-radius: 999px; }
        .gallery-split button:not(:first-child) { border-inline-start: 1px solid var(--text-primary-color); }
        .gallery-split button:disabled { opacity: .55; cursor: default; }
        .pid { color: var(--secondary-text-color); font: 12px monospace; }
        .photo-head .photo-title { flex: 1 1 10ch; min-width: 0; display: flex; align-items: baseline; gap: 10px; }
        .photo-head .photo-title strong { flex: 0 1 auto; }
        .photo-title .lbpos { margin: 0; }
        .photo-head svg { flex: none; }
        [data-act="fav"] svg path { fill: none; }
        .faved svg path { fill: currentColor; }
        .tile img.hi { position: absolute; inset: 0; height: 100%; opacity: 0; transition: opacity .15s; }
        .tile img.hi.in { opacity: 1; }
        .psize { flex: 0 0 auto; display: inline-flex; box-sizing: border-box; height: var(--fab-header-h); padding: 3px; border: 1px solid var(--divider-color); border-radius: 999px; }
        .psize button { min-width: 36px; border: 0; border-radius: 999px; background: transparent; color: var(--primary-text-color); font: inherit; font-weight: 500; cursor: pointer; }
        .psize button[aria-pressed="true"] { background: var(--primary-color); color: var(--text-primary-color); }
        .psize button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
        .grid.ps-m { grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); }
        .grid.ps-l { grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); }
        .grid.ps-l .tile, .grid.ps-l .tile img.hi { background: #111; }
        .grid.ps-l .tile img { aspect-ratio: 16 / 9; object-fit: contain; }
        .grid.ps-l .missing { box-sizing: border-box; aspect-ratio: 16 / 9; background: var(--secondary-background-color); }
        ${DIALOG_CHROME_CSS}
        @media (max-width: 401px) {
          .grid.ps-s { grid-template-columns: repeat(3, minmax(0, 1fr)); }
        }
        @media (max-width: 600px) {
          .grid.ps-m { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          .grid.ps-l { grid-template-columns: minmax(0, 1fr); }
          .panel.window > .sized ~ .manager-pane { margin-block: 12px 0; padding: 12px; }
          /* The photo: name over ID and position, then the actions. */
          .photo-head .photo-title { flex: 1 1 calc(100% - 132px); flex-wrap: wrap; gap: 0 8px; }
          .photo-head .photo-title strong { flex: 1 0 100%; white-space: normal; overflow-wrap: anywhere; }
          .photo-head .gallery-split button { flex-basis: 0; }
          .photo-head .pill { order: 4; min-width: 44px; padding: 0 12px; font-size: 14px; }
          .photo-head .solo .long { display: inline; }
          .croprow .pill { min-height: 44px; padding: 0 16px; }
        }
        .rotation-draft .row { flex-wrap: wrap; justify-content: flex-start; }
        .rotation-draft { border-top: 1px solid var(--divider-color); padding-top: 8px; }
        /* The rotation editor in a tag view: it scrolls with the photos, its bar stays below them. */
        .rotation-bar { flex: none; --rotation-padding: 0px; min-width: 0; font-size: 14px; text-align: start; }
        .rotation-bar.changed { border-top: 1px solid var(--divider-color); padding-top: 8px; }
        .rotation-bar.changed .rotation-draft { border-top: 0; padding-top: 4px; }
        .rotation-bar.changed .summary-count { color: inherit; font-weight: 700; }
        /* Below a photo the bar scrolls with the page until there is an edit. */
        .light .rotation-bar { margin-top: 18px; }
        /* Sticky inside .photo-editor only, so the bar cannot cover the photo or its crop buttons. */
        .light .rotation-bar.changed { position: sticky; bottom: 0; padding-bottom: var(--bar-lift, 0px); z-index: 2; background: var(--card-background-color);
          box-shadow: 0 2px var(--card-background-color); /* no line of the page below it at a fractional height */ }
        .photo-rotation { --rotation-padding: 0px; margin-top: 12px; font-size: 14px; text-align: start; }
        .manager-pane .pill.primary { background: var(--rotation-blue); color: var(--rotation-surface); border-color: transparent; }
        .after-apply:empty { display: none; }
        .scroll > #manager-rotation { margin-bottom: 12px; }
        .scroll:has(> #manager-rotation) { overflow-anchor: none; }
        .rotation-edit > .taglist { margin: 0; }
        .builder { --member-green: color-mix(in srgb, #2e7d32 75%, var(--primary-text-color)); }
        .membership { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 16px; margin-bottom: 18px; }
        .member { display: flex; align-items: center; gap: 8px; font-size: 15px; line-height: 1.3; }
        .membership .member { flex: 1 1 300px; }
        .member > :last-child { min-width: 0; overflow-wrap: anywhere; }
        .member-when { margin-inline-end: 2px; padding: 1px 6px; border: 1px solid var(--divider-color); border-radius: 6px; font-size: 13px; }
        .member-when.next { border: 1px dashed currentColor; color: var(--rotation-blue); }
        .member-mark { flex: none; display: grid; place-items: center; width: 22px; height: 22px; border-radius: 50%; border: 2px solid currentColor; box-sizing: border-box; font-size: 12px; font-weight: 700; }
        .member.in .member-mark { background: var(--member-green); border-color: var(--member-green); color: var(--rotation-surface); }
        .membership:has(> .pill) .member { flex: 0 1 auto; }
        .membership > .pill { display: inline-flex; align-items: center; justify-content: center; gap: 5px; max-width: 100%; box-sizing: border-box; white-space: nowrap; }
        .this-photo { display: flex; align-items: center; gap: 8px; }
        .this-photo .pill { line-height: 1; }
        .builder .this-photo .on { border: 2px solid currentColor; }
        .match { flex: none; padding: 1px 6px; border: 1px solid currentColor; border-radius: 999px; font-size: 11px; font-weight: 700; color: var(--member-green); white-space: nowrap; }
        .match.no { color: var(--rotation-red); }
        .group-tab .match { display: inline-block; margin-block: -4px; line-height: 14px; }
        .overlay:has(> .builder) { width: 100vw; box-sizing: border-box; }
        .lib, .panel.window {
          --rotation-padding: 22px;
          --rotation-surface: var(--card-background-color);
          --rotation-muted: var(--secondary-background-color);
          --rotation-blue: var(--primary-color);
          --rotation-red: var(--error-color, #d34539);
          --rotation-blue-tint: var(--rotation-muted);
          --rotation-red-tint: var(--rotation-muted);
        }
        .panel.window.builder { padding: 16px 0 20px; font-size: 14px; }
        @supports (color: color-mix(in srgb, red, blue)) {
          .lib, .panel.window {
            --rotation-blue: color-mix(in srgb, var(--primary-color) 68%, var(--primary-text-color));
            --rotation-red: color-mix(in srgb, #d34539 65%, var(--primary-text-color));
            --rotation-blue-tint: color-mix(in srgb, var(--rotation-blue) 11%, var(--rotation-surface));
            --rotation-red-tint: color-mix(in srgb, var(--rotation-red) 10%, var(--rotation-surface));
          }
        }
        :is(.builder, .manager-pane) :is(h2, h3, h4, p) { margin: 0; }
        :is(.builder, .manager-pane) h2, .builder .settings-head { font-size: 19px; line-height: 1.2; font-weight: 700; }
        .builder h3 { font-size: 15px; line-height: 1.2; }
        .builder h4 { font-size: 13px; }
        :is(.builder, .manager-pane) .pill { min-height: 40px; padding: 0 10px; border-radius: 8px; font: inherit;
          font-weight: 650; font-size: 13px; color: var(--rotation-blue); }
        :is(.builder, .manager-pane) .quiet { border-color: transparent; color: inherit; }
        :is(.builder, .manager-pane) .danger { color: var(--rotation-red); }
        :is(.builder, .manager-pane) .quiet svg { width: 14px; height: 14px; margin-inline-end: 3px; vertical-align: -2px;
          fill: none; stroke: currentColor; stroke-width: 1.7; }
        :is(.builder, .manager-pane) .pill:hover:not(:disabled, .primary), .group-tab:hover { background: var(--rotation-muted); }
        :is(.builder, .manager-pane) :is(button, summary, input, select):focus-visible { outline: 2px solid var(--rotation-blue); outline-offset: 1px; }
        .builder :is(.manager-sections, .manager-overflow) { display: none; }
        .manager-head { padding-bottom: 8px; margin: 0; min-height: 40px; }
        .manager-head strong { font-size: 21px; }
        .manager-tools, .manager-disclosures, .conditions-head, .manager-find, .manager-actions, .now-playing,
        .saved-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
        .manager-tools { padding: 12px var(--dlg-pad, 8px) 16px; justify-content: space-between; }
        .manager-context { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; line-height: 1.15; }
        .manager-status, .manager-hint { font-size: 13px; color: var(--secondary-text-color); }
        .save-link { padding: 0; border: 0; background: none; color: var(--rotation-blue); font: inherit;
          font-weight: 650; text-decoration: underline; cursor: pointer; }
        .manager-disclosures { flex: none; }
        .manager-disclosures [aria-expanded="true"] { background: var(--rotation-muted); border-color: var(--rotation-blue); }
        /* No vertical padding: a sticky line reaches the top of the body. The gaps are in the content. */
        .bgrid.scroll { padding-block: 0; padding-inline: max(0px, calc(var(--dlg-pad, 8px) - var(--dlg-sbw, 0px))); overflow-anchor: none; }
        .manager-groups { padding-block: 2px 10px; }
        .manager-pane { margin-bottom: 18px; padding: 14px 16px; border: 1px solid var(--divider-color); border-radius: 10px; }
        .manager-hint { line-height: 1.3; }
        .builder p.manager-hint { margin-top: 2px; }
        .manager-group { margin-bottom: 18px; }
        /* "+" stands after the last tab, outside the strip: it stays in view while the tabs scroll. */
        .group-bar { display: flex; align-items: center; min-width: 0; border-bottom: 1px solid var(--divider-color); }
        .group-strip { flex: 0 1 auto; min-width: 0; overflow-x: auto; overscroll-behavior-inline: contain; scrollbar-width: thin; }
        /* Chrome up to 119 knows only the prefixed mask. */
        .group-strip.fade-l { -webkit-mask-image: linear-gradient(90deg, #0000, #000 32px); mask-image: linear-gradient(90deg, #0000, #000 32px); }
        .group-strip.fade-r { -webkit-mask-image: linear-gradient(270deg, #0000, #000 32px); mask-image: linear-gradient(270deg, #0000, #000 32px); }
        .group-strip.fade-l.fade-r { -webkit-mask-image: linear-gradient(90deg, #0000, #000 32px, #000 calc(100% - 32px), #0000); mask-image: linear-gradient(90deg, #0000, #000 32px, #000 calc(100% - 32px), #0000); }
        .group-tabs { display: flex; align-items: stretch; gap: 4px; }
        .group-tab { display: grid; grid-template-columns: minmax(0, 1fr); flex: none; gap: 4px; max-width: 190px; min-height: 52px;
          padding: 5px 14px 6px; text-align: start; border: 0; border-radius: 8px 8px 0 0; border-bottom: 3px solid transparent;
          background: transparent; color: var(--secondary-text-color); font: inherit; white-space: nowrap; cursor: pointer; }
        .tab-sub { display: flex; gap: 4px; font-size: 12px; }
        .tab-tags { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
        .tab-count { flex: none; font-variant-numeric: tabular-nums; }
        /* Above 900 px a mark has its words: "Group N" with them stays whole, in a wider tab if
           needed. The tags and the count keep a normal tab's inner width: 190 px less 2 x 14 px. */
        @media not all and (max-width: 900px) {
          .group-tab:has(.match) { max-width: none; }
          .group-tab:has(.match) .tab-sub { max-width: 162px; }
        }
        .group-add { flex: none; display: grid; place-items: center; width: 44px; height: 44px; margin-inline-start: 6px; padding: 0; border: 0;
          border-radius: 10px; background: none; color: var(--rotation-blue); font: inherit; font-size: 24px; line-height: 1; cursor: pointer; }
        .group-add:hover { background: var(--rotation-muted); }
        .group-tab[aria-selected="true"] { color: var(--rotation-blue); border-color: currentColor; background: var(--rotation-muted); }
        .builder .group-tab:focus-visible { outline-offset: -3px; }
        .group-conditions { box-sizing: border-box; margin-top: 10px; border: 1px solid var(--divider-color); border-radius: 10px; }
        .conditions-head { justify-content: space-between; padding: 6px 14px; }
        .condition-columns { display: grid; grid-template-columns: 2fr 1fr; border-top: 1px solid var(--divider-color); }
        .condition-columns > div { min-width: 0; padding: 9px 14px 11px; }
        /* Not "div + div": that restyles every tag row when a part of the window is replaced. */
        .condition-columns > div:last-child { border-inline-start: 1px solid var(--divider-color); }
        .condition-columns h4 { color: var(--rotation-blue); margin-bottom: 4px; }
        .condition-columns > div:last-child h4 { color: var(--rotation-red); }
        .condition-columns h4 small { color: var(--secondary-text-color); font-size: 12px; font-weight: 400; }
        .add-term { display: inline-flex; align-items: center; justify-content: center; gap: 4px; min-height: 36px; padding: 0 12px;
          border: 1px dashed currentColor; border-radius: 999px; background: none; color: var(--rotation-blue); font: inherit;
          font-size: 13px; font-weight: 650; cursor: pointer; }
        .condition-columns > div:last-child .add-term { color: var(--rotation-red); }
        .add-term[aria-expanded="true"] { border-style: solid; background: var(--rotation-blue-tint); }
        .condition-columns > div:last-child .add-term[aria-expanded="true"] { background: var(--rotation-red-tint); }
        .group-math { padding: 8px 14px; border-top: 1px solid var(--divider-color); color: var(--secondary-text-color);
          font-variant-numeric: tabular-nums; }
        .group-math b { color: var(--primary-text-color); }
        .active-terms { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
        .term-chip { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; padding: 6px 10px;
          border: 0; border-radius: 999px; color: inherit; background: var(--rotation-muted); overflow-wrap: anywhere;
          min-height: 32px; font: inherit; font-size: 13px; cursor: pointer; }
        .term-chip span { color: var(--secondary-text-color); font-size: 15px; line-height: 1; }
        .singles { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px; margin-bottom: 18px; }
        .singles[hidden] { display: none; }
        .singles-head { display: flex; flex-wrap: wrap; align-items: center; gap: 2px 8px; }
        .singles-head h2 { font-size: 17px; }
        .singles-row { display: grid; grid-template-columns: 116px minmax(0, 1fr); gap: 8px 12px; }
        .singles-row h3 { align-self: start; box-sizing: border-box; min-height: 46px; display: grid; grid-template-columns: auto 1fr; align-content: center; align-items: center; gap: 2px 6px; font-size: 13px; color: var(--rotation-blue); }
        .singles-row.exc h3 { color: var(--rotation-red); }
        .singles-row h3 .c { justify-self: start; padding: 1px 7px; border-radius: 999px; background: var(--rotation-muted); font-size: 12px; font-variant-numeric: tabular-nums; }
        .singles-row h3 small { grid-column: 1 / -1; font-size: 12px; font-weight: 400; color: var(--secondary-text-color); }
        .singles-list { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }
        .single { display: flex; box-sizing: border-box; min-width: 0; max-width: 100%; border: 1px solid var(--divider-color); border-radius: 10px; background: var(--card-background-color); }
        .single.pending { border: 1px dashed var(--rotation-blue); }
        .single.own { outline: 2px solid var(--secondary-text-color); outline-offset: -1px; }
        .single-open { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 44px; padding: 0 6px 0 0; border: 0; border-radius: 9px 0 0 9px; background: none; color: inherit; font: inherit; text-align: start; }
        button.single-open { cursor: pointer; }
        button.single-open:hover code { text-decoration: underline; }
        .single :is(img, .noimg) { flex: none; width: 60px; height: 44px; object-fit: cover; border-radius: 9px 0 0 9px; }
        .single .noimg { display: grid; place-items: center; background: var(--rotation-muted); color: var(--secondary-text-color); font-size: 18px; font-weight: 700; }
        .single-id { display: grid; min-width: 0; line-height: 1.25; }
        .single code { font: 12px monospace; }
        .single small { overflow: hidden; text-overflow: ellipsis; font-size: 11px; color: var(--secondary-text-color); white-space: nowrap; }
        .single.pending small { color: var(--rotation-blue); }
        .single.removed img { opacity: .4; }
        .single.removed code { text-decoration: line-through; color: var(--secondary-text-color); }
        .single-x { flex: none; display: grid; place-items: center; width: 44px; min-height: 44px; padding: 0; border: 0; border-inline-start: 1px solid var(--divider-color); border-radius: 0 9px 9px 0; background: none; color: var(--secondary-text-color); font: inherit; font-size: 18px; cursor: pointer; }
        .single-x:hover { background: var(--rotation-muted); }
        .builder .single button:focus-visible { outline-offset: -3px; }
        .builder .singles-more { min-height: 46px; }
        .singles .singles-more.phone-only { display: none; }
        .singles .exboth { text-align: start; }
        .remove-group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 14px;
          border-top: 1px solid var(--divider-color); background: var(--rotation-red-tint); }
        .remove-group strong { flex: 1 1 auto; }
        .manager-find { margin-bottom: 8px; }
        .manager-find h2 { font-size: 17px; }
        .taglist { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 12px; }
        /* The rows of the tag view and the photo. One outside the view is not laid out. */
        .taglist .brow { min-width: 0; align-items: stretch; gap: 0; font-size: 14px; content-visibility: auto; contain-intrinsic-size: auto 44px;
          border: 1px solid var(--divider-color); border-radius: 10px; background: var(--card-background-color); }
        .taglist .bt { display: flex; align-items: center; gap: 6px; flex: 1; min-width: 0; padding: 6px 10px;
          border: 0; border-radius: 9px 0 0 9px; background: transparent; color: inherit; font: inherit; text-align: start; cursor: pointer; }
        .taglist .bt:hover .tag-name { text-decoration: underline; }
        .tag-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .taglist .c { flex: none; padding: 2px 6px; border-radius: 999px; background: var(--secondary-background-color);
          font-variant-numeric: tabular-nums; }
        .taglist .b { display: flex; align-items: center; justify-content: center; gap: 4px;
          flex: none; width: 78px; height: auto; min-height: 44px; padding: 0; border: 0; border-radius: 0;
          border-inline-start: 1px solid var(--divider-color); color: var(--secondary-text-color); font: inherit; font-size: 12px; }
        .taglist .b span:first-child { font-size: 16px; }
        .taglist .b.inc { background: var(--rotation-blue-tint); color: var(--rotation-blue); font-weight: 700; }
        .taglist .b.exc { background: var(--rotation-red-tint); color: var(--rotation-red); font-weight: 700; }
        .taglist .b:last-child { border-radius: 0 9px 9px 0; }
        .builder .taglist button:focus-visible { outline-offset: -3px; }
        .builder .rotation-draft { display: grid; grid-template-columns: minmax(0, 1fr) auto;
          align-items: center; gap: 0 12px; flex: 0 0 auto; padding: 12px var(--dlg-pad, 8px) 0; }
        /* The tags of a section. Their controls stay at the top while the tags scroll. */
        .tag-picker { margin-bottom: 8px; padding: 0 14px 12px; border-radius: 10px; background: var(--rotation-muted); outline: 0; }
        .picker-stick { position: sticky; top: 0; z-index: 1; display: flex; flex-direction: column; gap: 8px;
          padding: 12px 0 8px; background: var(--rotation-muted); }
        .picker-head { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
        .picker-title { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; min-width: 0; }
        .picker-title h3 { color: var(--rotation-blue); }
        .tag-picker.exc .picker-title h3 { color: var(--rotation-red); }
        .picker-count { flex: 1 1 auto; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
        .picker-count b { color: var(--primary-text-color); }
        .manager-search { flex: 1 1 160px; box-sizing: border-box; min-width: 0; max-width: 300px; min-height: 40px; padding: 0 12px;
          border: 1px solid var(--divider-color); border-radius: 8px; color: inherit; background: var(--rotation-surface); font: inherit; }
        .picker-chosen { align-items: center; gap: 6px; }
        .picker-chosen .term-chip { background: var(--rotation-surface); }
        .picker-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; font-size: 13px; }
        :is(.picker-signs, .picker-which, .picker-order) { display: inline-flex; gap: 2px; padding: 2px;
          border: 1px solid var(--divider-color); border-radius: 8px; background: var(--rotation-surface); }
        :is(.picker-signs, .picker-which, .picker-order) button { min-height: 32px; padding: 0 12px; border: 0; border-radius: 6px;
          background: transparent; color: inherit; font: inherit; font-size: 13px; cursor: pointer; }
        :is(.picker-signs, .picker-which, .picker-order) button[aria-pressed="true"] { background: var(--rotation-blue-tint);
          color: var(--rotation-blue); font-weight: 650; }
        .picker-bar button:disabled { color: var(--secondary-text-color); font-weight: 400; cursor: default; }
        .picker-letters { display: flex; flex: 1 1 auto; flex-wrap: wrap; justify-content: flex-end; }
        .picker-letters button { width: 24px; height: 32px; padding: 0; border: 0; border-radius: 6px; background: none;
          color: var(--rotation-blue); font: inherit; font-weight: 650; cursor: pointer; }
        /* The conditions box shows the sections and their tags; one filter row is enough. */
        .picker-signs, .picker-chosen, .picker-bar.phone-bar { display: none; }
        .tag-picker .taglist { grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 6px; margin-top: 4px; }
        /* A tag outside the view is not laid out: there is one button for every tag.
           Its height is exact: a skipped tag would keep the height of another width,
           shrink when it is laid out, and move the photos below. */
        .taglist .tag-pick { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0;
          box-sizing: border-box; min-height: 38px; height: max(38px, 2.7em); padding: 2px 10px; border: 1px solid var(--divider-color); border-radius: 8px;
          background: var(--rotation-surface); color: inherit; font: inherit; text-align: start; cursor: pointer;
          content-visibility: auto; contain-intrinsic-size: auto 32px; }
        .taglist .tag-pick.on { border-color: var(--rotation-blue); background: var(--rotation-blue-tint); }
        .tag-picker.exc .taglist .tag-pick.on { border-color: var(--rotation-red); background: var(--rotation-red-tint); }
        .taglist .tag-pick.nil { background: none; }
        .tag-pick .tag-name { flex: 0 1 auto; font-weight: 600; }
        .tag-pick.nil .tag-name { color: var(--secondary-text-color); font-weight: 400; }
        .tag-note { flex: none; color: var(--secondary-text-color); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
        .tag-note i { font-style: normal; }
        .tag-note .zero { color: var(--rotation-red); }
        .tag-picker[hidden], .taglist .tag-pick[hidden] { display: none; }
        .picking > .manager-tools, .picking .conditions-head, .picking .group-math { display: none; }
        /* While the tags are open an edit that leaves few photos does not move the
           page: the photos are one window body high. 100cqh needs the size container;
           the window has a definite height at every width. */
        .picking .manager-body { container-type: size; }
        .picking .manager-photos { box-sizing: border-box; min-height: 100cqh; padding-bottom: 12px; }
        /* A focused tag or tile stands below the sticky lines. */
        .tag-pick { scroll-margin-top: calc(var(--stick-h, 170px) + 4px); }
        .manager-grid .tile-open { scroll-margin-top: 56px; }
        /* While the tags are open, a section of the conditions is one row: its name, then its tags. */
        .picking .manager-group { margin-bottom: 10px; }
        .picking .condition-columns { border-top: 0; }
        .picking .condition-columns > div { display: grid; grid-template-columns: auto minmax(0, 1fr); align-items: start; gap: 12px; padding: 7px 12px; }
        .picking .condition-columns h4 { margin: 0; padding-top: 7px; }
        .picking .condition-columns h4 small { display: none; }
        @media not all and (max-width: 900px) {
          .picking .condition-columns { grid-template-columns: 1fr 1fr; }
        }
        .builder .picker-head .primary { background: var(--rotation-blue); color: var(--rotation-surface); border-color: transparent; }
        @media (max-width: 1000px) {
          .picker-letters { display: none; }
        }
        /* The photos of the manager. Their header line stays at the top while they scroll. */
        .photos-head { position: sticky; top: 0; z-index: 2; display: flex; flex-wrap: wrap; align-items: center; gap: 0 20px;
          margin-bottom: 8px; border-bottom: 1px solid var(--divider-color); background: var(--rotation-surface); }
        .photo-scope { display: flex; gap: 4px 20px; min-width: 0; }
        .photo-scope button { min-height: 40px; margin-bottom: -1px; padding: 2px 0 0; border: 0; border-bottom: 3px solid transparent;
          background: none; color: var(--secondary-text-color); font: inherit; font-size: 15px; font-weight: 600; white-space: nowrap;
          font-variant-numeric: tabular-nums; cursor: pointer; }
        .photo-scope button[aria-pressed="true"] { border-bottom-color: var(--rotation-blue); color: var(--primary-text-color); }
        .hand-note { font-size: 13px; }
        span.hand-note { color: var(--secondary-text-color); }
        .photo-jump { min-height: 34px; margin-inline-start: auto; padding: 0 14px; border: 1px solid var(--rotation-blue); border-radius: 17px;
          background: var(--rotation-surface); color: var(--rotation-blue); font: inherit; font-size: 14px; font-weight: 600;
          white-space: nowrap; cursor: pointer; }
        .jump-short { display: none; }
        .manager-grid { grid-template-columns: repeat(auto-fill, minmax(132px, 1fr)); }
        .manager-grid .tile img { aspect-ratio: 16 / 10; }
        .tile.out img { opacity: .35; }
        .tile-out { position: absolute; top: 6px; left: 6px; padding: 2px 7px; border-radius: 6px; background: var(--error-color, #d34539);
          color: #fff; font-size: 12px; font-style: normal; font-weight: 600; pointer-events: none; }
        .tile-tags { overflow: hidden; padding: 4px 8px 5px; color: var(--secondary-text-color); font-size: 12.5px; text-overflow: ellipsis;
          white-space: nowrap; }
        .manager-empty { padding: 28px 16px; border-radius: 10px; background: var(--rotation-muted); color: var(--secondary-text-color);
          text-align: center; }
        .photo-jump[hidden], .manager-empty[hidden] { display: none; }
        /* No "All 0 shown" below the empty state. */
        .manager-empty:not([hidden]) ~ .pageend { display: none; }
        .picking .manager-grid { grid-template-columns: repeat(auto-fill, minmax(112px, 1fr)); gap: 6px; }
        .picking .tile-tags { display: none; }
        .picking .manager-photos .singles { margin: 12px 0 0; }
        .rule-line { display: flex; align-items: center; gap: 6px; min-width: 0; min-height: 40px; }
        /* Lovelace disables text selection on its dashboard root. */
        .rule-text { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
          -webkit-user-select: text; user-select: text; }
        .rule-line .rl-label, .summary-count { flex: none; color: var(--secondary-text-color); font-size: 12px; }
        .rule-line.open { align-items: flex-start; }
        .rule-line.open .rule-text { white-space: normal; overflow-wrap: normal; max-height: 86px; overflow: auto; }
        .rule-line.open .rule-text .rg { display: block; }
        ${RULE_DISPLAY_STYLE}
        .rule-text:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
        .rule-caret { flex: none; display: grid; place-items: center; width: 40px; height: 40px; margin-block: -6px; padding: 0;
          border: 0; border-radius: 8px; background: transparent; color: var(--rotation-blue); cursor: pointer; }
        .rule-caret:hover { background: var(--rotation-muted); }
        .rule-caret[hidden] { display: none; }
        .builder .rotation-draft .row { margin: 0; justify-content: flex-end; }
        .builder .rotation-draft .primary { background: var(--rotation-blue); color: var(--rotation-surface); border-color: transparent; }
        .builder .rotation-draft .primary:disabled { background: var(--rotation-muted); color: var(--secondary-text-color); }
        .builder .draft-feedback { grid-column: 1 / -1; order: 3; overflow-wrap: anywhere; }
        .builder .draft-feedback:not(:empty) { margin-top: 8px; }
        .now-playing { flex-wrap: wrap; margin-top: 8px; }
        .now-playing img { width: 64px; height: 54px; object-fit: cover; border-radius: 8px; }
        .now-picture { flex: 1 1 140px; overflow-wrap: anywhere; }
        .ptile .missing { cursor: grab; }
        .tile:is(:has(.badge.now), .drop)::after { content: ""; position: absolute; inset: 0; border: 3px solid var(--primary-color); border-radius: inherit; pointer-events: none; }
        .tile .pos { flex: 0 0 auto; padding: 1px 6px; border-radius: 999px;
          background: rgba(0,0,0,.55); color: #fff; font-size: 11px; }
        .ptile .handle { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%;
          background: rgba(0,0,0,.55); color: #fff; font-size: 15px; line-height: 26px; text-align: center;
          cursor: grab; touch-action: none; user-select: none; }
        @media (pointer: coarse) {
          .ov, .ptile .handle { position: relative; }
          .ov::after, .ptile .handle::after { content: ""; position: absolute; }
          .ov::after { inset-block: -14px -4px; inset-inline: -4px -14px; }
          .ov.tv::after { inset-inline: -14px -4px; }
          .ptile .handle::after { inset-block: -4px -14px; inset-inline: -14px -4px; }
          .term-chip, .rule-caret, .manager-head :is(.close, .navb), .manager-sections button { position: relative; }
          .term-chip::after, .rule-caret::after, .manager-head .close::after, .manager-head .navb::after, .manager-sections button::after { content: ""; position: absolute; }
          .term-chip::after { inset: -8px -3px; }
          .rule-caret::after { inset: -2px; }
          .manager-head .close::after { inset: -3px -6px; }
          .manager-head .navb::after { inset: -5px; }
          .manager-sections button::after { inset: -5px 0; }
          .picker-stick > .picker-chosen { padding-block: 8px; }
          /* Wrapped chips: rows 8 px apart, so a touch area of 4 px above and below meets no other. */
          .manager-top .active-terms { row-gap: 8px; }
          .manager-top .condition-columns .term-chip { min-height: 36px; }
          .manager-top .condition-columns .term-chip::after { inset: -4px -3px; }
        }
        .missing { aspect-ratio: 1 / 1; display: flex; align-items: center; justify-content: center;
          padding: 6px; font-size: 11px; word-break: break-all; color: var(--secondary-text-color); }
        .sgrid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 16px; margin-top: 14px; }
        .settings-section { min-width: 0; padding: 9px 12px; border: 1px solid var(--divider-color); border-radius: 10px; }
        .settings-section h3 { margin-bottom: 4px; }
        .setting { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 51%); align-items: center;
          gap: 8px; box-sizing: border-box; min-height: 43px; padding: 3px 0; font-size: 13px; }
        .setting + .setting, .setting + .setting-trim { border-top: 1px solid var(--divider-color); }
        .setting .sl { overflow-wrap: anywhere; }
        .setting-control { position: relative; display: flex; min-width: 0; align-items: center; justify-content: flex-end; gap: 4px; }
        .setting :is(select, input[type="number"]) { box-sizing: border-box; width: 100%; min-width: 0; min-height: 34px;
          padding: 4px 8px; border: 1px solid var(--divider-color); border-radius: 6px; color: inherit;
          background: var(--rotation-muted); font: inherit; }
        .setting input[type="range"] { width: 100%; min-width: 0; accent-color: var(--rotation-blue); }
        .setting-control:has(.setting-unit) input { appearance: textfield; padding-inline-end: 48px; }
        .setting-control:has(.setting-unit) input::-webkit-inner-spin-button { appearance: none; }
        .setting-unit { position: absolute; inset-inline-end: 8px; pointer-events: none;
          font-size: 11px; color: var(--secondary-text-color); }
        .setting input[type="checkbox"] { appearance: none; width: 42px; height: 24px; box-sizing: border-box; padding: 2px;
          margin: 0; border: 1px solid var(--divider-color); border-radius: 999px; background: var(--rotation-muted);
          color: var(--secondary-text-color); cursor: pointer; }
        .setting input[type="checkbox"]:checked { background: var(--rotation-blue); color: var(--rotation-surface); }
        .setting input[type="checkbox"]::before { content: ""; display: block; width: 18px; height: 18px;
          border-radius: 50%; background: currentColor; }
        .setting input[type="checkbox"]:checked::before { margin-inline-start: auto; }
        .setting input:disabled, .setting select:disabled { opacity: .55; cursor: default; }
        .setting-trim { display: flex; justify-content: flex-end; padding-top: 6px; }
        .manager-pane .row { justify-content: flex-start; flex-wrap: wrap; margin-bottom: 0; }
        .now-playing .row { margin-block: 0; }
        .panel.window > .manager-pane { flex: none; box-sizing: border-box; max-height: 60%; overflow: auto; margin-bottom: 10px; }
        .saved-head { flex-wrap: wrap; gap: 12px 8px; margin-bottom: 12px; }
        .saved-head > :first-child { flex: 999 1 150px; }
        /* A long name gives way in "Update NAME"; "Save as new…" is never cut. */
        .saved-actions { flex: 1 1 auto; display: flex; gap: 8px; min-width: 0; }
        .saved-actions .pill { flex: 1 0 auto; }
        .saved-actions .on { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .srow { display: flex; align-items: center; gap: 8px; padding: 7px 0; border-top: 1px solid var(--divider-color); }
        .saved-description { flex: 1; min-width: 0; }
        .saved-description > * { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .saved-status { font-size: 13px; color: var(--secondary-text-color); }
        .saved-sign { margin-inline-end: 6px; vertical-align: -1px; fill: none; stroke: var(--success-color, #297d53); stroke-width: 2; }
        .saved-sign.edited { stroke: var(--warning-color, #c77700); fill: var(--warning-color, #c77700); }
        .saved-sign.none { stroke: var(--secondary-text-color); }
        .sdialog { border: 1px solid var(--primary-color); border-radius: 8px; padding: 8px; margin: 4px 0 6px; }
        .sdialog .sd-label { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
        .sdialog input.saved-name { flex: 1; min-width: 140px; font: inherit; padding: 4px 6px;
          border: 1px solid var(--divider-color); border-radius: 6px;
          background: var(--card-background-color); color: var(--primary-text-color); }
        .sdialog .row { justify-content: flex-start; flex-wrap: wrap; margin: 6px 0 0; }
        .saved .warn, .saved .ok { margin: 4px 0; }
        .saved-apply { flex: none; }
        .saved-apply svg { width: 16px; height: 16px; vertical-align: -3px; margin-inline-end: 4px; }
        .manager-overflow { flex: none; position: relative; }
        .manager-overflow summary { display: grid; place-items: center; width: 44px; height: 44px;
          list-style: none; cursor: pointer; border-radius: 8px; }
        .manager-overflow summary svg { width: 18px; height: 18px; fill: currentColor; }
        .manager-overflow summary::-webkit-details-marker { display: none; }
        .manager-menu { position: absolute; inset-inline-end: 0; z-index: 3; display: grid; min-width: max-content;
          padding: 4px; border: 1px solid var(--divider-color); border-radius: 8px; box-shadow: 0 4px 12px #0004;
          background: var(--rotation-surface); }
        .manager-menu .pill { text-align: start; }
        @media (max-width: 900px) {
          .panel.window.builder { --rotation-padding: 22px; width: min(100%, calc(100vw - 48px)); padding: 0; }
          :is(.builder, .manager-pane) :is(.wide-only, .manager-disclosures, .manager-actions) { display: none; }
          .builder .manager-overflow { display: block; }
          :is(.builder, .manager-pane) .pill { min-height: 44px; }
          .manager-head { display: grid; grid-template-columns: 36px 36px 1fr 36px 36px;
            padding: 6px var(--dlg-pad, 8px); min-height: 44px; gap: 8px; }
          .manager-head strong { text-align: center; font-size: 20px; }
          .manager-head .navb { border: 0; border-radius: 8px; height: 44px; }
          .manager-head .close { grid-column: 5; min-height: 44px; }
          .manager-tools { padding: 8px var(--dlg-pad, 8px) 10px; border-bottom: 1px solid var(--divider-color); }
          .manager-context { font-size: 13px; }
          .builder .manager-sections { flex: 0 0 54%; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
            padding: 3px; border: 1px solid var(--divider-color); border-radius: 10px;
            background: var(--rotation-muted); }
          .manager-sections button { min-height: 36px; padding: 0 2px; border: 1px solid transparent;
            border-radius: 8px; background: transparent; color: var(--secondary-text-color);
            font: inherit; font-size: 13px; font-weight: 700; cursor: pointer; }
          .manager-sections button[aria-pressed="true"] { border-color: var(--divider-color);
            background: var(--rotation-surface); color: var(--rotation-blue); }
          .manager-groups { padding-block: 10px; }
          .manager-body:not([data-pane="groups"]) .manager-groups { display: none; }
          .builder .manager-pane { margin: 0; padding: 0; border: 0; }
          .manager-body > .manager-pane { padding-block: 10px; }
          .manager-group, .membership { margin-bottom: 12px; }
          .singles { margin-bottom: 12px; }
          .singles-head h2 { font-size: 19px; }
          .membership > .pill { flex: 1 0 100%; min-height: 44px; }
          .light .rotation-bar { margin-top: 12px; }
          .group-tab .match { padding: 0 3px; }
          .group-tab[aria-selected="true"] { background: var(--rotation-blue-tint); }
          .group-conditions { margin-top: 8px; }
          .conditions-head { padding: 0 0 0 10px; }
          .condition-columns { grid-template-columns: minmax(0, 1fr); }
          .condition-columns > div { padding: 5px 10px 6px; }
          .term-chip { min-height: 28px; }
          .condition-columns > div:last-child { border-inline-start: 0; border-top: 1px solid var(--divider-color); }
          /* The section switch and the chosen tags stand in the tag controls, not in the conditions box. */
          .picking .group-conditions, .picking .picker-title h3 { display: none; }
          .picker-signs { display: inline-flex; }
          /* Title, search and Done in one row; below it the count and the chosen tags. */
          .picker-stick { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 8px 12px; }
          .picker-head { display: contents; }
          .picker-title { grid-area: 1 / 1; }
          .manager-search { grid-area: 1 / 2; width: 100%; max-width: none; }
          .picker-head .pill { grid-area: 1 / 3; }
          .picker-count { grid-area: 2 / 1; }
          /* One row that scrolls sideways. The padding holds the chips' focus ring. */
          .picker-chosen { grid-area: 2 / 2 / 3 / 4; display: flex; flex-wrap: nowrap; overflow-x: auto; min-width: 0; min-height: 30px; padding: 3px; scrollbar-width: none; }
          /* Chrome up to 120 does not know scrollbar-width. */
          .picker-chosen::-webkit-scrollbar { display: none; }
          .picker-chosen .term-chip { flex: none; max-width: none; white-space: nowrap; }
          .picker-bar.wide-bar { grid-area: 3 / 1 / 4 / 4; }
          .tag-picker .taglist { grid-template-columns: repeat(auto-fill, minmax(176px, 1fr)); }
          .manager-find { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px 8px; }
          .manager-find h2 { font-size: 19px; }
          .taglist { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 10px; }
          .taglist .b { width: 44px; }
          .taglist .b span:first-child { font-size: 22px; line-height: 1; }
          .builder .rotation-draft { display: flex; flex-direction: column; align-items: stretch; gap: 0;
            padding: 4px var(--dlg-pad, 8px) max(8px, env(safe-area-inset-bottom)); }
          .rule-line .rl-label { font-weight: 650; }
          .summary-count { margin-inline-start: auto; padding: 2px 7px; border-radius: 999px; background: var(--rotation-muted); }
          /* The open rule takes a row of its own, below the label, the count and the caret. */
          .rule-line.open { flex-wrap: wrap; row-gap: 0; }
          .rule-line.open .rule-text { order: 5; flex: 1 0 100%; max-height: 64px; }
          /* 6 px: more than the 2 px that the caret's touch area reaches out. */
          .builder .rotation-draft .row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); margin-top: 6px; }
          .sgrid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          .setting { grid-template-columns: minmax(0, 1fr) min(48%, 144px); }
          .settings-section[data-setting-section="Cache"] { grid-column: 1 / -1; }
          .setting-trim .pill { width: 100%; }
          .saved-head { min-height: 44px; }
          .srow { padding: 8px 0; gap: 4px; }
          .srow:last-child { padding-bottom: 0; }
          .srow .pill { flex: none; width: 44px; padding: 0; }
          .manager-pane .srow .quiet { border-color: var(--divider-color); }
          .srow .quiet svg { width: 20px; height: 20px; margin: 0; vertical-align: middle; }
          .sdialog { padding: 12px; margin: 0 0 12px; }
          .sdialog .sd-label { gap: 8px; }
          .sdialog input.saved-name { min-height: 44px; padding: 0 12px; flex-basis: 100%; box-sizing: border-box; }
          .sdialog .row { margin-top: 12px; gap: 8px; }
          .sdialog .pill { flex: 1 1 0; }
          :is(.builder, .manager-pane) .saved-apply { width: 44px; background: var(--rotation-blue-tint); border-color: transparent; }
          .saved-apply svg { margin: 0; width: 22px; height: 22px; }
        }
        /* A low window, such as a phone on its side: the tags need the height. */
        @media (max-width: 900px) and (max-height: 500px) {
          .picking .group-bar, .picking .rotation-draft .row { display: none; }
          .picker-bar.wide-bar { display: none; }
          .picker-bar.phone-bar { display: flex; }
        }
        @media (max-width: 600px) {
          .group-tab { max-width: 150px; padding-inline: 10px; }
          .panel.window.builder { --rotation-padding: 16px; width: 100%; height: 100%; height: 100dvh;
            max-height: 100%; border-radius: 0; }
          .overlay:has(> .builder) { padding: 0; }
          .manager-head { grid-template-columns: 38px 38px 1fr 38px 38px; gap: 8px; }
          .manager-head strong { font-size: 18px; white-space: nowrap; }
          .manager-tools { display: grid; grid-template-columns: minmax(0, 1fr); gap: 8px;
            padding: 8px var(--dlg-pad, 8px) 10px; }
          .scroll > #manager-rotation { padding: 12px 0; }
          .panel.window.light { padding-bottom: 0; }
          .light > .scroll { padding-bottom: 12px; }
          .panel.window.light .scroll { --photo-h: max(56.25cqw, 100cqh - 84px); }
          .panel.window.light .scroll:has(.croprow) { --photo-h: max(56.25cqw, 100cqh - 132px); }
          .light .rotation-bar.changed { bottom: -12px; margin-bottom: -12px; padding-bottom: calc(12px + var(--bar-lift, 0px)); }
          .this-photo { flex: 1 0 100%; display: grid; grid-template-columns: auto minmax(0, 1fr) minmax(0, 1fr); }
          .taglist, .sgrid { grid-template-columns: minmax(0, 1fr); }
          .singles-row { grid-template-columns: minmax(0, 1fr); gap: 4px; }
          .singles-row h3 { min-height: 0; display: flex; }
          .singles-list { display: grid; grid-template-columns: minmax(0, 1fr); gap: 6px; }
          .singles-list.cut .single:nth-child(n+4) { display: none; }
          .singles .singles-more.phone-only { display: block; }
          .single-open { flex: 1; gap: 6px; padding-inline-end: 2px; }
          .single :is(img, .noimg) { width: 46px; }
          .add-word { display: none; }
          .add-term { min-width: 44px; font-size: 18px; }
          .tag-picker .taglist { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          /* One row per section of the manager's conditions. */
          .manager-top .condition-columns > div { display: grid; grid-template-columns: 82px minmax(0, 1fr); align-items: start; gap: 8px; padding: 8px 12px; }
          .manager-top .condition-columns h4 { margin: 0; padding-top: 8px; }
          .manager-top .condition-columns h4 small { display: none; }
          .group-math { padding: 7px 12px; }
          /* Open tags: the tags and the photos take the width; Done brings the rest back. */
          .picking .group-bar, .picking .group-conditions, .picking .rotation-draft .row { display: none; }
          .picking .manager-group { margin: 0; }
          .picking .rotation-draft { padding-block: 2px max(6px, env(safe-area-inset-bottom)); }
          .tag-picker { padding: 0 8px 8px; }
          .picker-stick { gap: 6px 8px; padding: 8px 0 6px; }
          .picker-title { grid-area: 1 / 1 / 2 / 3; }
          .picker-signs { display: flex; flex: 1 1 100%; }
          .picker-signs button { flex: 1; min-height: 38px; padding: 0 6px; }
          .manager-search { grid-area: 2 / 1 / 3 / 4; min-height: 44px; font-size: 16px; }
          .picker-count { grid-area: 3 / 1; }
          .picker-chosen { grid-area: 3 / 2 / 4 / 4; }
          /* The filter row is below the sticky controls, so it scrolls away. */
          .picker-bar.wide-bar { display: none; }
          .picker-bar.phone-bar { display: flex; gap: 6px; padding: 2px 0 6px; }
          .picker-bar button { min-height: 38px; }
          .picker-bar :is(.picker-which, .picker-order) button { padding: 0 8px; }
          .photos-head { gap: 0 14px; }
          .photo-scope { gap: 14px; }
          .photo-scope button { min-height: 44px; font-size: 14px; }
          .hand-note { display: none; }
          .photo-jump { min-height: 38px; padding: 0 10px; font-size: 13px; }
          .jump-word { display: none; }
          .jump-short { display: inline; }
          .manager-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
          .picking .manager-grid { grid-template-columns: repeat(auto-fill, minmax(76px, 1fr)); gap: 5px; }
          /* The note stands below the name. */
          .taglist .tag-pick { display: grid; align-content: center; justify-content: stretch; gap: 0;
            min-height: 46px; height: max(46px, 3.25em); padding: 2px 10px; border: 1px solid var(--divider-color); box-sizing: border-box; line-height: 1.25;
            content-visibility: auto; contain-intrinsic-size: auto 40px; }
          /* An edit makes the label and the count long: the label takes a row, so the rule keeps a width. */
          .rule-line[data-edited] { flex-wrap: wrap; row-gap: 0; }
          .rule-line[data-edited] .rl-label { flex: 1 0 100%; }
          .rule-line[data-edited]:not(.open) .rule-text { flex: 1 1 0; }
          /* The caret may reach up into the label, never down to Discard and Apply. */
          .rule-line[data-edited] .rule-caret { margin-bottom: 0; }
        }
        @media (max-width: 600px) and (max-height: 700px) {
          .group-math { display: none; }
        }
        /* The title of the manager stands whole from 360 px on. */
        @media (max-width: 400px) {
          .manager-head strong { font-size: 16px; }
          .photos-head, .photo-scope { gap: 10px; }
          .photo-scope button { font-size: 13px; }
          .photo-jump { padding: 0 8px; }
        }
      </style>`;

class FrameCuratorCard extends HTMLElement {
  // The built-in views' keys are not possible tag names (tags never contain
  // a NUL), so tags literally named "all" or "fav" open their own grids.
  static ALL_VIEW = "\u0000all";
  static FAV_VIEW = "\u0000fav";
  static ROTATION_VIEW = "\u0000rotation";
  static MANAGER_PANELS = [
    ["saved", "Saved rotations", "Saved"],
    ["playback", "Playback", "Playback"],
    ["settings", "Frame settings", "Frame"],
  ];
  // The integration's TvAsleepError text (api.TV_ASLEEP_MESSAGE).
  static TV_ASLEEP = "The TV is asleep or off the network";
  static TV_ASLEEP_HELP = `${FrameCuratorCard.TV_ASLEEP}. Turn it on and check its network connection.`;
  static SORTS = [
    ["newest", "Newest first"],
    ["oldest", "Oldest first"],
    ["name", "Name A–Z"],
    ["recent", "Recently shown on this frame"],
    ["least", "Least recently shown"],
    ["favs", "Favorites first"],
  ];
  static PREVIEW_SIZES = [["s", "Small", "S"], ["m", "Medium", "M"], ["l", "Large", "L"]];
  // The size chosen on this page, by storage key (one per user), shared by its cards.
  static _previewSizes = new Map();
  static popupGapForScrollbar = popupGapForScrollbar;
  // 2.1.0 open-from-another-card: the connected cards, and the ll-custom
  // events one of them has claimed (an event, not its detail: HA passes the
  // same action config object on every tap).
  static _cards = new Set();
  static _claimed = new WeakSet();
  static _keyWindows = new Set();
  // Header icons as SVG (Material Design Icons: cog, refresh) so both render
  // at one size; text glyphs differ per font. Constants, no user data.
  static ICON_SETTINGS = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path fill="currentColor" d="M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z"/></svg>';
  // 3.4.0 window Back and Forward (MDI arrow-left, arrow-right).
  static ICON_BACK = ICON_BACK_SVG;
  static ICON_FORWARD = ICON_FORWARD_SVG;
  static ICON_UNDO = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M12.5,8C9.85,8 7.45,9 5.6,10.6L2,7V16H11L7.38,12.38C8.77,11.22 10.54,10.5 12.5,10.5C16.04,10.5 19.05,12.81 20.1,16L22.47,15.22C21.08,11.03 17.15,8 12.5,8Z"/></svg>';
  // Drawn, not typed: a sign from a font sits at another height in every font.
  static ICON_CARET = '<svg class="caret" viewBox="0 0 10 6" width="9" height="5" aria-hidden="true"><path fill="currentColor" d="M0 0h10L5 6z"/></svg>';
  static ICON_CLOSE = ICON_CLOSE_SVG;
  static ICON_TV = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" fill-rule="evenodd" d="M4 4H20V20H4ZM6 6V18H18V6ZM8 8H16V16H8Z"/></svg>';
  static ICON_PLAY_NEXT = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" d="M5 19h4a4 4 0 0 0 4-4V5M8 10l5-5 5 5"/></svg>';
  static ICON_TO_END = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>';
  static ICON_HEART = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path stroke="currentColor" stroke-width="2" d="M12 20.3C6 15.6 3 12.4 3 8.6a4.6 4.6 0 0 1 9-1.7 4.6 4.6 0 0 1 9 1.7c0 3.8-3 7-9 11.7Z"/></svg>';
  static ICON_PREVIOUS = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="M6,18V6H8V18H6M9.5,12L18,6V18L9.5,12Z"/></svg>';
  static ICON_NEXT = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="M16,18H18V6H16M6,18L14.5,12L6,6V18Z"/></svg>';
  static ICON_SHUFFLE = '<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path fill="currentColor" d="M17,3L22.25,7.5L17,12L22.25,16.5L17,21V18H14.26L11.44,15.18L13.56,13.06L15.5,15H17V12L17,9H15.5L6.5,18H2V15H5.26L14.26,6H17V3M2,6H6.5L9.32,8.82L7.2,10.94L5.26,9H2V6Z"/></svg>';

  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = null;
    this._index = null;
    this._error = null;
    this._configError = null;
    this._frames = null;      // the integration's frame list, once fetched
    this._frame = null;       // { entry_id, title, media_player } this card is pinned to
    this._frameScope = { entryId: null }; // survives rediscovery of the same entry
    this._entities = {};      // unique-ID suffix -> entity_id, plus library_sync
    this._entitiesFor = null; // entry_id the entities were resolved for
    this._entityRetryStep = 0;
    this._detachEpoch = 0;
    // History entries: {kind: "grid", view, visible, scrollTop}, {kind: "picture", id, list}
    // or {kind: "builder", scrollTop}. _view, _lightbox and _builder follow `cur`.
    this._nav = { back: [], fwd: [], cur: null };
    this._histGuard = false;  // a browser history entry catches its back button
    this._backPending = false; // our own history.back() has not run yet
    this._shownEntry = null;  // the entry the window's DOM shows
    // The user's place in Manage Rotation (see _fitManager).
    this._inPhotos = null;    // how far into the photos, while the tags are open
    this._boxHeight = 0;      // the conditions box; it does not shrink while they are open
    this._fitWidth = 0;       // the body width that the place was measured at
    this._managerBefore = null; // the place before a repaint
    this._view = null;        // null | ALL_VIEW | FAV_VIEW | ROTATION_VIEW | tag name
    this._tagFilter = "";
    this._libScope = "all";
    this._tagSorts = new Map();
    this._builder = false;
    // The draft rule text (`_items`, see _loadDraft) is the source of truth.
    // The groups and picture exceptions (pids, no "#") are derived from it.
    this._items = null;
    this._loadedDraftItems = null;
    this._groups = [emptyRuleGroup()];
    this._groupAt = [0];
    this._group = 0;
    this._pidInc = new Set();
    this._pidExc = new Set();
    this._retryStep = 0;
    this._retryAt = 0;
    this._builderLoaded = false;
    this._lightbox = null;
    this._scroll = { view: 0, builder: 0, light: 0 };
    this._scrollView = null;
    this._visible = 60;
    this._loadedAt = 0;
    this._indexReads = 0;
    this._successfulIndexRead = 0;
    this._applying = false;
    this._applyError = "";
    this._applyOk = "";
    this._detached = false;
    this._refreshTimer = null;
    this._refreshKind = null;
    this._refreshDelay = 1500;
    this._imageRefreshAt = 0;
    this._status = "";
    this._loading = false;
    this._loadAgain = false;
    this._loadPromise = null;
    this._lastOpenAction = null;
    this._lastRule = null;
    this._ruleEchoes = [];
    this._appliedRuleOverride = null;
    this._ruleAwaitingIndex = null;
    this._watched = {};       // watched entity key -> last state signature
    this._settingsSig = null; // ⚙ panel state signature at the last render
    this._settingsStale = false; // a re-render waits for the edited control
    this._drag = null;        // { name } while a playlist tile is dragged
    this._cropEdit = null;    // { id, window } unsaved crop in the photo popup
    this._cropDrag = null;    // the crop window being dragged
    this._photoTags = null;   // tag draft for the open photo
    // 3.4.0 saved rotations (one list per Home Assistant), in the builder.
    this._saved = null;       // [{name, rule}] once fetched
    this._savedError = "";
    this._savedOk = "";
    this._savedBusy = false;
    this._savedLoad = null;   // the list request in flight
    this._savedSeq = 0;       // the last saved-rotations request started
    this._savedShown = 0;     // the request whose list _saved shows
    // The in-card dialog: {kind: "save"|"overwrite"|"rename"|"delete",
    // name, value, rule, error, busy}, or null.
    this._savedDialog = null;
  }

  static getStubConfig() {
    return { type: "custom:frame-curator-card" };
  }

  setConfig(config) {
    const clean = { ...(config || {}) };
    for (const key of LEGACY_CONFIG_KEYS) delete clean[key];
    // 2.1.0: "Art Library" by default; `title: ""` (or null) hides the line.
    if (clean.title === undefined) delete clean.title;
    const pageSizeValue = clean.page_size;
    const size = typeof pageSizeValue === "number" || (typeof pageSizeValue === "string" && pageSizeValue.trim())
      ? Number(pageSizeValue) : NaN;
    const pageSize = Number.isFinite(size) ? Math.max(12, Math.min(500, Math.trunc(size))) : 60;
    const next = { title: "Art Library", ...clean, page_size: pageSize };
    const frameChanged = next.frame !== this._config.frame;
    const pageChanged = pageSize !== this._config.page_size;
    if (frameChanged) this._resetFrame();
    this._config = next;
    this._configError = null;
    this._retryStep = 0;
    this._retryAt = 0;
    if (pageChanged && this._view) {
      this._resetPaging();
      this._visible = this._gridEntry(this._view).visible;
    }
    if (frameChanged || (!this._index && !this._loading)) this._load();
    else this._render();
  }

  _resetFrame() {
    this._cancelScheduledRefresh();
    this._imageRefreshAt = 0;
    clearTimeout(this._entityRetryTimer);
    this._entityRetryTimer = null;
    this._entityRetryAt = 0;
    this._entityRetryStep = 0;
    this._frames = null;
    this._frame = null;
    this._frameScope = { entryId: null };
    this._entities = {};
    this._entitiesFor = null;
    this._index = null;
    this._close({ reopening: true });
    this._windowOpener = null;
    this._releaseHistory();
    this._syncScrollLock();
    this._syncWindowKeys();
    this._shownEntry = null;
    this._drag = null;
    this._renderHeld = false;
    this._settingsSig = null;
    this._settingsStale = false;
    this._savedBusy = false;
    this._savedLoad = null;
    this._savedFocus = false;
    this._items = null;
    this._loadedDraftItems = null;
    this._group = 0;
    this._syncDraft();
    this._builderLoaded = false;
    clearTimeout(this._statusTimer);
    this._statusTimer = null;
    this._status = "";
    this._applying = false;
    this._applyError = "";
    this._applyOk = "";
    this._lastRule = null;
    this._ruleEchoes = [];
    this._appliedRuleOverride = null;
    this._ruleAwaitingIndex = null;
    this._watched = {};
  }

  set hass(hass) {
    const previous = this._hass;
    const first = !previous;
    this._hass = hass;
    if (first) this._load();
    if (this._frame && previous) this._watchEntities(previous, hass);
    this._followRule(hass);
    this._watchFreshness(hass);
    this._followSettings();
    // After an HA restart the frame may load after the card: keep retrying,
    // backing off (RETRY_DELAYS) between attempts.
    if (!first && !this._loading && (this._error || this._configError)
        && Date.now() >= this._retryAt) {
      this._load();
    }
  }

  connectedCallback() {
    this._detached = false;
    this._syncScrollLock();
    this._syncWindowKeys();
    // Reattached with the window open: its history entry goes back up,
    // unless the browser's Back already brought ours back on top (a second
    // one would swallow the next Back): _syncHistory adopts it then.
    this._syncHistory();
    this._syncObserver();
    this._syncFitObserver();
    this._syncCustomAction();
    if (this._frame && this._entityRetryStep && this._entityRetryTimer == null
        && this._entityLookup?.frame !== this._frame) {
      this._scheduleEntityRetry(RETRY_DELAYS[this._entityRetryStep - 1]);
    }
    const pendingRefresh = this._refreshTimer === null ? this._refreshKind : null;
    if (pendingRefresh === "library_sync" || (!this._index && !this._loading)) this._load();
    if (pendingRefresh && pendingRefresh !== "library_sync") this._scheduleRefresh(pendingRefresh);
    if (!this._visBound) {
      this._visBound = true;
      this._onVisible = () => {
        if (document.visibilityState === "visible"
            && Date.now() - this._loadedAt > 60000 && !this._loading) {
          this._load();
        }
      };
      document.addEventListener("visibilitychange", this._onVisible);
    }
  }

  disconnectedCallback() {
    if (this._drag?.pointer) this._endDrag();
    this._detached = true;
    this._detachEpoch += 1;
    this._lastOpenAction = null;
    clearTimeout(this._entityRetryTimer);
    this._entityRetryTimer = null;
    clearTimeout(this._cropConfirmTimer);
    this._cropConfirmTimer = null;
    if (this._cropEdit?.savedAction) this._cropEdit = null;
    if (this._refreshKind === "crop") this._cancelScheduledRefresh();
    this._syncScrollLock();
    // Removed with the window open: take our history entry off, so the
    // next browser Back is not swallowed (only if it is still on top).
    this._releaseHistory();
    this._syncWindowKeys();
    this._syncObserver();
    this._syncFitObserver();
    this._syncCustomAction();
    if (this._refreshKind === "library_sync") this._cancelScheduledRefresh({ keepKind: true });
    if (this._visBound && this._onVisible) {
      document.removeEventListener("visibilitychange", this._onVisible);
      this._visBound = false;
    }
  }

  // The rule an entity state stands for. 3.4.0: past 255 characters the
  // state is shortened ("…") and the full_rule attribute holds the whole rule.
  _entityRule(stateObj) {
    const full = stateObj && stateObj.attributes ? stateObj.attributes.full_rule : undefined;
    return typeof full === "string" ? full : stateObj.state;
  }

  // An outside edit of the rule entity reloads the builder's selection and
  // the index; the first sighting and the card's own write do not.
  _followRule(hass) {
    const id = this._entities.rotation_rule;
    const stateObj = id && hass ? hass.states[id] : null;
    if (!stateObj) return;
    const rule = this._entityRule(stateObj);
    if (rule === this._lastRule) return;
    const firstRule = this._lastRule === null;
    this._lastRule = rule;
    this._pruneRuleEchoes();
    const echo = this._ruleEchoes.findIndex((write) => write.rule === rule);
    const pending = this._applying;
    if (pending) pending.ruleUpdates += 1;
    // One update accounts for one write. If it matches an older outstanding
    // write, the pending one can still echo later with the same rule text.
    const pendingEcho = echo === -1 && pending && pending.rule === rule && !pending.echoed;
    if (echo !== -1 || pendingEcho) {
      if (echo !== -1) this._ruleEchoes.splice(echo, 1);
      if (pendingEcho) pending.echoed = true;
      const applied = this._appliedRuleOverride;
      if (applied && applied.rule !== rule) {
        // The same text can also be a new external edit. Keep the draft and
        // applied rule until an index request started after this event confirms it.
        this._appliedRuleOverride = { ...applied, ignoredEcho: rule };
        if (!pendingEcho) this._scheduleRefresh();
      }
      return;
    }
    // An external edit supersedes the applied rule, but outstanding echoes
    // from earlier writes can still arrive after this event.
    this._appliedRuleOverride = null;
    this._ruleAwaitingIndex = null;
    if ((this._ruleEchoes.length || pending) && this._appliedRule() === rule) {
      this._appliedRuleOverride = { rule };
    }
    if (pending) pending.sawExternalRule = true;
    this._builderLoaded = false;
    if (!firstRule && !EMPTY_STATES.includes(rule)) this._scheduleRefresh();
    if (this._builder || this._lightbox || this._galleryExpanded()) {
      this._ensureSelection();
      this._renderDraftControls();
      // The new draft selects its first group.
      if (this._builder) this._revealManagerTab();
    }
  }

  _pruneRuleEchoes() {
    const now = Date.now();
    this._ruleEchoes = this._ruleEchoes.filter((write) => write.until > now);
  }

  // Apply and Switch to both confirm their write against the frame index.
  // Read again if a rule update arrived during the read. The confirmed rule
  // is independent of the entity's delivery order and of the draft.
  async _refreshRuleWrite(request) {
    this._ruleAwaitingIndex = null;
    let ruleUpdates;
    do {
      ruleUpdates = request.ruleUpdates;
      await this._load();
      if (this._applying !== request) return;
    } while (ruleUpdates !== request.ruleUpdates);
    const { rule } = request;
    if (!request.echoed) {
      // Keep the echo even if the index read lost discovery of this entry.
      this._pruneRuleEchoes();
      if (this._ruleEchoes.length >= RULE_ECHO_LIMIT) this._ruleEchoes.shift();
      this._ruleEchoes.push({ rule, until: Date.now() + RULE_ECHO_MS });
    }

    if (!this._frame || this._error) {
      // The service succeeded, but the next successful index read must
      // confirm it. An echo alone does not establish the applied rule.
      this._ruleAwaitingIndex = { rule };
      return;
    }
    if (this._index?.frame?.rule !== rule) return;
    const confirmed = { rule, indexConfirmed: true };
    this._appliedRuleOverride = confirmed;
    return confirmed;
  }

  // The playlist sensor moves on every tick, rule or order change; the
  // library sync sensor after every sync. Either refreshes the index.
  _watchFreshness(hass) {
    if (!hass) return;
    const signatures = {
      playlist: (s) => {
        const a = s.attributes || {};
        // The counts move the tiles' "Cached TV" and "Cached HA" chips.
        // 3.5.0: the saved rotation it follows, and whether the rule was edited.
        return [s.state, a.cursor, a.current, a.rule, a.on_tv_count, a.cached_count,
          a.saved_rotation, a.saved_rotation_edited].join("|");
      },
      library_sync: (s) => {
        const a = s.attributes || {};
        return [s.state, a.last_run, a.items].join("|");
      },
    };
    let refreshKind = null;
    for (const [key, signature] of Object.entries(signatures)) {
      const id = this._entities[key];
      const state = id ? hass.states[id] : null;
      if (!state) continue;
      const value = signature(state);
      if (this._watched[key] === undefined) {
        this._watched[key] = value;
      } else if (this._watched[key] !== value) {
        this._watched[key] = value;
        if (!refreshKind || key === "library_sync") refreshKind = key;
      }
    }
    if (refreshKind) this._scheduleRefresh(refreshKind);
  }

  _scheduleRefresh(kind = "index") {
    // An active load or the next attach can take a ready library refresh.
    if (this._libraryRefreshReady() && (this._loading || this._detached)) return;
    // A crop check can share another refresh, but only a crop-only check is
    // cancelled on detach. A playlist tick can also share a queued refresh.
    const replace = this._refreshKind === null || (kind !== "crop"
      && (kind !== "playlist" || this._refreshKind === "crop"));
    if (this._refreshKind !== "library_sync" && replace) {
      this._refreshKind = kind;
    }
    if (this._detached && this._refreshKind === "library_sync") {
      this._cancelScheduledRefresh({ keepKind: true });
      return;
    }
    clearTimeout(this._refreshTimer);
    this._refreshTimer = setTimeout(() => {
      if (!this._detached && this._loading && this._refreshKind === "playlist") {
        this._scheduleRefresh("playlist");
        return;
      }
      const libraryRefresh = this._refreshKind === "library_sync";
      this._cancelScheduledRefresh({ keepKind: this._detached || libraryRefresh });
      // An active pass may still send a read that covers this sync.
      if (!this._detached && (!this._loading || !libraryRefresh)) this._load();
    }, this._refreshDelay);
  }

  _cancelScheduledRefresh({ keepKind = false } = {}) {
    clearTimeout(this._refreshTimer);
    this._refreshTimer = null;
    if (!keepKind) this._refreshKind = null;
  }

  _libraryRefreshReady() {
    return this._refreshKind === "library_sync" && this._refreshTimer === null;
  }

  // The status line is written in place (2.1.0): a flash must not rebuild a
  // grid of up to every library tile. Callers whose action changed other
  // state call `_update()` themselves.
  _flasher(message, ms = 2500) {
    this._status = message;
    this._paintStatus();
    clearTimeout(this._statusTimer);
    this._statusTimer = setTimeout(() => { this._status = ""; this._paintStatus(); }, ms);
  }

  _paintStatus() {
    const el = this._windowNode()?.querySelector(".status") || this.shadowRoot?.querySelector(".status");
    if (!el) {
      this._render();
      return;
    }
    el.textContent = this._status;
  }

  _statusHtml(message) {
    return `<div class="status" role="status">${this._esc(message)}</div>`;
  }

  // A data change (index refresh, favourite, playlist move): patch the open
  // view in place when its shown tiles are the same ones in the same order;
  // a picture repaints the window's contents (3.4.0); otherwise a full
  // render. The card behind the overlay is rendered when the overlay closes.
  _update() {
    if (this._holdRender()) return;
    const clean = !this._builder && !this._configError && !this._error;
    if (this._view && clean && this._patchView()) return;
    if (this._lightbox && clean && this._windowNode()) {
      this._paintWindow(true);
      return;
    }
    this._render();
  }

  _visibleIds() {
    return this._viewItems().slice(0, this._visible).map((item) => item.id);
  }

  _patchView() {
    const root = this.shadowRoot;
    if (!this._index || !this._shownIds || typeof root.querySelectorAll !== "function") return false;
    const grid = root.querySelector(".panel.viewer .grid");
    if (!grid) return false;
    const ids = this._visibleIds();
    const shown = this._shownIds;
    if (ids.length !== shown.length || ids.some((id, i) => id !== shown[i])) return false;
    const tiles = [...root.querySelectorAll(".panel.viewer .grid .tile")];
    if (tiles.length !== ids.length) return false;
    const parts = tiles.map((el) => [el, el.querySelector(".thead"), el.querySelector(".tfoot")]);
    if (parts.some(([, head, foot]) => !head || !foot)) return false;
    const items = this._viewItems();
    // A photo that left the library, or came back, needs another tile.
    if (tiles.some((el, i) => !!el.dataset.foot?.startsWith("missing") !== !!items[i].missing)) return false;
    if (this._view === FrameCuratorCard.ROTATION_VIEW && !this._patchRotationHead(root)) return false;
    const context = this._tileContext();
    parts.forEach(([el, head, foot], i) => {
      const item = items[i];
      const nextHead = this._tileHeadInner(item, context);
      if (head.innerHTML !== nextHead) head.innerHTML = nextHead;
      const tv = context.onTv.has(item.id);
      const footState = this._tileFootState(item, tv);
      if (el.dataset.foot !== footState) {
        const focus = this._focusIn(foot);
        foot.innerHTML = this._tileFootInner(item, tv);
        el.dataset.foot = footState;
        this._restoreControl(foot, focus);
      }
      this._patchThumb(el, item);
    });
    const total = this._pageTotal();
    const count = root.querySelector(".panel.viewer .panel-head .count");
    if (count) count.textContent = this._countText();
    const end = root.querySelector(".panel.viewer .pageend");
    if (end) end.innerHTML = this._pageEndInner(Math.min(this._visible, total), total);
    if (this._galleryExpanded()) this._patchRotationEditor();
    this._applyTagFilter(); // 2.1.3
    this._syncLarge();
    return true;
  }

  // The state button's label and "now N" follow changes made elsewhere without
  // a full render, so the focus and an open box stay.
  _patchRotationHead(root) {
    if (this._rotationHeadKey() === this._rotHeadKey) return true;
    const label = root.querySelector(".panel.viewer .whead .saved-label");
    const now = root.querySelector(".panel.viewer .now-link");
    if (!label || !now !== !this._nowText()) return false;
    this._paintSavedPanel();
    return true;
  }

  _rotationHeadKey() {
    return this._savedLabelHtml() + this._nowText();
  }

  // 2.1.1: thumbnail URLs are signed for 12 h (index.py SIGN_EXPIRY). A view
  // left open gets the re-signed URL from the next index refresh; write it
  // only when it changed, so an unchanged tile does not reload its image.
  _patchThumb(el, item) {
    if (!item || !item.thumb || !el || typeof el.querySelector !== "function") return;
    const large = el.querySelector("img.hi");
    if (large?.dataset) {
      const url = this._largeUrl(item);
      large.dataset.src = url;
      // One not fetched yet waits for _syncLarge.
      const src = large.getAttribute("src");
      if (src && src !== url) large.setAttribute("src", url);
    }
    // The tile's thumbnail only (both tile kinds render it as img.thumb).
    const img = el.querySelector("img.thumb");
    if (!img || typeof img.getAttribute !== "function") return;
    if (img.getAttribute("src") !== item.thumb) img.setAttribute("src", item.thumb);
  }

  _countText() {
    return `${this._viewItems().length} artworks`;
  }

  _nowText() {
    const now = this._view === FrameCuratorCard.ROTATION_VIEW ? this._playlist().indexOf(this._currentName()) : -1;
    return now < 0 ? "" : `now\u00a0${now + 1}`;
  }

  // The builder's current group (a read-only view of the draft text).
  _cur() {
    if (!this._items) {
      this._items = [];
      this._syncDraft();
    }
    if (this._group >= this._groups.length) this._group = this._groups.length - 1;
    if (this._group < 0) this._group = 0;
    return this._groups[this._group];
  }

  _withTimeout(promise, ms, message) {
    let timer = null;
    const timeout = new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(new Error(message || "timeout")), ms);
    });
    return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
  }

  _errorText(err) {
    const message = String(err && typeof err === "object" && err.message ? err.message : err);
    return message === FrameCuratorCard.TV_ASLEEP ? FrameCuratorCard.TV_ASLEEP_HELP : message;
  }

  _frameEntity() {
    return (this._frame && this._frame.media_player) || this._config.frame;
  }

  _cacheKey(frame = this._frame) {
    return `${INDEX_CACHE_PREFIX}${frame?.entry_id || ""}`;
  }

  _clearCache(key) {
    try { localStorage.removeItem(key); } catch (err) { /* storage disabled */ }
  }

  _pruneCaches(frames) {
    const known = new Set(frames.map((frame) => this._cacheKey(frame)));
    try {
      // Walk backwards because each removal shifts later storage keys.
      for (let i = localStorage.length - 1; i >= 0; i -= 1) {
        const key = localStorage.key(i);
        if (key?.startsWith("frame_curator.index.v2:")) this._clearCache(key);
        if (key?.startsWith(INDEX_CACHE_PREFIX)) {
          const raw = known.has(key) ? localStorage.getItem(key) : null;
          // Old v3 entries held signed URLs. Do not keep or paint them.
          if (!raw?.startsWith('{"metadata":true,') || raw.length > INDEX_CACHE_LIMIT) this._clearCache(key);
        }
      }
    } catch (err) {
      /* storage disabled */
    }
  }

  _readCache() {
    if (!this._frame) return null;
    try {
      const raw = localStorage.getItem(this._cacheKey());
      if (!raw || raw.length > INDEX_CACHE_LIMIT) return null;
      const data = JSON.parse(raw);
      if (!data?.metadata || !Array.isArray(data.items) || !data.items.length) return null;
      if (!data.frame || data.frame.entry_id !== this._frame.entry_id) return null;
      // An index from before picture IDs would paint chips as missing.
      if (!data.items.every((item) => typeof item?.id === "string" && typeof item.pid === "string" && item.pid
          && Array.isArray(item.tags) && item.tags.every((tag) => typeof tag === "string"))) return null;
      if (!Array.isArray(data.tags) || !data.tags.every((entry) => typeof entry?.tag === "string")) return null;
      return this._prepare(data);
    } catch (err) {
      return null;
    }
  }

  _writeCache(data) {
    const key = this._cacheKey();
    try {
      const { entry_id, rule, cursor, playlist, favorites, on_tv, on_tv_ids, saved } = data.frame;
      const raw = JSON.stringify({
        metadata: true,
        frame: { entry_id, rule, cursor, playlist, favorites, on_tv, on_tv_ids, saved },
        items: data.items.map(({ id, pid, title, tags, processed_at, last_shown, cached }) =>
          ({ id, pid, title, tags, processed_at, last_shown, cached })),
        tags: data.tags.map(({ tag, count }) => ({ tag, count })),
      });
      if (raw.length <= INDEX_CACHE_LIMIT) localStorage.setItem(key, raw);
      else this._clearCache(key);
    } catch (err) {
      this._clearCache(key);
    }
  }

  _load() {
    if (!this._hass) {
      this._render();
      return Promise.resolve();
    }
    if (this._loading) {
      this._loadAgain = true;
      return this._loadPromise;
    }
    this._loadPromise = this._loadLoop();
    return this._loadPromise;
  }

  async _loadLoop() {
    this._loading = true;
    try {
      let readsAtStart;
      do {
        this._loadAgain = false;
        readsAtStart = this._indexReads;
        await this._loadOnce();
        // A timer that expires after a read starts needs another pass.
        // If discovery never reached the index, wait for the next trigger.
      } while (!this._detached && (this._loadAgain
        || (this._indexReads !== readsAtStart && this._libraryRefreshReady())));
    } finally {
      this._loading = false;
      if (this._error || this._configError) {
        const step = Math.min(this._retryStep, RETRY_DELAYS.length - 1);
        this._retryAt = Date.now() + RETRY_DELAYS[step];
        this._retryStep += 1;
      } else {
        this._retryStep = 0;
        this._retryAt = 0;
      }
      this._update();
    }
  }

  async _loadOnce() {
    this._error = null;
    this._update();
    let scope = this._frameScope;
    const epoch = this._detachEpoch;
    try {
      const frame = await this._resolveFrame();
      if (!frame || this._frame !== frame) return;
      const replaced = scope !== this._frameScope;
      scope = this._frameScope;
      if (!this._index) {
        const cached = this._readCache();
        if (cached) {
          this._index = cached;
          this._draftFollowsIndex();
        }
        if (cached || replaced) this._render();
      }
      await this._resolveEntities();
      if (this._frame !== frame) return;
      const appliedBeforeFetch = this._appliedRuleOverride;
      const awaitingBeforeFetch = this._ruleAwaitingIndex;
      if (!this._detached && this._refreshKind === "library_sync") this._cancelScheduledRefresh();
      const read = ++this._indexReads;
      const data = await this._fetchIndex(frame.entry_id);
      // A config change re-pinned the card meanwhile; the next pass loads it.
      if (this._frame !== frame) return;
      this._setIndex(data, appliedBeforeFetch, awaitingBeforeFetch);
      if (epoch === this._detachEpoch && this._lightbox) {
        this._confirmCrop(this._lightbox.missing ? null : this._lightbox);
      }
      this._successfulIndexRead = read;
    } catch (err) {
      if (scope !== this._frameScope) return;
      this._error = this._errorText(err);
      if (epoch === this._detachEpoch) this._expireCrop(this._cropEdit);
      // The pinned frame's entry is gone (removed, or re-added under a new
      // entry): resolve the frame and its entities again on the next load.
      if (err && err.code === "not_found") {
        clearTimeout(this._entityRetryTimer);
        this._entityRetryTimer = null;
        this._entityRetryStep = 0;
        this._frame = null;
        this._frames = null;
        this._entitiesFor = null;
        this._entities = {};
      }
    }
  }

  async _resolveFrame() {
    if (this._frame) return this._frame;
    this._configError = null;
    if (!this._frames) {
      const scope = this._frameScope;
      const frames = await this._withTimeout(
        this._hass.callWS({ type: `${DOMAIN}/frames` }), 15000, "frame list timeout");
      if (scope !== this._frameScope) return null;
      this._frames = frames;
      if (Array.isArray(frames)) this._pruneCaches(frames);
    }
    const frames = Array.isArray(this._frames) ? this._frames : [];
    const names = frames.map((f) => f.media_player || f.title || f.entry_id).join(", ");
    const noFrames = "Check Frame Curator under Settings → Devices & services. Add a frame if none is set up, or wait for it to load.";
    const wanted = this._config.frame;
    let frame = null;
    if (wanted) {
      frame = frames.find((f) => f.media_player === wanted) || null;
      if (!frame) {
        this._configError = frames.length
          ? `Frame "${wanted}" is not loaded. Set "frame:" to one of: ${names}`
          : `Frame "${wanted}" is not loaded. ${noFrames}`;
      }
    } else if (frames.length === 1) {
      frame = frames[0];
    } else if (frames.length > 1) {
      this._configError = `Set "frame:" to one of: ${names}`;
    } else {
      this._configError = `No Frame Curator frame is loaded. ${noFrames}`;
    }
    if (!frame) {
      this._frames = null;
      return null;
    }
    // not_found clears discovery, but only a different config entry owns
    // a different draft, history and set of in-flight actions.
    if (this._frameScope.entryId && this._frameScope.entryId !== frame.entry_id) this._resetFrame();
    this._frameScope.entryId = frame.entry_id;
    this._frame = frame;
    return frame;
  }

  _resolveEntities() {
    const frame = this._frame;
    if (this._entityLookup?.frame === frame) {
      const pending = this._entityLookup.promise;
      return this._refreshEntities
        ? pending.then(() => { if (this._frame === frame) return this._resolveEntities(); })
        : pending;
    }
    if (!this._refreshEntities && (this._entitiesFor === frame.entry_id || this._entityRetryStep)) {
      return Promise.resolve();
    }
    this._refreshEntities = false;
    clearTimeout(this._entityRetryTimer);
    this._entityRetryTimer = null;
    const request = { frame };
    request.promise = this._findEntities(frame).finally(() => {
      if (this._entityLookup === request) this._entityLookup = null;
    });
    this._entityLookup = request;
    return request.promise;
  }

  _watchEntities(previous, hass) {
    if (this._detached || this._entityRetryStep) return;
    const registryChanged = previous.entities !== hass.entities;
    const missing = Object.values(this._entities).some((id) =>
      (previous.states?.[id] && !hass.states?.[id])
      || (registryChanged && previous.entities?.[id] && !hass.entities?.[id]));
    if (missing) {
      this._recheckEntities();
      return;
    }
    if (!registryChanged || !hass.entities || (!this._entitiesPartial && this._entitiesFor)
        || this._entityRetryTimer != null) return;
    const device = hass.entities[this._frame.media_player]?.device_id;
    const couldAddEntity = Object.entries(hass.entities).some(([id, entry]) => {
      if (entry.platform !== DOMAIN) return false;
      const prior = previous.entities?.[id];
      if (prior?.platform === DOMAIN && prior.device_id === entry.device_id
          && !(prior.disabled_by && !entry.disabled_by)) return false;
      // Library sync is shared. Other entities normally belong to this device.
      return !device || !entry.device_id || entry.device_id === device
        || (!this._entities.library_sync && id.startsWith("sensor."));
    });
    if (!couldAddEntity) return;
    const delay = (this._entityRetryAt || 0) - Date.now();
    if (delay <= 0) this._recheckEntities();
    else this._scheduleEntityRetry(delay);
  }

  _scheduleEntityRetry(delay) {
    if (this._detached) return;
    clearTimeout(this._entityRetryTimer);
    this._entityRetryTimer = setTimeout(() => this._recheckEntities(), delay);
  }

  _recheckEntities() {
    clearTimeout(this._entityRetryTimer);
    this._entityRetryTimer = null;
    const frame = this._frame;
    if (!frame || this._detached) return;
    this._entityRetryAt = Date.now() + ENTITY_RETRY_MS;
    const previous = this._entities;
    this._refreshEntities = true;
    this._resolveEntities().then(() => {
      if (this._frame === frame && this._entities !== previous && !this._loading && !this._detached) this._update();
    });
  }

  async _findEntities(frame) {
    const entryId = frame.entry_id;
    const hass = this._hass;
    let failed = false;
    let display;
    if (hass.entities && Object.keys(hass.entities).length) {
      display = Object.entries(hass.entities).map(([id, e]) => ({
        id, platform: e.platform, device: e.device_id,
      }));
    } else {
      try {
        const result = await this._withTimeout(
          hass.callWS({ type: "config/entity_registry/list_for_display" }),
          ENTITY_LOOKUP_TIMEOUT_MS, "entity registry list timeout");
        display = ((result && result.entities) || []).map((e) => ({
          id: e.ei, platform: e.pl, device: e.di,
        }));
      } catch (err) {
        failed = true;
        display = [];
      }
    }
    const ours = display.filter((e) => e.platform === DOMAIN);
    const found = {};
    if (ours.length) {
      try {
        const entries = await this._withTimeout(
          hass.callWS({ type: "config/entity_registry/get_entries", entity_ids: ours.map((e) => e.id) }),
          ENTITY_LOOKUP_TIMEOUT_MS, "entity registry lookup timeout");
        const prefix = `${entryId}_`;
        for (const [id, entry] of Object.entries(entries || {})) {
          const uid = entry && entry.unique_id;
          if (typeof uid !== "string") continue;
          if (uid.endsWith(LIBRARY_SYNC_SUFFIX)) {
            if (!found.library_sync) found.library_sync = id;
          } else if (uid.startsWith(prefix)) {
            const suffix = uid.slice(prefix.length);
            if (FRAME_ENTITY_SUFFIXES.includes(suffix)) found[suffix] = id;
          }
        }
      } catch (err) {
        failed = true;
        // No unique IDs: the media player's device and default entity IDs.
        const player = ours.find((e) => e.id === this._frameEntity());
        const device = player && player.device;
        for (const e of ours) {
          if (e.id.startsWith("sensor.") && e.id.endsWith(LIBRARY_SYNC_SUFFIX)) {
            if (!found.library_sync) found.library_sync = e.id;
          }
          if (!device || e.device !== device) continue;
          const [domain, object] = [e.id.slice(0, e.id.indexOf(".")), e.id.slice(e.id.indexOf(".") + 1)];
          const ends = (end) => object === end || object.endsWith(`_${end}`);
          for (const suffix of FRAME_ENTITY_SUFFIXES) {
            if (found[suffix]) continue;
            const renamed = ENTITY_ID_ENDINGS[suffix];
            if (ends(suffix) || (renamed && domain === renamed[0] && ends(renamed[1]))) found[suffix] = e.id;
          }
        }
      }
    }
    if (this._frame !== frame) return;
    this._entitiesFor = failed ? null : entryId;
    if (failed) {
      const step = Math.min(this._entityRetryStep, RETRY_DELAYS.length - 1);
      this._entityRetryStep = step + 1;
      this._scheduleEntityRetry(RETRY_DELAYS[step]);
    } else {
      this._entityRetryStep = 0;
    }
    this._entitiesPartial = !found.library_sync || FRAME_ENTITY_SUFFIXES.some((suffix) => !found[suffix]);
    const keys = Object.keys(found);
    if (keys.length === Object.keys(this._entities).length && keys.every((key) => found[key] === this._entities[key])) return;
    this._entities = found;
    this._followRule(this._hass);
    this._watchFreshness(this._hass);
  }

  async _fetchIndex(entryId) {
    const data = await this._withTimeout(
      this._hass.callWS({ type: `${DOMAIN}/index`, entry_id: entryId }),
      20000,
      "index timeout",
    );
    if (!data || !Array.isArray(data.items)) {
      throw new Error("index payload has no items");
    }
    if (data.frame?.entry_id !== entryId) throw new Error("index payload does not match the requested frame");
    return data;
  }

  // Card-side fields: item.name, item.fav (this frame's favourite).
  _prepare(data) {
    const frame = data.frame && typeof data.frame === "object" ? data.frame : {};
    frame.playlist = Array.isArray(frame.playlist) ? frame.playlist : [];
    frame.favorites = Array.isArray(frame.favorites) ? frame.favorites : [];
    frame.on_tv = Array.isArray(frame.on_tv) ? frame.on_tv : [];
    data.frame = frame;
    data.tags = Array.isArray(data.tags) ? data.tags : [];
    const favorites = new Set(frame.favorites);
    for (const item of data.items) {
      item.tags = Array.isArray(item.tags) ? item.tags : [];
      item.name = item.title || item.id;
      item.fav = favorites.has(item.id);
    }
    return data;
  }

  _setIndex(data, appliedBeforeFetch, awaitingBeforeFetch) {
    const previousRule = this._index?.frame?.rule;
    const previousSaved = this._frameSaved();
    this._index = this._prepare(data);
    this._draftFollowsIndex();
    const rule = this._index.frame.rule;
    if (awaitingBeforeFetch && awaitingBeforeFetch === this._ruleAwaitingIndex) {
      this._ruleAwaitingIndex = null;
      if (awaitingBeforeFetch.rule === rule) this._appliedRuleOverride = { rule, indexConfirmed: true };
    }
    const applied = this._appliedRuleOverride;
    if (applied && applied === appliedBeforeFetch && applied.rule !== rule) {
      if (!this._applying && applied.ignoredEcho === rule && this._lastRule === rule) {
        this._appliedRuleOverride = null;
        this._builderLoaded = false;
        if (this._builder || this._lightbox || this._galleryExpanded()) this._ensureSelection();
      } else if (applied.indexConfirmed && applied.ignoredEcho === undefined) {
        this._appliedRuleOverride = null;
      }
    }
    this._writeCache(data);
    this._loadedAt = Date.now();
    this._error = null;
    if (this._lightbox) {
      const id = this._lightbox.id;
      const photo = data.items.find((i) => i.id === id);
      if (!photo || !data.frame.tag_edit || photo.revision !== this._lightbox.revision
          || photo.processed_at !== this._lightbox.processed_at) this._photoTags = null;
      this._lightbox = photo || { ...this._lightbox, missing: true };
    }
    const saved = this._frameSaved();
    if (this._savedHost() && (previousRule !== rule || previousSaved?.id !== saved?.id
        || previousSaved?.name !== saved?.name || previousSaved?.edited !== saved?.edited)) {
      this._loadSaved({ afterPending: true });
    }
  }

  // A new index can know new hyphenated tags: the draft's text is read again,
  // so the preview counts what rules.py will select from the same text.
  _draftFollowsIndex() {
    if (this._items) this._syncDraft();
  }

  _playlist() {
    return this._index && this._index.frame ? this._index.frame.playlist : [];
  }

  // Paging slices the whole view in display order. Pass `view` to use a
  // grid from history instead of the open view.
  _viewItems(view = this._view) {
    if (!this._index || !view) return [];
    const items = this._index.items;
    // Paging, the popup and patches call this often. Copy the shared list before mutation.
    const sort = this._sortFor(view);
    const memo = this._memo;
    const playlist = view === FrameCuratorCard.ROTATION_VIEW ? this._playlist() : null;
    if (memo && memo.index === this._index && memo.view === view
        && memo.sort === sort && memo.fav === this._favRev && memo.playlist === playlist) {
      return memo.list;
    }
    let list;
    if (playlist) {
      const byId = new Map(items.map((i) => [i.id, i]));
      // A name without a photo keeps its place in the order.
      list = playlist.map((name) => byId.get(name) || { id: name, name, tags: [], missing: true });
    } else {
      if (view === FrameCuratorCard.ALL_VIEW) list = items;
      else if (view === FrameCuratorCard.FAV_VIEW) list = items.filter((i) => i.fav);
      else list = items.filter((i) => i.tags.includes(view));
      list = this._sorted(list, sort);
    }
    this._memo = { index: this._index, view, sort, fav: this._favRev, playlist, list };
    return list;
  }

  // Parsed sort dates per item object; a new index brings new objects.
  _datesOf(item) {
    if (!this._dates) this._dates = new WeakMap();
    let dates = this._dates.get(item);
    if (!dates) {
      dates = { added: this._time(item.processed_at), shown: this._time(item.last_shown) };
      this._dates.set(item, dates);
    }
    return dates;
  }


  _viewKind(view = this._view) {
    if (!view) return null;
    if (view === FrameCuratorCard.ROTATION_VIEW) return "rotation";
    if (view === FrameCuratorCard.ALL_VIEW) return "all";
    if (view === FrameCuratorCard.FAV_VIEW) return "fav";
    return "tag";
  }

  _sortStoreKey() {
    return `frame_curator.sort.v1:${this._frame ? this._frame.entry_id : ""}`;
  }

  _sortPrefs() {
    try {
      const raw = localStorage.getItem(this._sortStoreKey());
      const prefs = raw ? JSON.parse(raw) : {};
      return prefs && typeof prefs === "object" ? prefs : {};
    } catch (err) {
      return {};
    }
  }

  _sortFor(view = this._view) {
    const kind = this._viewKind(view);
    if (!kind || kind === "rotation") return null;
    const saved = this._sortPrefs()[kind];
    if (FrameCuratorCard.SORTS.some(([value]) => value === saved)) return saved;
    return kind === "tag" ? "name" : "newest";
  }

  _setSort(value) {
    const kind = this._viewKind();
    if (!this._sortFor() || !FrameCuratorCard.SORTS.some(([v]) => v === value)) return;
    const prefs = this._sortPrefs();
    prefs[kind] = value;
    try {
      localStorage.setItem(this._sortStoreKey(), JSON.stringify(prefs));
    } catch (err) {
      /* storage full or disabled: the choice lasts until reload */
    }
    this._resetPaging();
    this._render();
  }

  _tagSort() {
    const value = this._tagSorts.get(this._frame?.entry_id) ?? this._sortPrefs().tags;
    return ["az", "za", "most", "fewest"].includes(value) ? value : "az";
  }

  _setTagSort(value) {
    if (!["az", "za", "most", "fewest"].includes(value)) return;
    this._tagSorts.set(this._frame?.entry_id, value);
    try {
      localStorage.setItem(this._sortStoreKey(), JSON.stringify({ ...this._sortPrefs(), tags: value }));
    } catch (err) {
      /* storage full or disabled: keep the value for this frame in memory */
    }
    this._render();
  }

  _toggleTagSort(key) {
    const sort = this._tagSort();
    if (key === "az") this._setTagSort(sort === "az" ? "za" : "az");
    else if (key === "most") this._setTagSort(sort === "most" ? "fewest" : "most");
  }

  // Back to page 1 at the top (a sort or filter change).
  _resetPaging() {
    this._visible = this._config.page_size;
    this._scroll.view = 0;
    const el = this.shadowRoot && this.shadowRoot.querySelector(".panel.viewer .scroll");
    if (el) el.scrollTop = 0;
  }

  _time(value) {
    if (value === null || value === undefined || value === "") return null;
    const t = Date.parse(value);
    return Number.isFinite(t) ? t : null;
  }

  // Fields missing from an older index count as unknown: no added time sorts
  // last, no last_shown counts as never shown. Every tie goes by name.
  _sorted(items, sort) {
    const rows = items.map((item) => ({ item, ...this._datesOf(item) }));
    const byName = (a, b) => String(a.item.name).localeCompare(String(b.item.name), undefined, { numeric: true })
      || (a.item.id < b.item.id ? -1 : a.item.id > b.item.id ? 1 : 0);
    // Known values first in the given direction; unknown last.
    const by = (key, dir) => (a, b) => {
      const x = a[key];
      const y = b[key];
      if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
      return dir * (x - y);
    };
    const chain = (...compares) => (a, b) => {
      for (const compare of compares) {
        const result = compare(a, b);
        if (result) return result;
      }
      return 0;
    };
    const neverFirst = (a, b) => (a.shown === null) === (b.shown === null) ? 0 : a.shown === null ? -1 : 1;
    const favFirst = (a, b) => (!!a.item.fav === !!b.item.fav ? 0 : a.item.fav ? -1 : 1);
    const compare = {
      newest: chain(by("added", -1), byName),
      oldest: chain(by("added", 1), byName),
      name: byName,
      recent: chain(by("shown", -1), byName),
      least: chain(neverFirst, by("shown", 1), byName),
      favs: chain(favFirst, by("added", -1), byName),
    }[sort] || byName;
    return rows.sort(compare).map((row) => row.item);
  }

  _sortHtml() {
    const current = this._sortFor();
    if (!current) return "";
    const options = FrameCuratorCard.SORTS
      .map(([value, label]) => `<option value="${this._esc(value)}"${value === current ? " selected" : ""}>${this._esc(label)}</option>`)
      .join("");
    return `<select class="sort" aria-label="Sort" title="Sort">${options}</select>`;
  }

  // ---- preview size ----
  // Small, Medium or Large tiles. One choice per user on this device, for
  // every frame and view.
  // Until one is made, the grid keeps its default tile size.

  _previewKey() {
    return `frame_curator.preview.v1:${this._hass?.user?.id || ""}`;
  }

  _previewRead() {
    const known = FrameCuratorCard._previewSizes;
    const key = this._previewKey();
    if (known.has(key)) return known.get(key);
    let saved = null;
    try { saved = localStorage.getItem(key); } catch (err) { /* storage disabled */ }
    if (!FrameCuratorCard.PREVIEW_SIZES.some(([value]) => value === saved)) return null;
    known.set(key, saved);
    return saved;
  }

  _previewWrite(value) {
    FrameCuratorCard._previewSizes.set(this._previewKey(), value);
    try {
      localStorage.setItem(this._previewKey(), value);
    } catch (err) {
      /* storage full or disabled: the choice lasts until reload */
    }
  }

  _previewChoice(view = this._view) {
    return this._viewKind(view) ? this._previewRead() : null;
  }

  // The chosen size, or the one that looks like the default grid.
  _previewSize(view = this._view) {
    if (!this._viewKind(view)) return null;
    return this._previewRead() || (window.matchMedia?.("(max-width: 401px)")?.matches ? "m" : "s");
  }

  _previewSizeHtml() {
    const current = this._previewSize();
    if (!current) return "";
    const buttons = FrameCuratorCard.PREVIEW_SIZES
      .map(([value, label, text]) => `<button data-act="preview-size" data-size="${value}" aria-label="${label}" title="${label}" aria-pressed="${value === current}">${text}</button>`)
      .join("");
    return `<span class="psize" role="group" aria-label="Preview size">${buttons}</span>`;
  }

  // Redraw at the new size with the same tile at the top of the scroll box.
  _setPreviewSize(value) {
    if (!FrameCuratorCard.PREVIEW_SIZES.some(([size]) => size === value)) return;
    const box = () => this.shadowRoot.querySelector(".panel.viewer .scroll");
    const tiles = () => [...(box()?.querySelectorAll?.(".grid .tile") || [])];
    const top = box()?.getBoundingClientRect?.().top;
    const id = tiles().find((el) => el.getBoundingClientRect().bottom > top)?.dataset.id;
    this._previewWrite(value);
    this._render();
    const tile = id && tiles().find((el) => el.dataset.id === id);
    if (!tile) return;
    const scroll = box();
    scroll.scrollTop += tile.getBoundingClientRect().top - scroll.getBoundingClientRect().top;
    this._scroll.view = scroll.scrollTop;
  }

  // The 960 px preview is worth fetching only where the tile needs more
  // pixels than the 420 px one has. A square tile crops a 16:9 photo, so
  // there the short edge (236 px) counts.
  _needsLarge(size, tileWidth) {
    return size !== "s" && tileWidth * (window.devicePixelRatio || 1) > (size === "l" ? 420 : 236);
  }

  // Fetch the 960 px previews of the tiles near the screen. Where the 420 px
  // one is sharp enough, only a tile whose 420 px one failed gets it.
  _syncLarge() {
    this._largeObserver?.disconnect();
    this._largeObserver = null;
    const size = this._previewSize();
    if ((size !== "m" && size !== "l") || this._detached || !this._canObserve()) return;
    const root = this.shadowRoot.querySelector(".panel.viewer .scroll");
    const tile = root?.querySelector(".grid .tile");
    if (!tile) return;
    const which = this._needsLarge(size, tile.getBoundingClientRect().width) ? "" : "img.thumb[data-failed] ~ ";
    // A local const: this._largeObserver may be null or replaced when the callback runs.
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const img = entry.target;
        observer.unobserve(img);
        img.onload = () => img.classList.add("in");
        img.src = img.dataset.src;
      }
    }, { root, rootMargin: "50% 0px" });
    this._largeObserver = observer;
    root.querySelectorAll(`${which}img.hi[data-src]:not([src])`).forEach((img) => observer.observe(img));
  }

  _viewTitle() {
    if (this._view === FrameCuratorCard.ALL_VIEW) return "All art";
    if (this._view === FrameCuratorCard.FAV_VIEW) return "Favorites";
    if (this._view === FrameCuratorCard.ROTATION_VIEW) return "Current Rotation";
    return this._view || "";
  }

  async _call(service, data) {
    if (!this._hass || !this._frame) return;
    return this._hass.callService(DOMAIN, service, data, { entity_id: this._frameEntity() }, false);
  }

  _canProcessInbox() {
    // The server sets tag_edit only on a library primary. Old and cached
    // indexes that omit it must not offer the action.
    return this._index?.items.length === 0 && this._index.frame?.tag_edit === true;
  }

  async _processInbox() {
    const scope = this._frameScope;
    if (!this._canProcessInbox() || !this._frame || this._inboxRun === scope) return;
    this._inboxRun = scope;
    this._flasher("Processing Inbox…", 4000);
    try {
      await this._call("process_inbox", {});
      if (this._frameScope !== scope || this._detached) return;
      this._flasher("Check the Home Assistant notification for the Inbox result.", 4000);
      this._scheduleRefresh();
    } catch (err) {
      if (this._frameScope === scope && !this._detached) {
        this._flasher(`Process Inbox failed: ${this._errorText(err)}. Check the library configuration and try again.`, 4000);
      }
    } finally {
      if (this._inboxRun === scope) this._inboxRun = null;
    }
  }

  _onImageError(event) {
    if (event.target?.tagName !== "IMG" || this._detached || !this._index) return;
    // Without its 960 px preview a tile keeps the 420 px one below it.
    if (event.target.classList?.contains("hi")) { event.target.remove(); return; }
    if (event.target.classList?.contains("thumb")) {
      event.target.dataset.failed = "";
      this._syncLarge();
    }
    // Signed URLs can expire while a view stays open. Back off in case
    // the image still fails after the refresh, and share an existing read.
    const now = Date.now();
    if (now < this._imageRefreshAt) return;
    this._imageRefreshAt = now + IMAGE_REFRESH_COOLDOWN_MS;
    if (this._refreshTimer === null) this._scheduleRefresh();
  }

  _setFav(item, fav) {
    item.fav = fav;
    this._favRev = (this._favRev || 0) + 1; // invalidates the sorted view
    if (this._index && this._index.frame) {
      const favorites = this._index.frame.favorites.filter((name) => name !== item.id);
      if (fav) favorites.push(item.id);
      this._index.frame.favorites = favorites;
    }
  }

  // Optimistic: the heart flips at once and flips back if the call fails.
  _toggleFav(item) {
    const scope = this._frameScope;
    const wanted = !item.fav;
    this._setFav(item, wanted);
    this._update();
    this._call("toggle_favorite", { name: item.id, favorite: wanted }).then(() => {
      if (scope === this._frameScope && item.fav === wanted) {
        this._flasher(wanted ? "Added to favorites" : "Removed from favorites");
      }
    }, (err) => {
      if (scope !== this._frameScope) return;
      if (item.fav === wanted) {
        this._setFav(item, !wanted);
        this._update();
      }
      this._flasher(`Favorite failed: ${this._errorText(err)}`, 4000);
    });
  }

  _inPlaylist(name) {
    return this._playlist().includes(name);
  }

  // The playlist sensor does not change on a pure reorder, so a successful
  // call refreshes the index itself; a failed one reloads the true order.
  _playlistAction(service, data, label, success) {
    const scope = this._frameScope;
    return this._call(service, data).then(
      () => {
        if (scope !== this._frameScope) return;
        if (success) this._flasher(success);
        this._scheduleRefresh();
      },
      (err) => {
        if (scope !== this._frameScope) return;
        this._flasher(`${label} failed: ${this._errorText(err)}`, 4000);
        this._load();
      },
    );
  }

  // Moves `name` to the place of `placeOf`, like playlist.py `move_to`:
  // removed, then inserted; the cursor stays on the current item. The names
  // decide, because the order can be newer than the tiles, and on the server
  // newer still. The local order follows at once; a failure reloads.
  _movePlaylist(name, placeOf) {
    if (name === placeOf) return;
    const playlist = [...this._playlist()];
    const from = playlist.indexOf(name);
    const index = playlist.indexOf(placeOf);
    // A photo that left the list: the server decides, and says why not.
    const known = from !== -1 && index !== -1;
    if (known) {
      const frame = this._index.frame;
      const head = Number.isInteger(frame.cursor) ? playlist[frame.cursor] : undefined;
      playlist.splice(from, 1);
      playlist.splice(index, 0, name);
      frame.playlist = playlist;
      if (head !== undefined) frame.cursor = playlist.indexOf(head);
    }
    this._playlistAction("playlist_move", { name, place_of: placeOf }, "Move", known ? `Moved to position ${index + 1}` : "Moved");
    this._update();
  }

  // With a wake path the player stays available and off while asleep.
  // Check `tv_reachable` as well as its state before TV actions.
  _tvAsleep() {
    const id = this._frameEntity();
    const state = id && this._hass && this._hass.states ? this._hass.states[id] : null;
    if (!state) return false;
    return state.state === "unavailable" || (state.attributes || {}).tv_reachable === false;
  }

  _asleepFlash() {
    if (!this._tvAsleep()) return false;
    this._flasher(FrameCuratorCard.TV_ASLEEP_HELP, 4000);
    return true;
  }

  _sendToTv(item) {
    if (this._asleepFlash()) return;
    const scope = this._frameScope;
    this._call("show_now", { name: item.id }).then(() => {
      if (scope === this._frameScope) this._flasher(`Showing ${item.name} on the Frame`, 3000);
    }, (err) => {
      if (scope !== this._frameScope) return;
      this._flasher(`Show now failed: ${this._errorText(err)}`, 4000);
    });
  }

  // Must split exactly like rules.py `_split_group`: a term joins the
  // following "-" pieces when the joined name is a known tag, taking the
  // longest known join ("black-and-white" even though "black-and" is not).
  _splitGroup(text) {
    return this._termSpans(text).map((term) => [term.op, term.text]);
  }

  // The index's tag names, lower-cased; one Set per index.
  _knownTags() {
    const index = this._index;
    if (!this._knownMemo || this._knownMemo.index !== index) {
      const source = index ? (index.tags || []).map((t) => t.tag) : [];
      this._knownMemo = { index, known: new Set(source.map((t) => String(t).toLowerCase())) };
    }
    return this._knownMemo.known;
  }

  // Each token's half-open span [start, end) includes its operator (implicit
  // for the leading term). The builder deletes exactly that span.
  _termSpans(text) {
    const source = String(text ?? "");
    const known = this._knownTags();
    const pieces = [];
    let op = "+";
    let opAt = -1;
    let wordStart = 0;
    const flush = (end) => {
      const word = source.slice(wordStart, end);
      const value = ruleTrim(word);
      if (!value) return;
      const lead = word.length - word.replace(RULE_EDGE_START, "").length;
      const trail = word.length - word.replace(RULE_EDGE_END, "").length;
      pieces.push({ op, text: value, start: opAt >= 0 ? opAt : wordStart + lead, end: end - trail });
    };
    for (let i = 0; i < source.length; i += 1) {
      const char = source[i];
      if (char === "+" || char === "-") {
        flush(i);
        op = char;
        opAt = i;
        wordStart = i + 1;
      }
    }
    flush(source.length);
    const merged = [];
    let index = 0;
    while (index < pieces.length) {
      const first = pieces[index];
      let currentText = first.text;
      let end = first.end;
      let candidate = currentText;
      let cursor = index + 1;
      let nextIndex = cursor;
      // Picture IDs never join, either way (3.4.0).
      if (exceptionId(currentText) === null) {
        while (cursor < pieces.length && pieces[cursor].op === "-"
               && exceptionId(pieces[cursor].text) === null) {
          candidate = `${candidate}-${pieces[cursor].text}`;
          cursor += 1;
          if (known.has(candidate.toLowerCase())) {
            currentText = candidate;
            end = pieces[cursor - 1].end;
            nextIndex = cursor;
          }
        }
      }
      merged.push({ op: first.op, text: currentText, start: first.start, end });
      index = nextIndex;
    }
    return merged;
  }

  _readableRule(text) {
    const groups = [];
    for (const raw of String(text ?? "").split(",")) {
      const item = ruleTrim(raw);
      const [first, ...rest] = this._termSpans(item);
      if (!first) continue;
      const prefix = first.op === "-" || item[first.start] === "+" ? `${first.op} ` : "";
      groups.push(prefix + first.text + rest.map(({ op, text: term }) => ` ${op} ${term}`).join(""));
    }
    return groups.join(", ");
  }

  _ruleHtml(text) {
    return ruleDisplayHtml(this._readableRule(text));
  }

  // rules.py parse_rule: {groups, include, exclude}. Picture exceptions are
  // rotation-level wherever they are written; an item of only exceptions is
  // not a group.
  _parseRule(value) {
    const groups = [];
    const include = new Set();
    const exclude = new Set();
    for (const raw of String(value || "").split(",")) {
      const text = ruleTrim(raw);
      if (!text) continue;
      const group = emptyRuleGroup();
      let hasTerms = false;
      for (const [op, term] of this._splitGroup(text)) {
        const pid = exceptionId(term);
        if (pid !== null) {
          (op === "-" ? exclude : include).add(pid);
          continue;
        }
        hasTerms = true;
        const name = ruleTag(term);
        if (FAV_WORDS.includes(name)) {
          if (op === "-") group.favExc = true; else group.fav = true;
        } else if (op === "-") {
          group.exc.add(name);
        } else {
          group.inc.add(name);
        }
      }
      if (!hasTerms) continue; // only exceptions: not a group
      groups.push(group);
    }
    return { groups, include, exclude };
  }

  // rules.py validate_rule: the error text, or null when the rule is usable.
  _validateRule(parsed) {
    const bad = parsed.groups.findIndex((group) => !group.inc.size && !group.fav);
    if (bad !== -1) return errorGroup(bad + 1);
    if (parsed.groups.length || parsed.include.size) return null;
    if (parsed.exclude.size) return ERROR_ONLY_EXCLUDES;
    return ERROR_EMPTY;
  }

  // rules.py rule_matches; `pid` is the item's picture ID (older indexes: none).
  _ruleMatches(parsed, tags, fav, pid) {
    const id = typeof pid === "string" ? pid.toLowerCase() : null;
    if (id !== null && parsed.exclude.has(id)) return false;
    if (id !== null && parsed.include.has(id)) return true;
    return parsed.groups.some((group) => this._groupMatches(group, tags, fav));
  }

  _itemMatches(parsed, item) {
    const tags = parsed.groups.length ? item.tags.map((tag) => tag.toLowerCase()) : [];
    return this._ruleMatches(parsed, tags, !!item.fav, item.pid);
  }

  // Why a rule plays a photo or not: the required tags of each group that has
  // it, and the excluding tags of each group it would match without them. A
  // group with no required tag is still being built and does not count.
  _membership({ groups, include, exclude }, item) {
    const pid = String(item.pid || "").toLowerCase();
    const tags = item.tags.map((tag) => tag.toLowerCase());
    const found = { included: include.has(pid), excluded: exclude.has(pid), groups: new Map(), blocked: new Map() };
    groups.forEach((group, index) => {
      const required = [...group.inc, ...(group.fav ? ["favorites"] : [])];
      const has = (tag) => (tag === "favorites" ? !!item.fav : tags.includes(tag));
      if (!required.length || !required.every(has)) return;
      const blockers = [...group.exc, ...(group.favExc ? ["favorites"] : [])].filter(has);
      if (blockers.length) found.blocked.set(index, blockers);
      else found.groups.set(index, required);
    });
    return { ...found, in: !found.excluded && (found.included || found.groups.size > 0) };
  }

  _membershipText({ included, excluded, groups, blocked, in: inside }) {
    const list = (map, word) => [...map].map(([index, tags]) => word(index + 1, tags.join(" + "))).join(", ");
    if (excluded) return "Not in the rotation: this photo is excluded";
    if (inside) {
      return `In the rotation: ${[included ? "this photo is included" : "", list(groups, (n, tags) => `group ${n} (${tags})`)].filter(Boolean).join(", ")}`;
    }
    if (blocked.size) return `Not in the rotation: ${list(blocked, (n, tags) => `excluded by ${tags} in group ${n}`)}`;
    return "Not in the rotation: no group matches this photo";
  }

  // The same for the photos of one tag: how many play, and through which groups.
  _tagSentence(rule, items) {
    const n = items.length;
    if (!n) return { text: "No photo has this tag", in: false };
    const found = items.map((item) => this._membership(rule, item)).filter((m) => m.in);
    const groups = new Map(found.flatMap((m) => [...m.groups]).sort(([a], [b]) => a - b));
    const byHand = found.filter((m) => !m.groups.size).length;
    const by = [...groups].map(([index, tags]) => `group ${index + 1} (${tags.join(" + ")})`).concat(byHand ? [`${byHand} included one by one`] : []);
    if (by.length > 3) by.splice(3, by.length, `${by.length - 3} more`);
    const text = n === 1 ? `Its only photo is ${found.length ? "" : "not "}in the rotation`
      : `${!found.length ? "None of the" : found.length === n ? "All" : `${found.length} of`} ${n} photos in the rotation`;
    return { text: `${text}${by.length ? `: ${by.join(", ")}` : ""}`, in: found.length > 0 };
  }

  // The builder's draft as a parsed rule. A draft whose groups are all empty
  // has none (a rule of only pictures); otherwise every group counts.
  _draft() {
    const groups = this._groups.every(groupIsEmpty) ? [] : this._groups;
    return { groups, include: this._pidInc, exclude: this._pidExc };
  }

  _draftError() {
    return this._validateRule(this._draft());
  }

  // pid -> index item.
  _pidItem(pid) {
    if (!this._index) return null;
    if (!this._pidMap || this._pidMap.index !== this._index) {
      const map = new Map();
      for (const item of this._index.items) if (item.pid) map.set(String(item.pid).toLowerCase(), item);
      this._pidMap = { index: this._index, map };
    }
    return this._pidMap.map.get(pid) || null;
  }

  _ensureSelection() {
    if (!this._builderLoaded) this._loadDraft(this._appliedRule());
  }

  _appliedRule() {
    const id = this._entities.rotation_rule;
    const state = id && this._hass ? this._hass.states[id] : null;
    const rule = state ? this._entityRule(state) : "";
    const indexRule = this._index?.frame?.rule;
    // Discard uses the latest accepted rule even if the entity still shows
    // an older write. A genuine entity update replaces this value.
    const applied = this._appliedRuleOverride;
    if (applied && rule === this._lastRule) {
      return applied.rule;
    }
    // full_rule is the stored rule itself: trusted as it is, even when the
    // rule happens to end in "…". Only a bare state (an entity from before
    // 3.4.0) that looks shortened is skipped: the index has the rule then.
    const hasFull = !!state && typeof (state.attributes || {}).full_rule === "string";
    const cut = !hasFull && rule.length >= 255 && rule.endsWith("…");
    if (hasFull) {
      // The stored rule, even "none", "unknown", "unavailable" or empty:
      // those words are only sentinels in a bare entity state.
      return rule;
    }
    if (state && !EMPTY_STATES.includes(rule) && !cut) return rule;
    return indexRule || "";
  }

  // ---- the builder's draft (3.4.0) ----
  // The draft is the rule text as typed: its comma-separated items, each
  // kept verbatim in `_items` ({text, slot}). An untouched draft goes back
  // byte-for-byte. The tag + / − buttons, favorites and Include / Exclude
  // edit only their own term: adding appends it (a picture as a new item at
  // the end), removing deletes exactly its token. No reordering, no case or
  // spacing changes. Every edit is checked by reading the text back; one
  // that would make neighbouring terms join into another known tag ("art"
  // and "-deco" into "art-deco") is refused in words. `_groups`, `_pidInc`
  // and `_pidExc` are read-only views of the text, rebuilt after each edit.
  // A `slot` item is a builder group with no terms yet (+ Group, Clear); it
  // is left out of the text while blank.

  // The builder's draft from a rule's text. A new rule starts with its first
  // group. Discard gives `keep`, the shown group: it stays on it or on the
  // last one, and so does every manager in the history. A manager that then
  // shows another group than before starts that one anew.
  _loadDraft(value, keep) {
    const before = this._group;
    this._items = String(value ?? "").split(",").map((text) => ({ text, slot: false }));
    this._group = 0;
    this._syncDraft();
    this._group = Math.min(keep ?? 0, this._groups.length - 1);
    // A new rule: open tags must not keep the view and the count of the old one.
    if (keep === undefined) delete this._nav.cur?.snap;
    if (this._builder && this._group !== before) this._resetGroupView(this._nav.cur);
    // Kept places of the tab strip are for other tabs: the selected one is revealed.
    for (const entry of [...this._nav.back, this._nav.cur, ...this._nav.fwd]) delete entry?.groupStripWidth;
    for (const entry of this._hiddenManagers()) {
      const at = entry.group ?? 0;
      // Discard brings back removed groups: the manager's own group has the
      // index it had in that rule.
      const noted = keep !== undefined && entry.removal?.rule === value && entry.removal.now === at;
      const own = noted ? entry.removal.was : at;
      delete entry.removal;
      const group = keep === undefined ? 0 : Math.min(own, this._groups.length - 1);
      if (group) entry.group = group;
      else delete entry.group;
      if (group === own) continue;
      this._resetGroupView(entry);
      entry.scrollTop = 0;
    }
    // The shown manager's draft is loaded anew: a removal noted for it is history.
    if (this._builder) delete this._nav.cur?.removal;
    // Edits replace the items array, even when a blank group adds no rule text.
    this._loadedDraftItems = this._items;
    this._builderLoaded = true;
  }

  _draftText(items = this._items) {
    return (items || []).filter((item) => !(item.slot && !ruleTrim(item.text))).map((item) => item.text).join(",");
  }

  _isGroupItem(item) {
    return item.slot || this._parseRule(item.text).groups.length > 0;
  }

  // {groups, include, exclude} of a list of items, groups in builder order
  // (slots included, as empty groups).
  _modelOf(items) {
    const groups = [];
    const at = [];
    const include = new Set();
    const exclude = new Set();
    items.forEach((item, i) => {
      const parsed = this._parseRule(item.text);
      if (item.slot || parsed.groups.length) {
        groups.push(parsed.groups[0] || emptyRuleGroup());
        at.push(i);
      }
      for (const pid of parsed.include) include.add(pid);
      for (const pid of parsed.exclude) exclude.add(pid);
    });
    return { groups, at, include, exclude };
  }

  // Rebuild the read-only views; there is always at least one group.
  _syncDraft(model) {
    if (!this._items) this._items = [];
    model ??= this._modelOf(this._items);
    if (!model.groups.length) {
      // Only a genuinely empty draft ("") lends its one item to the group, so
      // the first edit writes "sea", not ",sea". Any other text, blank comma
      // items included, stays byte-for-byte; the group is a new item.
      const only = this._items.length === 1 ? this._items[0] : null;
      if (only && only.text === "") only.slot = true; else this._items.push({ text: "", slot: true });
      model.groups.push(emptyRuleGroup());
      model.at.push(this._items.length - 1);
    }
    this._groups = model.groups;
    this._groupAt = model.at;
    this._pidInc = model.include;
    this._pidExc = model.exclude;
    if (this._group >= this._groups.length) this._group = this._groups.length - 1;
    if (this._group < 0) this._group = 0;
  }

  static _modelKey(model) {
    const sorted = (set) => [...set].sort().join("\u0001");
    return [
      model.groups.map((g) => `${sorted(g.inc)}|${sorted(g.exc)}|${g.fav}|${g.favExc}`).join("\u0002"),
      sorted(model.include),
      sorted(model.exclude),
    ].join("\u0003");
  }

  // Compare the stored rule grammar, independently of the editor's group order
  // and blank slots. Keep _modelKey order-sensitive for text edit validation.
  _rotationKey(rule) {
    const { groups, include, exclude } = this._parseRule(rule);
    const sorted = (set) => [...set].sort();
    const keys = groups.map(({ inc, exc, fav, favExc }) =>
      JSON.stringify([sorted(inc), sorted(exc), fav, favExc]));
    return JSON.stringify([sorted(new Set(keys)), sorted(include), sorted(exclude)]);
  }

  _rotationComparison() {
    const applied = this._rotationKey(this._appliedRule());
    const edited = this._rotationKey(this._draftText());
    return { applied, edited, changed: applied !== edited };
  }

  // Take `items` when they read back as `expected`; otherwise keep the draft
  // and say why. True when taken.
  _takeEdit(items, expected) {
    const model = this._modelOf(items);
    if (FrameCuratorCard._modelKey(model) !== FrameCuratorCard._modelKey(expected)) {
      this._applyError = ERROR_EDIT_JOINS;
      return false;
    }
    return this._acceptEdit(items, model);
  }

  _acceptEdit(items, model) {
    this._items = items;
    this._syncDraft(model);
    // The tabs of a hidden manager change width: its kept place is stale.
    for (const entry of this._hiddenManagers()) delete entry.groupStripWidth;
    return true;
  }

  // `text` without the given token spans.
  static _cut(text, spans) {
    let out = text;
    for (const span of [...spans].sort((a, b) => b.start - a.start)) {
      out = out.slice(0, span.start) + out.slice(span.end);
    }
    return out;
  }

  // `text` with one more term at its end (before trailing blanks). A blank
  // item gets the bare term, after a space unless it is the first item.
  static _append(text, op, word, first) {
    const trail = (text.match(RULE_EDGE_END) || [""])[0];
    const body = text.slice(0, text.length - trail.length);
    if (!ruleTrim(body)) return `${body || (first ? "" : " ")}${op === "+" ? "" : "-"}${word}${trail}`;
    return `${body}${op}${word}${trail}`;
  }

  // `text` with one more term at its start: the fallback when appending
  // would join; the old first term gets an explicit "+" if it had none.
  static _prepend(text, op, word) {
    const lead = (text.match(RULE_EDGE_START) || [""])[0];
    const rest = text.slice(lead.length);
    const glue = rest.startsWith("+") || rest.startsWith("-") ? "" : "+";
    return `${lead}${op === "+" ? "" : "-"}${word}${glue}${rest}`;
  }

  static _cloneModel(model) {
    return {
      groups: model.groups.map((g) => ({ inc: new Set(g.inc), exc: new Set(g.exc), fav: g.fav, favExc: g.favExc })),
      include: new Set(model.include),
      exclude: new Set(model.exclude),
    };
  }

  _currentModel() {
    return { groups: this._groups, include: this._pidInc, exclude: this._pidExc };
  }

  // `text` without `spans`, as candidates in order: the plain cut first.
  // When the cut makes the terms around a removed token join into a known
  // tag ("art+#ffffffff-deco" -> "art-deco"), the -term that followed it
  // moves to the start of the group ("-deco+art"), then the whole run of
  // -terms after it; the caller takes the first that reads back right.
  // This, and the same move for an append, is the only reordering.
  _cutCandidates(text, spans) {
    const out = [FrameCuratorCard._cut(text, spans)];
    const removed = new Set(spans.map((span) => span.start));
    const terms = this._termSpans(text);
    for (const span of spans) {
      const after = terms.filter((t) => t.start >= span.end && !removed.has(t.start));
      if (!after.length || after[0].op !== "-") continue;
      const run = [];
      for (const term of after) {
        if (term.op !== "-") break;
        run.push(term);
      }
      for (const moved of [run.slice(0, 1), run]) {
        const rest = FrameCuratorCard._cut(text, [...spans, ...moved]);
        const lead = (rest.match(RULE_EDGE_START) || [""])[0];
        const body = rest.slice(lead.length);
        const glue = ruleTrim(body) && !body.startsWith("+") && !body.startsWith("-") ? "+" : "";
        out.push(`${lead}${moved.map((t) => text.slice(t.start, t.end)).join("")}${glue}${body}`);
      }
    }
    return out;
  }

  // The group part of an item's text, as a key (pictures left out).
  _groupKeyOf(text) {
    return FrameCuratorCard._modelKey({ groups: this._parseRule(text).groups, include: new Set(), exclude: new Set() });
  }

  // Toggle the term and drop its opposite.
  _editTerm(kind, name, mode) {
    this._ensureSelection();
    // A tag whose name holds a picture ID cannot be written as one term: the
    // ID would read as an exception. Refused before any edit.
    if (kind === "tag" && TAG_WITH_ID.test(String(name))) {
      this._applyError = ERROR_TAG_HAS_ID;
      return false;
    }
    this._cur();
    const at = this._groupAt[this._group];
    const item = this._items[at];
    const group = this._groups[this._group];
    const want = mode === "inc" ? "+" : "-";
    const isFav = (term) => FAV_WORDS.includes(ruleTag(term.text));
    const matches = (term, op) => exceptionId(term.text) === null && term.op === op
      && (kind === "fav" ? isFav(term) : !isFav(term) && ruleTag(term.text) === name);
    const has = kind === "fav"
      ? (mode === "inc" ? group.fav : group.favExc)
      : (mode === "inc" ? group.inc : group.exc).has(name);
    const expected = FrameCuratorCard._cloneModel(this._currentModel());
    const target = expected.groups[this._group];
    if (kind === "fav") {
      target[mode === "inc" ? "fav" : "favExc"] = !has;
      if (!has) target[mode === "inc" ? "favExc" : "fav"] = false;
    } else {
      const [mine, other] = mode === "inc" ? [target.inc, target.exc] : [target.exc, target.inc];
      other.delete(name);
      if (has) mine.delete(name); else mine.add(name);
    }
    const terms = this._termSpans(item.text);
    const word = kind === "fav" ? "favorites" : name;
    const items = this._items.map((x) => ({ ...x }));
    const edited = items[at];
    edited.slot = true; // still a group while it has no terms left
    const expectedKey = FrameCuratorCard._modelKey(expected);
    // Removing a tag takes the tag out of the group (both signs, as the
    // pre-3.4 builder did); removing favorites takes only its own sign.
    // Adding drops the opposite sign first.
    const opposite = want === "+" ? "-" : "+";
    const removing = terms.filter((t) => (has
      ? matches(t, want) || (kind === "tag" && matches(t, opposite))
      : matches(t, opposite)));
    const first = !ruleTrim(this._draftText(items.slice(0, at)));
    for (const kept of this._cutCandidates(item.text, removing)) {
      const tries = has
        ? [kept]
        : [FrameCuratorCard._append(kept, want, word, first), FrameCuratorCard._prepend(kept, want, word)];
      for (const text of tries) {
        edited.text = text;
        const model = this._modelOf(items);
        if (FrameCuratorCard._modelKey(model) === expectedKey) return this._acceptEdit(items, model);
      }
    }
    edited.text = item.text;
    return this._takeEdit(items, expected); // refused, in words
  }

  // The draft's group that is this tag alone, or -1.
  _ownGroup(tag) {
    return this._groups.findIndex((group) => isOwnGroup(group, tag));
  }

  // Whether the rule text can hold this tag as one term of its own.
  _isTagTerm(tag) {
    if (TAG_WITH_ID.test(tag)) return false;
    const parsed = this._parseRule(tag);
    return parsed.groups.length === 1 && isOwnGroup(parsed.groups[0], tag) && !parsed.include.size && !parsed.exclude.size;
  }

  // Add an independent OR group, or select the same group if it already
  // exists. Stage the slot and its text together, so a refusal edits neither.
  _addGalleryTag(tag) {
    if (TAG_WITH_ID.test(tag)) {
      this._applyError = ERROR_TAG_HAS_ID;
      return false;
    }
    if (!this._isTagTerm(tag)) {
      this._applyError = "This tag's name can't be written as a single tag in a rotation rule.";
      return false;
    }
    this._ensureSelection();
    const existing = this._ownGroup(tag);
    if (existing !== -1) {
      this._group = existing;
      return true;
    }
    const expected = FrameCuratorCard._cloneModel(this._currentModel());
    const blank = expected.groups.findIndex(groupIsEmpty);
    const index = blank === -1 ? expected.groups.length : blank;
    const items = [...this._items];
    const at = blank === -1 ? items.length : this._groupAt[blank];
    if (blank === -1) expected.groups.push(emptyRuleGroup());
    expected.groups[index].inc.add(tag);
    const first = !ruleTrim(this._draftText(items.slice(0, at)));
    const text = FrameCuratorCard._append(items[at]?.text || "", "+", tag, first);
    items[at] = { text, slot: true };
    if (!this._takeEdit(items, expected)) return false;
    this._group = index;
    return true;
  }

  // Include / Exclude of a picture: a rotation-level term. Removing deletes
  // its tokens wherever they are; adding appends a new item at the end.
  _editPid(pid, mode) {
    this._ensureSelection();
    const id = String(pid).toLowerCase();
    const want = mode === "inc" ? "+" : "-";
    const has = (mode === "inc" ? this._pidInc : this._pidExc).has(id);
    const expected = FrameCuratorCard._cloneModel(this._currentModel());
    const mine = mode === "inc" ? expected.include : expected.exclude;
    if (!has) {
      mine.add(id);
      const first = !ruleTrim(this._draftText());
      return this._takeEdit([...this._items, { text: `${first ? "" : " "}${want}#${id}`, slot: false }], expected);
    }
    mine.delete(id);
    // Each button touches only its own sign (Astra round 3 ruling): Include
    // off removes +#id only, so an exclusion written next to it stays and
    // still wins; Include on keeps an existing -#id (the card warns).
    const edited = this._items.map((item) => {
      const spans = this._termSpans(item.text).filter((t) => t.op === want && exceptionId(t.text) === id);
      if (!spans.length) return { ...item };
      // The group's own terms must read the same without the picture.
      const key = this._groupKeyOf(item.text);
      const candidates = this._cutCandidates(item.text, spans);
      const text = candidates.find((c) => this._groupKeyOf(c) === key) ?? candidates[0];
      return { text, slot: item.slot || this._isGroupItem(item) };
    });
    // An item left blank by the removal goes, with its comma.
    const items = edited.filter((item, i) => item.slot || ruleTrim(item.text) || !ruleTrim(this._items[i].text));
    return this._takeEdit(items, expected);
  }

  // Clear: the current group loses its terms (its pictures stay).
  _clearGroup() {
    this._ensureSelection();
    this._cur();
    const at = this._groupAt[this._group];
    const expected = FrameCuratorCard._cloneModel(this._currentModel());
    expected.groups[this._group] = emptyRuleGroup();
    const items = this._items.map((x) => ({ ...x }));
    const text = items[at].text;
    items[at] = {
      text: FrameCuratorCard._cut(text, this._termSpans(text).filter((t) => exceptionId(t.text) === null)),
      slot: true,
    };
    return this._takeEdit(items, expected);
  }

  // One group without any term is enough: with one there, "+" goes to it.
  _addGroup() {
    this._ensureSelection();
    const empty = this._groups.findIndex((g) => !(g.inc.size || g.exc.size || g.fav || g.favExc));
    if (empty >= 0) {
      this._group = empty;
      return;
    }
    this._items = [...this._items, { text: "", slot: true }];
    this._syncDraft();
    this._group = this._groups.length - 1;
  }

  // × Group: the group goes; pictures written inside it stay.
  _delGroup() {
    this._ensureSelection();
    if (this._groups.length < 2) return false;
    const at = this._groupAt[this._group];
    const expected = FrameCuratorCard._cloneModel(this._currentModel());
    expected.groups.splice(this._group, 1);
    const text = this._items[at].text;
    const pids = this._termSpans(text).filter((t) => exceptionId(t.text) !== null)
      .map((t) => text.slice(t.start, t.end)).join("");
    const items = this._items.map((x) => ({ ...x }));
    if (ruleTrim(pids)) items[at] = { text: `${at > 0 ? " " : ""}${pids}`, slot: false };
    else items.splice(at, 1);
    const before = this._group;
    const taken = this._takeEdit(items, expected);
    if (taken) {
      this._group = Math.max(0, before - 1);
      this._removeFromManagers(before);
    }
    return taken;
  }

  // The manager entries that are not drawn: in the history, or the current one
  // before it counts as shown.
  _hiddenManagers() {
    const { back, cur, fwd } = this._nav;
    return [...back, this._builder ? null : cur, ...fwd].filter((entry) => entry?.kind === "builder");
  }

  // Group `removed` is gone. A hidden manager on it starts anew, as after
  // Remove group there; one on a later group stays on its group.
  _removeFromManagers(removed) {
    for (const entry of this._hiddenManagers()) {
      const at = entry.group ?? 0;
      if (at === removed) {
        this._leaveGroup(entry);
        delete entry.group;
        delete entry.removal;
        entry.scrollTop = 0;
      } else if (at > removed) {
        if (at > 1) entry.group = at - 1;
        else delete entry.group;
        // For a Discard: where its group stands in the applied rule.
        const rule = this._appliedRule();
        const was = entry.removal?.rule === rule && entry.removal.now === at ? entry.removal.was : at;
        entry.removal = { rule, was, now: at - 1 };
      }
    }
  }

  _openBuilder({ external = false } = {}) {
    this._ensureSelection();
    this._go(external ? { kind: "builder", external: true } : { kind: "builder" });
  }

  // The draft's text: exactly as loaded, plus the edits made since.
  _ruleText() {
    if (!this._items) return "none yet";
    const text = this._draftText();
    return ruleTrim(text) ? text : "none yet";
  }

  _groupMatches(group, tags, fav) {
    if (group.fav && !fav) return false;
    if (group.favExc && fav) return false;
    for (const tag of group.inc) if (!tags.includes(tag)) return false;
    for (const tag of group.exc) if (tags.includes(tag)) return false;
    return true;
  }

  // A fact that changes only with its key (the index, a rule text): kept between repaints.
  _kept(slot, key, make) {
    const held = (this._keptFacts ||= {})[slot];
    if (held && held.key.length === key.length && held.key.every((part, i) => part === key[i])) return held.value;
    const value = make();
    this._keptFacts[slot] = { key, value };
    return value;
  }

  // The tags of each photo of the index, lower-cased, each once. Made once per
  // index: every edit counts again.
  _lowerTags() {
    return this._kept("lowerTags", [this._index],
      () => (this._index?.items || []).map((item) => [...new Set(item.tags.map((tag) => tag.toLowerCase()))]));
  }

  // Per group of the draft: its photos, without those excluded by hand. A group
  // without a required tag has none yet.
  _groupCounts() {
    return this._kept("groupCounts", [this._index, this._favRev, this._items],
      () => this._countGroups(this._groups, this._pidExc));
  }

  _countGroups(groups, exclude) {
    const lower = this._lowerTags();
    const counts = groups.map(() => 0);
    (this._index?.items || []).forEach((item, n) => {
      if (exclude.has(String(item.pid || "").toLowerCase())) return;
      groups.forEach((group, i) => {
        if ((group.inc.size || group.fav) && this._groupMatches(group, lower[n], !!item.fav)) counts[i] += 1;
      });
    });
    return counts;
  }

  _photoCount(n) {
    return n === 1 ? "1 photo" : `${n} photos`;
  }

  // Each photo not excluded by hand that matches the group `wanted`; `miss`
  // gets the others.
  _eachMatch(wanted, visit, miss) {
    const lower = this._lowerTags();
    (this._index?.items || []).forEach((item, n) => {
      if (this._pidExc.has(String(item.pid || "").toLowerCase())) return;
      if (this._groupMatches(wanted, lower[n], !!item.fav)) visit(lower[n], !!item.fav);
      else miss?.(lower[n], !!item.fav);
    });
  }

  // For a photo that does not match: the one term it fails, when that term is
  // in the section other than `sign`; else null. Only moving that term over
  // to `sign` takes the photo in.
  _onlyFailed(group, sign, tags, fav) {
    const inc = sign === "inc";
    // The terms of `sign` stay, so the photo must pass all of them.
    if (inc ? group.fav && !fav : group.favExc && fav) return null;
    for (const tag of group[sign]) if (tags.includes(tag) !== inc) return null;
    let only = (inc ? group.favExc && fav : group.fav && !fav) ? FrameCuratorCard.FAV_VIEW : null;
    for (const tag of group[inc ? "exc" : "inc"]) {
      if (tags.includes(tag) !== inc) continue;
      if (only !== null) return null;
      only = tag;
    }
    return only;
  }

  // For section `sign` ("inc" or "exc") of the selected group: its photo count
  // now, and the count after each library tag or favorites is added there (and
  // taken out of the other section). Terms already in the section have none.
  _pickerCounts(sign) {
    return this._kept("picker", [this._index, this._favRev, this._items, this._group, sign], () => {
      const group = this._cur();
      const now = this._groupCounts()[this._group];
      // One pass: how many of the group's photos have each tag. A group without
      // a required tag has no photos yet, so the pass is over every photo its
      // exclusions leave: what a first required tag would give. The same pass
      // counts, for each term of the other section, the photos that only it
      // keeps out: they come in when it moves over.
      const have = new Map();
      const back = new Map();
      const add = (map, key) => map.set(key, (map.get(key) || 0) + 1);
      const required = group.inc.size > 0 || group.fav;
      const [other, mineFav, otherFav] = sign === "inc" ? ["exc", "fav", "favExc"] : ["inc", "favExc", "fav"];
      const miss = (tags, fav) => {
        const key = this._onlyFailed(group, sign, tags, fav);
        if (key !== null) add(back, key);
      };
      this._eachMatch(group, (tags, fav) => {
        for (const tag of tags) add(have, tag);
        if (fav) add(have, FrameCuratorCard.FAV_VIEW);
      }, group[other].size || group[otherFav] ? miss : undefined);
      const after = new Map();
      for (const key of [...this._knownTags(), FrameCuratorCard.FAV_VIEW]) {
        const fav = key === FrameCuratorCard.FAV_VIEW;
        if (fav ? group[mineFav] : group[sign].has(key)) continue;
        if (fav ? group[otherFav] : group[other].has(key)) {
          // A term that moves over. Without a required term left, no photo.
          const left = sign === "inc" || (fav ? group.inc.size > 0 : group.inc.size > 1 || group.fav);
          after.set(key, left ? back.get(key) || 0 : 0);
          continue;
        }
        const n = have.get(key) || 0;
        after.set(key, sign === "inc" ? n : required ? now - n : 0);
      }
      return { now, after };
    });
  }

  // The count line of the selected group: the photos with every required term,
  // less those with an excluded one, less those excluded by hand.
  _groupMath() {
    return this._kept("math", [this._index, this._favRev, this._items, this._group], () => {
      const group = this._cur();
      const terms = [...group.inc, ...(group.fav ? ["favorites"] : [])];
      let required = 0;
      let lost = 0;
      let hand = 0;
      if (!terms.length) return { required, lost, hand, left: 0, html: "Add a required tag to give this group photos." };
      const unfiltered = { inc: group.inc, exc: new Set(), fav: group.fav, favExc: false };
      const lower = this._lowerTags();
      (this._index?.items || []).forEach((item, n) => {
        if (!this._groupMatches(unfiltered, lower[n], !!item.fav)) return;
        required += 1;
        if (!this._groupMatches(group, lower[n], !!item.fav)) lost += 1;
        else if (this._pidExc.has(String(item.pid || "").toLowerCase())) hand += 1;
      });
      const left = required - lost - hand;
      // Favorites alone is no tag that a photo "has".
      const what = group.fav && !group.inc.size
        ? (required === 1 ? "is a favorite" : "are favorites")
        : `${required === 1 ? "has" : "have"} ${terms.length === 1 ? this._esc(terms[0]) : "every required tag"}`;
      const html = `${required} ${what}`
        + (lost ? ` − ${lost} with an excluded tag` : "")
        + (hand ? ` − ${hand} excluded by hand` : "")
        + ` = <b>${this._photoCount(left)}</b>`;
      return { required, lost, hand, left, html };
    });
  }

  // The draft's rotation size: its usable groups and its picture exceptions
  // (a group still being built is left out, as before).
  _previewCount(draft = this._draft()) {
    if (!this._index) return 0;
    const groups = draft.groups.filter((group) => group.inc.size || group.fav);
    if (!groups.length && !draft.include.size) return 0;
    // A picture cannot match more distinct required tags than it has tags.
    // Every picture at or above the largest requirement shares all groups.
    let maxRequired = 0;
    for (const group of groups) maxRequired = Math.max(maxRequired, group.inc.size);
    const all = { ...draft, groups };
    const byTagCount = new Map();
    let count = 0;
    for (const item of this._index.items) {
      const size = item.tags.length;
      let parsed = all;
      if (size < maxRequired) {
        parsed = byTagCount.get(size);
        if (!parsed) {
          parsed = { ...draft, groups: groups.filter((group) => group.inc.size <= size) };
          byTagCount.set(size, parsed);
        }
      }
      if ((parsed.groups.length || parsed.include.size) && this._itemMatches(parsed, item)) count += 1;
    }
    return count;
  }

  // The photos that the rotation includes or excludes one by one. They belong
  // to the whole rotation, so they stand below the group box. A photo whose
  // removal is not applied yet stays, with Undo: nobody finds it again by hand.
  // Always in the markup, so a repaint finds one old and one new node.
  _singlePhotosHtml({ show = true } = {}) {
    if (!show) return `<section class="singles" aria-label="Single photos" hidden></section>`;
    const applied = this._kept("singles", [this._appliedRule()], () => this._parseRule(this._appliedRule()));
    const own = this._lightbox?.pid ? String(this._lightbox.pid).toLowerCase() : "";
    const row = (kind, title, meaning, draft, before) => {
      // The last one added comes first; a removal or its Undo moves nothing.
      const all = [...[...draft].filter((pid) => !before.has(pid)).reverse(), ...[...before].reverse()];
      if (!all.length) return "";
      // The opened photo stands before them.
      const pids = all.includes(own) ? [own, ...all.filter((pid) => pid !== own)] : all;
      const open = !!this._nav.cur?.singles?.[kind];
      // Closed: five and the button on a wide window; the styles show three on a phone.
      const wide = pids.length > 6;
      const phone = pids.length > 4;
      const shown = wide && !open ? pids.slice(0, 5) : pids;
      const where = kind === "inc" ? "Included" : "Excluded";
      const chip = (pid) => {
        const item = this._pidItem(pid);
        const gone = !!this._index && !item;
        const removed = !draft.has(pid);
        const mine = pid === own;
        const id = this._esc(pid);
        const note = [mine ? "this photo" : "", gone ? "not in library" : "", removed ? "removed" : before.has(pid) ? "" : "not applied"].filter(Boolean).join(" · ");
        const body = `${item?.thumb ? `<img src="${this._esc(item.thumb)}" alt="">` : `<span class="noimg" aria-hidden="true">${gone ? "?" : ""}</span>`}<span class="single-id"><code>#${id}</code>${note ? `<small>${note}</small>` : ""}</span>`;
        return `<div class="single${removed ? " removed" : ""}${removed || !before.has(pid) ? " pending" : ""}${mine ? " own" : ""}">${item && !mine
          ? `<button class="single-open" data-act="open-pid" data-pid="${id}" title="${this._esc(item.name || item.id)}" aria-label="Open photo ${id}${note ? `, ${note}` : ""}">${body}</button>`
          : `<span class="single-open"${item ? ` title="${this._esc(item.name || item.id)}"` : ""}>${body}</span>`}<button class="single-x" data-act="pid-${kind}" data-pid="${id}" title="${removed ? "Undo" : "Remove"}" aria-label="${removed
          ? `Undo: keep photo ${id} in ${where}` : `Remove photo ${id} from ${where}`}">${removed ? FrameCuratorCard.ICON_UNDO : '<span aria-hidden="true">×</span>'}</button></div>`;
      };
      return `<div class="singles-row ${kind}"><h3>${title} <span class="c">${draft.size}</span><small>${meaning}</small></h3>
        <div class="singles-list${phone && !open ? " cut" : ""}" role="group" aria-label="${title} photos">${shown.map(chip).join("")}${phone
          ? `<button class="pill singles-more${wide ? "" : " phone-only"}" data-act="singles-more" data-kind="${kind}" aria-expanded="${open}">${open ? "Show fewer" : `Show all ${pids.length}`}</button>` : ""}</div>
      </div>`;
    };
    const rows = row("inc", "Included", "always play", this._pidInc, applied.include)
      + row("exc", "Excluded", "never play", this._pidExc, applied.exclude);
    const both = [...this._pidInc].sort().filter((pid) => this._pidExc.has(pid))
      .map((pid) => `<div class="warn exboth">#${this._esc(pid)} is both included and excluded; the exclusion wins.</div>`).join("");
    return `<section class="singles" aria-label="Single photos"${rows ? "" : " hidden"}>${rows
      ? `<div class="singles-head"><h2>Single photos</h2><small class="manager-hint">For the whole rotation</small></div>${rows}${both}` : ""}</section>`;
  }

  // Apply disables its own button, so a browser may drop the focus, or a
  // repaint may leave it on the window.
  _focusAfterApply(done) {
    const root = this.shadowRoot;
    const active = root.activeElement;
    const elsewhere = document.activeElement && document.activeElement !== document.body;
    if (active && active !== this._windowNode() ? active.dataset?.act !== "apply" : !active && elsewhere) return;
    root.querySelector(done ? '.builder [role="tab"][aria-selected="true"]' : '.builder [data-act="apply"]')?.focus({ preventScroll: true });
  }

  // Sets the pinned frame's rule through set_rule; its response drives the
  // notices (error text, or the new playlist length).
  async _applyBuilder() {
    if (this._applying) return;
    this._applyError = "";
    this._applyOk = "";
    // rules.py's validation (3.4.0: a rule of only included pictures is fine).
    const invalid = this._draftError();
    if (invalid) {
      this._applyError = invalid;
      this._renderDraftControls(true);
      return;
    }
    // 3.4.0: no length limit; set_rule stores the whole rule.
    const rule = this._ruleText();
    if (!this._hass || !this._frame) {
      this._applyError = "Not connected to Home Assistant";
      this._renderDraftControls(true);
      return;
    }
    const submitted = this._items;
    const focused = this.shadowRoot.activeElement?.dataset?.act === "apply";
    const request = { rule, echoed: false, ruleUpdates: 0, sawExternalRule: false };
    this._applying = request;
    clearTimeout(this._statusTimer);
    this._status = "Applying selection…";
    this._paintStatus();
    this._renderDraftControls(true);
    let error = null;
    let count = null;
    try {
      // set_rule answers {error, count}; the rule entity follows through the
      // frame listener. Writing the entity instead would add a persistent
      // notification on every rejected rule.
      const result = await this._hass.callService(
        DOMAIN, "set_rule", { rule, saved_link: "keep" }, { entity_id: this._frameEntity() }, false, true);
      const response = result && result.response ? result.response : null;
      if (response && response.error) error = String(response.error);
      else if (response && Number.isFinite(response.count)) count = response.count;
    } catch (err) {
      error = this._errorText(err);
    }
    if (this._applying !== request) return; // the card changed frames
    if (error) {
      this._applying = false;
      this._applyError = error;
      this._renderDraftControls(true);
      if (focused) this._focusAfterApply(false);
      this._flasher(error, 4000);
      return;
    }
    // Keep the current view and the shared draft. The user can keep editing
    // while set_rule is in flight, so the draft can differ from the submission.
    const confirmed = await this._refreshRuleWrite(request);
    if (this._applying !== request) return;
    this._applying = false;
    const snap = this._pickerSign() && this._nav.cur.snap;
    if (confirmed && snap?.group === this._group) {
      // Use the refreshed index and the confirmed submission, not later draft edits.
      // Keep the submitted slots so the manager's group numbers still match.
      const { groups, exclude } = this._modelOf(submitted);
      const group = groups[this._group];
      snap.base = group ? this._countGroups([group], exclude)[0] : 0;
    }
    this._applyOk = count === null ? "Rotation rule applied" : `Applied: ${count} artworks in the rotation`;
    this._renderDraftControls();
    if (focused) this._focusAfterApply(true);
    this._flasher(this._applyOk, 4000);
  }

  // ---- saved rotations (3.4.0) ----
  // One named list of rules per Home Assistant, shared by its frames, over
  // the frame_curator/saved_rotations/* websocket commands. Switch to sets
  // the frame's rule through set_rule, as Apply does. Names are entered in
  // an in-card dialog (_savedDialog), never window.prompt or confirm.

  _savedWs(op, data = {}) {
    return this._hass.callWS({ type: `${DOMAIN}/saved_rotations/${op}`, ...data });
  }

  // The websocket error codes, in words.
  _savedErrorText(err) {
    const code = err && typeof err === "object" ? err.code : null;
    if (code === "name_invalid") return `A name needs 1 to ${SAVED_NAME_MAX} characters.`;
    if (code === "name_exists") return "Another saved rotation is already called that.";
    if (code === "not_found") return "That saved rotation no longer exists; the list has been reloaded.";
    if (code === "not_linked") {
      return "This frame is no longer on that saved rotation (its rule was changed elsewhere), so nothing was updated.";
    }
    if (code === "unauthorized") return "You don't have permission to control this frame.";
    if (code === "not_loaded") return "The Art Library is not ready yet. Try again in a moment.";
    if (code === "unknown_command") return "This Home Assistant has no saved rotations yet: update Frame Curator.";
    if (code === "write_failed") {
      return "Couldn't save the change to Home Assistant's storage, so nothing was changed. "
        + "Try again; if it keeps failing, check the Home Assistant log.";
    }
    return this._errorText(err);
  }

  // Fetch the list (each time the builder opens: another frame may have
  // changed it). Reuse only a request for the current frame scope.
  _loadSaved({ afterPending = false } = {}) {
    if (!this._hass) return this._savedLoad;
    const scope = this._frameScope;
    if (this._savedLoad) {
      if (!afterPending) return this._savedLoad;
      // A request that left before a rule change may carry the old list.
      return this._savedLoad.then(() => {
        if (scope === this._frameScope && this._savedHost()) return this._loadSaved();
      });
    }
    const seq = this._savedRequest();
    this._savedLoad = (async () => {
      try {
        const list = await this._savedWs("list");
        // A message already shown (the not_found that asked for this
        // reload) stays.
        if (scope === this._frameScope) this._takeSaved(seq, Array.isArray(list) ? list : []);
      } catch (err) {
        if (scope === this._frameScope) this._savedError = this._savedErrorText(err);
      } finally {
        if (scope === this._frameScope) this._savedLoad = null;
      }
      if (scope === this._frameScope && this._savedHost()) this._paintSavedPanel();
    })();
    return this._savedLoad;
  }

  // Every list, save, rename and delete request gets the next number when it
  // starts; a reply only replaces the list when it started after the one
  // shown, so a list that left before a save cannot undo the save's reply.
  _savedRequest() {
    this._savedSeq = (this._savedSeq || 0) + 1;
    return this._savedSeq;
  }

  _takeSaved(seq, list) {
    if (seq <= (this._savedShown || 0)) return;
    this._savedShown = seq;
    this._saved = list;
  }

  // The windows with the Saved rotations box.
  _savedHost() {
    return !!this._builder || this._view === FrameCuratorCard.ROTATION_VIEW;
  }

  // The box, and in Current rotation the state button and "now N". A refresh on
  // Back must not replace the window, the photos or the manager's other controls.
  _paintSavedPanel() {
    const root = this.shadowRoot;
    if (!this._builder && this._rotationHeadKey() !== this._rotHeadKey) {
      const label = root.querySelector(".panel.viewer .whead .saved-label");
      const now = root.querySelector(".panel.viewer .now-link");
      if (label) label.innerHTML = this._savedLabelHtml();
      if (now) now.textContent = this._nowText();
      this._rotHeadKey = this._rotationHeadKey();
    }
    const panel = root.querySelector("#manager-saved");
    if (!panel) {
      if (this._builder) this._render();
      return;
    }
    const caret = this._savedFieldFocus();
    const focus = this._focusIn(panel);
    const rotation = this._savedComparison();
    // A press on a button is lost if the button is replaced before the release.
    if (this._savedMarkup !== this._savedHtml(rotation)) panel.innerHTML = this._savedMarkup;
    const status = root.querySelector(".manager-status");
    if (status) {
      const text = this._managerStatusHtml(rotation);
      if (status.innerHTML !== text) status.innerHTML = text;
    }
    if (focus && !caret && !this._savedFocus) this._restoreControl(panel, focus);
    this._restoreSavedFocus(caret);
    if (focus && !panel.contains(root.activeElement)) this._focusSavedButton();
  }

  // Current rotation has no draft, and it follows the index in every part: the
  // rule entity can be older.
  _savedComparison() {
    if (this._builder) return this._rotationComparison();
    const key = this._indexRuleKey();
    return { applied: key, edited: key };
  }

  // The button that opens the box takes the focus of a control that is gone.
  _focusSavedButton() {
    [...this.shadowRoot.querySelectorAll('.panel.window button[data-pane="saved"]')]
      .find((el) => this._tabStop(el))?.focus({ preventScroll: true });
  }

  // What scrolls the saved rotations.
  _savedBox() {
    return this.shadowRoot.querySelector(this._builder ? ".bgrid.scroll" : "#manager-saved");
  }

  // After a change of the box: Current rotation keeps its photos, which can be
  // thousands of tiles. `top` scrolls the box: 0 shows a question or a message.
  _renderSaved(top) {
    const panel = this._builder ? null : this.shadowRoot.querySelector("#manager-saved");
    const button = panel && this.shadowRoot.querySelector('.panel.viewer [data-pane="saved"]');
    if (button) {
      const open = this._nav.cur.pane === "saved";
      button.setAttribute("aria-expanded", String(open));
      panel.hidden = !open;
      this._paintSavedPanel();
    } else {
      this._render();
    }
    const box = this._savedBox();
    if (box && top !== undefined) box.scrollTop = top;
  }

  _savedNotes() {
    this._savedError = "";
    this._savedOk = "";
  }

  _savedFailed(err) {
    this._savedError = this._savedErrorText(err);
    // A closed box cannot show it.
    if (this._nav.cur?.pane !== "saved") this._flasher(this._savedError, 4000);
  }

  _savedActionPending() {
    return this._savedBusy || !!this._applying?.switching;
  }

  // Rename and Delete are disabled while a Switch to runs.
  _openSavedDialog(dialog) {
    if (this._savedActionPending() && (dialog.kind === "rename" || dialog.kind === "delete")) return;
    this._savedNotes();
    this._savedDialog = { name: "", value: "", rule: "", error: "", busy: false, from: this._savedOpener, ...dialog };
    if (this._savedHost()) this._nav.cur.pane = "saved";
    // The name field, or the confirmation's primary button, takes the focus,
    // so Enter confirms and Escape cancels from the keyboard.
    this._savedFocus = true;
    this._renderSaved(0);
  }

  _cancelSavedDialog() {
    if (!this._savedDialog) return false;
    const from = this._savedDialog.from;
    this._savedDialog = null;
    this._renderSaved(from?.top);
    // The last one: Manage rotation has another "Save as…" in the status line above the box.
    const opener = from && [...this.shadowRoot.querySelectorAll(".panel.window button[data-act]")]
      .findLast((el) => el.dataset.act === from.act && el.dataset.name === from.name && !el.disabled);
    if (opener) opener.focus({ preventScroll: true });
    else this._focusSavedButton();
    return true;
  }

  // Save as… takes the rule shown in the editor.
  _startSave() {
    this._ensureSelection();
    if (this._builder) this._nav.cur.pane = "saved";
    if (!this._validateDraftSave()) return;
    this._openSavedDialog({ kind: "save", rule: this._ruleText(), fromDraft: true, fromEntry: this._frameScope.entryId });
  }

  _validateDraftSave() {
    const invalid = this._draftError();
    if (!invalid) return true;
    this._savedDialog = null;
    this._savedNotes();
    this._savedError = `Nothing to save: ${invalid}`;
    this._render();
    return false;
  }

  // The dialog's OK: Save, Replace, Rename or Delete.
  async _confirmSaved() {
    const dialog = this._savedDialog;
    if (!dialog || dialog.busy || !this._hass) return;
    const scope = this._frameScope;
    const entry = dialog.fromDraft && dialog.fromEntry ? { entry_id: dialog.fromEntry } : this._entryRef();
    if (dialog.fromDraft) {
      if (!this._validateDraftSave()) return;
      const rule = this._ruleText();
      if (dialog.rule !== rule) {
        // An overwrite confirmation applies only to the rule the user saw.
        this._openSavedDialog({ ...dialog, kind: "save", rule, error: "The rules changed. Confirm the rules shown in the editor." });
        return;
      }
    }
    // A name may belong to another rotation by now. Never fall back to it.
    if ((dialog.kind === "rename" || dialog.kind === "delete") && !dialog.savedId) {
      this._savedDialog = null;
      this._renderSaved();
      this._loadSaved();
      return;
    }
    let request;
    if (dialog.kind === "save" || dialog.kind === "rename") {
      const name = String(dialog.value || "").trim();
      if (name.length < 1 || name.length > SAVED_NAME_MAX) {
        dialog.error = this._savedErrorText({ code: "name_invalid" });
        this._renderSaved(0);
        return;
      }
      request = dialog.kind === "save"
        ? ["save", { name, rule: dialog.rule, overwrite: false, ...entry }]
        : ["rename", { saved_id: dialog.savedId, new_name: name }];
      dialog.name = dialog.kind === "save" ? name : dialog.name;
    } else if (dialog.kind === "overwrite") {
      request = ["save", { name: dialog.name, rule: dialog.rule, overwrite: true, ...entry }];
      if (dialog.fromDraft) request[1].follow_origin = false;
    } else {
      request = ["delete", { saved_id: dialog.savedId }];
    }
    dialog.busy = true;
    dialog.error = "";
    this._renderSaved();
    const seq = this._savedRequest();
    let list;
    try {
      list = await this._savedWs(...request);
    } catch (err) {
      if (this._savedDialog !== dialog) return;
      dialog.busy = false;
      const code = err && err.code;
      if (dialog.kind === "save" && code === "name_exists") {
        // Ask before overwriting.
        this._savedDialog = { ...dialog, kind: "overwrite", error: "" };
        this._savedFocus = !!this._windowNode()?.contains(this.shadowRoot.activeElement);
      } else if ((dialog.kind === "save" || dialog.kind === "rename")
          && (code === "name_exists" || code === "name_invalid")) {
        dialog.error = this._savedErrorText(err);
        this._savedFocus = !!this._windowNode()?.contains(this.shadowRoot.activeElement);
      } else {
        this._savedDialog = null;
        this._savedFailed(err);
        if (code === "not_found") {
          this._loadSaved();
          this._reloadLink();
        }
      }
      this._renderSaved(0);
      return;
    }
    if (this._savedDialog === dialog) this._savedDialog = null;
    // 3.5.0: save answers {rotations, id, followed, failed}; the others a list.
    const reply = list && !Array.isArray(list) && typeof list === "object" ? list : null;
    const rotations = reply ? reply.rotations : list;
    if (Array.isArray(rotations)) this._takeSaved(seq, rotations);
    if (scope !== this._frameScope) {
      if (this._savedHost()) this._paintSavedPanel();
      return;
    }
    const done = {
      save: `Saved as ${dialog.name}`,
      overwrite: `Replaced ${dialog.name}`,
      rename: `Renamed to ${request[1].new_name}`,
      delete: `Deleted ${dialog.name}`,
    }[dialog.kind];
    this._savedOk = done + this._followText(reply);
    this._renderSaved(0);
    this._flashFollow(reply, this._savedOk);
    // The frame's link (and a rename or delete's label) comes from the index.
    this._reloadLink();
  }

  // {entry_id} for requests that may link or follow the pinned frame.
  _entryRef() {
    return this._frame && this._frame.entry_id ? { entry_id: this._frame.entry_id } : {};
  }

  // The frames that followed a save or update: "; Bedroom, Hall followed".
  _followText(reply) {
    const followed = reply && Array.isArray(reply.followed) ? reply.followed : [];
    return followed.length ? `; ${followed.join(", ")} followed` : "";
  }

  // The frames that did not follow, one line each.
  _failedLines(reply) {
    const failed = reply && Array.isArray(reply.failed) ? reply.failed : [];
    return failed.map((f) => `${f && f.title} didn't follow: ${f && f.error}`);
  }

  // The failures are an error note; the success text (when there is one) a flash.
  _flashFollow(reply, ok) {
    const lines = this._failedLines(reply);
    if (lines.length) {
      this._savedError = lines.join("\n");
      this._savedOk = "";
      this._renderSaved();
      this._flasher(lines.join("; "), 6000);
    } else if (ok) {
      this._flasher(ok, 4000);
    }
  }

  async _reloadLink() {
    if (this._detached) return;
    await this._load();
    this._renderSaved();
  }

  // The saved rotation the pinned frame follows: {id, name, edited} or null.
  _frameSaved() {
    const frame = this._index && this._index.frame ? this._index.frame : null;
    return frame && frame.saved && typeof frame.saved === "object" ? frame.saved : null;
  }

  // Update "<name>": the saved rotation takes the frame's rule; the frames
  // linked to it and unedited follow.
  async _updateSaved() {
    const saved = this._frameSaved();
    if (!saved || this._savedActionPending() || !this._hass || !this._frame) return;
    const scope = this._frameScope;
    this._savedDialog = null;
    this._savedNotes();
    this._savedBusy = true;
    this._renderSaved();
    const seq = this._savedRequest();
    let reply;
    try {
      reply = await this._savedWs("update", { saved_id: saved.id, entry_id: this._frame.entry_id });
    } catch (err) {
      if (scope !== this._frameScope) return;
      this._savedBusy = false;
      this._savedFailed(err);
      this._renderSaved(0);
      if (err && (err.code === "not_found" || err.code === "not_linked")) this._reloadLink();
      return;
    }
    if (reply && Array.isArray(reply.rotations)) this._takeSaved(seq, reply.rotations);
    if (scope !== this._frameScope) {
      if (this._savedHost()) this._paintSavedPanel();
      return;
    }
    this._savedBusy = false;
    this._savedOk = `Updated ${saved.name}${this._followText(reply)}`;
    this._renderSaved(0);
    this._flashFollow(reply, this._savedOk);
    this._reloadLink();
  }

  // Save as… / Save as new… in the Current rotation view: the frame's own
  // applied rule, not the builder's draft.
  _startSaveFrameRule() {
    const frame = this._index && this._index.frame ? this._index.frame : null;
    if (!frame || typeof frame.rule !== "string") return;
    if (!frame.rule.trim()) {
      // As in the editor, an empty rule is not worth a name.
      this._savedDialog = null;
      this._savedNotes();
      this._savedError = "Nothing to save: The rotation rule is empty.";
      this._renderSaved(0);
      return;
    }
    this._openSavedDialog({ kind: "save", rule: frame.rule });
  }

  // Capture the row's id before showing Rename or Delete. If it has no id,
  // read the list again instead.
  _startSavedRowDialog(kind, name) {
    const item = (this._saved || []).find((x) => x.name === name);
    if (!item || !item.id) {
      if (this._savedDialog) {
        this._savedDialog = null;
        this._renderSaved();
      }
      this._loadSaved();
      return;
    }
    this._openSavedDialog({ kind, name, savedId: item.id, value: kind === "rename" ? name : "" });
  }

  // Switch to: the frame's rule becomes the saved rule, byte for byte.
  async _switchSaved(name) {
    const item = (this._saved || []).find((x) => x.name === name);
    if (!item || this._savedBusy || this._applying) return;
    this._savedDialog = null;
    this._savedNotes();
    if (!this._hass || !this._frame) {
      this._savedError = "Not connected to Home Assistant";
      this._renderSaved(0);
      return;
    }
    const request = { rule: item.rule, echoed: false, ruleUpdates: 0, sawExternalRule: false, switching: true };
    const draftAtSwitch = this._items;
    this._applying = request;
    this._renderSaved();
    let error = null;
    let count = null;
    try {
      const data = { rule: item.rule, saved_link: item.id };
      if (item.id) data.verify_saved_rule = true;
      const result = await this._hass.callService(
        DOMAIN, "set_rule", data, { entity_id: this._frameEntity() }, false, true);
      const response = result && result.response ? result.response : null;
      if (response && response.error) error = String(response.error);
      else if (response && Number.isFinite(response.count)) count = response.count;
    } catch (err) {
      error = this._errorText(err);
    }
    if (this._applying !== request) return;
    if (error) {
      this._applying = false;
      this._savedError = error;
      this._renderSaved(0);
      this._flasher(error, 4000);
      this._loadSaved({ afterPending: true });
      return;
    }
    // Only replace the draft if nobody edited it while the service ran.
    // The items array changes even when an edit only adds a blank group.
    const loadedSwitchDraft = !request.sawExternalRule && this._items === draftAtSwitch;
    if (loadedSwitchDraft) this._loadDraft(item.rule);
    const confirmed = await this._refreshRuleWrite(request);
    if (this._applying !== request) return;
    let loaded = loadedSwitchDraft;
    if (confirmed && this._appliedRuleOverride === confirmed && !loadedSwitchDraft && this._items === this._loadedDraftItems) {
      this._loadDraft(request.rule);
      loaded = true;
    }
    this._applying = false;
    this._savedOk = count === null ? `Switched to ${item.name}` : `Switched to ${item.name}: ${count} artworks in the rotation`;
    if (this._view === FrameCuratorCard.ROTATION_VIEW) this._resetPaging();
    this._render();
    // The new draft selects its first group.
    if (loaded && this._builder) this._revealManagerTab();
    const box = this._savedBox();
    if (box) box.scrollTop = 0;
    this._flasher(this._savedOk, 4000);
  }

  _onSavedInput(event) {
    const field = event && event.target;
    if (!field || !field.classList || !field.classList.contains("saved-name") || !this._savedDialog) return;
    this._savedDialog.value = String(field.value ?? "");
  }

  _savedDialogVisible() {
    return !!this._savedDialog && this._nav.cur?.pane === "saved";
  }

  // Keys in the dialog: Enter confirms in the name field, Escape cancels
  // (handled here, so the window's Escape does not go Back).
  _onSavedKey(event) {
    if (!this._savedDialogVisible() || !event) return;
    if (event.key === "Escape") {
      event.preventDefault();
      this._cancelSavedDialog();
      return true;
    }
    const field = event.target;
    if (event.key === "Enter" && field && field.classList && field.classList.contains("saved-name")) {
      event.preventDefault();
      this._confirmSaved();
    }
  }

  _savedDialogHtml() {
    const d = this._savedDialog;
    if (!d) return "";
    const name = this._esc(d.name);
    const off = d.busy ? " disabled" : "";
    let body;
    let ok;
    if (d.kind === "save" || d.kind === "rename") {
      const label = d.kind === "save"
        ? (d.fromDraft ? "Save these rules as" : "Save the current rotation as")
        : `Rename “${name}” to`;
      body = `<label class="sd-label">${label}
          <input class="saved-name" type="text" maxlength="${SAVED_NAME_MAX}" value="${this._esc(d.value)}" placeholder="Name" aria-label="Name"${off}>
        </label>`;
      ok = d.kind === "save" ? "Save" : "Rename";
    } else if (d.kind === "overwrite") {
      body = `<div>A saved rotation is already called “${name}”. Replace it with ${d.fromDraft ? "these rules" : "the current rotation"}?
        ${d.fromDraft ? "Other frames that follow this rotation can change." : ""}</div>`;
      ok = "Replace";
    } else {
      body = `<div>Delete the saved rotation “${name}”?</div>`;
      ok = "Delete";
    }
    return `<div class="sdialog" role="dialog" aria-label="${ok}">
        ${body}
        ${d.error ? `<div class="warn">${this._esc(d.error)}</div>` : ""}
        <div class="row">
          <button class="pill" data-act="saved-ok"${off}>${ok}</button>
          <button class="pill" data-act="saved-cancel">Cancel</button>
        </div>
      </div>`;
  }

  // The error (one line per failed frame) or, failing that, the success note.
  _savedNotesHtml() {
    if (this._savedError) {
      return `<div class="warn">${String(this._savedError).split("\n").map((l) => this._esc(l)).join("<br>")}</div>`;
    }
    return this._savedOk ? `<div class="ok">${this._esc(this._savedOk)}</div>` : "";
  }

  // A rule cut to `max` characters plus "…" (a saved row's tooltip).
  _shortRule(rule, max) {
    const text = String(rule ?? "");
    return text.length > max ? `${text.slice(0, max)}…` : text;
  }

  _indexRuleKey() {
    return this._rotationKey(this._index?.frame?.rule);
  }

  // The saved rotation with the rule of `key`, the frame's linked one first.
  _savedMatch(key) {
    const same = (this._saved || []).filter((item) => this._rotationKey(item.rule) === key);
    return same.find((item) => item.id === this._frameSaved()?.id) || same[0];
  }

  // Is the rule of `key` saved? The index is newer than the list, so an
  // unedited link answers first for the index rule. For another rule (an old
  // rule entity) an unedited link says nothing.
  _savedState(key = this._indexRuleKey()) {
    const linked = this._frameSaved();
    if (linked && !linked.edited && key === this._indexRuleKey()) return { kind: "saved", name: linked.name };
    const match = this._savedMatch(key);
    if (match) return { kind: "saved", name: linked && match.id === linked.id ? linked.name : match.name };
    if (linked?.edited) return { kind: "edited", name: linked.name };
    return { kind: this._saved ? "none" : "unknown", name: "" };
  }

  _savedLabelHtml() {
    const { kind, name } = this._savedState();
    // Only the name gives way to "…": the state stays readable.
    const text = { saved: `Saved: ${name}`, edited: name, none: "Not saved", unknown: "Saved rotations" }[kind];
    return `${this._savedSignHtml(kind)}<span>${this._esc(text)}</span>${kind === "edited" ? "<i>, edited</i>" : ""}`;
  }

  _savedSignHtml(kind) {
    if (kind === "unknown") return "";
    return `<svg class="saved-sign ${kind}" viewBox="0 0 12 12" width="12" height="12" aria-hidden="true">${
      kind === "saved" ? `<path d="M1.5 6.5l3 3 6-7"/>` : `<circle cx="6" cy="6" r="4"/>`}</svg>`;
  }

  // The box of Manage rotation and of Current rotation. Only the first has a
  // draft: its Save as… takes the edits, and Update waits until there are none.
  // Every caller writes the result, so `_savedMarkup` is what the box shows.
  _savedHtml(rotation) {
    const list = this._saved || [];
    const off = this._savedActionPending() ? " disabled" : "";
    const switchOff = this._applying ? " disabled" : off;
    const manager = this._builder;
    const { kind, name: current } = this._savedState(rotation.applied);
    const hint = manager ? "Apply a saved rule to this frame." : {
      saved: `Plays the saved rotation <b>${this._esc(current)}</b>.`,
      edited: `Plays <b>${this._esc(current)}</b> with unsaved changes.`,
      none: "This rotation is not saved.",
      unknown: "",
    }[kind];
    const update = kind === "edited" && !(manager && rotation.changed)
      ? `<button class="pill on" data-act="rot-update"${off}>Update ${this._esc(current)}</button>` : "";
    const rows = list.map((item) => {
      const name = this._esc(item.name);
      const key = this._rotationKey(item.rule);
      const readable = this._readableRule(item.rule);
      const title = escapeRuleText(this._shortRule(readable, SAVED_TITLE_MAX));
      const status = key === rotation.applied
        ? `${this._savedSignHtml("saved")}Applied to this frame`
        : manager && key === rotation.edited ? "Matches edits"
        : kind === "edited" && item.id === this._frameSaved().id ? `${this._savedSignHtml("edited")}Edited on this frame` : ruleDisplayHtml(readable);
      return `<div class="srow">
          <div class="saved-description" title="${title}">
            <strong class="sname">${name}</strong><span class="saved-status">${status}</span>
          </div>
          <button class="pill saved-apply" data-act="saved-switch" data-name="${name}" aria-label="Apply ${name} to this frame"${switchOff}>
            ${FrameCuratorCard.ICON_FORWARD}<span class="wide-only">Apply to frame</span>
          </button>
          <button class="pill quiet" data-act="saved-rename" data-name="${name}" aria-label="Rename ${name}"${off}>${ICON_RENAME}<span class="wide-only"> Rename</span></button>
          <button class="pill quiet danger" data-act="saved-delete" data-name="${name}" aria-label="Delete ${name}"${off}>${ICON_TRASH}<span class="wide-only"> Delete</span></button>
        </div>`;
    }).join("");
    const empty = this._saved === null
      ? (this._savedError ? "" : `<div class="muted">Loading…</div>`)
      : `<div class="muted">No saved rotations yet.</div>`;
    this._savedMarkup = `<div class="saved">
        <div class="saved-head">
          <div><h2>Saved rotations</h2>
            <p class="manager-hint">${hint}</p></div>
          <div class="saved-actions">${update}
            <button class="pill" data-act="${manager ? "saved-save" : "rot-save"}"><span aria-hidden="true">+</span> ${kind === "edited" ? "Save as new…" : "Save as…"}</button></div></div>
        ${this._savedDialogHtml()}
        ${this._savedNotesHtml()}
        ${rows || empty}
      </div><!-- /saved -->`;
    return this._savedMarkup;
  }

  // After a render: the dialog's name field keeps (or, just opened, gets)
  // the focus and caret; a confirmation (Delete, Replace) keeps or gets it
  // on its primary button.
  _savedFieldFocus() {
    const active = this.shadowRoot ? this.shadowRoot.activeElement : null;
    if (active && active.dataset && active.dataset.act === "saved-ok") return { ok: true };
    if (!active || !active.classList || !active.classList.contains("saved-name")) return null;
    return { start: active.selectionStart, end: active.selectionEnd };
  }

  _restoreSavedFocus(caret) {
    const fresh = this._savedFocus;
    this._savedFocus = false;
    if (!caret && !fresh) return;
    const input = this.shadowRoot.querySelector(".saved-name");
    if (!input) {
      const ok = this.shadowRoot.querySelector('.sdialog button[data-act="saved-ok"]');
      if (ok && typeof ok.focus === "function") ok.focus({ preventScroll: true });
      return;
    }
    if (caret && caret.ok) caret = null;
    if (typeof input.focus !== "function") return;
    input.focus({ preventScroll: true });
    if (typeof input.setSelectionRange !== "function") return;
    const end = String(input.value || "").length;
    try {
      if (caret && caret.start != null) input.setSelectionRange(caret.start, caret.end ?? caret.start);
      else input.setSelectionRange(0, end);
    } catch (err) {
      /* a type without a caret */
    }
  }

  // ---- ⚙ panel: the pinned frame's settings entities ----

  _settingsSignature() {
    const states = this._hass ? this._hass.states : {};
    return [...SETTINGS.map(([key]) => key), "previous", "next", "shuffle", "trim_tv"].map((key) => {
      const id = this._entities[key];
      const state = id ? states[id] : null;
      if (!state) return `${key}:${id || ""}:-`;
      const a = state.attributes || {};
      return `${key}:${id}:${state.state}:${JSON.stringify([a.options, a.min, a.max, a.step, a.mode])}`;
    }).join("|");
  }

  // Values follow hass: a state change re-renders the open panel, except
  // while the user is editing one of its controls (a re-render would replace
  // the control under them); that control's change or blur catches up.
  _followSettings() {
    if (!this._builder || this._configError) return;
    if (this._settingsSignature() === this._settingsSig) return;
    if (this._editingSetting()) {
      this._settingsStale = true;
      return;
    }
    this._settingsStale = false;
    this._render();
  }

  _editingSetting() {
    const active = this.shadowRoot ? this.shadowRoot.activeElement : null;
    return !!(active && active.dataset && active.dataset.set);
  }

  // After a settings control's change or blur: apply a deferred re-render.
  _settingsEditDone(event) {
    const field = event && event.target;
    if (!field || !field.dataset || !field.dataset.set || !this._settingsStale) return;
    if (event.type === "focusout") {
      // Focus moving to another settings control: still editing.
      const next = event.relatedTarget;
      if (next && next.dataset && next.dataset.set) return;
    }
    this._settingsStale = false;
    if (this._builder && !this._configError && this._settingsSignature() !== this._settingsSig) {
      this._render();
    }
  }

  _settingsHtml() {
    const states = this._hass ? this._hass.states : {};
    const sections = { Rotation: [], Display: [], Cache: [] };
    for (const [key, label, kind, section, unit] of SETTINGS) {
      const id = this._entities[key];
      if (!id) continue;
      const state = states[id];
      const attrs = (state && state.attributes) || {};
      const disabled = !state || state.state === "unavailable" ? " disabled" : "";
      const value = state ? state.state : "";
      let control;
      if (kind === "switch") {
        control = `<input type="checkbox" role="switch" data-set="${key}" ${value === "on" ? "checked" : ""}${disabled}>`;
      } else if (kind === "select") {
        const options = Array.isArray(attrs.options) ? [...attrs.options] : [];
        if (value && !EMPTY_STATES.includes(value) && !options.includes(value)) options.unshift(value);
        control = `<select data-set="${key}"${disabled}>${options
          .map((o) => `<option value="${this._esc(o)}"${o === value ? " selected" : ""}>${this._esc(o)}</option>`)
          .join("")}</select>`;
      } else {
        const bound = (name) => (Number.isFinite(Number(attrs[name])) && attrs[name] !== null && attrs[name] !== undefined
          ? ` ${name}="${this._esc(attrs[name])}"` : "");
        const type = attrs.mode === "slider" ? "range" : "number";
        control = `<input type="${type}" data-set="${key}"${bound("min")}${bound("max")}${bound("step")} value="${this._esc(EMPTY_STATES.includes(value) ? "" : value)}"${disabled}>`;
        if (type === "range") control += `<span class="c" aria-hidden="true">${this._esc(value)}</span>`;
        else if (unit) control += `<span class="setting-unit">${unit}</span>`;
      }
      sections[section].push(`<label class="setting"><span class="sl">${label}</span><span class="setting-control">${control}</span></label>`);
    }
    const trim = this._pressButtons([["trim_tv", "Trim TV now"]]);
    if (trim) sections.Cache.push(`<div class="setting-trim">${trim}</div>`);
    const cards = Object.entries(sections).filter(([, rows]) => rows.length).map(([title, rows]) =>
      `<div class="settings-section" data-setting-section="${title}"><h3>${title}</h3>${rows.join("")}</div>`).join("");
    return `<div class="settings">
      <h2>Frame settings</h2>
      <p class="manager-hint">These controls change the frame directly.</p>
      ${cards ? `<div class="sgrid">${cards}</div>` : `<div class="muted">No frame settings available.</div>`}
    </div>`;
  }

  _pressButtons(actions) {
    return actions
      .filter(([key]) => this._entities[key])
      .map(([key, label]) => `<button class="pill small" data-act="press" data-key="${key}">${label}</button>`)
      .join("");
  }

  _playbackHtml() {
    const playlist = this._playlist();
    const current = this._currentName();
    const picture = current && this._index.items.find((item) => item.id === current);
    const buttons = this._pressButtons([
      ["previous", "⏮ Previous"],
      ["next", "Next ⏭"],
      ["shuffle", "⤮ Shuffle"],
    ]);
    return `<div class="playback">
      <div class="settings-head">Playback</div>
      <div class="now-playing">
        ${picture?.thumb ? `<img src="${this._esc(picture.thumb)}" alt="">` : ""}
        ${current ? `<div class="now-picture">
          <strong>${this._esc(picture?.name || current)}</strong>
          <div class="muted">Now showing · ${this._index.frame.cursor + 1} of ${playlist.length}</div>
        </div>` : `<span class="muted">${playlist.length ? "No current picture." : "No pictures in this rotation."}</span>`}
        ${buttons ? `<div class="row">${buttons}</div>` : ""}
      </div>
    </div>`;
  }

  _onChange(event) {
    const field = event.target;
    if (field && field.classList && field.classList.contains("sort")) {
      this._setSort(field.value);
      return;
    }
    const key = field && field.dataset ? field.dataset.set : null;
    const spec = key && SETTINGS.find(([k]) => k === key);
    const id = spec && this._entities[key];
    if (!id || !this._hass) return;
    const domain = id.split(".")[0];
    let call;
    if (spec[2] === "switch") {
      call = [domain, field.checked ? "turn_on" : "turn_off", {}];
    } else if (spec[2] === "select") {
      call = [domain, "select_option", { option: field.value }];
    } else {
      const value = Number(field.value);
      if (field.value === "" || !Number.isFinite(value)) return;
      call = [domain, "set_value", { value }];
    }
    this._entityCall(...call, id, spec[1]);
  }

  _press(key) {
    const id = this._entities[key];
    if (!id || !this._hass) return;
    if (["trim_tv", "next", "previous"].includes(key) && this._asleepFlash()) return;
    const label = { trim_tv: "Trim TV", next: "Next", previous: "Previous", shuffle: "Shuffle" }[key] || key;
    this._entityCall(id.split(".")[0], "press", {}, id, label);
  }

  _entityCall(domain, service, data, entityId, label) {
    // A TV-backed setting is unavailable while the TV sleeps.
    const target = this._hass && this._hass.states ? this._hass.states[entityId] : null;
    if (target && target.state === "unavailable" && this._asleepFlash()) return;
    const scope = this._frameScope;
    Promise.resolve()
      .then(() => this._hass.callService(domain, service, data, { entity_id: entityId }, false))
      .catch((err) => {
        if (scope !== this._frameScope) return;
        // The control shows the value it was set to; put hass's value back.
        this._update();
        this._flasher(`${label} failed: ${this._errorText(err)}`, 4000);
      });
  }

  // One status chip per tile: on the TV wins over cached on Home Assistant.
  _statusChip(item, onTv) {
    if (onTv) return `<span class="badge tv" title="Uploaded to the TV">Cached TV</span>`;
    if (item.cached) return `<span class="badge cached" title="Cached on Home Assistant">Cached HA</span>`;
    return "";
  }

  _tileFootState(item, onTv) {
    return `${item.missing ? "missing" : item.fav ? "favorite" : "photo"}:${onTv ? "tv" : item.cached ? "ha" : ""}`;
  }

  _openPhotoButton(item) {
    return `<button type="button" class="tile-open" data-act="open-photo" data-id="${this._esc(item.id)}"
      aria-label="Open ${this._esc(item.name)}"></button>`;
  }

  // Top row: the Now badge; a tile that can be moved also has its number and
  // the drag handle.
  _tileHeadInner(item, { current, positions }) {
    return `${positions ? `<span class="pos">${positions.get(item.id) + 1}</span>` : ""}
        <span class="tmid">${item.id === current ? `<span class="badge now">Now</span>` : ""}</span>
        ${positions ? `<span class="handle" title="Drag to reorder">⠿</span>` : ""}`;
  }

  // Bottom row of a tile: ♡ (left), status chip, ▣ (right).
  _tileFootInner(item, onTv) {
    const id = this._esc(item.id);
    const chip = `<span class="tmid">${this._statusChip(item, onTv)}</span>`;
    if (item.missing) return chip;
    return `<button class="ov fav ${item.fav ? "on" : ""}" data-act="fav" data-id="${id}"
        title="${item.fav ? "Remove from favorites" : "Add to favorites"}">${item.fav ? "♥" : "♡"}</button>${chip}<button class="ov tv" data-act="tv" data-id="${id}" title="Show now" aria-label="Show now">▣</button>`;
  }

  // The playlist item at the cursor (the one showing now), or null.
  _currentName() {
    const frame = this._index && this._index.frame;
    if (!frame || !Number.isInteger(frame.cursor)) return null;
    const playlist = Array.isArray(frame.playlist) ? frame.playlist : [];
    return frame.cursor >= 0 && frame.cursor < playlist.length ? playlist[frame.cursor] : null;
  }

  _onTvSet() {
    const frame = this._index && this._index.frame ? this._index.frame : {};
    return new Set(frame.on_tv || []);
  }

  _galleryExpanded() {
    return this._viewKind() === "tag" && !!this._nav.cur?.galleryOpen;
  }

  // What a view adds to the shared gallery: `state` beside its title, `actions`
  // before the size control, and a `panel` between the header and the photos.
  // The editor of a tag gallery scrolls with the photos (`top`); its `bar` stays below them.
  _viewExtras() {
    const kind = this._viewKind();
    if (kind === "rotation") {
      const open = this._nav.cur?.pane === "saved";
      const now = this._nowText();
      const link = now && `<span class="now-at"><span class="muted long">· </span><button class="now-link" data-act="show-current" title="Show the current photo">${now}</button></span>`;
      return {
        state: `<span class="playing">${link}${this._disclosureButton("saved", `<span class="saved-label">${this._savedLabelHtml()}</span>`, open)}</span>`,
        actions: `<span class="gallery-split">
            <button data-act="pl-previous" title="Previous" aria-label="Previous">${FrameCuratorCard.ICON_PREVIOUS}<span class="long">Previous</span></button>
            <button data-act="pl-next" title="Next" aria-label="Next"><span class="long">Next</span>${FrameCuratorCard.ICON_NEXT}</button>
          </span>
          <span class="gallery-split"><button data-act="pl-shuffle" title="Shuffle, keeping the current item first" aria-label="Shuffle">${FrameCuratorCard.ICON_SHUFFLE}<span class="long">Shuffle</span></button></span>`,
        panel: `<p class="sr">With a keyboard, open a photo for Play next and Move to end.</p>
        ${this._disclosurePane("saved", "Saved rotations", open, this._savedHtml(this._savedComparison()))}`,
      };
    }
    if (kind !== "tag") return { state: "", actions: "", panel: "" };
    const parts = this._editorParts();
    return {
      state: "",
      actions: this._disclosureButton("rotation", "Edit rotation", parts.open, "gallery-expand"),
      panel: "",
      top: this._disclosurePane("rotation", "Edit rotation", parts.open, `<div class="builder rotation-edit">${parts.editor}</div>`),
      bar: this._rotationBarHtml(parts),
    };
  }

  // The window's contents for every grid view (3.4.0: inside the one window).
  _gridHtml() {
    const { state, actions, panel, top = "", bar = "" } = this._viewExtras();
    const title = this._esc(this._viewTitle());
    return `${this._windowHead(`<span class="heading" title="${title}"><strong>${title}</strong>
            <span class="muted count">${this._countText()}</span></span>
          ${state}
          ${actions}
          ${this._previewSizeHtml()}
          ${this._sortHtml()}`, "gallery-head sized")}
        ${panel}
        <div class="scroll">${top}${this._grid()}</div>
        ${bar}`;
  }

  _dragTile(event) {
    const target = event && event.target;
    return target && target.closest ? target.closest(".ptile") : null;
  }

  _onDragStart(event) {
    const tile = this._dragTile(event);
    if (!tile) return;
    this._drag = { name: tile.dataset.name, at: Date.now() };
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      // Firefox starts no drag without data.
      try { event.dataTransfer.setData("text/plain", tile.dataset.name); } catch (err) { /* ignore */ }
    }
  }

  // dragenter and dragover must both be cancelled over a tile, or the
  // browser shows "no drop" and never fires drop.
  _onDragOver(event) {
    if (!this._drag || this._drag.pointer || !this._dragTile(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
  }

  _onDrop(event) {
    const drag = this._drag;
    const tile = this._dragTile(event);
    if (!drag || drag.pointer || !tile) return;
    event.preventDefault();
    this._endDrag();
    this._movePlaylist(drag.name, tile.dataset.name);
  }

  // Ends any drag and runs a render that was held back while it was active.
  _endDrag() {
    clearTimeout(this._drag?.timer);
    this._drag?.over?.classList.remove("drop");
    this._drag = null;
    if (this._renderHeld) {
      this._renderHeld = false;
      this._render();
    }
  }

  // A render replaces the shadow DOM; during a drag that would remove the
  // drag source and the tiles under the pointer. Hold it until the drop,
  // but never for longer than a minute (a lost dragend must not freeze it).
  _holdRender() {
    // A crop drag holds renders the same way: a render would detach the
    // window element the drag moves (2.0.4). Check the crop drag first.
    const slot = this._cropDrag ? "_cropDrag" : "_drag";
    const drag = this[slot];
    if (!drag) return false;
    if (Date.now() - (drag.at || 0) > 60000) {
      this[slot] = null;
      return false;
    }
    this._renderHeld = true;
    return true;
  }

  // Touch: HTML5 drag does not start from a finger, so the ⠿ handle starts a
  // pointer drag and the tile under the finger at release is the target.
  _onPointerDown(event) {
    if (event.pointerType === "mouse") return;
    const target = event.target;
    if (!target || !target.closest || !target.closest(".handle")) return;
    const tile = target.closest(".ptile");
    if (!tile) return;
    this._drag = { name: tile.dataset.name, pointer: true, at: Date.now(), tile };
    if (event.preventDefault) event.preventDefault();
  }

  _tileAt(x, y) {
    return this.shadowRoot?.elementFromPoint?.(x, y)?.closest?.(".ptile") || null;
  }

  _onPointerMove(event) {
    if (event.pointerType === "mouse") return;
    const drag = this._drag;
    if (!drag?.pointer) return;
    Object.assign(drag, { x: event.clientX, y: event.clientY, at: Date.now() });
    drag.timer ??= setTimeout(() => this._dragStep(drag), 16);
  }

  // While the finger holds a tile: scroll when it is within 64 px of an edge
  // of the list, the nearer the faster, and frame the tile under it.
  _dragStep(drag) {
    const scroll = this.shadowRoot.querySelector(".panel.viewer .scroll");
    if (this._drag === drag && (!scroll || drag.tile.isConnected === false)) this._endDrag();
    if (this._drag !== drag) {
      drag.over?.classList.remove("drop");
      return;
    }
    const { top, bottom } = scroll.getBoundingClientRect();
    const depth = (px) => Math.max(0, Math.min(64, px + 64));
    const before = scroll.scrollTop;
    scroll.scrollTop += (depth(drag.y - bottom) - depth(top - drag.y)) / 4;
    // A list that stands still must not keep a lost drag alive (_holdRender).
    if (scroll.scrollTop !== before) drag.at = Date.now();
    const over = this._tileAt(drag.x, drag.y);
    if (over !== drag.over) {
      drag.over?.classList.remove("drop");
      over?.classList.add("drop");
      drag.over = over;
    }
    drag.timer = setTimeout(() => this._dragStep(drag), 16);
  }

  _onPointerUp(event) {
    const drag = this._drag;
    if (!drag || !drag.pointer) return;
    const tile = this._tileAt(event.clientX, event.clientY);
    this._endDrag();
    if (!tile) return;
    if (event.preventDefault) event.preventDefault();
    this._movePlaylist(drag.name, tile.dataset.name);
  }

  // Starting an HTML5 drag fires pointercancel at the source (HTML drag and
  // drop processing model, step 10). Only a pointer (touch) drag ends here;
  // clearing a mouse drag here made every dragover refuse the drop.
  _onPointerCancel() {
    if (this._cropDrag) this._endCropDrag();
    if (this._drag && this._drag.pointer) this._endDrag();
  }

  _largeUrl(item) {
    return `${item.thumb}&width=960`;
  }

  // What the tiles of the open view share, read once per pass. `positions`
  // (name to place in the play order) is there when tiles can be moved.
  _tileContext() {
    const positions = this._viewKind() === "rotation" ? new Map(this._playlist().map((name, i) => [name, i])) : null;
    return { onTv: this._onTvSet(), size: this._previewSize(), current: this._currentName(), positions };
  }

  _tile(item, context) {
    const id = this._esc(item.id);
    const { onTv, size, positions } = context;
    const tv = onTv.has(item.id);
    // The browser's own image drag would take the place of moving the tile.
    const still = positions ? ` draggable="false"` : "";
    const large = size === "m" || size === "l"
      ? `<img class="hi" alt="" decoding="async"${still}${item.thumb ? ` data-src="${this._esc(this._largeUrl(item))}"` : ""}>` : "";
    const picture = item.missing ? `<div class="missing">${id}</div>`
      : `<img class="thumb" loading="lazy"${still}${item.thumb ? ` src="${this._esc(item.thumb)}"` : ""} alt="${this._esc(item.name)}">
      ${large}
      ${this._openPhotoButton(item)}`;
    const move = positions ? ` data-pos="${positions.get(item.id)}" data-name="${id}" draggable="true"` : "";
    return `<div class="tile${positions ? " ptile" : ""}" data-id="${id}"${move} data-foot="${this._tileFootState(item, tv)}">
      ${picture}
      <div class="thead">${this._tileHeadInner(item, context)}</div>
      <div class="tfoot">${this._tileFootInner(item, tv)}</div>
    </div>`;
  }

  _grid() {
    const total = this._pageTotal();
    if (!total) return this._index?.items.length === 0 ? this._emptyLibraryHtml() : `<div class="muted pad">Nothing here yet.</div>`;
    const choice = this._previewChoice();
    return `
      <div class="grid${choice ? ` ps-${choice}` : ""}">${this._pageTilesHtml(0, this._visible)}</div>
      ${this._pageEndHtml(Math.min(this._visible, total), total)}`;
  }

  _emptyLibraryHtml() {
    const inbox = "the configured Inbox folder (default: <code>/media/frame/inbox</code>)";
    if (this._canProcessInbox()) {
      return `<div class="muted pad">
        <p>No artworks yet. Add photos to ${inbox}, then press <strong>Process Inbox</strong>.</p>
        <button class="pill" data-act="process-inbox">Process Inbox</button>
      </div>`;
    }
    return `<div class="muted pad">
      <p>No artworks yet. On the library primary, put images in ${inbox}.</p>
      <p>On that Home Assistant, open Developer Tools → Actions and run <strong>Process inbox</strong> (<code>frame_curator.process_inbox</code>). Target a frame on the primary.</p>
    </div>`;
  }

  // `_loadNextPage` serves the sentinel and its button fallback when
  // IntersectionObserver is unavailable. Append in place to keep scroll,
  // focus and open state.

  _canObserve() {
    return typeof IntersectionObserver === "function";
  }

  _pageEndInner(shown, total) {
    const n = Number(shown);
    const all = Number(total);
    if (n >= all) return `All ${all} shown`;
    if (this._canObserve()) return `Loading… ${n} of ${all}`;
    return `<span>${n} of ${all} shown</span><button class="more" data-act="more">Show more (${all - n} left)</button>`;
  }

  _pageEndHtml(shown, total) {
    return `<div class="pageend muted">${this._pageEndInner(shown, total)}</div><div class="sentinel" aria-hidden="true"></div>`;
  }

  // The open paged list: a view, or the photos of the manager. Its grid, end
  // line and sentinel stand in `box`; `root` is what scrolls.
  _pager() {
    if (this._view) return { root: ".panel.viewer .scroll", box: ".panel.viewer", items: () => this._viewItems(), tiles: (from, to) => this._pageTilesHtml(from, to) };
    if (this._builder) return { root: ".bgrid.scroll", box: ".manager-photos", items: () => this._managerItems(), tiles: (from, to) => this._managerTilesHtml(from, to) };
    return null;
  }

  _pageTotal() {
    return this._pager()?.items().length ?? 0;
  }

  _pageTilesHtml(from, to) {
    const context = this._tileContext();
    return this._viewItems().slice(from, to).map((item) => this._tile(item, context)).join("");
  }

  _loadNextPage() {
    const pager = this._pager();
    if (!pager || !this._index) return false;
    const total = this._pageTotal();
    if (this._visible >= total) return false;
    const from = this._visible;
    this._visible = Math.min(total, from + this._config.page_size);
    const root = this.shadowRoot;
    const grid = root.querySelector(`${pager.box} .grid`);
    const end = root.querySelector(`${pager.box} .pageend`);
    if (grid && end && typeof grid.insertAdjacentHTML === "function") {
      grid.insertAdjacentHTML("beforeend", pager.tiles(from, this._visible));
      end.innerHTML = this._pageEndInner(this._visible, total);
      if (this._view) this._shownIds = this._visibleIds();
      this._syncLarge();
      this._reobserve(total);
    } else {
      this._render();
    }
    return true;
  }

  // Scroll to the current photo: a whole row at the top, the photo near the
  // middle. The page after the photo's page fills the window below it.
  _showCurrent(keyboard) {
    const id = this._currentName();
    if (id === null) return;
    this._ensureLoaded(id);
    if (this._playlist().indexOf(id) >= this._visible - this._config.page_size) this._loadNextPage();
    const tile = [...this.shadowRoot.querySelectorAll(".panel.viewer .tile")].find((el) => el.dataset.id === id);
    const scroll = tile?.closest(".scroll");
    if (!scroll) return;
    const box = scroll.getBoundingClientRect();
    const { top, height } = tile.getBoundingClientRect();
    const gap = parseFloat(window.getComputedStyle(tile.parentNode).rowGap) || 0;
    const row = height + gap;
    const above = Math.round((box.height - height) / 2 / row) * row;
    scroll.scrollTop = Math.ceil(scroll.scrollTop + top - box.top - gap - above);
    this._scroll.view = scroll.scrollTop;
    if (keyboard) tile.querySelector(".tile-open")?.focus({ preventScroll: true });
  }

  // Load through the current picture. Update its grid or manager entry in
  // history so Back restores the larger visible count.
  _ensureLoaded(id) {
    if (!this._index) return;
    if (this._view) {
      const pos = this._viewItems().findIndex((item) => item.id === id);
      let guard = 0;
      while (pos >= this._visible && guard < 1000 && this._loadNextPage()) guard += 1;
      return;
    }
    const below = this._nav.back[this._nav.back.length - 1];
    const manager = below?.kind === "builder";
    if (!manager && below?.kind !== "grid") return;
    // The manager's list is the one the photo steps through.
    const list = manager ? this._lbList : this._viewItems(below.view).map((item) => item.id);
    const pos = list.indexOf(id);
    const page = this._config.page_size;
    let visible = below.visible || page;
    while (pos >= visible && visible < list.length) visible = Math.min(list.length, visible + page);
    if (!manager || visible > page) below.visible = visible;
  }

  // After every render: a new observer on the sentinel, rooted at the scroll
  // box of the open list, starting the next page one screen early.
  _syncObserver() {
    this._syncLarge();
    if (this._observer) {
      this._observer.disconnect();
      this._observer = null;
    }
    const pager = this._pager();
    if (!pager || this._detached || !this._index || !this._canObserve()) return;
    if (this._visible >= this._pageTotal()) return;
    const root = this.shadowRoot.querySelector(pager.root);
    const sentinel = this.shadowRoot.querySelector(`${pager.box} .sentinel`);
    if (!root || !sentinel) return;
    this._observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) this._loadNextPage();
    }, { root, rootMargin: "0px 0px 100% 0px" });
    this._observer.observe(sentinel);
  }

  // After an append: stop at the end; otherwise observe again, which reports
  // the sentinel's state at once (it may still be within the margin).
  _reobserve(total) {
    if (!this._observer) return;
    const sentinel = this.shadowRoot.querySelector(`${this._pager()?.box} .sentinel`);
    if (this._visible >= total || !sentinel) {
      this._observer.disconnect();
      this._observer = null;
      return;
    }
    this._observer.unobserve(sentinel);
    this._observer.observe(sentinel);
  }

  // The card title on its own line, styled like an ha-card header (2.1.0).
  // An empty or null `title` leaves no element, so no gap above the controls.
  _titleHtml() {
    const title = this._config.title;
    if (title === null || title === undefined || String(title) === "") return "";
    return `<h1 class="card-header">${this._esc(title)}</h1>`;
  }

  _esc(value) {
    return escapeHtml(value);
  }

  // Keep filter text in card state (`_tagFilter`) because a full repaint
  // rebuilds the input. Do not store it across reloads.

  _tagQuery() {
    return this._tagFilter.trim().toLowerCase();
  }

  _tagRotationCounts() {
    const playlist = this._playlist();
    return this._kept("tagRotation", [this._index, playlist], () => {
      const counts = new Map();
      const names = new Set(playlist);
      const library = this._libraryTags();
      for (const item of this._index?.items || []) {
        if (!names.has(item.id)) continue;
        for (const tag of new Set(item.tags.map((name) => name.toLowerCase()))) {
          if (library.has(tag)) counts.set(tag, (counts.get(tag) || 0) + 1);
        }
      }
      return counts;
    });
  }

  _ruleTagScope() {
    const rule = this._appliedRule();
    return this._kept("ruleTagScope", [this._index, rule], () => {
      const inc = new Set(), exc = new Set();
      for (const group of this._parseRule(rule).groups) {
        for (const term of group.inc) inc.add(term);
        for (const term of group.exc) exc.add(term);
      }
      const all = new Set([...inc, ...exc]);
      const library = this._libraryTags();
      const tags = new Map(), missing = [];
      for (const key of [...all].sort((a, b) => a.localeCompare(b))) {
        const marks = { inc: inc.has(key), exc: exc.has(key) };
        if (library.has(key)) tags.set(key, { name: library.get(key).name, ...marks });
        else missing.push({ key, name: key, ...marks });
      }
      return { count: all.size, all, tags, missing };
    });
  }

  _libraryShows(name, query = this._tagQuery(), counts = this._tagRotationCounts(), ruleScope = this._ruleTagScope()) {
    const key = String(name ?? "").toLowerCase();
    if (query) return key.includes(query);
    if (this._libScope === "rotation") return counts.has(key);
    if (this._libScope === "rule") return ruleScope.all.has(key);
    return true;
  }

  _libraryBarHtml(counts, query, shown = 0, ruleScope = this._ruleTagScope()) {
    const librarySize = this._libraryTags().size;
    if (query) {
      const total = librarySize + (this._libScope === "rule" ? ruleScope.missing.length : 0);
      return `<span class="picker-found">${shown} of ${total} tags</span><button class="save-link" data-act="clear-tag-filter">Clear search</button>`;
    }
    const scope = this._segHtml({ cls: "picker-which", label: "Which tags", act: "lib-scope", name: "scope", options: [
      { value: "all", on: this._libScope === "all", text: `All tags · ${librarySize}` },
      { value: "rotation", on: this._libScope === "rotation", off: counts.size === 0, text: `In rotation · ${counts.size}` },
      { value: "rule", on: this._libScope === "rule", off: ruleScope.count === 0, text: `In rule · ${ruleScope.count}` },
    ] });
    const sort = this._tagSort();
    const byName = sort === "az" || sort === "za";
    const up = '<i class="lib-dir" aria-hidden="true">↑</i>';
    const down = '<i class="lib-dir" aria-hidden="true">↓</i>';
    const order = this._segHtml({ cls: "picker-order", label: "Order", act: "lib-sort", name: "sort", options: [
      sort === "za"
        ? { value: "az", on: true, text: "Z–A", say: "Z–A, descending. Activate to sort A to Z.", mark: down }
        : { value: "az", on: byName, text: "A–Z", say: `A–Z, ascending${byName ? ". Activate to sort Z to A." : ""}`, mark: up },
      sort === "fewest"
        ? { value: "most", on: true, text: "Fewest photos", say: "Fewest photos, ascending. Activate for most photos.", mark: up }
        : { value: "most", on: !byName, text: "Most photos", say: `Most photos, descending${byName ? "" : ". Activate for fewest photos."}`, mark: down },
    ] });
    const letters = byName ? this._kept("libLetters", [this._index, counts, this._libScope, ruleScope], () => {
      const keys = this._libScope === "rule" ? ruleScope.tags.keys()
        : this._libScope === "rotation" ? counts.keys() : this._libraryTags().keys();
      return this._lettersHtml("lib-letter", new Set([...keys].map((tag) => tag[0]?.toUpperCase())));
    }) : "";
    return scope + order + letters;
  }

  _libraryHtml() {
    const library = this._libraryTags();
    const counts = this._tagRotationCounts();
    const ruleScope = this._ruleTagScope();
    if (this._libScope === "rotation" && !counts.size) this._libScope = "all";
    if (this._libScope === "rule" && !ruleScope.count) this._libScope = "all";
    const isRule = this._libScope === "rule";
    const query = this._tagQuery();
    const sort = this._tagSort();
    const { byName, byCount, byFewest } = this._tagSorters(library, counts);
    const compare = sort === "most" ? byCount : sort === "fewest" ? byFewest : sort === "za" ? (a, b) => byName(b, a) : byName;
    const keys = this._kept("libOrder", [library, sort], () => [...library.keys()].sort(compare));
    const marks = ({ inc, exc }) => `${inc ? " rule-inc" : ""}${exc ? " rule-exc" : ""}`;
    const labels = ({ inc, exc }) => `<span class="lib-rule-labels">${inc ? '<i class="lib-rule-inc">Included</i>' : ""}${inc && exc ? " " : ""}${exc ? '<i class="lib-rule-exc">Excluded</i>' : ""}</span>`;
    let shown = 0;
    const tiles = keys.map((key) => {
      const { name, count } = library.get(key);
      const inRotation = counts.get(key) || 0;
      const total = `${count} ${count === 1 ? "photo" : "photos"}`;
      const hidden = !this._libraryShows(key, query, counts, ruleScope);
      const term = isRule ? ruleScope.tags.get(key) : null;
      if (!hidden) shown += 1;
      return this._tagTileHtml({
        name, act: "tag", classes: ` lib-tag${term ? marks(term) : inRotation ? " on" : ""}${this._view === name ? " active" : ""}`,
        attrs: ` data-tag="${this._esc(name)}"`,
        note: `${total}${term || inRotation ? `<i class="lib-in"> · ${inRotation} in rotation</i>` : ""}${term ? labels(term) : ""}`, hidden,
      });
    }).join("");
    const missing = isRule ? ruleScope.missing.map((term) => {
      const name = this._esc(term.name);
      const hidden = !this._libraryShows(term.key, query, counts, ruleScope);
      if (!hidden) shown += 1;
      return `<div class="tag-pick lib-tag rule-missing${marks(term)}" data-tag="${name}" title="${name}"${hidden ? " hidden" : ""}><b class="tag-name">${name}</b><span class="tag-note">Not in library${labels(term)}</span></div>`;
    }).join("") : "";
    return `<div class="lib">
      <div class="picker-bar lib-bar">${this._libraryBarHtml(counts, query, shown, ruleScope)}</div>
      <div class="taglist lib-grid">${tiles}${missing}</div>
      <p class="muted pad lib-empty"${query && shown === 0 ? "" : " hidden"}>No tags match.</p>
    </div>`;
  }

  _libraryLetter(letter) {
    const target = this._letterTile(this.shadowRoot.querySelectorAll("ha-card .lib-grid button.tag-pick"), letter);
    if (!target) return;
    target.scrollIntoView({ block: "start" });
    target.focus({ preventScroll: true });
  }

  // Sync the live DOM with the state: the input's text, which tiles show,
  // and the clear button. Runs on typing, after every render and patch.
  _applyTagFilter() {
    const root = this.shadowRoot;
    if (!root || typeof root.querySelectorAll !== "function") return;
    const filter = this._tagFilter || "";
    const input = root.querySelector(".head .search");
    if (input && input.value !== filter) input.value = filter;
    const query = this._tagQuery();
    const counts = this._tagRotationCounts();
    const ruleScope = this._ruleTagScope();
    if (this._libScope === "rotation" && !counts.size) this._libScope = "all";
    if (this._libScope === "rule" && !ruleScope.count) this._libScope = "all";
    const isRule = this._libScope === "rule";
    const shown = this._filterTiles(root.querySelectorAll("ha-card .lib-grid .tag-pick"), (tile) => {
      const tag = tile.dataset.tag;
      if (tile.tagName === "DIV" && !(isRule && ruleScope.all.has(tag) && !ruleScope.tags.has(tag))) return false;
      return this._libraryShows(tag, query, counts, ruleScope);
    });
    const bar = root.querySelector("ha-card .lib-bar");
    if (bar) {
      const markup = this._libraryBarHtml(counts, query, shown, ruleScope);
      if (bar.innerHTML !== markup) bar.innerHTML = markup;
    }
    const empty = root.querySelector("ha-card .lib-empty");
    if (empty) empty.hidden = !query || shown > 0;
    const clear = root.querySelector(".head .search-clear");
    if (clear) clear.hidden = !filter;
  }

  // The focused filter's caret before a render, or null.
  _tagFilterFocus(className = "search") {
    const active = this.shadowRoot ? this.shadowRoot.activeElement : null;
    if (!active?.classList?.contains(className)) return null;
    return { start: active.selectionStart, end: active.selectionEnd };
  }

  _restoreTagFilterFocus(caret, selector = ".head .search") {
    if (!caret) return;
    const input = this.shadowRoot.querySelector(selector);
    if (!input || typeof input.focus !== "function") return;
    input.focus({ preventScroll: true });
    if (typeof input.setSelectionRange === "function" && caret.start != null) {
      try {
        input.setSelectionRange(caret.start, caret.end ?? caret.start);
      } catch (err) {
        /* a type without a caret */
      }
    }
  }

  _clearTagFilter() {
    this._tagFilter = "";
    this._applyTagFilter();
    const input = this.shadowRoot.querySelector(".head .search");
    if (input && typeof input.focus === "function") input.focus({ preventScroll: true });
  }

  _render(focusWindow = false) {
    if (this._configError) {
      // A config error replaces the whole card, overlays included.
      this._syncScrollLock();
      this.shadowRoot.innerHTML = `
        <style>
          :host { display: block; }
          ha-card { padding: 12px; }
          .warn { color: var(--error-color); font-size: 13px; }
        </style>
        <ha-card><div class="warn">${this._esc(this._configError)}</div></ha-card>`;
      return;
    }
    this._syncScrollLock();
    this._syncWindowKeys();
    if (this._holdRender()) return;
    const filterFocus = this._tagFilterFocus();
    const libraryFocus = this._focusIn(this.shadowRoot.querySelector("ha-card .lib"));
    const windowFocus = this._focusIn(this._windowNode());
    const managerSearchFocus = this._tagFilterFocus("manager-search");
    const managerButton = this._builder && this._shownEntry === this._nav.cur
      ? this.shadowRoot.activeElement?.closest?.(".builder button[data-act]")?.dataset : null;
    const savedFocus = this._savedFieldFocus();
    this._captureScrolls();
    this._managerBefore = this._builder && this._shownEntry === this._nav.cur ? this._managerPlace() : null;
    if (this._scrollView !== this._view) {
      this._scroll.view = 0;
      this._scrollView = this._view;
    }
    const patched = !focusWindow && this._patchManager();
    if (!patched) this._renderCard();
    this._afterWindow();
    // The tag list stayed, so a control focused in it still has the focus.
    if (patched && !this._savedFocus && this._windowNode().contains(this.shadowRoot.activeElement)) return;
    this._restoreTagFilterFocus(filterFocus);
    if (libraryFocus && !this._windowOpen() && !this.shadowRoot.activeElement) {
      this._restoreControl(this.shadowRoot.querySelector("ha-card .lib"), libraryFocus);
    }
    if (focusWindow || windowFocus) this._focusWindow(windowFocus);
    this._restoreTagFilterFocus(managerSearchFocus, ".manager-search");
    if (managerButton && !savedFocus && !this._savedFocus) this._restoreManagerButton(managerButton);
    this._restoreSavedFocus(savedFocus);
  }

  // The whole card and its window.
  _renderCard() {
    const total = this._index ? this._index.items.length : 0;
    const favCount = this._index ? this._index.items.filter((i) => i.fav).length : 0;
    const rotationCount = this._playlist().length;
    const pills = [
      `<button class="chip ${this._view === FrameCuratorCard.ALL_VIEW ? "active" : ""}" data-act="all"><span class="lbl">All</span><span class="c">${total}</span></button>`,
      `<button class="chip ${this._view === FrameCuratorCard.FAV_VIEW ? "active" : ""}" data-act="favs"><span class="lbl">Favorites</span><span class="c">${favCount}</span></button>`,
      `<button class="chip marker ${this._view === FrameCuratorCard.ROTATION_VIEW ? "active" : ""}" data-act="rotation"><span class="lbl">Current Rotation</span><span class="c">${rotationCount}</span></button>`,
    ].join("");
    const filter = this._tagFilter || "";
    const searchInput = `<input class="search" type="search" placeholder="Search ${this._index?.tags.length ?? 0} tags…" aria-label="Search tags"${filter ? ` value="${this._esc(filter)}"` : ""}>`
      + `<button class="search-clear" data-act="clear-tag-filter" title="Clear search" aria-label="Clear search"${filter ? "" : " hidden"}>×</button>`;

    const windowHtml = this._windowOpen()
      ? `<div class="overlay" data-panel="window">
        <div class="panel window ${this._windowKind()}" role="dialog" aria-modal="true" aria-label="${this._esc(this._windowLabel())}" tabindex="-1">${this._windowInner()}</div>
      </div>`
      : "";

    const ready = !!this._index;
    let body;
    if (this._error) {
      body = `<div class="muted pad">${ready ? "Could not refresh" : "Could not load"} the art library. Select Retry. (${this._esc(this._error)})</div>
              <div class="row"><button class="pill" data-act="retry">Retry</button></div>`;
    } else if (!ready) {
      body = `<div class="loading"><span class="spinner"></span>Loading art</div>`;
    } else {
      body = total === 0 ? this._emptyLibraryHtml() : "";
    }

    this._replaceWindowMarkup(this.shadowRoot, `${CARD_STYLE}
      <ha-card${windowHtml ? " inert" : ""}>
        ${this._titleHtml()}<div class="head">
          ${ready ? `<div class="views" role="group" aria-label="View">${pills}</div>
          ${searchInput}
          <button class="hbtn" data-act="builder" title="Settings" aria-label="Settings">${FrameCuratorCard.ICON_SETTINGS}</button>` : ""}
        </div>
        ${ready ? this._libraryHtml() : ""}
        ${body}
        ${windowHtml ? "" : this._statusHtml(this._status)}
      </ha-card>
      ${windowHtml}`);
    if (windowHtml) applyDialogInset(this._windowNode());

    if (!this._bound) {
      this._bound = true;
      this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
      this.shadowRoot.addEventListener("input", (event) => {
        this._onSavedInput(event);
        const field = event.target;
        if (field?.id === "photo-tag-input") this._photoTagInput(field.value);
        if (this._builder && field?.classList?.contains("manager-search")) {
          this._pickerSearch(String(field.value ?? ""));
          return;
        }
        if (!field || !field.classList || !field.classList.contains("search")) return;
        this._tagFilter = String(field.value ?? "");
        this._applyTagFilter();
      });
      const root = this.shadowRoot;
      root.addEventListener("copy", (event) => {
        const element = event.target?.closest?.("#manager-rule");
        if (!element) return;
        const stored = this._appliedRule();
        // The browser copies the displayed draft verbatim when it differs.
        if (this._ruleText() === stored) copyStoredRule(event, element, stored);
      });
      root.addEventListener("error", (event) => this._onImageError(event), true);
      root.addEventListener("submit", (event) => {
        if (event.target?.classList?.contains("photo-tag-editor")) {
          event.preventDefault();
          this._photoTagAction("photo-tag-add");
        }
      });
      root.addEventListener("change", (event) => {
        this._onChange(event);
        this._settingsEditDone(event);
      });
      root.addEventListener("focusout", (event) => this._settingsEditDone(event));
      root.addEventListener("dragstart", (event) => this._onDragStart(event));
      root.addEventListener("dragenter", (event) => this._onDragOver(event));
      root.addEventListener("dragover", (event) => this._onDragOver(event));
      root.addEventListener("drop", (event) => this._onDrop(event));
      root.addEventListener("dragend", () => { if (this._drag && !this._drag.pointer) this._endDrag(); });
      root.addEventListener("pointerdown", (event) => {
        this._backdropPress = event.button === 0 && event.target?.classList?.contains("overlay")
          ? { overlay: event.target, pointerId: event.pointerId, released: false } : null;
        if (!this._onCropPointerDown(event)) this._onPointerDown(event);
      });
      root.addEventListener("pointermove", (event) => this._onCropPointerMove(event));
      root.addEventListener("pointermove", (event) => this._onPointerMove(event));
      root.addEventListener("pointerup", (event) => {
        const press = this._backdropPress;
        if (press && event.pointerId === press.pointerId && event.target === press.overlay) {
          // Touch capture can retarget pointerup to the overlay. Check the
          // actual release point before accepting the ensuing click.
          press.released = !press.overlay.hasPointerCapture?.(event.pointerId)
            || root.elementFromPoint?.(event.clientX, event.clientY) === press.overlay;
        }
        if (!this._onCropPointerUp(event)) this._onPointerUp(event);
      });
      root.addEventListener("keydown", (event) => this._onCropKey(event));
      root.addEventListener("keydown", (event) => this._onSavedKey(event));
      root.addEventListener("keydown", (event) => this._onManagerTabKey(event));
      root.addEventListener("scroll", (event) => this._onInnerScroll(event), true);
      root.addEventListener("pointercancel", () => {
        this._backdropPress = null;
        this._onPointerCancel();
      });
      // One delegated guard for every overlay (they are re-rendered often).
      root.addEventListener("wheel", (event) => this._onOverlayWheel(event), { passive: false });
      root.addEventListener("touchstart", (event) => this._onOverlayTouchStart(event), { passive: true });
      root.addEventListener("touchmove", (event) => this._onOverlayTouchMove(event), { passive: false });
      // Swipe left / right in the photo popup (2.1.0).
      root.addEventListener("touchstart", (event) => this._onSwipeStart(event), { passive: true });
      root.addEventListener("touchmove", (event) => this._onSwipeMove(event), { passive: true });
      root.addEventListener("touchend", (event) => this._onSwipeEnd(event), { passive: true });
    }
  }

  // Navigation repaints the same window element in place. Edits and refreshes
  // can rebuild it at the same size.

  _windowOpen() {
    return !!(this._view || this._lightbox || this._builder);
  }

  _windowKind() {
    if (this._builder) return this._nav.cur?.pick ? "builder picking" : "builder";
    if (this._lightbox) return "light";
    return "viewer";
  }

  _windowLabel() {
    if (this._builder) return "Manage Rotation";
    return this._lightbox ? this._lightbox.name : this._viewTitle();
  }

  _windowInner() {
    const body = this._builder ? this._builderHtml()
      : this._lightbox ? this._lightboxHtml() : this._gridHtml();
    return body + this._statusHtml(this._status);
  }

  _windowNode() {
    return this.shadowRoot ? this.shadowRoot.querySelector(".panel.window") : null;
  }

  _controlKey(el) {
    if (!el?.tagName) return null;
    if (el.id) return el.id;
    if (Object.keys(el.dataset || {}).length) return JSON.stringify([el.tagName, { ...el.dataset }]);
    return `${el.tagName}:${el.className || ""}`;
  }

  _focusIn(container) {
    const el = this.shadowRoot.activeElement;
    if (!el || !container?.contains?.(el)) return null;
    if (el === container) return {};
    const key = this._controlKey(el);
    let occurrence = 0;
    // IDs and data actions identify named controls. Distinguish unnamed
    // controls with the same tag and class by their order in this region.
    if (!el.id && !Object.keys(el.dataset || {}).length) {
      for (const candidate of container.querySelectorAll(FOCUSABLE)) {
        if (candidate === el) break;
        if (this._controlKey(candidate) === key) occurrence += 1;
      }
    }
    return { key, occurrence, start: el.selectionStart, end: el.selectionEnd };
  }

  _tabStop(el) {
    return el.tabIndex >= 0 && !el.matches?.(":disabled") && !el.disabled && el.getClientRects().length
      && window.getComputedStyle?.(el).visibility !== "hidden";
  }

  _restoreControl(container, focus) {
    if (!container || !focus?.key) return false;
    let occurrence = focus.occurrence || 0;
    for (const el of container.querySelectorAll(FOCUSABLE)) {
      if (this._controlKey(el) !== focus.key || occurrence-- > 0) continue;
      if (!this._tabStop(el)) return false;
      el.focus({ preventScroll: true });
      if (typeof focus.start === "number") el.setSelectionRange?.(focus.start, focus.end);
      return true;
    }
    return false;
  }

  _focusWindow(focus) {
    const node = this._windowNode();
    if (!node || this._restoreControl(node, focus)) return;
    // A rule is a tab stop only while its line is open.
    if (focus?.key === "manager-rule") this._focusFallback();
    else node.focus?.({ preventScroll: true });
  }

  _rememberWindowOpener(el) {
    const dashboardControl = !!el;
    if (!el) {
      el = document.activeElement;
      while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
    }
    if (el && !this._windowNode()?.contains?.(el)) {
      const local = dashboardControl || el.getRootNode?.() === this.shadowRoot;
      this._windowOpener = { el, key: local ? this._controlKey(el) : null };
    }
  }

  _restoreWindowOpener() {
    const opener = this._windowOpener;
    this._windowOpener = null;
    if (opener?.el.isConnected) opener.el.focus?.({ preventScroll: true });
    else this._restoreControl(this.shadowRoot, opener);
  }

  _replaceWindowMarkup(container, html) {
    const card = container === this.shadowRoot ? container.querySelector("ha-card") : null;
    const image = this._lightbox && this._shownPhotoId === this._lightbox.id
      ? container.querySelector("img.big") : null;
    const status = (container === this.shadowRoot && this._windowNode()?.querySelector(".status"))
      || container.querySelector(".status");
    if (card || image || status) {
      // Parse off the document so a second full-size image never loads.
      const template = document.createElement("template");
      template.innerHTML = html;
      const replacement = image && template.content.querySelector("img.big");
      if (replacement) {
        for (const attr of ["src", "alt"]) {
          const value = replacement.getAttribute(attr);
          if (image.getAttribute(attr) === value) continue;
          if (value === null) image.removeAttribute(attr);
          else image.setAttribute(attr, value);
        }
        replacement.replaceWith(image);
      }
      const statusSlot = status && template.content.querySelector?.(".status");
      if (statusSlot && status.parentNode === container && statusSlot.parentNode === template.content) {
        // The status row is last in a window. Leave it connected so the
        // screen reader keeps its live region through the repaint.
        statusSlot.remove();
        while (container.firstChild !== status) container.firstChild.remove();
        container.insertBefore(template.content, status);
        if (status.textContent !== this._status) status.textContent = this._status;
        return;
      }
      if (statusSlot) statusSlot.replaceWith(status);
      const nextCard = card && template.content.querySelector("ha-card");
      if (nextCard) {
        // A new ha-card has no slot until its first Lit update. Keep the
        // mounted host so the long tag grid cannot collapse during a redraw.
        const style = card.previousElementSibling;
        const nextStyle = nextCard.previousElementSibling;
        if (style?.textContent !== nextStyle?.textContent) style?.replaceWith(nextStyle);
        card.toggleAttribute("inert", nextCard.hasAttribute("inert"));
        card.replaceChildren(...nextCard.childNodes);
        const overlay = card.nextElementSibling;
        const nextOverlay = nextCard.nextElementSibling;
        if (overlay && nextOverlay) overlay.replaceWith(nextOverlay);
        else if (overlay) overlay.remove();
        else if (nextOverlay) container.append(nextOverlay);
        if (statusSlot && status.textContent !== this._status) status.textContent = this._status;
        return;
      }
      if (replacement || statusSlot) {
        container.textContent = "";
        container.appendChild(template.content);
        if (statusSlot && status.textContent !== this._status) status.textContent = this._status;
        return;
      }
    }
    container.innerHTML = html;
  }

  // The one header: Back and Forward at the left, the view's own controls,
  // × at the right. At a requested window's first view, Back also closes it.
  _windowHead(inner, extraClass = "") {
    const closes = this._closesAtRoot();
    const backLabel = closes ? "Close this window" : "Back";
    const off = (list) => (list.length ? "" : " disabled");
    return `<div class="panel-head whead${extraClass ? ` ${extraClass}` : ""}">
          <button class="navb" data-act="nav-back" title="${backLabel}" aria-label="${backLabel}"${closes ? "" : off(this._nav.back)}>${FrameCuratorCard.ICON_BACK}</button>
          <button class="navb" data-act="nav-fwd" title="Forward" aria-label="Forward"${off(this._nav.fwd)}>${FrameCuratorCard.ICON_FORWARD}</button>
          ${inner}
          <button class="close" data-act="close" title="Close" aria-label="Close">${FrameCuratorCard.ICON_CLOSE}</button>
        </div>`;
  }

  // The open view's scroll boxes into _scroll, when the DOM still shows the
  // current entry (after navigation it shows the previous one).
  _captureScrolls() {
    if (this._shownEntry !== this._nav.cur) return;
    const root = this.shadowRoot;
    const view = root.querySelector(".panel.viewer .scroll");
    const builder = root.querySelector(".bgrid.scroll");
    const light = root.querySelector(".panel.light .scroll");
    if (view) this._scroll.view = view.scrollTop;
    if (builder) this._scroll.builder = builder.scrollTop;
    const rule = root.querySelector(".builder .rule-text");
    if (rule && this._nav.cur.summary) this._nav.cur.previewScrollTop = rule.scrollTop;
    const groupStrip = root.querySelector(".group-strip");
    if (groupStrip?.clientWidth) this._keepStripPlace(groupStrip);
    if (light) this._scroll.light = light.scrollTop;
    const saved = this._view ? root.querySelector("#manager-saved") : null;
    if (saved && !saved.hidden) this._nav.cur.savedScrollTop = saved.scrollTop;
  }

  _keepStripPlace(strip) {
    this._nav.cur.groupScrollLeft = strip.scrollLeft;
    // The place holds for this width only (see _afterWindow).
    this._nav.cur.groupStripWidth = strip.clientWidth;
  }

  // After the window's DOM changed (full render or repaint).
  _afterWindow() {
    applyDialogInset(this._windowNode());
    this._settingsSig = this._builder ? this._settingsSignature() : null;
    // The tiles now in the grid, for in-place patches (_patchView).
    this._shownIds = this._view && this._index ? this._visibleIds() : null;
    // The Current rotation header just written (_patchRotationHead).
    this._rotHeadKey = this._view === FrameCuratorCard.ROTATION_VIEW && this._index
      ? this._rotationHeadKey() : null;
    const root = this.shadowRoot;
    if (this._view) {
      const el = root.querySelector(".panel.viewer .scroll");
      if (el) el.scrollTop = this._scroll.view;
      const saved = root.querySelector("#manager-saved");
      if (saved && !saved.hidden) saved.scrollTop = this._nav.cur.savedScrollTop ?? 0;
    }
    this._syncObserver();
    if (this._builder) {
      const el = root.querySelector(".bgrid.scroll");
      if (el) el.scrollTop = this._scroll.builder;
      this._fitManager(this._returnedPlace(el) ?? this._managerBefore);
      this._managerBefore = null;
    }
    if (this._lightbox) {
      const el = root.querySelector(".panel.light .scroll");
      if (el) el.scrollTop = this._scroll.light;
    }
    const rule = root.querySelector(".builder .rule-text");
    if (rule) rule.scrollTop = this._nav.cur?.previewScrollTop ?? 0;
    const groupStrip = root.querySelector(".group-strip");
    if (groupStrip) groupStrip.scrollLeft = this._nav.cur?.groupScrollLeft ?? 0;
    // A hidden strip takes no scroll: the observer places it when it shows.
    if (groupStrip && !groupStrip.clientWidth) (this._unplaced ||= new WeakSet()).add(groupStrip);
    // A manager just opened has no place of its own yet, and a place kept at
    // another width is stale (the window changed while another pane hid the
    // tabs): show the selected group.
    if (groupStrip && this._builder) {
      const { groupScrollLeft, groupStripWidth } = this._nav.cur;
      const width = groupStrip.clientWidth;
      if (groupScrollLeft === undefined || (width && width !== groupStripWidth)) this._revealManagerTab();
    }
    // Another photo can select another group.
    if (this._lightbox && this._shownPhotoId !== this._lightbox.id) this._revealManagerTab();
    this._syncFitObserver();
    this._fitWindow();
    this._shownEntry = this._nav.cur;
    this._shownPhotoId = this._lightbox?.id;
  }

  // What depends on a width, after every repaint and after a change of width.
  _fitWindow() {
    this._fitRuleLines();
    this._fadeStrips();
  }

  // A strip of tabs fades at each edge where tabs are cut.
  _fadeStrips() {
    for (const strip of this.shadowRoot.querySelectorAll(".group-strip")) {
      // A hidden strip cannot be measured, as with a rule line.
      if (!strip.clientWidth) continue;
      const hidden = strip.scrollWidth - strip.clientWidth;
      // Right to left, scrollLeft runs from 0 at the start down to -hidden.
      const rtl = typeof window.getComputedStyle === "function"
        && window.getComputedStyle(strip).direction === "rtl";
      const left = rtl ? hidden + strip.scrollLeft : strip.scrollLeft;
      strip.classList.toggle("fade-l", left > 2);
      strip.classList.toggle("fade-r", left < hidden - 2);
    }
  }

  // Scroll does not bubble: one capturing listener on the shadow root.
  _onInnerScroll(event) {
    const strip = event.target;
    if (strip?.classList?.contains("manager-body")) {
      // Not while the width is being dragged: the browser moves the scroll
      // before the observer reports, and the kept place would be a wrong one.
      if (this._shownEntry === this._nav.cur && strip.clientWidth === this._fitWidth) this._jumpState();
      return;
    }
    if (!strip?.classList?.contains("group-strip")) return;
    // Kept at once: CSS can hide the strip before the next repaint. A late
    // event, of a hidden strip or of a view no longer shown, keeps nothing.
    if (strip.clientWidth && this._shownEntry === this._nav.cur) this._keepStripPlace(strip);
    this._fadeStrips();
  }

  // A rule line has its caret only when the rule is cut. Each line is measured
  // closed and without the caret, so the answer does not depend on what it
  // showed before. It changes classes, attributes and scroll, and never renders.
  _fitRuleLines() {
    const root = this.shadowRoot;
    // A line closed for the measure makes its page lower: the browser may move the scroll.
    const boxes = [".bgrid.scroll", ".panel.viewer .scroll", ".panel.light .scroll"]
      .map((selector) => root.querySelector(selector)).filter(Boolean)
      .map((box) => [box, box.scrollTop]);
    for (const line of root.querySelectorAll(".rule-line")) {
      // A line without a layout of its own (in a hidden bar) cannot be measured.
      // A rule squeezed to 0 px in a line that has a width is cut.
      if (!line.clientWidth) continue;
      const rule = line.querySelector(".rule-text");
      const caret = line.querySelector(".rule-caret");
      const top = rule.scrollTop;
      const focused = root.activeElement === caret;
      const reading = root.activeElement === rule;
      line.classList.remove("open");
      caret.hidden = true;
      const cut = rule.scrollWidth > rule.clientWidth;
      caret.hidden = !cut;
      const open = cut && !!this._nav.cur?.summary;
      line.classList.toggle("open", open);
      const name = open ? "Show less" : "Show the whole rule";
      caret.setAttribute("aria-expanded", String(open));
      caret.setAttribute("aria-label", name);
      caret.setAttribute("title", name);
      if (open) rule.scrollTop = top;
      // Only the rule of an open line scrolls, so only that one is a tab stop.
      for (const [attribute, value] of [["tabindex", "0"], ["role", "region"], ["aria-label", "Whole rule"]]) {
        if (open) rule.setAttribute?.(attribute, value);
        else rule.removeAttribute?.(attribute);
      }
      if (focused) {
        if (cut) caret.focus({ preventScroll: true });
        else this._focusFallback();
      }
      if (reading && !open) this._focusFallback();
      // Closed, not only hidden: a rule that is long again later starts closed.
      if (!cut) {
        delete this._nav.cur?.summary;
        delete this._nav.cur?.previewScrollTop;
      }
    }
    for (const [box, top] of boxes) if (box.scrollTop !== top) box.scrollTop = top;
  }

  // One observer for the widths, made anew because a repaint brings new nodes.
  // A node reports once when it is observed: that report only stores its width.
  _syncFitObserver() {
    this._fitObserver?.disconnect();
    this._fitObserver = null;
    if (!this._windowOpen() || this._detached || typeof ResizeObserver !== "function") return;
    this._fitWidths ||= new WeakMap();
    this._stripWidths ||= new WeakMap();
    this._fitObserver = new ResizeObserver((entries) => {
      let changed = false;
      let resized = false;
      let body = false;
      for (const { target, contentRect } of entries) {
        const { width } = contentRect;
        const last = this._fitWidths.get(target);
        if (last !== undefined && last !== width) {
          changed = true;
          if (target.classList?.contains("manager-body")) body = true;
        }
        this._fitWidths.set(target, width);
        // A hidden strip has no width: compare with the last one that it had.
        if (width && target.classList?.contains("group-strip")) {
          const shown = this._stripWidths.get(target);
          if (shown !== undefined && shown !== width) resized = true;
          // Painted while a pane hid it, and now shown by CSS alone: it gets
          // the kept place, or at another width the selected tab.
          else if (shown === undefined && this._unplaced?.delete(target)) {
            if (this._nav.cur.groupStripWidth !== target.clientWidth) resized = true;
            else {
              target.scrollLeft = this._nav.cur.groupScrollLeft;
              this._fadeStrips();
            }
          }
          this._stripWidths.set(target, width);
        }
      }
      if (changed) this._fitWindow();
      if (body) this._managerWidthChanged();
      // The selected tab can now stand outside. This only scrolls and toggles
      // the fades, which change no width: the observer does not report again.
      if (resized) this._revealManagerTab();
    });
    for (const line of this.shadowRoot.querySelectorAll(".rule-line")) this._fitObserver.observe(line);
    for (const strip of this.shadowRoot.querySelectorAll(".group-strip")) this._fitObserver.observe(strip);
    const manager = this.shadowRoot.querySelector(".manager-body");
    if (manager) this._fitObserver.observe(manager);
  }

  // ---- the user's place in Manage Rotation ----
  // All of these change styles, attributes and scroll only; they never render.

  // Where the photos start in the body's scroll, and whether the user is there
  // (8 px before counts). Null without layout; a hidden body has none.
  _managerJump() {
    const body = this.shadowRoot.querySelector(".bgrid.scroll");
    const photos = this.shadowRoot.querySelector(".manager-photos");
    if (!body?.getBoundingClientRect || !photos?.getBoundingClientRect || body.clientWidth === 0) return null;
    const max = body.scrollHeight - body.clientHeight;
    const to = Math.min(max, Math.round(body.scrollTop + photos.getBoundingClientRect().top - body.getBoundingClientRect().top));
    return { body, max, to, there: body.scrollTop >= to - 8 };
  }

  // The place before a repaint: how far into the photos, and where the tags stand.
  _managerPlace() {
    const root = this.shadowRoot;
    const body = root.querySelector(".bgrid.scroll");
    if (!body?.getBoundingClientRect) return null;
    // Tags not shown yet have no place.
    const win = this._windowNode();
    const list = this._pickerSign() && !win?.querySelector(".tag-picker")?.hidden ? win?.querySelector(".taglist") : null;
    const tagsTop = list?.getBoundingClientRect ? list.getBoundingClientRect().top - body.getBoundingClientRect().top : null;
    return { inPhotos: this._inPhotos, tagsTop };
  }

  // Back or Forward at another width: the kept scroll is in pixels of another
  // layout, so a user who was in the photos gets the same distance into them.
  _returnedPlace(body) {
    const kept = this._nav.cur?.place;
    if (!kept || !body?.clientWidth) return null;
    delete this._nav.cur.place;
    return body.clientWidth === kept.width ? null : { inPhotos: kept.inPhotos, tagsTop: null };
  }

  // "Back to tags" shows only in the photos, while the tags are open.
  _jumpState() {
    if (!this._pickerSign()) {
      this._inPhotos = null;
      return;
    }
    const place = this._managerJump();
    if (!place) return;
    const { body, to, there } = place;
    this._inPhotos = there ? Math.max(0, body.scrollTop - to) : null;
    const jump = this.shadowRoot.querySelector(".photo-jump");
    if (!jump) return;
    const focused = this.shadowRoot.activeElement === jump;
    if (jump.hidden !== !there) jump.hidden = !there;
    if (!there && focused) this.shadowRoot.querySelector("#manager-picker")?.focus({ preventScroll: true });
  }

  // After a repaint, with `before` from _managerPlace: keeps the conditions box
  // high and the clicked tag, or the photo, where it was.
  _fitManager(before) {
    const root = this.shadowRoot;
    const body = root.querySelector(".bgrid.scroll");
    // A hidden body cannot be measured: the kept place stays.
    if (!body?.getBoundingClientRect || body.clientWidth === 0) return;
    const open = !!this._pickerSign();
    const box = root.querySelector(".group-conditions");
    // At another width (a resize below an opened photo) the box is measured anew.
    if (!open || body.clientWidth !== this._fitWidth) this._boxHeight = 0;
    if (box?.style) {
      if (!open) box.style.minHeight = "";
      else {
        box.style.minHeight = `${this._boxHeight}px`;
        this._boxHeight = box.offsetHeight;
      }
    }
    if (before?.inPhotos != null) {
      const jump = this._managerJump();
      if (jump) body.scrollTop = jump.to + before.inPhotos;
    } else if (open && before?.tagsTop != null) {
      const now = this._managerPlace().tagsTop;
      if (now != null && now !== before.tagsTop) body.scrollTop += now - before.tagsTop;
    }
    const stick = this._windowNode()?.querySelector(".picker-stick");
    const height = stick ? `${stick.offsetHeight}px` : null;
    this._scroll.builder = body.scrollTop;
    this._fitWidth = body.clientWidth;
    this._jumpState();
    // Last, and only when it differs: every tag reads it (scroll-margin-top).
    if (height !== null && body.style && body.style.getPropertyValue?.("--stick-h") !== height) {
      body.style.setProperty("--stick-h", height);
    }
  }

  // Only the observer calls this: the box is measured anew, and a user in the
  // photos stays there.
  _managerWidthChanged() {
    const body = this.shadowRoot.querySelector(".bgrid.scroll");
    if (!body?.getBoundingClientRect || body.clientWidth === 0) return;
    this._boxHeight = 0;
    const box = this.shadowRoot.querySelector(".group-conditions");
    if (box?.style) box.style.minHeight = "";
    this._fitManager({ inPhotos: this._inPhotos, tagsTop: null });
  }

  // Repaint the window element's contents in place; the element (and its
  // size) stays. `keep`: the same view, so its scroll positions are kept.
  _paintWindow(keep) {
    const node = this._windowNode();
    if (!node || !this._windowOpen() || this._configError) {
      this._render(!keep);
      return;
    }
    if (this._holdRender()) return;
    const focus = this._focusIn(node);
    if (keep) {
      this._captureScrolls();
      this._managerBefore = this._builder && this._shownEntry === this._nav.cur ? this._managerPlace() : null;
    }
    this._syncScrollLock();
    this._syncWindowKeys();
    node.className = `panel window ${this._windowKind()}`;
    node.setAttribute("aria-label", this._windowLabel());
    this._replaceWindowMarkup(node, this._windowInner());
    this._afterWindow();
    if (!keep || focus) this._focusWindow(focus);
  }

  // An edit repaints the shared editor and its bar: never the photos, the
  // header or the card. `applyOnly`: only the buttons and the message changed.
  _patchRotationEditor(applyOnly = false) {
    const shown = this._shownEntry === this._nav.cur && (!this._lightbox || this._shownPhotoId === this._lightbox.id);
    const parts = shown ? this._editorParts() : null;
    const root = this.shadowRoot;
    const node = parts && root.querySelector(".rotation-edit");
    const bar = node && root.querySelector(".rotation-bar");
    if (!bar) return false;
    if (!parts.changed) this._dropBarLift();
    if (!this._lightbox) {
      root.querySelector("#manager-rotation").hidden = !parts.open;
      root.querySelector('[data-act="gallery-expand"]').setAttribute("aria-expanded", String(parts.open));
    }
    // Keep the feedback's live region mounted so a rejected Apply is announced.
    if (applyOnly && parts.open && this._patchManagerApply()) return true;
    const active = root.activeElement?.closest?.(".builder button[data-act]");
    const focused = active ? { ...active.dataset } : null;
    const menu = root.activeElement?.matches?.(".rotation-edit summary");
    const old = bar.querySelector(".rule-text");
    const reading = !!old && root.activeElement === old;
    const top = old?.scrollTop ?? 0;
    const left = node.querySelector(".group-strip")?.scrollLeft ?? 0;
    const singles = node.querySelector(".singles");
    node.innerHTML = parts.editor;
    this._keepSingles(singles, node);
    bar.hidden = !parts.open;
    bar.classList.toggle("changed", parts.changed);
    const after = bar.querySelector(".after-apply");
    if (after.dataset.key !== parts.afterKey) {
      after.innerHTML = parts.after;
      after.dataset.key = parts.afterKey;
    }
    const live = bar.querySelector(".draft-feedback");
    bar.querySelector(".bar-draft").innerHTML = parts.draft;
    this._keepFeedback(live, bar);
    const rule = bar.querySelector(".rule-text");
    if (rule) rule.scrollTop = top;
    const strip = node.querySelector(".group-strip");
    if (strip) strip.scrollLeft = left;
    this._revealManagerTab();
    this._syncFitObserver();
    this._fitWindow();
    if (menu) node.querySelector(".manager-overflow summary")?.focus({ preventScroll: true });
    else if (focused) this._restoreManagerButton(focused);
    else if (reading) {
      if (this._nav.cur?.summary) rule?.focus({ preventScroll: true });
      else this._focusFallback();
    }
    return true;
  }

  // The pictures of an unchanged section are not loaded again by an edit.
  _keepSingles(live, container) {
    const fresh = container.querySelector(".singles");
    if (live && fresh && live !== fresh && live.isEqualNode(fresh)) fresh.replaceWith(live);
  }

  // The same live region after a repaint, so a refused edit is announced.
  _keepFeedback(live, container) {
    const fresh = container.querySelector(".draft-feedback");
    if (!live || !fresh || live === fresh) return;
    const { className, textContent } = fresh;
    fresh.replaceWith(live);
    live.className = className;
    if (live.textContent !== textContent) live.textContent = textContent;
  }

  // Repaint the open manager around its tag list and its photo grid. The list
  // has a button for every library tag, thousands in a large library: it is
  // built again only when the view of the tags was frozen again; an edit
  // patches its buttons. The photos are patched by their ids.
  // The card behind stays as it was until the window closes.
  _patchManager() {
    const node = this._builder && this._shownEntry === this._nav.cur ? this._windowNode() : null;
    const list = node?.querySelector(".taglist");
    if (!list) return false;
    const template = document.createElement("template");
    template.innerHTML = this._builderHtml("", "");
    const open = this._pickerReady();
    const parts = ".manager-head, .manager-tools, .manager-pane, .manager-group, .picker-title, .picker-count, .picker-chosen, .picker-bar, .photos-head, .singles, .rotation-draft";
    const next = [...template.content.querySelectorAll(parts)];
    const live = node.querySelector(".draft-feedback");
    // An unchanged section or filter row stays: pictures are not loaded again, and a focus in it is not lost.
    const stays = [...node.querySelectorAll(".singles, .picker-bar")];
    [...node.querySelectorAll(parts)].forEach((el, i) => {
      if (stays.includes(el) && el.isEqualNode(next[i])) return;
      el.replaceWith(next[i]);
    });
    this._keepFeedback(live, node);
    const kind = `panel window ${this._windowKind()}`;
    if (node.className !== kind) node.className = kind;
    const sign = this._pickerSign();
    const body = node.querySelector(".manager-body");
    const pane = this._nav.cur.pane || "groups";
    if (body.dataset.pane !== pane) body.dataset.pane = pane;
    if (body.dataset.pick !== (sign || "")) body.dataset.pick = sign || "";
    const picker = node.querySelector(".tag-picker");
    if (picker) {
      if (picker.hidden !== !sign) picker.hidden = !sign;
      picker.classList.toggle("exc", sign === "exc");
    }
    const field = node.querySelector(".manager-search");
    if (field) {
      const text = this._nav.cur.search || "";
      if (field.value !== text) field.value = text;
      const hint = this._pickerHint();
      if (field.placeholder !== hint) field.placeholder = hint;
    }
    if (!open) {
      if (this._tagRowsKey !== "") {
        list.innerHTML = "";
        this._tagRowsKey = "";
      }
    } else if (this._tagRowsKey !== this._pickerKey()) {
      list.innerHTML = this._pickerTagsHtml();
      this._pickerFilter();
    } else {
      // An edit does not change which tags show: the filter is frozen.
      this._patchPickerTags(list);
    }
    this._patchManagerPhotos(node);
    const status = node.querySelector(".status");
    if (status && status.textContent !== this._status) status.textContent = this._status;
    return true;
  }

  _renderDraftControls(applyOnly = false) {
    if (this._patchRotationEditor(applyOnly)) return;
    if (applyOnly && this._builder && this._patchManagerApply()) return;
    this._render();
  }

  // Apply changes the buttons and feedback, but not the manager's draft.
  // Leave the live region mounted so it can announce a rejected Apply.
  _patchManagerApply() {
    const draft = this.shadowRoot.querySelector(".builder .rotation-draft");
    if (!draft) return false;
    const apply = draft.querySelector('[data-act="apply"]');
    const discard = draft.querySelector('[data-act="discard-draft"]');
    const feedback = draft.querySelector(".draft-feedback");
    const pending = !!this._applying;
    apply.disabled = discard.disabled = pending || !this._rotationComparison().changed;
    for (const button of this.shadowRoot.querySelectorAll('#manager-saved [data-act="saved-switch"]')) {
      button.disabled = pending || this._savedBusy;
    }
    this._savedMarkup = null;
    apply.textContent = this._applying ? "Applying…" : "Apply to rotation";
    const { message, tone } = this._draftFeedback();
    feedback.className = `draft-feedback ${tone}`;
    if (feedback.textContent !== message) feedback.textContent = message;
    return true;
  }

  _restoreManagerButton(focused) {
    const buttons = this.shadowRoot.querySelectorAll(".builder button[data-act]:not(:disabled)");
    // A button that is hidden, or in a part that CSS hides, cannot take the
    // focus. One in the closed three-dot menu counts: its summary gets it.
    const shown = (el) => el.closest?.(".manager-overflow") || (!el.hidden && el.getClientRects?.().length !== 0);
    const same = [...buttons].find((el) => {
      const { dataset } = el;
      // A tag button's state follows the draft: it does not name the button.
      return Object.keys(focused).every((key) => key === "state" || dataset[key] === focused[key])
        && dataset.term === focused.term && dataset.compact === focused.compact && shown(el);
    });
    const inMenu = same?.closest?.(".manager-overflow");
    if (inMenu) {
      inMenu.querySelector("summary")?.focus({ preventScroll: true });
      return;
    }
    if (same) same.focus({ preventScroll: true });
    else if (focused.term || ["g-del", "g-confirm", "g-cancel", "discard-draft", "apply", "gallery-add", "pid-inc", "pid-exc", "manager-summary"].includes(focused.act)) {
      this._focusFallback();
    }
  }

  // Where the focus goes when its control is gone: the selected tab, else (on a
  // narrow window another pane hides the tabs) the pressed pane button, else the
  // window.
  _focusFallback() {
    const root = this.shadowRoot;
    const target = ['.builder [role="tab"][aria-selected="true"]', '.builder .manager-sections button[aria-pressed="true"]']
      .map((selector) => root.querySelector(selector))
      .find((el) => el && el.getClientRects?.().length !== 0);
    (target || this._windowNode())?.focus({ preventScroll: true });
  }

  _onManagerTabKey(event) {
    const tab = event.target?.closest?.('.group-tabs [role="tab"]');
    if (!tab) return;
    const count = this._groups.length;
    const current = Number(tab.dataset.i);
    const next = {
      ArrowLeft: (current + count - 1) % count,
      ArrowRight: (current + 1) % count,
      Home: 0,
      End: count - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    this._selectGroup(next, true);
  }

  _selectGroup(next, focus = false) {
    const left = this._builder && next !== this._group;
    this._group = next;
    delete this._nav.cur.removeGroup;
    if (left) this._leaveGroup();
    this._renderDraftControls();
    if (left) this._managerTop();
    // The repaint keeps the strip's place: the selected tab may stand under a fade.
    this._revealManagerTab(focus);
  }

  _revealManagerTab(focus = false) {
    const tab = this.shadowRoot.querySelector('.group-tab[aria-selected="true"]');
    const strip = tab?.closest(".group-strip");
    if (!strip) return;
    // A hidden strip takes no scroll: the kept place no longer holds, so the
    // tab is revealed when the strip shows.
    if (!strip.clientWidth && this._nav.cur) delete this._nav.cur.groupStripWidth;
    if (focus) tab?.focus({ preventScroll: true });
    const bounds = strip.getBoundingClientRect();
    const selected = tab.getBoundingClientRect();
    // The tab stays clear of the fade at each edge.
    const clear = 36;
    if (selected.left < bounds.left + clear) strip.scrollLeft += selected.left - bounds.left - clear;
    else if (selected.right > bounds.right - clear) strip.scrollLeft += selected.right - bounds.right + clear;
    this._fadeStrips();
  }

  _managerRemovalPending() {
    const pending = this._nav.cur?.removeGroup;
    return !!pending && pending.items === this._items && pending.group === this._group;
  }

  // Opening a view pushes the current one onto `back` and drops `fwd`.
  // Arrows and swipes change the picture entry's `id` without adding an entry.

  _gridEntry(view) {
    const page = this._config.page_size;
    let visible = page;
    if (view === FrameCuratorCard.ROTATION_VIEW) {
      // Open on the page holding the current item.
      const frame = this._index && this._index.frame;
      const cursor = frame && Number.isInteger(frame.cursor) ? frame.cursor : 0;
      visible = Math.max(page, Math.ceil((cursor + 1) / page) * page);
    }
    return { kind: "grid", view, visible, scrollTop: 0 };
  }

  // `afterSave` runs after the entry that is left was saved, before the new one shows.
  _go(entry, afterSave) {
    let next;
    if (entry.kind === "grid") {
      next = this._gridEntry(entry.view);
      if (Number.isInteger(entry.visible)) next.visible = entry.visible;
      if (Number.isFinite(entry.scrollTop)) next.scrollTop = entry.scrollTop;
    } else if (entry.kind === "picture") {
      next = { kind: "picture", id: entry.id, list: Array.isArray(entry.list) ? entry.list : [] };
    } else if (entry.kind === "builder") {
      next = { kind: "builder", scrollTop: 0 }; // 3.4.1: a fresh builder starts at the top
    } else {
      next = { kind: entry.kind };
    }
    if (entry.external === true) next.external = true;
    const nav = this._nav;
    if (nav.cur) {
      this._saveCur();
      if (nav.back.length >= HISTORY_LIMIT && nav.back.shift().external === true) {
        nav.back[0].external = true;
      }
      nav.back.push(nav.cur);
    }
    afterSave?.();
    nav.fwd = [];
    nav.cur = next;
    this._show();
  }

  _closesAtRoot() {
    return this._nav.cur?.external === true && !this._nav.back.length;
  }

  _back() {
    const nav = this._nav;
    if (!nav.cur || !nav.back.length) return false;
    this._saveCur();
    nav.fwd.push(nav.cur);
    nav.cur = nav.back.pop();
    this._show(true);
    return true;
  }

  _forward() {
    const nav = this._nav;
    if (!nav.cur || !nav.fwd.length) return false;
    this._saveCur();
    nav.back.push(nav.cur);
    nav.cur = nav.fwd.pop();
    this._show(true);
    return true;
  }

  // Escape, the backdrop and the browser's back button: Back, or close from
  // the first view.
  _backOrClose() {
    if (!this._back()) this._close();
  }

  // × (and Back at a requested window's first view): close the window and
  // clear both histories. `reopening` skips the render and keeps the browser
  // history entry when a dashboard tap starts a fresh history.
  _close({ reopening = false } = {}) {
    this._lastOpenAction = null;
    this._nav = { back: [], fwd: [], cur: null };
    this._applyCur();
    if (reopening) return;
    this._syncHistory();
    this._render();
    this._restoreWindowOpener();
  }

  // The open grid's loaded count and scroll position into its entry.
  // 3.4.1: the builder keeps its scroll in its entry too, so Back and Forward
  // return to the same place; a builder opened afresh starts at the top.
  _saveCur() {
    const cur = this._nav.cur;
    this._captureScrolls();
    if (cur && cur.kind === "builder") {
      cur.scrollTop = this._scroll.builder;
      // In the photos the place also counts from their start (_returnedPlace).
      if (this._shownEntry === cur) {
        // _inPhotos is kept only while the tags are open.
        const jump = this._pickerSign() ? null : this._managerJump();
        const into = jump?.there ? Math.max(0, jump.body.scrollTop - jump.to) : this._inPhotos;
        if (into === null) delete cur.place;
        else cur.place = { inPhotos: into, width: this._fitWidth };
      }
      // A photo opened from here selects its own group and can load more pages.
      if (this._group) cur.group = this._group;
      else delete cur.group;
      if (this._visible > this._config.page_size) cur.visible = this._visible;
      else delete cur.visible;
      // A draft that changes while the manager is not shown freezes the tags anew.
      if (cur.snap && cur.pick) cur.snap.left = this._items;
      return;
    }
    if (!cur || cur.kind !== "grid") return;
    cur.visible = this._visible;
    cur.scrollTop = this._scroll.view;
  }

  // `returning`: by Back or Forward, to an entry that was shown before.
  _show(returning = false) {
    this._lastOpenAction = null;
    if (!this._windowOpen() && !this._windowOpener) this._rememberWindowOpener();
    this._applyCur(returning);
    this._syncHistory();
    this._paintWindow(false);
  }

  // The card's view state from the current entry.
  _applyCur(returning = false) {
    const cur = this._nav.cur;
    this._photoTags = null;
    const kind = cur ? cur.kind : null;
    // A rule that changed meanwhile is read while this manager does not count
    // as shown: its entry is corrected like the others in the history.
    this._builder = false;
    if (kind === "builder") this._ensureSelection();
    this._builder = kind === "builder";
    if (this._builder) {
      this._scroll.builder = cur.scrollTop || 0;
      this._visible = cur.visible || this._config.page_size;
      // The manager's group, not the one a photo selected since.
      if (returning) this._group = Math.min(cur.group ?? 0, this._groups.length - 1);
    }
    this._view = kind === "grid" ? cur.view : null;
    if (kind === "grid") {
      this._visible = cur.visible;
      this._scroll.view = cur.scrollTop || 0;
      this._scrollView = cur.view;
    }
    if (kind === "picture") {
      const found = this._index ? this._index.items.find((i) => i.id === cur.id) : null;
      const kept = this._lightbox && this._lightbox.id === cur.id ? this._lightbox : null;
      // A picture gone from the library since: shown as missing.
      const item = found || kept || { id: cur.id, name: cur.id, tags: [], missing: true };
      if (this._cropEdit?.id !== item.id) this._clearCropEdit();
      this._lightbox = item;
      this._lbList = cur.list;
      this._scroll.light = 0;
      delete cur.barLift; // the caller paints
      this._preloadNeighbours();
    } else {
      this._lightbox = null;
      this._clearCropEdit();
    }
    this._cropDrag = null;
    this._applyOk = "";
    this._applyError = "";
    // A saved-rotations dialog does not outlive its view; the list is
    // fetched again each time the builder opens.
    this._savedDialog = null;
    this._savedNotes();
    if (this._savedHost()) this._loadSaved();
    // Load the shared draft only in views that show its controls.
    if (this._builder || kind === "picture" || this._galleryExpanded()) this._ensureSelection();
  }

  // The browser's back button acts as Back: while the window is open, one
  // history entry of ours sits on top. Its popstate goes Back (and puts a
  // new entry up if the window stays open); closing otherwise takes it off.
  _browserHistory() {
    const win = typeof window !== "undefined" ? window : null;
    const history = win && win.history;
    return history && typeof history.pushState === "function" ? history : null;
  }

  _syncHistory() {
    const history = this._browserHistory();
    if (!history) return;
    if (!this._histToken) this._histToken = `fc-${Math.random().toString(36).slice(2)}`;
    const open = !!this._nav.cur;
    if (open && !this._histGuard) {
      // Our own entry already on top (the browser's Forward after a close,
      // or a reattach after the browser's Back) is reused, unless our back()
      // is still queued to pop it (a same-tick detach and reattach, or a
      // close then reopen); a second entry would swallow the next Back.
      const state = history.state;
      if (!this._backPending && state && state.frameCurator === this._histToken) {
        this._histGuard = true;
        return;
      }
      history.pushState({ frameCurator: this._histToken }, "");
      this._histGuard = true;
    } else if (!open && this._histGuard) {
      this._releaseHistory();
    }
  }

  // Take our entry off: only when it is still on top (after an HA
  // navigation the top is someone else's, and back() would undo it). Used
  // by a close, a frame reset and the card's removal.
  _releaseHistory() {
    if (!this._histGuard) return;
    this._histGuard = false;
    const history = this._browserHistory();
    const state = history ? history.state : null;
    if (state && state.frameCurator === this._histToken && typeof history.back === "function") {
      this._armBackPending();
      history.back();
    }
  }

  // Our history.back() is queued until its popstate. A one-shot listener of
  // its own clears the flag, attached or not (the card's popstate listener
  // goes with the window). Without addEventListener the flag stays set, and
  // a reattach pushes a fresh entry instead of adopting.
  _armBackPending() {
    this._backPending = true;
    const win = typeof window !== "undefined" ? window : null;
    if (!win || typeof win.addEventListener !== "function" || this._backPendingFn) return;
    this._backPendingFn = () => {
      this._backPending = false;
      win.removeEventListener("popstate", this._backPendingFn);
      this._backPendingFn = null;
    };
    win.addEventListener("popstate", this._backPendingFn);
  }

  _onPopState(event) {
    // Our entry was popped (the back button); with no entry of ours, the
    // popstate is someone else's, or the one our own close caused.
    if (!this._histGuard || !this._nav.cur) return;
    // Landing on an entry of ours is never the back button leaving our
    // entry: it is a close's late back() that ran after a reopen pushed a
    // new entry (the traversal is relative to the entry current when it
    // runs). An entry of ours is still on top, so the guard stays.
    const state = event && event.state;
    if (state && state.frameCurator === this._histToken) return;
    this._histGuard = false;
    // With the tags open, Back closes only them: our entry goes up again.
    if (this._closePicker()) {
      this._syncHistory();
      return;
    }
    this._backOrClose();
  }

  _draftFeedback() {
    if (this._applyError) return { message: this._applyError, tone: "warn" };
    return { message: this._applyOk, tone: "ok" };
  }

  _draftFeedbackHtml() {
    const { message, tone } = this._draftFeedback();
    return `<div class="draft-feedback ${tone}" role="status">${this._esc(message)}</div>`;
  }

  // One sentence: what is, or with a label what will be after Apply.
  _membershipHtml(text, isIn, when) {
    return `<p class="member${isIn ? " in" : ""}"><span class="member-mark" aria-hidden="true">${isIn ? "✓" : "✕"}</span>
          <span>${when ? `<strong class="member-when${when === "Now" ? "" : " next"}">${when}</strong> ` : ""}${this._esc(text)}</span></p>`;
  }

  _rotationDraftHtml({ changed = this._rotationComparison().changed, before } = {}) {
    const label = changed ? "Edited — not applied" : "Current Rotation:";
    const disabled = this._applying || !changed ? " disabled" : "";
    const expanded = !!this._nav.cur?.summary;
    const count = this._draftCount();
    const raw = this._ruleText();
    const rule = raw === "none yet" ? raw : this._ruleHtml(raw);
    const more = expanded ? "Show less" : "Show the whole rule";
    // The caret of a closed line is hidden until _fitRuleLines sees that the rule is cut.
    return `<div class="rotation-draft">
      <div class="rule-line${expanded ? " open" : ""}"${changed ? " data-edited" : ""}>
        <span class="rl-label">${label}</span><b class="rule-text" id="manager-rule">${rule}</b><span class="summary-count">${changed && before !== undefined ? `${before} → ` : ""}${count || !this._index ? this._photoCount(count) : `<span class="warn">no matches</span>`}</span>
        <button class="rule-caret" data-act="manager-summary" aria-controls="manager-rule" aria-expanded="${expanded}" aria-label="${more}" title="${more}"${expanded ? "" : " hidden"}>${FrameCuratorCard.ICON_CARET}</button>
      </div>
      <div class="row">
        <button class="pill" data-act="discard-draft"${disabled}>Discard all edits</button>
        <button class="pill primary" data-act="apply"${disabled}>${this._applying ? "Applying…" : "Apply to rotation"}</button>
      </div>
      ${this._draftFeedbackHtml()}
    </div>`;
  }

  // Manage rotation's editor for one tag: what is, the groups, the tag.
  _rotationEditorHtml({ now, isIn, changed, marks, noun, title, rows, extra = "" }) {
    return `<div class="membership">${this._membershipHtml(now, isIn, changed ? "Now" : "")}${extra}</div>
      ${this._managerGroupHtml(this._cur(), marks, noun)}
      ${this._singlePhotosHtml()}
      <div class="manager-find"><h2>${title}</h2><span class="manager-hint">Edits go to group ${this._group + 1}</span></div>
      <div class="taglist">${rows}</div>`;
  }

  // The shared editor of the open tag gallery or photo: one source for the full render
  // and for the repaint. Null where no editor shows.
  _editorParts() {
    if (this._lightbox) return this._photoEditorParts();
    if (this._viewKind() !== "tag") return null;
    const open = this._galleryExpanded();
    if (!open) return { open, changed: false, editor: "", after: "", afterKey: "", draft: "" };
    const tag = this._view;
    const items = this._viewItems();
    const group = this._cur();
    const { changed } = this._rotationComparison();
    const applied = this._appliedRule();
    const data = [this._index, this._favRev, tag];
    const now = this._kept("now", [...data, applied], () => this._tagSentence(this._parseRule(applied), items));
    // Keyed by the item list, not the text: two drafts with one text can number their groups differently.
    const next = changed ? this._kept("next", [...data, this._items], () => this._tagSentence(this._draft(), items)) : null;
    const before = this._kept("before", [this._index, this._favRev, applied], () => this._previewCount(this._parseRule(applied)));
    const current = this._nowFact(before, now);
    const uses = (sign) => new Map([...this._groups.entries()].filter(([, g]) => g[sign].has(tag)).map(([index]) => [index, [tag]]));
    return {
      open,
      changed,
      editor: this._rotationEditorHtml({ now: current.text, isIn: current.in, changed, marks: { groups: uses("inc"), blocked: uses("exc") }, noun: "tag", title: "This tag",
        // Only where it has an effect: not when the draft has a group that is this tag alone.
        extra: this._ownGroup(tag) === -1 ? `<button class="pill" data-act="gallery-add"><span aria-hidden="true">＋</span><span>Add</span> <span class="tag-name">${this._esc(tag)}</span> <span>as a new group</span></button>` : "",
        rows: this._tagRowHtml(tag, `<span class="c">${items.length}</span>`, group.inc.has(tag), group.exc.has(tag), { here: true }) }),
      ...this._afterApply(changed, next),
      draft: this._rotationDraftHtml({ changed, before }),
    };
  }

  // The same below an opened photo: why it plays or not, and its tags.
  _photoEditorParts() {
    const item = this._lightbox;
    if (item.missing) return null;
    const group = this._cur();
    const { changed } = this._rotationComparison();
    const applied = this._appliedRule();
    const data = [this._index, this._favRev, item, item.tags];
    const now = this._kept("now", [...data, applied], () => this._membership(this._parseRule(applied), item));
    // Kept without an edit too: the marks of the group tabs need it.
    const next = this._kept("next", [...data, this._items],
      () => this._membership({ groups: this._groups, include: this._pidInc, exclude: this._pidExc }, item));
    const before = this._kept("before", [this._index, this._favRev, applied], () => this._previewCount(this._parseRule(applied)));
    const current = this._nowFact(before, { text: this._membershipText(now), in: now.in });
    const pid = item.pid ? String(item.pid).toLowerCase() : "";
    const included = this._pidInc.has(pid);
    const excluded = this._pidExc.has(pid);
    const note = (tag) => {
      const mark = (map, sign, no) => {
        const list = [...map].filter(([, tags]) => tags.includes(tag.toLowerCase())).map(([index]) => index + 1);
        return list.length ? `<span class="match${no}">${sign} group ${list.join(", ")}</span>` : "";
      };
      return mark(next.groups, "✓", "") + mark(next.blocked, "✕", " no");
    };
    const row = (tag, inc, exc, options) => this._tagRowHtml(tag, note(tag), inc, exc, options);
    return {
      open: true,
      changed,
      editor: this._rotationEditorHtml({ now: current.text, isIn: current.in, changed, marks: next, noun: "photo", title: "Tags of this photo",
        extra: pid ? `<div class="this-photo" role="group" aria-label="This photo"><span>This photo</span>
          <button class="pill${included ? " on" : ""}" data-act="pic-include" title="Always include this picture in the rotation">${included ? "✓ Included" : "＋ Include"}</button>
          <button class="pill${excluded ? " on" : ""}" data-act="pic-exclude" title="Always keep this picture out of the rotation">${excluded ? "✓ Excluded" : "− Exclude"}</button></div>` : "",
        rows: row("favorites", group.fav, group.favExc, { favorite: true })
          + item.tags.map((tag) => row(tag, group.inc.has(tag), group.exc.has(tag))).join("") }),
      ...this._afterApply(changed, { text: this._membershipText(next), in: next.in }),
      draft: this._rotationDraftHtml({ changed, before }),
    };
  }

  // The After Apply line: what will be, or why Apply would refuse the draft.
  _afterApply(changed, fact) {
    if (!changed) return { after: "", afterKey: "" };
    const refused = this._draftError() || (this._draftCount() ? "" : "No photo matches this rule");
    const text = refused || fact.text;
    const isIn = !refused && fact.in;
    return { after: this._membershipHtml(text, isIn, "After Apply"), afterKey: `${isIn}|${text}` };
  }

  // The photos the draft plays, counted once per draft.
  _draftCount() {
    return this._kept("count", [this._index, this._favRev, this._items], () => this._previewCount());
  }

  // An applied rule without a match leaves the playlist as it was.
  _nowFact(before, fact) {
    return !before && this._index?.frame?.playlist?.length
      ? { text: "The rule matches no photo; the previous rotation keeps playing", in: false } : fact;
  }

  // What will be, the photos before and after, Discard and Apply. The first
  // child is a live region: it stays mounted and only its content changes.
  _rotationBarHtml({ open, changed, after, afterKey, draft }) {
    if (!changed) delete this._nav.cur?.barLift;
    const lift = this._lightbox && Number(this._nav.cur?.barLift);
    return `<div class="builder rotation-bar${changed ? " changed" : ""}"${lift ? ` style="--bar-lift: ${lift}px"` : ""}${open ? "" : " hidden"}>
        <div class="after-apply" role="status" data-key="${this._esc(afterKey)}">${after}</div>
        <div class="bar-draft">${draft}</div>
      </div>`;
  }

  _managerStatusHtml(rotation) {
    if (rotation.changed) {
      const match = this._savedMatch(rotation.edited);
      return match ? `Edits match ${this._esc(match.name)}` : "";
    }
    if (this._saved === null) return "";
    const { kind, name } = this._savedState(rotation.applied);
    if (kind === "saved") return `Current Rotation · Saved as ${this._esc(name)}`;
    if (kind === "edited") return `Current Rotation · ${this._esc(name)}, edited`;
    return `Current Rotation isn't saved <button class="save-link" data-act="saved-save">Save as…</button>`;
  }

  _managerToolbarHtml(rotation) {
    const selected = this._nav.cur?.pane;
    const frame = this._frame?.title || this._frame?.media_player || "Frame";
    const panels = FrameCuratorCard.MANAGER_PANELS;
    const sections = [["groups", "", "Groups"], ...panels];
    return `<div class="manager-tools">
      <div class="manager-context">
        <strong>${this._esc(frame)}</strong>
        <div class="manager-status" aria-live="polite">${this._managerStatusHtml(rotation)}</div>
      </div>
      <div class="manager-disclosures">
        ${panels.map(([key, label]) => this._disclosureButton(key, label, selected === key)).join("")}
      </div>
      <div class="manager-sections" role="group" aria-label="Rotation sections">
        ${sections.map(([key, , label]) => `<button data-act="manager-section" data-pane="${key}" aria-controls="manager-${key}"
          aria-pressed="${(selected || "groups") === key}">${label}</button>`).join("")}
      </div>
    </div>`;
  }

  // A button that opens a box between the header and the content.
  _disclosureButton(key, label, open, act = "manager-panel") {
    return `<button class="pill" data-act="${act}" data-pane="${key}" aria-controls="manager-${key}" aria-expanded="${open}">${label}${FrameCuratorCard.ICON_CARET}</button>`;
  }

  _disclosurePane(key, label, open, html) {
    return `<section id="manager-${key}" class="manager-pane" aria-label="${label}"${open ? "" : " hidden"}>
        ${html}
      </section>`;
  }

  _managerPanelsHtml(rotation) {
    const selected = this._nav.cur?.pane;
    const contents = {
      saved: this._savedHtml(rotation),
      playback: this._playbackHtml(),
      settings: this._settingsHtml(),
    };
    return FrameCuratorCard.MANAGER_PANELS.map(([key, label]) =>
      this._disclosurePane(key, label, selected === key, contents[key])).join("");
  }

  _managerQuery() {
    return (this._nav.cur?.search || "").trim().toLowerCase();
  }

  // One tag with its + and −, for the selected group.
  _tagRowHtml(name, note, inc, exc, { favorite = false, here = false } = {}) {
    const tag = this._esc(name);
    const dataTag = favorite ? "" : ` data-tag="${tag}"`;
    const edit = favorite ? "fav" : "b";
    const browse = favorite ? "open-favs" : "open-tag";
    return `<div class="brow" role="group" aria-label="${tag}" data-library-tag="${tag}">
        ${here ? "<span class=\"bt\">" : `<button class="bt" data-act="${browse}"${dataTag}>`}<span class="tag-name">${tag}</span>
          ${note}${here ? "</span>" : "</button>"}
        <button class="b ${inc ? "inc" : ""}" data-act="${edit}-inc"${dataTag} aria-label="Require ${tag}" aria-pressed="${inc}">
          <span aria-hidden="true">+</span><span class="wide-only">Require</span></button>
        <button class="b ${exc ? "exc" : ""}" data-act="${edit}-exc"${dataTag} aria-label="Exclude ${tag}" aria-pressed="${exc}">
          <span aria-hidden="true">−</span><span class="wide-only">Exclude</span></button>
      </div>`;
  }

  // ---- the tags of a section of Manage Rotation ----
  // "inc" or "exc" while the tags of that section are open, else null.
  _pickerSign() {
    return this._builder ? this._nav.cur?.pick || null : null;
  }

  _openPicker(sign, focus = true) {
    const entry = this._nav.cur;
    const wasOpen = !!this._pickerSign();
    if (entry.pane) entry.pane = null;
    entry.pick = sign;
    delete entry.search;
    // Up to 900 px the question stands in the hidden conditions: no Escape for it.
    delete entry.removeGroup;
    this._pickerFreeze(wasOpen);
    this._render();
    if (!wasOpen) this._managerTop();
    this._tagsStart();
    if (!focus) return;
    const node = this._windowNode();
    // Not on a phone, upright or on its side: the search field would bring up the keyboard.
    const phone = node?.clientWidth <= 600 || node?.clientHeight <= 500;
    node?.querySelector(phone ? "#manager-picker" : ".manager-search")?.focus({ preventScroll: true });
  }

  // False when the tags are closed already.
  _closePicker() {
    const sign = this._pickerSign();
    if (!sign) return false;
    const entry = this._nav.cur;
    delete entry.pick;
    delete entry.search;
    delete entry.snap;
    this._render();
    this._managerTop();
    this.shadowRoot.querySelector(`.add-term[data-sign="${sign}"]`)?.focus({ preventScroll: true });
    return true;
  }

  // Another group in the manager: the tags close, and the rest starts anew.
  // The caller goes to the top after its render.
  _leaveGroup(entry = this._nav.cur) {
    delete entry.pick;
    delete entry.search;
    delete entry.snap;
    this._resetGroupView(entry);
  }

  // The filter, the scope and the loaded photos belong to a manager's group.
  _resetGroupView(entry) {
    delete entry.which;
    delete entry.scope;
    delete entry.visible;
    delete entry.place;
    if (this._builder && entry === this._nav.cur) this._visible = this._config.page_size;
  }

  _managerTop() {
    const body = this.shadowRoot.querySelector(".bgrid.scroll");
    if (body) body.scrollTop = 0;
    this._scroll.builder = 0;
  }

  // Where the tags start in the body's scroll. Null without layout.
  _tagsPlace() {
    const body = this.shadowRoot.querySelector(".bgrid.scroll");
    const picker = this.shadowRoot.querySelector(".tag-picker");
    if (!body?.getBoundingClientRect || !picker?.getBoundingClientRect) return null;
    return { body, picker, top: picker.getBoundingClientRect().top - body.getBoundingClientRect().top + body.scrollTop };
  }

  // Back up to the first tag; never further down.
  _tagsStart() {
    const place = this._pickerSign() && this._tagsPlace();
    if (place && place.body.scrollTop > place.top) place.body.scrollTop = place.top;
  }

  // "Back to tags".
  _jumpToTags() {
    const place = this._tagsPlace();
    if (!place) return;
    const still = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    place.body.scrollTo?.({ top: place.top, behavior: still ? "instant" : "smooth" });
    place.picker.focus?.({ preventScroll: true });
  }

  // The library's tags by their term: the name and the count of the index.
  _libraryTags() {
    return this._kept("libraryTags", [this._index], () => {
      const tags = new Map();
      for (const { tag, count } of this._index?.tags || []) {
        const key = String(tag).toLowerCase();
        if (!tags.has(key)) tags.set(key, { name: String(tag), count: Number(count) || 0 });
      }
      return tags;
    });
  }

  // The names only: a new count does not change the string.
  _tagNames() {
    return this._kept("tagNames", [this._index],
      () => JSON.stringify((this._index?.tags || []).map((t) => String(t.tag)).sort()));
  }

  // Tags that the rule text cannot hold as one term: a click on one is refused.
  _unwritableTags() {
    return this._kept("unwritable", [this._index],
      () => new Set([...this._libraryTags().keys()].filter((tag) => !this._isTagTerm(tag))));
  }

  _pickerHint() {
    return `Search all ${this._index ? this._libraryTags().size + 1 : 0} tags…`;
  }

  _tagSorters(library, have) {
    const byName = (a, b) => library.get(a).name.localeCompare(library.get(b).name);
    const byCount = (a, b) => library.get(b).count - library.get(a).count || byName(a, b);
    const byFewest = (a, b) => library.get(a).count - library.get(b).count || byName(a, b);
    const byUse = (a, b) => (have.get(b) || 0) - (have.get(a) || 0) || byCount(a, b);
    return { byName, byCount, byFewest, byUse };
  }

  // Fix which tags "On these photos" shows and in which order, until the view
  // is opened anew or its filter, order or section changes. An edit does not.
  _pickerFreeze(keepBase = false) {
    const sign = this._pickerSign();
    if (!sign || !this._index) return;
    const entry = this._nav.cur;
    const group = this._cur();
    const favorites = FrameCuratorCard.FAV_VIEW;
    const library = this._libraryTags();
    const required = group.inc.size > 0 || group.fav;
    const have = new Map();
    if (required) {
      this._eachMatch(group, (tags, fav) => {
        for (const tag of tags) have.set(tag, (have.get(tag) || 0) + 1);
        if (fav) have.set(favorites, 1);
      });
    }
    const own = [...group.inc, ...group.exc, ...(group.fav || group.favExc ? [favorites] : [])];
    const used = required
      ? new Set([...have.keys(), ...own].filter((key) => key === favorites || library.has(key))) : null;
    const { byName, byUse } = this._tagSorters(library, have);
    this._snapId = (this._snapId || 0) + 1;
    entry.snap = {
      id: this._snapId,
      group: this._group,
      sign,
      // The count at opening; "N → M photos" compares with it.
      base: keepBase && entry.snap?.group === this._group ? entry.snap.base : this._groupCounts()[this._group],
      used,
      order: [favorites, ...[...library.keys()].sort(entry.order === "most" ? byUse : byName)],
      names: this._tagNames(),
    };
  }

  // Make the frozen view fit what will be drawn. False: no tag is drawn.
  _pickerReady() {
    if (!this._pickerSign() || !this._index) return false;
    const entry = this._nav.cur;
    const { snap } = entry;
    if (!snap || snap.group !== this._group || (snap.left && snap.left !== this._items)) this._pickerFreeze();
    // A refresh added or removed a tag, or the section was switched while no index was there.
    else if (snap.sign !== this._pickerSign() || snap.names !== this._tagNames()) this._pickerFreeze(true);
    delete entry.snap.left;
    return true;
  }

  // What the tag list was built from: it is built again for a new frozen view.
  _pickerKey() {
    return String(this._nav.cur.snap.id);
  }

  _pickerShows(name) {
    const key = String(name).toLowerCase();
    const query = this._managerQuery();
    if (query) return key.includes(query);
    const used = this._nav.cur?.snap?.used;
    return this._nav.cur?.which === "all" || !used || used.has(key === "favorites" ? FrameCuratorCard.FAV_VIEW : key);
  }

  // Hide and show only; the order never changes. A button that an edit left
  // out is brought up to date before it shows. Returns how many show.
  _pickerFilter() {
    let patch = null;
    return this._filterTiles(this._windowNode()?.querySelectorAll(".taglist .tag-pick") || [],
      (button) => this._pickerShows(button.dataset.libraryTag), (button) => {
        if (this._staleTags?.has(button)) (patch ||= this._tagPatcher())(button);
      });
  }

  _filterTiles(tiles, shows, onShow = null) {
    let shown = 0;
    for (const button of tiles) {
      const hidden = !shows(button);
      if (!hidden) {
        onShow?.(button);
        shown += 1;
      }
      if (button.hidden !== hidden) button.hidden = hidden;
    }
    return shown;
  }

  _pickerSearch(text) {
    const win = this._windowNode();
    const entry = this._nav.cur;
    if (text) entry.search = text;
    else delete entry.search;
    if (!win) return;
    const field = win.querySelector(".manager-search");
    if (field && field.value !== text) field.value = text;
    this._pickerFilter();
    for (const node of win.querySelectorAll(".picker-bar")) {
      node.innerHTML = this._pickerBarHtml(node.className?.includes("phone-bar"));
    }
    this._tagsStart();
  }

  // The first shown tag of the letter, below the controls that stay on top.
  _pickerLetter(letter) {
    const win = this._windowNode();
    if (!win) return;
    const body = this.shadowRoot.querySelector(".bgrid.scroll");
    const controls = win.querySelector(".picker-stick");
    const target = this._letterTile(win.querySelectorAll(".taglist .tag-pick"), letter);
    if (!body || !controls || !target) return;
    body.scrollTop += target.getBoundingClientRect().top - body.getBoundingClientRect().top - controls.getBoundingClientRect().height;
  }

  _letterTile(tiles, letter) {
    const start = String(letter ?? "").toLowerCase();
    if (start) {
      for (const button of tiles) {
        if (!button.hidden && button.dataset.tag?.toLowerCase().startsWith(start)) return button;
      }
    }
    return null;
  }

  // One tag for section `sign`: the count before and after, or what it is.
  _pickerNote(key, counts, group, sign) {
    const fav = key === FrameCuratorCard.FAV_VIEW;
    const other = sign === "inc" ? "exc" : "inc";
    const inSection = (section) => !!(fav ? group[section === "inc" ? "fav" : "favExc"] : group[section].has(key));
    const on = inSection(sign);
    const moves = !on && inSection(other);
    const refused = !on && !fav && this._unwritableTags().has(key);
    const { now } = counts;
    const after = counts.after.get(key);
    const nil = !on && !refused && after === 0;
    const where = sign === "inc" ? "Excluded" : "Required";
    const count = (n) => n || '<span class="zero">0</span>';
    let html;
    if (on) html = "✓ Added";
    // A click cannot give a count for a tag that it refuses.
    else if (refused) html = "no change";
    else if (after === now) html = moves ? `<i>${where},</i> no change` : "no change";
    else html = `${moves ? `<i>${where}</i>` : count(now)} → ${count(after)}`;
    return { on, nil, html, state: `${on ? "on" : nil ? "nil" : ""}|${html}` };
  }

  _tagTileHtml({ name, act, classes = "", attrs = "", note, hidden = false }) {
    const escaped = this._esc(name);
    return `<button class="tag-pick${classes}" data-act="${act}"${attrs} title="${escaped}"${hidden ? " hidden" : ""}><b class="tag-name">${escaped}</b><span class="tag-note">${note}</span></button>`;
  }

  _pickerTagsHtml() {
    this._tagRowsKey = this._pickerKey();
    const sign = this._pickerSign();
    const counts = this._pickerCounts(sign);
    const group = this._cur();
    const library = this._libraryTags();
    return this._nav.cur.snap.order.map((key) => {
      const fav = key === FrameCuratorCard.FAV_VIEW;
      const raw = fav ? "favorites" : library.get(key).name;
      const name = this._esc(raw);
      const note = this._pickerNote(key, counts, group, sign);
      return this._tagTileHtml({
        name: raw, act: "tag-pick", classes: `${note.on ? " on" : ""}${note.nil ? " nil" : ""}`,
        attrs: `${fav ? "" : ` data-tag="${name}"`} data-library-tag="${name}" data-state="${this._esc(note.state)}" aria-pressed="${note.on}"`,
        note: note.html, hidden: !this._pickerShows(raw),
      });
    }).join("");
  }

  // Only the shown buttons: nearly every note holds the group's count, so an
  // edit would write thousands. `_pickerFilter` does a hidden one when it shows.
  _patchPickerTags(list) {
    const stale = (this._staleTags ||= new WeakSet());
    const patch = this._tagPatcher();
    for (const button of list.querySelectorAll(".tag-pick")) {
      if (button.hidden) stale.add(button);
      else patch(button);
    }
  }

  // Brings one tag button up to date. `data-state` says what it shows, so each
  // part is written only when it differs.
  _tagPatcher() {
    const sign = this._pickerSign();
    const counts = this._pickerCounts(sign);
    const group = this._cur();
    return (button) => {
      this._staleTags?.delete(button);
      const { tag, state } = button.dataset;
      const note = this._pickerNote(tag === undefined ? FrameCuratorCard.FAV_VIEW : tag.toLowerCase(), counts, group, sign);
      if (state === note.state) return;
      const cut = state.indexOf("|");
      const was = state.slice(0, cut);
      if ((was === "on") !== note.on) {
        button.classList.toggle("on", note.on);
        button.setAttribute("aria-pressed", String(note.on));
      }
      if ((was === "nil") !== note.nil) button.classList.toggle("nil", note.nil);
      const html = state.slice(cut + 1);
      if (html !== note.html) this._writeNote(button.querySelector(".tag-note"), html, note.html);
      button.dataset.state = note.state;
    };
  }

  // When only the numbers of a note differ, its text nodes take them and the
  // elements stay; else the markup is written.
  _writeNote(span, was, html) {
    const shape = (note) => note.replace(/\d+/g, "#");
    const texts = [...(span.childNodes || [])].filter((node) => node.nodeType === 3);
    const next = html.split(/<(?:i|span)\b[^>]*>[^<]*<\/(?:i|span)>/).filter(Boolean);
    if (shape(was) !== shape(html) || texts.length !== next.length) {
      span.innerHTML = html;
      return;
    }
    texts.forEach((node, i) => { if (node.data !== next[i]) node.data = next[i]; });
  }

  _segHtml({ cls, label, act, name, options, short = false }) {
    const buttons = options.map(({ value, text, brief = text, on, off = false, say = "", mark = "" }) => {
      const accessible = say || (short && brief !== text ? text : "");
      return `<button data-act="${act}" data-${name}="${value}" aria-pressed="${on}"${accessible ? ` aria-label="${this._esc(accessible)}"` : ""}${off ? " disabled" : ""}>${short ? brief : text}${mark}</button>`;
    }).join("");
    return `<span class="${cls}" role="group" aria-label="${label}">${buttons}</span>`;
  }

  _lettersHtml(act, have) {
    return `<span class="picker-letters" role="group" aria-label="Jump to a letter">${[..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
      .map((letter) => `<button data-act="${act}" data-letter="${letter}"${have.has(letter) ? "" : " disabled"}>${letter}</button>`).join("")}</span>`;
  }

  // The filter, the order and the letters; with a search text what it found.
  // `short`: the row of a phone and of a low window, which has one line.
  _pickerBarHtml(short = false) {
    const entry = this._nav.cur;
    if (!this._pickerSign() || !this._index || !entry.snap) return "";
    const { order, used } = entry.snap;
    const favorites = FrameCuratorCard.FAV_VIEW;
    const shown = order.filter((key) => this._pickerShows(key === favorites ? "favorites" : key));
    if (this._managerQuery()) {
      return `<span class="picker-found">${shown.length} of ${order.length} tags</span><button class="save-link" data-act="picker-clear">Clear search</button>`;
    }
    const all = entry.which === "all" || !used;
    const most = entry.order === "most";
    const which = this._segHtml({ cls: "picker-which", label: "Which tags", act: "picker-which", name: "which", short, options: [
      { value: "used", on: !all, off: !used, text: `On these photos · ${used?.size ?? 0}`, brief: `These photos · ${used?.size ?? 0}` },
      { value: "all", on: all, text: `All tags · ${order.length}`, brief: `All · ${order.length}` },
    ] });
    const sort = this._segHtml({ cls: "picker-order", label: "Order", act: "picker-order", name: "order", short, options: [
      { value: "az", on: !most, text: "A–Z" },
      { value: "most", on: most, text: "Most photos", brief: "Most" },
    ] });
    return which + sort + (most ? "" : this._lettersHtml("picker-letter",
      new Set(shown.filter((key) => key !== favorites).map((key) => key[0]?.toUpperCase()))));
  }

  // The section of the tags. Always in the markup, with the same parts, so a
  // repaint finds one old and one new node for each.
  _pickerHtml(tagRows) {
    const sign = this._pickerSign();
    const entry = this._nav.cur;
    const group = this._cur();
    const ready = !!(sign && this._index && entry.snap);
    let title = "";
    let count = "";
    if (sign) {
      const sections = [["inc", "Require all"], ["exc", "Exclude any"]];
      title = `<h3>Add to ${sign === "inc" ? "Require all" : "Exclude any"}</h3><div class="picker-signs" role="group" aria-label="Add to">${sections
        .map(([value, label]) => `<button class="picker-sign" data-act="picker-sign" data-sign="${value}" aria-pressed="${value === sign}">${label}</button>`).join("")}</div>`;
    }
    if (ready) {
      const now = this._groupCounts()[this._group];
      const { base } = entry.snap;
      count = `Group ${this._group + 1}: <b>${base === now ? "" : `${base} → `}${this._photoCount(now)}</b>`;
    }
    const bar = this._pickerBarHtml();
    return `<section class="tag-picker${sign === "exc" ? " exc" : ""}" id="manager-picker" aria-label="Tag picker" tabindex="-1"${sign ? "" : " hidden"}>
            <div class="picker-stick">
              <div class="picker-head">
                <div class="picker-title">${title}</div>
                <p class="picker-count">${count}</p>
                <input type="search" class="manager-search" placeholder="${this._pickerHint()}" aria-label="Search all tags" value="${this._esc(entry?.search || "")}">
                <button class="pill primary" data-act="picker-done">Done</button>
              </div>
              <div class="picker-chosen">${sign ? this._termChipsHtml(group, sign) : ""}</div>
              <div class="picker-bar wide-bar">${bar}</div>
            </div>
            <div class="picker-bar phone-bar">${this._pickerBarHtml(true)}</div>
            <div class="taglist">${tagRows}</div>
          </section>`;
  }

  _managerOverflow(label, actions) {
    return `<details class="manager-overflow" name="rotation-actions">
      <summary aria-label="${label}"><svg viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="4" r="1.7"/><circle cx="12" cy="12" r="1.7"/><circle cx="12" cy="20" r="1.7"/>
      </svg></summary>
      <div class="manager-menu">${actions}</div>
    </details>`;
  }

  _managerGroupTabHtml(group, index, marks, noun) {
    const selected = index === this._group;
    const required = group.inc.size + Number(group.fav);
    const excluded = group.exc.size + Number(group.favExc);
    const label = `Group ${index + 1}`;
    const count = this._groupCounts()[index];
    const counts = `${required} required · ${excluded} excluded, ${this._photoCount(count)}`;
    const tags = this._esc([...group.inc, ...(group.fav ? ["favorites"] : [])].join(" + ") || "no tag yet");
    // A mark is a word and a sign, never the look of the selected tab.
    const [mark, match] = marks?.groups.has(index) ? ["✓", `has this ${noun}`]
      : marks?.blocked.has(index) ? ["✕", `excludes this ${noun}`] : [];
    return `<button class="group-tab" role="tab" id="manager-tab-${index}" data-act="g-select" data-i="${index}"
      aria-controls="manager-conditions" aria-selected="${selected}" tabindex="${selected ? 0 : -1}" aria-label="${label}, ${counts}${match ? `, ${match}` : ""}" title="${tags}">
      <strong>${label}${match ? ` <span class="match${mark === "✓" ? "" : " no"}" aria-hidden="true">${mark}<span class="wide-only"> ${match}</span></span>` : ""}</strong><span class="tab-sub"><span class="tab-tags">${tags}</span><span class="tab-count">· ${count}</span></span>
    </button>`;
  }

  // The tags of one section of a group, each a button that removes it.
  _termChipsHtml(group, sign) {
    const chip = (name, favorite = false) => {
      const tag = this._esc(name);
      const kind = sign === "inc" ? "required" : "excluded";
      const action = favorite ? `fav-${sign}` : `b-${sign}`;
      const dataTag = favorite ? "" : ` data-tag="${tag}"`;
      return `<button class="term-chip" data-act="${action}"${dataTag} data-term="true"
        aria-label="Remove ${kind} ${favorite ? "" : "tag "}${tag}">${tag} <span aria-hidden="true">×</span></button>`;
    };
    return [...group[sign]].map((tag) => chip(tag)).join("")
      + (group[sign === "inc" ? "fav" : "favExc"] ? chip("favorites", true) : "");
  }

  // `picker`: the manager, where each section has "+ Add" and the count line follows.
  _managerGroupHtml(group, marks, noun, { picker = false } = {}) {
    const open = picker ? this._pickerSign() : null;
    const column = (sign, title, meaning, none) => {
      const terms = this._termChipsHtml(group, sign);
      const add = picker
        ? `<button class="add-term" data-act="manager-pick" data-sign="${sign}" aria-controls="manager-picker" aria-expanded="${open === sign}" aria-label="Add a tag to ${title}"><span aria-hidden="true">+</span><span class="add-word">Add</span></button>`
        : "";
      return `<div><h4>${title}${picker ? ` <small>${meaning}</small>` : ""}</h4><div class="active-terms">${terms || (picker ? "" : `<span class="muted">${none}</span>`)}${add}</div></div>`;
    };
    const actions = (compact = "") => `<button class="pill quiet" data-act="clear"${compact}>Clear tags</button>
      ${this._groups.length > 1 ? `<button class="pill quiet danger" data-act="g-del"${compact}>${ICON_TRASH} Remove group</button>` : ""}`;
    const number = this._group + 1;
    const confirm = this._managerRemovalPending();
    return `<div class="manager-group">
      <div class="group-bar">
        <div class="group-strip"><div class="group-tabs" role="tablist" aria-label="Rotation groups">
          ${this._groups.map((g, index) => this._managerGroupTabHtml(g, index, marks, noun)).join("")}
        </div></div>
        <button class="group-add" data-act="g-add" aria-label="Add group" title="Add group: a photo plays if it matches any group">+</button>
      </div>
      <section class="group-conditions" id="manager-conditions" role="tabpanel" aria-labelledby="manager-tab-${this._group}">
        <div class="conditions-head">
          <h3>Group ${number} conditions</h3>
          <div class="manager-actions">${actions()}</div>
          ${this._managerOverflow("Group actions", actions(" data-compact"))}
        </div>
        ${confirm ? `<div class="remove-group" role="group" aria-label="Confirm group removal">
          <strong>Remove group ${number}?</strong>
          <button class="pill" data-act="g-cancel">Cancel</button>
          <button class="pill danger" data-act="g-confirm">Remove group</button>
        </div>` : ""}
        <div class="condition-columns">
          ${column("inc", "Require all", "A photo must have every tag", "No required tags")}
          ${column("exc", "Exclude any", "A photo with one of these is out", "No excluded tags")}
        </div>
        ${picker ? `<p class="group-math">${this._groupMath().html}</p>` : ""}
      </section>
    </div>`;
  }

  // ---- the photos of Manage Rotation ----
  // "group": those of the selected group. "all": the whole rotation.
  _managerScope() {
    return this._nav.cur?.scope === "all" ? "all" : "group";
  }

  // In the order of the All view. For the whole rotation: what the draft's
  // usable groups and its photos by hand play. For a group: what matches it,
  // also a photo excluded by hand.
  _managerItems() {
    const group = this._cur();
    const scope = this._managerScope();
    const sort = this._sortFor(FrameCuratorCard.ALL_VIEW);
    return this._kept("managerItems", [this._index, this._favRev, this._items, this._group, scope, sort], () => {
      const all = this._viewItems(FrameCuratorCard.ALL_VIEW);
      if (scope === "all") {
        const draft = this._draft();
        const usable = { ...draft, groups: draft.groups.filter((g) => g.inc.size || g.fav) };
        return all.filter((item) => this._itemMatches(usable, item));
      }
      if (!group.inc.size && !group.fav) return [];
      const lower = this._lowerTags();
      const found = new Set((this._index?.items || []).filter((item, n) => this._groupMatches(group, lower[n], !!item.fav)));
      return all.filter((item) => found.has(item));
    });
  }

  // Up to two tags below a picture: those that the group does not require anyway.
  _tileTags(item, skip) {
    const other = item.tags.filter((tag) => !skip.has(tag.toLowerCase()));
    return (other.length ? other : item.tags).slice(0, 2).join(", ");
  }

  _tileLabel(item, excluded) {
    return `Open ${item.name}${excluded ? ", excluded by hand" : ""}`;
  }

  // A picture with its mark and tags; its actions are in the opened photo.
  // `out`: the IDs excluded by hand. `skip`: the group's required tags.
  _managerTile(item, { out, skip }) {
    const id = this._esc(item.id);
    const excluded = out.has(String(item.pid || "").toLowerCase());
    return `<div class="tile mtile${excluded ? " out" : ""}" data-id="${id}"${excluded ? ` data-out="1"` : ""} title="${this._esc(item.tags.join(", "))}">
      <img class="thumb" loading="lazy"${item.thumb ? ` src="${this._esc(item.thumb)}"` : ""} alt="${this._esc(item.name)}">
      <button type="button" class="tile-open" data-act="open-photo" data-id="${id}" aria-label="${this._esc(this._tileLabel(item, excluded))}"></button>
      ${excluded ? TILE_OUT : ""}
      <div class="tile-tags">${this._esc(this._tileTags(item, skip))}</div>
    </div>`;
  }

  _managerTilesHtml(from, to) {
    const context = { out: this._pidExc, skip: this._cur().inc };
    return this._managerItems().slice(from, to).map((item) => this._managerTile(item, context)).join("");
  }

  _managerEmptyText() {
    const group = this._cur();
    return group.inc.size || group.fav ? "No photo matches. Remove a required or an excluded tag." : "Add a required tag to see photos.";
  }

  // The line above the photos: which ones, and a note about them.
  _photosHeadHtml() {
    const group = this._cur();
    const scope = this._managerScope();
    const count = this._groupCounts()[this._group];
    const button = (value, label, n) => `<button data-act="manager-scope" data-scope="${value}" aria-pressed="${value === scope}">${label} · ${n}</button>`;
    let note = "";
    if (scope === "all") note = `<span class="hand-note">A photo in two groups counts once.</span>`;
    else {
      // The count leaves out what is excluded by hand; the list keeps it.
      const hand = group.inc.size || group.fav ? this._managerItems().length - count : 0;
      if (hand) note = `<button class="save-link hand-note" data-act="manager-scope" data-scope="all">${this._photoCount(hand)} excluded by hand</button>`;
    }
    const jump = this._pickerSign()
      ? `<button class="photo-jump" data-act="manager-jump" aria-label="Back to tags" hidden><span class="jump-word">Back to tags </span><span class="jump-short">Tags </span><span aria-hidden="true">↑</span></button>` : "";
    return `<div class="photos-head">
          <div class="photo-scope" role="group" aria-label="Photos of">
            ${button("group", `Group ${this._group + 1}`, count)}
            ${button("all", "Whole rotation", this._draftCount())}
          </div>
          ${note}
          ${jump}
        </div>`;
  }

  // Every part is always in the markup, so a repaint finds it. The Single
  // photos stand before the photos, and after them while the tags are open.
  _managerPhotosHtml(tiles) {
    const open = !!this._pickerSign();
    const singles = this._singlePhotosHtml({ show: this._managerScope() === "all" });
    const total = this._managerItems().length;
    return `<section class="manager-photos" aria-label="Photos">
        ${this._photosHeadHtml()}
        ${open ? "" : singles}
        <div class="grid manager-grid">${tiles ?? this._managerTilesHtml(0, this._visible)}</div>
        <p class="manager-empty"${total ? " hidden" : ""}>${this._managerEmptyText()}</p>
        ${this._pageEndHtml(Math.min(this._visible, total), total)}
        ${open ? singles : ""}
      </section>`;
  }

  // Brings a tile that stays up to date: the group's required tags, a photo
  // excluded by hand and a refreshed index change it. Only what differs is written.
  _patchManagerTile(el, item, { out, skip }) {
    if (typeof el.querySelector !== "function") return;
    const excluded = out.has(String(item.pid || "").toLowerCase());
    const tags = el.querySelector(".tile-tags");
    if (!!el.dataset.out !== excluded) {
      el.classList.toggle("out", excluded);
      if (excluded) {
        el.dataset.out = "1";
        tags.insertAdjacentHTML("beforebegin", TILE_OUT);
      } else {
        delete el.dataset.out;
        el.querySelector(".tile-out")?.remove();
      }
    }
    const set = (node, name, value) => { if (node && node.getAttribute(name) !== value) node.setAttribute(name, value); };
    this._patchThumb(el, item);
    set(el.querySelector("img.thumb"), "alt", item.name);
    set(el.querySelector(".tile-open"), "aria-label", this._tileLabel(item, excluded));
    set(el, "title", item.tags.join(", "));
    const shown = this._tileTags(item, skip);
    if (tags && tags.textContent !== shown) tags.textContent = shown;
  }

  // The photos of the open manager after a repaint: a tile that stays keeps its
  // node, so its picture is not loaded again. The grid is never written whole.
  _patchManagerPhotos(node) {
    const grid = node.querySelector(".manager-grid");
    if (!grid) return;
    const items = this._managerItems();
    const page = items.slice(0, this._visible);
    const context = { out: this._pidExc, skip: this._cur().inc };
    const wanted = new Set(page.map((item) => item.id));
    const tiles = new Map();
    for (const el of [...grid.children]) {
      if (wanted.has(el.dataset.id) && !tiles.has(el.dataset.id)) tiles.set(el.dataset.id, el);
      else el.remove();
    }
    const fresh = [];
    for (const item of page) {
      const el = tiles.get(item.id);
      if (el) this._patchManagerTile(el, item, context);
      else fresh.push(item);
    }
    if (fresh.length) {
      const template = document.createElement("template");
      template.innerHTML = fresh.map((item) => this._managerTile(item, context)).join("");
      for (const el of [...template.content.children]) tiles.set(el.dataset.id, el);
    }
    page.forEach((item, i) => {
      const el = tiles.get(item.id);
      if (grid.children[i] !== el) grid.insertBefore(el, grid.children[i] || null);
    });
    const empty = node.querySelector(".manager-empty");
    if (empty) {
      const text = this._managerEmptyText();
      if (empty.hidden !== !!items.length) empty.hidden = !!items.length;
      if (empty.textContent !== text) empty.textContent = text;
    }
    const end = node.querySelector(".manager-photos .pageend");
    const line = this._pageEndInner(Math.min(this._visible, items.length), items.length);
    if (end && end.innerHTML !== line) end.innerHTML = line;
    const singles = node.querySelector(".singles");
    const sentinel = node.querySelector(".manager-photos .sentinel");
    if (singles && sentinel) {
      if (this._pickerSign()) {
        if (sentinel.nextElementSibling !== singles) sentinel.after(singles);
      } else if (grid.previousElementSibling !== singles) grid.before(singles);
    }
    this._syncObserver();
  }

  _builderHtml(tagRows, tiles) {
    const group = this._cur();
    const rotation = this._rotationComparison();
    const ready = this._pickerReady();
    return `${this._windowHead('<strong>Manage Rotation</strong>', "manager-head")}
      ${this._managerToolbarHtml(rotation)}
      <div class="bgrid scroll manager-body" data-pane="${this._nav.cur?.pane || "groups"}" data-pick="${this._pickerSign() || ""}">
        ${this._managerPanelsHtml(rotation)}
        <div class="manager-groups" id="manager-groups">
          <div class="manager-top">
            ${this._managerGroupHtml(group, undefined, undefined, { picker: true })}
            ${this._pickerHtml(tagRows ?? (ready ? this._pickerTagsHtml() : (this._tagRowsKey = "")))}
          </div>
          ${this._managerPhotosHtml(tiles)}
        </div>
      </div>
      ${this._rotationDraftHtml({ changed: rotation.changed })}`;
  }

  // The picture view's contents. 3.4.0: a tag pill's text opens that tag's
  // grid; its + and − edit the selected group as before.
  _lightboxHtml() {
    if (!this._lightbox) return "";
    const item = this._lightbox;
    const picture = item.missing
      ? `<div class="missing gone">${this._esc(item.id)} is no longer in the library.</div>`
      : this._cropHtml(item, this._lbNavHtml());
    const parts = this._editorParts();
    const pid = item.pid ? String(item.pid).toLowerCase() : "";
    const id = this._esc(item.id);
    const queued = this._inPlaylist(item.id);
    const action = (act, icon, label, extra = "") => `<button${extra} data-act="${act}" data-id="${id}" title="${label}" aria-label="${label}">${icon}<span class="long">${label}</span></button>`;
    const form = this._photoTagEditorHtml();
    return `${this._windowHead(`<div class="photo-title"><strong class="ttl">${this._esc(item.name)}</strong>
            ${pid ? `<span class="pid" title="Picture ID">#${this._esc(pid)}</span>` : ""}${this._lbPosHtml()}</div>
          ${item.missing ? "" : `<span class="gallery-split${queued ? "" : " solo"}">${action("tv", FrameCuratorCard.ICON_TV, "Show now")}</span>
          ${queued ? `<span class="gallery-split">${action("pl-play-next", FrameCuratorCard.ICON_PLAY_NEXT, "Play next")}${action("pl-to-end", FrameCuratorCard.ICON_TO_END, "Move to end")}</span>` : ""}
          ${action("fav", FrameCuratorCard.ICON_HEART, item.fav ? "Unfavorite" : "Favorite", ` class="pill${item.fav ? " faved" : ""}"`)}
          ${this._canEditPhotoTags() ? this._disclosureButton("tags", "Edit tags", !!form, "photo-tag-edit") : ""}`}`, "gallery-head sized photo-head")}
      ${form ? this._disclosurePane("tags", "Edit tags", true, form) : ""}
      <div class="scroll">
        ${picture}
        ${parts ? `<div class="photo-editor"><div class="builder rotation-edit photo-rotation">${parts.editor}</div>${this._rotationBarHtml(parts)}</div>` : ""}
      </div>`;
  }

  _canEditPhotoTags() {
    return !!(this._index?.frame?.tag_edit && this._lightbox && !this._lightbox.missing);
  }

  _photoTagEditorHtml() {
    const edit = this._photoTags;
    if (!edit || !this._canEditPhotoTags()) return "";
    const suggestions = this._index.tags.filter(({ tag }) => !edit.tags?.has(tag));
    const disabled = edit.busy ? " disabled" : "";
    return `<form class="photo-tag-editor" id="photo-tag-editor" aria-label="Edit photo tags">
      ${edit.error ? `<p role="alert">${this._esc(edit.error)}</p>` : ""}
      ${edit.busy ? `<p role="status">${edit.tags ? "Saving tags…" : "Loading tags…"}</p>` : ""}
      ${edit.tags ? `<div class="edit-tags" role="group" aria-label="Photo tags">
          ${[...edit.tags].map((tag) => `<button type="button" class="term-chip" data-act="photo-tag-remove"
            data-tag="${this._esc(tag)}" aria-label="Remove ${this._esc(tag)}"${disabled}>${this._esc(tag)} <span aria-hidden="true">×</span></button>`).join("")}
        </div>` : ""}
      <div class="edit-fields">${edit.tags ? `<label for="photo-tag-input">New tag</label>
        <input id="photo-tag-input" list="photo-tag-suggestions" value="${this._esc(edit.input)}"${disabled}>
        <datalist id="photo-tag-suggestions">${suggestions.map(({ tag }) => `<option value="${this._esc(tag)}">`).join("")}</datalist>
        <button type="submit" class="pill"${disabled}>Add tag</button>` : ""}
        <div class="edit-end"><button type="button" class="pill" data-act="photo-tag-cancel">Cancel</button>
          ${edit.tags ? `<button type="button" class="pill primary" data-act="photo-tag-save"${disabled}>Save tags</button>` : ""}</div></div>
    </form>`;
  }

  _photoTagInput(value) {
    if (this._photoTags) this._photoTags.input = value;
  }

  _focusPhotoTagField(selector) {
    this._paintWindow(true);
    this.shadowRoot.querySelector(selector)?.focus({ preventScroll: true });
  }

  async _requestPhotoTags(edit, changes) {
    const scope = this._frameScope;
    edit.busy = true;
    edit.error = "";
    this._paintWindow(true);
    try {
      const reply = await this._hass.callService(DOMAIN, "update_tags", { name: edit.name, ...changes }, undefined, false, true);
      if (!Array.isArray(reply?.response?.tags)) throw new Error("The Library did not return photo tags");
      if (scope !== this._frameScope) return;
      if (changes) this._scheduleRefresh();
      if (this._photoTags !== edit) return;
      const tags = reply.response.tags.map(ruleTag);
      if (changes) {
        this._lightbox.tags = tags;
        this._keptFacts = null; // no key sees tags that change in place
        this._photoTags = null;
        this._focusPhotoTagField('[data-act="photo-tag-edit"]');
      } else {
        edit.original = new Set(tags);
        edit.tags = new Set(tags);
        edit.busy = false;
        this._focusPhotoTagField("#photo-tag-input");
      }
    } catch (err) {
      if (scope !== this._frameScope || this._photoTags !== edit) return;
      edit.busy = false;
      edit.error = this._errorText(err);
      this._focusPhotoTagField(edit.tags ? "#photo-tag-input" : '[data-act="photo-tag-cancel"]');
    }
  }

  _photoTagAction(action, tag) {
    if (!this._canEditPhotoTags()) return;
    const edit = this._photoTags;
    if (action === "photo-tag-cancel" || (action === "photo-tag-edit" && edit)) {
      this._photoTags = null;
      this._focusPhotoTagField('[data-act="photo-tag-edit"]');
      return;
    }
    if (action === "photo-tag-edit") {
      this._photoTags = { name: this._lightbox.id, input: "", tags: null };
      this._requestPhotoTags(this._photoTags);
      return;
    }
    if (!edit?.tags || edit.busy) return;
    if (action === "photo-tag-remove") edit.tags.delete(tag);
    else {
      const typed = ruleTag(edit.input);
      if (typed.includes(",") || [...typed].length > 80) {
        edit.error = "Use tags of 1 to 80 characters without commas.";
        this._focusPhotoTagField("#photo-tag-input");
        return;
      }
      if (typed) edit.tags.add(typed);
      edit.input = "";
    }
    edit.error = "";
    if (action === "photo-tag-save") {
      const add = [...edit.tags].filter((value) => !edit.original.has(value));
      const remove = [...edit.original].filter((value) => !edit.tags.has(value));
      if (add.length || remove.length) this._requestPhotoTags(edit, { add, remove });
      else this._photoTagAction("photo-tag-cancel");
    } else this._focusPhotoTagField("#photo-tag-input");
  }

  // ---- smart crop (2.0.4) ----
  // The index gives each item the frame's crop decision ({kind, window} as
  // fractions). The popup draws the 16:9 window over the image; on the
  // library primary, in Smart fit, it can be dragged along its free axis
  // (pointer or arrow keys) and saved with set_crop.

  _cropEditable(item) {
    const frame = this._index && this._index.frame ? this._index.frame : {};
    return !!(frame.crop_edit && frame.fit === "smart" && item && item.crop && item.crop.kind !== "resize");
  }

  _defaultCropWindow(item) {
    const ratio = 16 / 9;
    if (item.width / item.height > ratio) {
      const w = (item.height * ratio) / item.width;
      return [(1 - w) / 2, 0, (1 + w) / 2, 1].map((v) => this._round(v));
    }
    const h = (item.width / ratio) / item.height;
    return [0, (1 - h) / 2, 1, (1 + h) / 2].map((v) => this._round(v));
  }

  _cropWindowFor(item) {
    const edit = this._cropEdit;
    if (edit?.id === item.id && (!edit.savedAction || edit.savedAction === "crop")) return edit.window;
    return item.crop && item.crop.kind === "crop" && Array.isArray(item.crop.window) ? item.crop.window : null;
  }

  _round(v) {
    return Math.round(v * 1e6) / 1e6;
  }

  // Shift a window by fractions, along its free axis only, kept in the image.
  _moveCropWindow(w, dx, dy) {
    const clamp = (start, size, d) => Math.min(Math.max(start + d, 0), 1 - size);
    const width = w[2] - w[0];
    const height = w[3] - w[1];
    if (width < 1 - 1e-6) {
      const x = clamp(w[0], width, dx);
      return [x, w[1], x + width, w[3]].map((v) => this._round(v));
    }
    const y = clamp(w[1], height, dy);
    return [w[0], y, w[2], y + height].map((v) => this._round(v));
  }

  _cropStyle(w) {
    const pct = (v) => `${(Number(v) * 100).toFixed(4)}%`;
    return { left: pct(w[0]), top: pct(w[1]), width: pct(w[2] - w[0]), height: pct(w[3] - w[1]) };
  }

  _cropSlider(w) {
    const horizontal = w[2] - w[0] < 1 - 1e-6;
    const start = horizontal ? w[0] : w[1];
    const travel = 1 - ((horizontal ? w[2] : w[3]) - start);
    return {
      "aria-orientation": horizontal ? "horizontal" : "vertical",
      "aria-valuemin": 0,
      "aria-valuemax": 100,
      "aria-valuenow": travel > 0 ? Math.min(100, Math.max(0, Math.round(start / travel * 100))) : 0,
    };
  }

  // The image (with its crop overlay) in a stage; `nav` puts the ‹ › buttons
  // at the stage's edges, vertically centred on the image (2.1.0).
  _cropHtml(item, nav = { prev: "", next: "" }) {
    const url = item.full || item.thumb;
    const img = url ? `<img class="big" src="${this._esc(url)}" alt="${this._esc(item.name)}">`
      : this._error
        ? `<div class="muted pad">Could not load the photo. <button class="pill" data-act="retry">Retry</button></div>`
        : `<div class="muted pad" role="status">Loading photo…</div>`;
    const stage = (inner) => `<div class="lbstage">${nav.prev}${inner}${nav.next}</div>`;
    const width = Number(item.width);
    const height = Number(item.height);
    if (!item.crop || !(width > 0) || !(height > 0)) return stage(img);
    const editable = this._cropEditable(item);
    const win = this._cropWindowFor(item);
    let overlay = "";
    if (win) {
      const s = this._cropStyle(win);
      const attrs = editable ? ' tabindex="0" role="slider" aria-label="Crop: drag, or use the arrow keys"'
        + Object.entries(this._cropSlider(win)).map(([name, value]) => ` ${name}="${value}"`).join("") : "";
      overlay = `<div class="cropwin${editable ? "" : " ro"}"${attrs} style="left:${s.left};top:${s.top};width:${s.width};height:${s.height}"></div>`;
    }
    const kind = item.crop.kind;
    let note;
    const fit = this._index && this._index.frame ? this._index.frame.fit : null;
    if (kind === "blur" && !win) {
      // 2.1.3: Smart never keeps artworks whole; name the actual cause.
      if (fit === "blur") note = "Shown whole with blurred sides (Image fit: Fit Blurred).";
      else if (item.focus_source === "manual") note = "Shown whole with blurred sides (your choice).";
      else note = "Shown whole with blurred sides.";
    }
    else if (kind === "letterbox") note = "Shown whole with black bars (Image fit: Fit Black).";
    else if (kind === "resize") note = "Fills the screen (16:9).";
    else note = editable ? "Drag the frame to choose what the TV shows." : "The TV shows the framed part.";
    const id = this._esc(item.id);
    let buttons = "";
    if (editable) {
      const button = (act, label) => `<button class="pill small" data-act="${act}" data-id="${id}">${label}</button>`;
      buttons = [
        win ? button("crop-save", "Save crop") : button("crop-start", "Crop instead"),
        button("crop-whole", "Show whole"),
        item.focus_source === "manual" ? button("crop-reset", "Reset to AI") : "",
      ].join("");
    }
    return `${stage(`<div class="cropbox" style="--crop-ratio: ${width} / ${height}">${img}${overlay}</div>`)}
        <div class="cropnote">${this._esc(note)}</div>
        ${buttons ? `<div class="row croprow">${buttons}</div>` : ""}`;
  }

  _applyCropStyle(el, w) {
    if (!el || !el.style) return;
    Object.assign(el.style, this._cropStyle(w));
    for (const [name, value] of Object.entries(this._cropSlider(w))) el.setAttribute?.(name, value);
  }

  // Returns true when the event belonged to the crop editor.
  _onCropPointerDown(event) {
    const target = event.target;
    const win = target && target.closest ? target.closest(".cropwin") : null;
    if (!win) return false;
    const item = this._lightbox;
    if (!item || !this._cropEditable(item)) return true;
    const box = win.closest(".cropbox");
    const window = this._cropWindowFor(item);
    if (!box || !window) return true;
    this._cropDrag = {
      el: win,
      rect: box.getBoundingClientRect(),
      x: event.clientX,
      y: event.clientY,
      start: window,
      at: Date.now(),
    };
    this._cropEdit = { id: item.id, window };
    if (win.setPointerCapture && event.pointerId !== undefined) {
      try { win.setPointerCapture(event.pointerId); } catch (err) { /* ignore */ }
    }
    if (event.preventDefault) event.preventDefault();
    return true;
  }

  _onCropPointerMove(event) {
    const drag = this._cropDrag;
    if (!drag || !this._lightbox) return;
    const dx = drag.rect.width ? (event.clientX - drag.x) / drag.rect.width : 0;
    const dy = drag.rect.height ? (event.clientY - drag.y) / drag.rect.height : 0;
    const window = this._moveCropWindow(drag.start, dx, dy);
    this._cropEdit = { id: this._lightbox.id, window };
    this._applyCropStyle(drag.el, window);
    if (event.preventDefault) event.preventDefault();
  }

  _onCropPointerUp() {
    if (!this._cropDrag) return false;
    this._endCropDrag();
    return true;
  }

  _endCropDrag() {
    this._cropDrag = null;
    if (this._renderHeld && !this._drag) {
      this._renderHeld = false;
      this._render();
    }
  }

  _onCropKey(event) {
    const target = event.target;
    const win = target && target.closest ? target.closest(".cropwin") : null;
    const item = this._lightbox;
    if (!win || !item || !this._cropEditable(item)) return;
    const step = 0.02;
    const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    const move = moves[event.key];
    const window = this._cropWindowFor(item);
    if (!move || !window) return;
    event.preventDefault();
    const next = this._moveCropWindow(window, move[0], move[1]);
    this._cropEdit = { id: item.id, window: next };
    this._applyCropStyle(win, next);
  }

  _saveCrop(action, id) {
    const item = this._index && this._index.items.find((i) => i.id === id);
    if (!item || !this._hass) return;
    const data = { name: id, action };
    if (action === "crop") {
      const window = this._cropWindowFor(item);
      if (!window) return;
      data.crop = window.slice();
    }
    const done = { crop: "Crop saved", whole: "Shown whole", reset: "Back to the AI crop" }[action];
    const scope = this._frameScope;
    const epoch = this._detachEpoch;
    const edit = this._cropEdit;
    const entry = this._nav.cur;
    const current = () => !this._detached && epoch === this._detachEpoch && scope === this._frameScope;
    Promise.resolve()
      .then(() => this._hass.callService(DOMAIN, "set_crop", data, undefined, false))
      .then(
        () => {
          if (!current()) return;
          if (this._nav.cur === entry && this._lightbox?.id === id && this._cropEdit === edit
              && (edit || data.crop)) {
            this._clearCropEdit();
            const saved = { id, window: data.crop, savedAction: action };
            this._cropEdit = saved;
            this._cropConfirmTimer = setTimeout(() => this._expireCrop(saved), CROP_CONFIRM_MS);
            this._confirmCrop(this._lightbox);
            this._update();
          }
          this._flasher(`${done}; the Frame updates the next time it shows this image`, 4000);
          this._scheduleRefresh("crop");
        },
        (err) => { if (current()) this._flasher(`Crop failed: ${this._errorText(err)}`, 4000); },
      );
  }

  _confirmCrop(photo) {
    const edit = this._cropEdit;
    if (!edit?.savedAction) return;
    const window = photo?.crop?.window;
    // crop.py rebuilds the aspect-ratio window around the saved center, then
    // rounds its coordinates to four decimals. Allow two units of rounding.
    const matches = edit.window && window?.length === 4
      && window.every((value, i) => Math.abs(value - edit.window[i]) <= 0.0002);
    if (!photo || !this._cropEditable(photo)
        || (edit.savedAction === "crop" && photo.focus_source === "manual" && matches)
        || (edit.savedAction === "whole" && photo.focus_source === "manual" && photo.crop?.kind === "blur")
        || (edit.savedAction === "reset" && photo.focus_source !== "manual")) {
      this._clearCropEdit();
    }
  }

  _clearCropEdit() {
    clearTimeout(this._cropConfirmTimer);
    this._cropConfirmTimer = null;
    this._cropEdit = null;
  }

  _expireCrop(edit) {
    if (this._detached || !edit?.savedAction || edit !== this._cropEdit) return;
    this._clearCropEdit();
    this._update();
    this._flasher("The crop was saved, but the library has not shown it yet. Reload the page.", 4000);
  }

  // ---- open a picture, tag grid or Manage Rotation from another card ----
  // A picture card's `tap_action: { action: fire-dom-event, frame_curator:
  // { open: current, frame: media_player.x } }` makes HA fire `ll-custom`
  // (bubbles, composed; detail = the action config) up to window.

  _syncCustomAction() {
    const win = typeof window !== "undefined" ? window : null;
    if (!win || typeof win.addEventListener !== "function") return;
    if (!this._onCustomBound) this._onCustomBound = (event) => this._onCustomAction(event);
    const want = !this._detached;
    if (want && !this._customBound) {
      win.addEventListener("ll-custom", this._onCustomBound);
      this._customBound = true;
      FrameCuratorCard._cards.add(this);
    } else if (!want && this._customBound) {
      win.removeEventListener("ll-custom", this._onCustomBound);
      this._customBound = false;
      FrameCuratorCard._cards.delete(this);
    }
  }

  _canOpenFromAction() {
    if (this._configError) return false;
    // A configured entity name can outlive the frame that supplied the index.
    return !this._index || (this._frame && this._index.frame.entry_id === this._frame.entry_id);
  }

  _onCustomAction(event) {
    const detail = event ? event.detail : null;
    const spec = detail && typeof detail === "object" ? detail.frame_curator : null;
    if (!spec || typeof spec !== "object" || Array.isArray(spec) || FrameCuratorCard._claimed.has(event)) return;
    if (!this._canOpenFromAction()) return;
    if (spec.frame) {
      if (spec.frame !== this._frameEntity()) return;
    } else if (FrameCuratorCard._cards.size !== 1) {
      return; // no frame named and several cards: ambiguous
    }

    let request;
    if ("manage" in spec) {
      if (detail.action !== "fire-dom-event" || spec.manage !== true || "open" in spec || "gallery" in spec) return;
      if ("frame" in spec && (typeof spec.frame !== "string" || !spec.frame.trim())) return;
      request = { manage: true };
    } else if ("gallery" in spec) {
      const { gallery } = spec;
      if (detail.action !== "fire-dom-event" || "open" in spec
          || !gallery || typeof gallery !== "object" || Array.isArray(gallery)
          || typeof gallery.tag !== "string") return;
      if ("frame" in spec && (typeof spec.frame !== "string" || !spec.frame.trim())) return;
      const tag = gallery.tag.trim();
      if (!tag || tag.includes("\u0000")) return; // NUL keys are reserved for built-in views
      request = { tag };
    } else {
      request = { open: String(spec.open ?? "current") };
    }
    FrameCuratorCard._claimed.add(event); // one popup per tap
    this._lastOpenAction = request;
    this._openFromAction(request, { external: true });
  }

  // The name on the TV: the media player's content_id through the index's
  // on_tv_ids; without either, the playlist's current item. `unknown` when
  // the TV names art that is not a library upload (a Show-now one-off).
  _nameOnTv() {
    const id = this._frameEntity();
    const state = id && this._hass && this._hass.states ? this._hass.states[id] : null;
    const contentId = state && state.attributes ? state.attributes.content_id : null;
    const ids = this._index && this._index.frame ? this._index.frame.on_tv_ids : null;
    if (contentId && ids && typeof ids === "object") {
      const name = Object.keys(ids).find((key) => ids[key] === contentId);
      return name ? { name } : { unknown: true };
    }
    return { name: this._currentName() };
  }

  _toast(message) {
    this._flasher(message, 4000);
    if (typeof this.dispatchEvent !== "function" || typeof Event !== "function") return;
    const event = new Event("hass-notification", { bubbles: true, composed: true });
    event.detail = { message };
    this.dispatchEvent(event);
  }

  async _openFromAction(request, { external = false } = {}) {
    const { open, tag, manage } = request;
    const gallery = tag !== undefined;
    const frame = this._frameEntity();
    const entryId = this._frame?.entry_id;
    const readsAtTap = this._indexReads;
    let freshIndex = false;
    if (gallery || !this._index) {
      let joinedLoad;
      do {
        joinedLoad = this._loading;
        // A library timer belongs to the next index read, even if Back
        // cancels the gallery before that read starts.
        if (gallery && !joinedLoad && this._refreshKind !== "library_sync") this._cancelScheduledRefresh();
        try {
          await (joinedLoad ? this._loadPromise : this._load());
        } catch (err) {
          /* reported by the card */
        }
        if (request !== this._lastOpenAction || this._detached || !this._canOpenFromAction()
            || (entryId && entryId !== this._frame?.entry_id)
            || (this._index && frame && frame !== this._frameEntity())) return;
        freshIndex = this._successfulIndexRead > readsAtTap && this._successfulIndexRead === this._indexReads;
        // A pre-tap read cannot decide the result, even if it failed. Keep
        // waiting if a fresh read succeeded but a library sync still needs a pass.
      } while (gallery && (this._loading
        || (joinedLoad && this._frame && this._indexReads === readsAtTap)
        || (freshIndex && this._refreshKind === "library_sync")));
    }
    if (!this._index || (gallery && !freshIndex)) {
      this._toast("The Art Library is not loaded yet");
      return;
    }

    if (manage) {
      this._close({ reopening: true });
      this._openBuilder({ external });
      return;
    }

    let entry;
    if (gallery) {
      if (!this._index.items.some((item) => item.tags.includes(tag))) {
        this._toast(`Tag "${tag}" is not in the library`);
        return;
      }
      entry = { kind: "grid", view: tag };
    } else {
      const current = open === "current";
      const found = current ? this._nameOnTv() : { name: open };
      const item = found.name ? this._index.items.find((i) => i.id === found.name) : null;
      if (!item) {
        this._toast(current ? "The art on the TV is not in the library" : `${open} is not in the library`);
        return;
      }
      // Previous / next step through the play order; outside it, no stepping.
      const known = new Set(this._index.items.map((i) => i.id));
      const rotation = this._playlist().filter((name) => known.has(name));
      entry = { kind: "picture", id: item.id, list: rotation.includes(item.id) ? rotation : [item.id] };
    }
    // A dashboard tap starts a fresh history.
    this._close({ reopening: true });
    if (external) entry.external = true;
    this._go(entry);
  }

  // Step in the opening view's order: play order (skip names missing from
  // the index) for Current rotation, rendered order for the other views.

  _lbOrder() {
    const items = this._builder ? this._managerItems() : this._viewItems();
    if (this._photoOrder?.items !== items) {
      this._photoOrder = { items, order: items.filter((item) => !item.missing).map((item) => item.id) };
    }
    return this._photoOrder.order;
  }

  _lbIndex() {
    const list = this._lbList || [];
    return this._lightbox ? list.indexOf(this._lightbox.id) : -1;
  }

  _lbPosHtml() {
    const index = this._lbIndex();
    if (index < 0) return "";
    return `<span class="lbpos">${Number(index) + 1} / ${Number(this._lbList.length)}</span>`;
  }

  _lbNavHtml() {
    const index = this._lbIndex();
    if (index < 0) return { prev: "", next: "" };
    const last = this._lbList.length - 1;
    const button = (side, act, label, glyph, off) =>
      `<button class="lbnav ${side}" data-act="${act}" title="${label}" aria-label="${label}"${off ? " disabled" : ""}>${glyph}</button>`;
    return {
      prev: button("prev", "lb-prev", "Previous photo", "‹", index <= 0),
      next: button("next", "lb-next", "Next photo", "›", index >= last),
    };
  }

  // Replace the popup's contents with the neighbour; stops at the ends.
  _stepLightbox(delta) {
    const index = this._lbIndex();
    if (index < 0) return false;
    const target = index + delta;
    if (target < 0 || target >= this._lbList.length) return false;
    const id = this._lbList[target];
    const item = this._index && this._index.items.find((i) => i.id === id);
    if (!item) return false;
    this._lastOpenAction = null;
    this._clearCropEdit();
    this._photoTags = null;
    this._ensureLoaded(id); // the grid it came from follows past the loaded pages
    const cur = this._nav.cur;
    if (cur && cur.kind === "picture") cur.id = id;
    this._lightbox = item;
    this._cropDrag = null;
    delete cur?.removeGroup;
    delete cur?.barLift;
    this._applyOk = "";
    this._applyError = "";
    this._scroll.light = 0;
    this._preloadNeighbours();
    this._paintWindow(false);
    return true;
  }

  _preloadNeighbours() {
    const index = this._lbIndex();
    const urls = [];
    for (const offset of [-1, 1]) {
      const id = index >= 0 ? this._lbList[index + offset] : undefined;
      const item = id && this._index ? this._index.items.find((i) => i.id === id) : null;
      if (item && (item.full || item.thumb)) urls.push(item.full || item.thumb);
    }
    this._preloaded = urls;
    if (typeof Image === "function") {
      for (const url of urls) {
        const img = new Image();
        img.src = url;
      }
    }
  }

  // Document keys while the window is open: Escape acts as Back (3.4.0);
  // in a picture ← → step. Keys from a form field (input, select, textarea,
  // contenteditable) belong to the field: neither navigates. The crop
  // window nudges with the arrows, so they do not step there either.
  _onWindowKey(event) {
    if (!this._windowOpen() || event.defaultPrevented) return;
    if (!["Tab", "Escape", "ArrowLeft", "ArrowRight"].includes(event.key)) return;
    const panel = this._windowNode();
    const path = event.composedPath?.() || (event.target ? [event.target] : []);
    // When Home Assistant opens a dialog over the card, its keys belong to it.
    if (!path.includes(panel) && path.some((node) => node.tagName === "HA-DIALOG"
        || node.matches?.('dialog[open], [role="dialog"], [role="alertdialog"]'))) return;
    if (event.key === "Tab") {
      if (!panel) return;
      const active = this.shadowRoot.activeElement;
      const controls = panel.querySelectorAll(FOCUSABLE);
      let firstIndex = 0;
      while (firstIndex < controls.length && !this._tabStop(controls[firstIndex])) firstIndex += 1;
      let lastIndex = controls.length - 1;
      while (lastIndex > firstIndex && !this._tabStop(controls[lastIndex])) lastIndex -= 1;
      const first = controls[firstIndex];
      const last = first && controls[lastIndex];
      const edge = event.shiftKey ? first : last;
      if (edge && panel.contains(active) && active !== panel && active !== edge) return;
      const target = event.shiftKey ? last : first;
      event.preventDefault();
      (target || panel).focus({ preventScroll: true });
      return;
    }
    if (event.key === "Escape" && this._photoTags) {
      event.preventDefault();
      this._photoTagAction("photo-tag-cancel");
      return;
    }
    // An open saved-rotations dialog takes Escape first: it cancels.
    if (event.key === "Escape" && this._onSavedKey(event)) return;
    if (event.key === "Escape") {
      if (this._managerRemovalPending()) {
        event.preventDefault();
        delete this._nav.cur.removeGroup;
        this._renderDraftControls();
        return;
      }
      const menu = this.shadowRoot.querySelector(".manager-overflow[open]");
      if (menu) {
        event.preventDefault();
        menu.open = false;
        menu.querySelector("summary")?.focus({ preventScroll: true });
        return;
      }
      if (this._pickerSign()) {
        event.preventDefault();
        if (path.some((el) => el?.classList?.contains("manager-search") && el.value)) this._pickerSearch("");
        else this._closePicker();
        return;
      }
    }
    const inField = path.some((el) => el && (
      /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || "") || el.isContentEditable === true));
    if (inField) return;
    if (event.key === "Escape") {
      event.preventDefault();
      this._backOrClose();
      return;
    }
    if (!this._lightbox) return;
    // In the crop window the arrows nudge; in an opened rule they are its own.
    if (path.some((el) => el?.classList && (el.classList.contains("cropwin") || el.classList.contains("rule-text")))) return;
    if (this._stepLightbox(event.key === "ArrowLeft" ? -1 : 1)) event.preventDefault();
  }

  // Document keys and the window's popstate and resize, while the window is open.
  _syncWindowKeys() {
    const want = this._windowOpen() && !this._detached && !this._configError;
    const windows = FrameCuratorCard._keyWindows;
    if (!this._onKeyBound) this._onKeyBound = (event) => {
      let active;
      for (const card of windows) active = card;
      if (active === this) this._onWindowKey(event);
    };
    if (!this._onPopBound) this._onPopBound = (event) => this._onPopState(event);
    if (!this._onResizeBound) this._onResizeBound = () => this._dropBarLift();
    const win = typeof window !== "undefined" && window && typeof window.addEventListener === "function" ? window : null;
    if (want && !this._keysBound) {
      windows.add(this);
      document.addEventListener("keydown", this._onKeyBound);
      if (win) win.addEventListener("popstate", this._onPopBound);
      if (win) win.addEventListener("resize", this._onResizeBound);
      this._keysBound = true;
    } else if (!want && this._keysBound) {
      windows.delete(this);
      document.removeEventListener("keydown", this._onKeyBound);
      if (win) win.removeEventListener("popstate", this._onPopBound);
      if (win) win.removeEventListener("resize", this._onResizeBound);
      this._dropBarLift(); // a detached card does not see a resize
      this._keysBound = false;
    }
  }

  _zoomed() {
    const viewport = typeof window !== "undefined" ? window.visualViewport : null;
    return !!(viewport && viewport.scale > 1.01);
  }

  // A single-finger horizontal swipe on the popup steps (>= 50 px, more
  // horizontal than vertical). Never for a pinch, a zoomed page, inside the
  // crop window or during a crop drag.
  _onSwipeStart(event) {
    this._swipe = null;
    const touches = event.touches || [];
    const target = event.target;
    if (!this._lightbox || touches.length !== 1 || !target || !target.closest) return;
    if (!target.closest(".panel.light") || target.closest(".cropwin") || target.closest(".group-strip") || target.closest(".group-bar") || target.closest(".photo-tag-editor")) return;
    if (this._cropDrag || this._zoomed()) return;
    this._swipe = { x: touches[0].clientX, y: touches[0].clientY };
  }

  _onSwipeMove(event) {
    if (event.touches && event.touches.length > 1) this._swipe = null;
  }

  _onSwipeEnd(event) {
    const start = this._swipe;
    this._swipe = null;
    const end = event.changedTouches && event.changedTouches[0];
    if (!start || !end || this._cropDrag || this._zoomed()) return;
    const dx = end.clientX - start.x;
    const dy = end.clientY - start.y;
    if (Math.abs(dx) < 50 || Math.abs(dx) <= Math.abs(dy)) return;
    this._stepLightbox(dx < 0 ? 1 : -1);
  }

  // Open a picture in history. Use `list` for stepping, or use the current
  // list only if it contains the picture.
  _openLightbox(item, list) {
    let order = list;
    if (!order) order = this._lbList && this._lbList.includes(item.id) ? this._lbList : [];
    this._go({ kind: "picture", id: item.id, list: order });
  }

  // Prevent page scroll behind any overlay. Cards share a count: save
  // the page's values at 0 -> 1 and restore them only at 1 -> 0.
  _syncScrollLock() {
    const want = (!!this._lightbox || !!this._view || !!this._builder)
      && !this._detached && !this._configError;
    const doc = this.ownerDocument ?? (typeof document !== "undefined" ? document : null);
    const win = doc?.defaultView ?? (typeof window !== "undefined" ? window : null);
    if (want && !this._scrollLock) {
      this._scrollLock = true;
      acquirePageScrollLock(doc, win);
    } else if (!want && this._scrollLock) {
      this._scrollLock = false;
      releasePageScrollLock(doc, win);
    }
  }

  // Defence in depth for the page lock: a wheel or touch scroll inside an
  // overlay must not reach the page. Prevented on the backdrop, and when no
  // scrollable element between the target and the overlay can still move in
  // that direction; scrolling inside a panel keeps working.
  _scrollable(el) {
    if (!(el.scrollHeight > el.clientHeight + 1)) return false;
    const getStyle = window.getComputedStyle;
    if (typeof getStyle === "function") {
      const overflow = getStyle(el).overflowY;
      return overflow === "auto" || overflow === "scroll";
    }
    const cls = el.classList;
    return !!cls && (cls.contains("scroll") || cls.contains("panel") || cls.contains("bgrid"));
  }

  _guardOverlayScroll(event, dy) {
    const root = this.shadowRoot;
    const scrollers = [];
    let el = event.target;
    let overlay = null;
    while (el && el !== root) {
      if (el.classList && el.classList.contains("overlay")) {
        overlay = el;
        break;
      }
      if (this._scrollable(el)) scrollers.push(el);
      el = el.parentElement;
    }
    if (!overlay) return;
    const canMove = scrollers.some((s) =>
      (dy < 0 && s.scrollTop > 0)
      || (dy > 0 && s.scrollTop + s.clientHeight < s.scrollHeight - 1)
      || (dy === 0));
    if (!canMove && event.cancelable !== false) event.preventDefault();
  }

  _onOverlayWheel(event) {
    // Browser zoom and trackpad pinch arrive as ctrl+wheel; a mostly
    // horizontal wheel does not scroll the page vertically.
    if (event.ctrlKey) return;
    if (Math.abs(event.deltaX || 0) > Math.abs(event.deltaY || 0)) return;
    this._guardOverlayScroll(event, event.deltaY || 0);
  }

  _onOverlayTouchStart(event) {
    const touch = event.touches && event.touches[0];
    this._touchY = touch ? touch.clientY : null;
    this._touchX = touch ? touch.clientX : null;
  }

  _onOverlayTouchMove(event) {
    // Pinch-zoom (two or more fingers) always belongs to the browser.
    if (event.touches && event.touches.length > 1) {
      this._touchY = null;
      return;
    }
    const touch = event.touches && event.touches[0];
    if (!touch || this._touchY === null || this._touchY === undefined) return;
    // A finger moving up scrolls the content down.
    const dy = this._touchY - touch.clientY;
    const dx = this._touchX - touch.clientX;
    this._touchY = touch.clientY;
    this._touchX = touch.clientX;
    // The group strip has its own horizontal scroll in a compact sheet.
    if (Math.abs(dx) > Math.abs(dy) && event.target?.closest?.(".group-strip")) return;
    this._guardOverlayScroll(event, dy);
  }

  _onClick(event) {
    const bar = this._lightbox && this.shadowRoot.querySelector(".photo-editor > .rotation-bar:not(.changed)");
    const draft = this._items;
    this._handleClick(event);
    // A click that changed the draft in the manager (an edit, Discard, Remove
    // group) can move or widen the selected tab. A refresh does not come here.
    if (this._builder && this._items !== draft) this._revealManagerTab();
    if (bar?.isConnected && bar.classList.contains("changed")) this._showNewBar(bar, event);
  }

  // The first edit below a photo makes the bar appear. Scroll just enough for
  // the Include row to stand above it, at once and without an animation. A
  // second click at the same place must not hit Discard or Apply: if one of
  // them would come there, the bar keeps that place empty below its buttons.
  _showNewBar(bar, event) {
    const page = bar.closest(".scroll");
    const row = page.querySelector(".membership");
    const lift = (px) => {
      this._nav.cur.barLift = px;
      bar.style.setProperty("--bar-lift", `${px}px`);
      page.scrollTop += Math.max(0, row.getBoundingClientRect().bottom + bar.offsetHeight - page.getBoundingClientRect().bottom);
    };
    lift(0);
    if (!event.detail) return; // pressed with a key
    const { clientX: x, clientY: y } = event;
    const near = 12;
    const hit = [...bar.querySelectorAll('[data-act="discard-draft"], [data-act="apply"]')]
      .map((button) => button.getBoundingClientRect())
      .find((box) => x > box.left - near && x < box.right + near && y > box.top - near && y < box.bottom + near);
    if (hit) lift(Math.ceil(hit.bottom - y + near));
  }

  // That empty place belongs to the edit that made the bar appear: it goes when
  // no edit is left, and at another window size, where the buttons moved.
  _dropBarLift() {
    delete this._nav.cur?.barLift;
    this.shadowRoot.querySelector(".photo-editor > .rotation-bar")?.style.removeProperty("--bar-lift");
  }

  _handleClick(event) {
    const press = this._backdropPress;
    const backdropClick = press?.released && press.overlay === event.target;
    this._backdropPress = null;
    const button = event.target.closest("button[data-act]");
    if (button) {
      if (button.disabled) return;
      const act = button.dataset.act;
      if (act.startsWith("photo-tag-")) { this._photoTagAction(act, button.dataset.tag); return; }
      if (act.startsWith("b-") || act === "fav-inc" || act === "fav-exc" || act === "clear"
          || act === "g-select" || act === "g-add" || act === "g-del"
          || act === "pic-include" || act === "pic-exclude" || act === "pid-inc" || act === "pid-exc" || act === "tag-pick") {
        this._applyError = "";
        this._applyOk = "";
      }
      const chipView = {
        all: FrameCuratorCard.ALL_VIEW,
        favs: FrameCuratorCard.FAV_VIEW,
        rotation: FrameCuratorCard.ROTATION_VIEW,
        tag: button.dataset.tag,
      }[act];
      if (chipView !== undefined) {
        this._rememberWindowOpener(button);
        this._close({ reopening: true });
        this._go({ kind: "grid", view: chipView });
        return;
      }
      if (act === "nav-back") {
        if (!this._back() && this._closesAtRoot()) this._close();
        return;
      }
      if (act === "nav-fwd") { this._forward(); return; }
      if (act === "close") { this._close(); return; }
      if (act === "open-tag") { this._go({ kind: "grid", view: button.dataset.tag }); return; }
      if (act === "open-favs") { this._go({ kind: "grid", view: FrameCuratorCard.FAV_VIEW }); return; }
      if (act === "open-pid") {
        // `id` is the item's library name; the chip carries the short pid.
        const item = this._pidItem(String(button.dataset.pid || "").toLowerCase());
        if (!item) return;
        this._openPhoto(item, [item.id]);
        return;
      }
      if ((act === "pic-include" || act === "pic-exclude") && this._lightbox && this._lightbox.pid) {
        // The same draft as the tag buttons: toggled here, applied with Apply.
        this._editPid(this._lightbox.pid, act === "pic-include" ? "inc" : "exc");
        this._renderDraftControls();
        return;
      }
      if ((act === "pl-previous" || act === "pl-next") && this._asleepFlash()) return;
      if (act === "pl-previous") { this._playlistAction("playlist_previous", {}, "Previous", "Previous"); return; }
      if (act === "pl-next") { this._playlistAction("playlist_next", {}, "Next", "Next"); return; }
      if (act === "show-current") { this._showCurrent(event.detail === 0); return; }
      if (act === "pl-shuffle") { this._playlistAction("playlist_shuffle", {}, "Shuffle", "Shuffled"); return; }
      if (act === "pl-play-next" || act === "pl-to-end") {
        const name = button.dataset.id;
        if (!this._inPlaylist(name)) return;
        if (act === "pl-play-next") {
          this._playlistAction("playlist_play_next", { name }, "Play next", "Plays next");
        } else {
          this._playlistAction("playlist_move_to_end", { name }, "Move to end", "Moved to the end");
        }
        return;
      }
      if (act === "press") { this._press(button.dataset.key); return; }
      if (act === "clear-tag-filter") { this._clearTagFilter(); return; }
      if (act === "lib-scope") {
        const scope = button.dataset.scope;
        if (scope === "all" || (scope === "rotation" && this._tagRotationCounts().size)
            || (scope === "rule" && this._ruleTagScope().count)) {
          this._libScope = scope;
          this._render();
        }
        return;
      }
      if (act === "lib-sort") { this._toggleTagSort(button.dataset.sort); return; }
      if (act === "lib-letter") { this._libraryLetter(button.dataset.letter); return; }
      if (act === "lb-prev") { this._stepLightbox(-1); return; }
      if (act === "lb-next") { this._stepLightbox(1); return; }
      if (act === "crop-start" && this._lightbox) {
        this._cropEdit = { id: this._lightbox.id, window: this._defaultCropWindow(this._lightbox) };
        this._paintWindow(true);
        return;
      }
      if (act === "crop-save") { this._saveCrop("crop", button.dataset.id); return; }
      if (act === "crop-whole") { this._saveCrop("whole", button.dataset.id); return; }
      if (act === "crop-reset") { this._saveCrop("reset", button.dataset.id); return; }
      if (act === "retry") { this._load(); return; }
      if (act === "process-inbox") { this._processInbox(); return; }
      if (act === "more") { this._loadNextPage(); return; }
      if (act === "preview-size") { this._setPreviewSize(button.dataset.size); return; }
      if (act === "builder") {
        if (!this._windowOpen()) this._rememberWindowOpener(button);
        this._openBuilder();
        return;
      }
      if ((act === "manager-panel" || act === "manager-section") && this._savedHost()) {
        const pane = button.dataset.pane;
        const entry = this._nav.cur;
        const previous = entry.pane;
        entry.pane = pane === "groups" || (act === "manager-panel" && previous === pane) ? null : pane;
        delete entry.removeGroup;
        if (entry.pane === "saved" && this._savedDialog) this._savedFocus = true;
        if (entry.pane === "saved" && !this._builder) {
          // The list can have changed on another dashboard.
          this._savedNotes();
          this._loadSaved();
        }
        this._renderSaved();
        if (previous !== entry.pane && (act === "manager-section" || entry.pane)) {
          const scroll = this.shadowRoot.querySelector(".bgrid.scroll");
          if (scroll) scroll.scrollTop = 0;
        }
        return;
      }
      if (act === "manager-summary") {
        this._nav.cur.summary = !this._nav.cur.summary;
        this._renderDraftControls();
        // Opened with a key (a click without a count): on to the rule, which
        // stands before the caret. Only an open rule is a tab stop.
        if (event.detail === 0) {
          this.shadowRoot.querySelector(".builder .rule-text[tabindex]")?.focus({ preventScroll: true });
        }
        return;
      }
      if (act === "manager-pick") {
        const { sign } = button.dataset;
        if (this._pickerSign() === sign) this._closePicker();
        else this._openPicker(sign);
        return;
      }
      // The repaint puts the focus back on the pressed button.
      if (act === "picker-sign") { this._openPicker(button.dataset.sign, false); return; }
      if (act === "picker-done") { this._closePicker(); return; }
      if (act === "picker-which" || act === "picker-order") {
        const entry = this._nav.cur;
        if (act === "picker-order") {
          if (button.dataset.order === "most") entry.order = "most";
          else delete entry.order;
        } else if (button.dataset.which === "all") entry.which = "all";
        else delete entry.which;
        this._pickerFreeze(true);
        this._render();
        this._tagsStart();
        return;
      }
      if (act === "manager-scope") {
        const scope = button.dataset.scope === "all" ? "all" : "group";
        // The pressed button keeps the loaded pages.
        if (scope === this._managerScope()) return;
        if (scope === "all") this._nav.cur.scope = scope;
        else delete this._nav.cur.scope;
        this._visible = this._config.page_size;
        const inPhotos = this._inPhotos !== null;
        this._render();
        // The header line stays at the top; the list starts at its first photo.
        const jump = inPhotos ? this._managerJump() : null;
        if (jump) {
          jump.body.scrollTop = jump.to;
          this._scroll.builder = jump.body.scrollTop;
          this._jumpState();
        }
        return;
      }
      if (act === "manager-jump") { this._jumpToTags(); return; }
      if (act === "picker-letter") { this._pickerLetter(button.dataset.letter); return; }
      if (act === "picker-clear") {
        this._pickerSearch("");
        this._windowNode()?.querySelector(".manager-search")?.focus({ preventScroll: true });
        return;
      }
      if (act === "tag-pick") {
        const { tag } = button.dataset;
        this._editTerm(tag === undefined ? "fav" : "tag", tag === undefined ? "favorites" : ruleTag(tag), this._pickerSign());
        this._renderDraftControls();
        return;
      }
      if (act === "gallery-add") {
        if (this._viewKind() !== "tag") return;
        this._applyError = "";
        this._applyOk = "";
        this._addGalleryTag(this._view);
        this._renderDraftControls();
        return;
      }
      if (act === "gallery-expand") {
        if (this._viewKind() !== "tag") return;
        this._ensureSelection();
        this._nav.cur.galleryOpen = !this._galleryExpanded();
        delete this._nav.cur.removeGroup;
        const own = this._ownGroup(this._view);
        if (this._nav.cur.galleryOpen && own !== -1) this._group = own;
        const page = this.shadowRoot.querySelector(".panel.viewer .scroll");
        const from = page?.scrollTop;
        const height = (page?.querySelector(".manager-pane")?.offsetHeight ?? 0) + 12;
        this._renderDraftControls();
        if (page) {
          const entry = this._nav.cur;
          if (entry.galleryOpen) {
            entry.galleryFrom ??= from;
            page.scrollTop = 0;
          } else {
            // The same photos stay in view, or come back if the page never left the editor.
            page.scrollTop = from > height ? from - height : entry.galleryFrom ?? 0;
            delete entry.galleryFrom;
          }
        }
        return;
      }
      if (act === "discard-draft") {
        if (this._applying) return;
        if (this._savedDialog?.fromDraft) {
          this._savedDialog = null;
          this._savedFocus = false;
        }
        // The manager stays on its group, or the last one if that group is gone.
        this._loadDraft(this._appliedRule(), this._builder ? this._group : 0);
        if (this._builder && this._pickerSign()) this._pickerFreeze();
        this._applyError = "";
        this._applyOk = "";
        this._renderDraftControls();
        return;
      }
      // 3.4.0: each button edits only its own term of the draft text.
      if (act === "b-inc" || act === "b-exc") {
        this._editTerm("tag", ruleTag(button.dataset.tag), act === "b-inc" ? "inc" : "exc");
        this._renderDraftControls();
        return;
      }
      if (act === "fav-inc" || act === "fav-exc") {
        this._editTerm("fav", "favorites", act === "fav-inc" ? "inc" : "exc");
        this._renderDraftControls();
        return;
      }
      if (act === "pid-inc" || act === "pid-exc") {
        this._editPid(button.dataset.pid, act.slice(4));
        this._renderDraftControls();
        return;
      }
      if (act === "singles-more") {
        const entry = this._nav.cur;
        const open = { ...entry.singles };
        const { kind } = button.dataset;
        if (open[kind]) delete open[kind];
        else open[kind] = true;
        if (Object.keys(open).length) entry.singles = open;
        else delete entry.singles;
        this._renderDraftControls();
        return;
      }
      if (act === "g-select") {
        this._ensureSelection();
        this._selectGroup(Number(button.dataset.i) || 0);
        return;
      }
      if (act === "g-add") {
        // Going to an empty group is no edit: the question would stay.
        delete this._nav.cur.removeGroup;
        this._addGroup();
        if (this._builder) this._leaveGroup();
        this._renderDraftControls();
        if (this._builder) this._managerTop();
        this._revealManagerTab(true);
        return;
      }
      if (["g-del", "g-confirm", "g-cancel"].includes(act)) {
        const entry = this._nav.cur;
        const left = act === "g-confirm" && this._managerRemovalPending() && this._delGroup() && this._builder;
        if (act === "g-del" && this._groups.length > 1) entry.removeGroup = { items: this._items, group: this._group };
        else delete entry.removeGroup;
        if (left) this._leaveGroup();
        this._renderDraftControls();
        if (left) this._managerTop();
        if (this._managerRemovalPending()) {
          this.shadowRoot.querySelector('[data-act="g-cancel"]')?.focus({ preventScroll: true });
        }
        return;
      }
      if (act === "apply") { this._applyBuilder(); return; }
      if (["saved-save", "rot-save", "saved-rename", "saved-delete"].includes(act)) {
        this._savedOpener = { act, name: button.dataset.name, top: this._savedBox()?.scrollTop };
      }
      if (act === "saved-save") { this._startSave(); return; }
      if (act === "saved-ok") { this._confirmSaved(); return; }
      if (act === "saved-cancel") { this._cancelSavedDialog(); return; }
      if (act === "saved-switch") { this._switchSaved(button.dataset.name); return; }
      if (act === "rot-update") { this._updateSaved(); return; }
      if (act === "rot-save") { this._startSaveFrameRule(); return; }
      if (act === "saved-rename") { this._startSavedRowDialog("rename", button.dataset.name); return; }
      if (act === "saved-delete") { this._startSavedRowDialog("delete", button.dataset.name); return; }
      if (act === "clear") {
        this._clearGroup();
        this._renderDraftControls();
        return;
      }
      if (act === "open-photo") { this._openTile(button.dataset.id); return; }
      if (act === "fav" || act === "tv") {
        const item = this._index && this._index.items.find((i) => i.id === button.dataset.id);
        if (!item) return;
        if (act === "fav") this._toggleFav(item); else this._sendToTv(item);
        return;
      }
      return;
    }

    if (event.target.closest(".handle")) return;
    const tile = event.target.closest(".tile");
    if (tile) { this._openTile(tile.dataset.id); return; }

    // The backdrop acts as Back (as it did: a picture over a grid went back
    // to the grid; a first view closed).
    // With the tags open, it closes only them.
    if (backdropClick && !this._closePicker()) this._backOrClose();
  }

  // A photo opened from the open view. The caller takes `list` before anything
  // changes. The entry that is left is saved with its own group; the photo
  // selects its group only after that.
  _openPhoto(item, list) {
    this._go({ kind: "picture", id: item.id, list }, () => this._selectPhotoGroup(item));
  }

  _openTile(id) {
    const item = this._index?.items.find((photo) => photo.id === id);
    if (!item) return;
    this._openPhoto(item, this._lbOrder());
  }

  // The first group that has the photo, else the first that keeps it out.
  _selectPhotoGroup(item) {
    this._ensureSelection();
    const found = this._membership({ groups: this._groups, include: this._pidInc, exclude: this._pidExc }, item);
    const hit = [...found.groups.keys(), ...found.blocked.keys()][0];
    if (hit !== undefined) this._group = hit;
  }

  getCardSize() {
    return 5;
  }
}

// Guarded: the module may be loaded twice (a stale resource next to the
// auto-registered one), and a second define would throw.
if (!customElements.get("frame-curator-card")) {
  customElements.define("frame-curator-card", FrameCuratorCard);
}

function deepestFocus(root) {
  let active = root.activeElement;
  while (active?.shadowRoot?.activeElement) active = active.shadowRoot.activeElement;
  return active;
}

function dialogTabStops(node, win, controls = []) {
  if (!node || node.inert) return controls;
  if (node.matches?.(FOCUSABLE) && node.tabIndex >= 0 && !node.matches(":disabled")
      && node.getClientRects().length && win.getComputedStyle(node).visibility !== "hidden") {
    controls.push(node);
  }
  const assigned = node.assignedElements?.({ flatten: true });
  const children = assigned?.length ? assigned : (node.shadowRoot ?? node).children;
  for (const child of children ?? []) dialogTabStops(child, win, controls);
  return controls;
}

class FrameCuratorDialog extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._label = "Dialog";
    this._title = "";
    this._backdropHidden = false;
    this._forwardDisabled = true;
    this._open = false;
    this._key = (event) => this._onKey(event);
    this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
  }

  get label() { return this._label; }
  set label(value) {
    this._label = String(value ?? "Dialog");
    this.shadowRoot.querySelector(".panel")?.setAttribute("aria-label", this._label);
  }

  get title() { return this._title; }
  set title(value) {
    this._title = String(value ?? "");
    const title = this.shadowRoot.querySelector(".dlg-title");
    if (title) title.textContent = this._title;
  }

  get backdropHidden() { return this._backdropHidden; }
  set backdropHidden(value) {
    this._backdropHidden = Boolean(value);
    this.shadowRoot.querySelector(".overlay")?.classList.toggle("bare", this._backdropHidden);
  }

  get forwardDisabled() { return this._forwardDisabled; }
  set forwardDisabled(value) {
    this._forwardDisabled = Boolean(value);
    const forward = this.shadowRoot.querySelector('[data-act="nav-fwd"]');
    if (forward) forward.disabled = this._forwardDisabled;
  }

  openDialog() {
    if (this._open) return;
    this._doc = this.ownerDocument ?? document;
    this._win = this._doc.defaultView ?? window;
    this._returnFocus = deepestFocus(this._doc);
    this._open = true;
    this._paintChrome();
    applyDialogInset(this.shadowRoot.querySelector(".panel"));
    acquirePageScrollLock(this._doc, this._win);
    this._doc.addEventListener("keydown", this._key, true);
    this.shadowRoot.querySelector(".close")?.focus({ preventScroll: true });
  }

  closeDialog() {
    if (!this._open) return;
    this._open = false;
    this._paintChrome();
    this._doc.removeEventListener("keydown", this._key, true);
    releasePageScrollLock(this._doc, this._win);
    this._returnFocus?.focus?.({ preventScroll: true });
    this._returnFocus = null;
    this._emit("dialog-close");
  }

  disconnectedCallback() {
    this.closeDialog();
  }

  _paintChrome() {
    this.shadowRoot.innerHTML = this._open ? `${DIALOG_STYLE}
      <div class="overlay${this._backdropHidden ? " bare" : ""}">
        <div class="panel window dialog-shell-panel" role="dialog" aria-modal="true" aria-label="${escapeHtml(this._label)}" tabindex="-1">
          <div class="panel-head whead sized">
            <button type="button" class="navb" data-act="nav-back" title="Close this window" aria-label="Close this window">${ICON_BACK_SVG}</button>
            <button type="button" class="navb" data-act="nav-fwd" title="Forward" aria-label="Forward"${this._forwardDisabled ? " disabled" : ""}>${ICON_FORWARD_SVG}</button>
            <span class="heading"><strong class="dlg-title">${escapeHtml(this._title)}</strong></span>
            <button type="button" class="close" data-act="close" title="Close" aria-label="Close">${ICON_CLOSE_SVG}</button>
          </div>
          <div class="scroll dlg-body"><slot></slot></div>
        </div>
      </div>` : "";
  }

  _emit(type) {
    this.dispatchEvent(new CustomEvent(type, { bubbles: true, composed: true, detail: {} }));
  }

  _onClick(event) {
    if (!this._open || this.inert || this._backdropHidden) return;
    const button = event.target?.closest?.("button[data-act]");
    // Controls in slotted content belong to the caller, not the shell.
    if (button?.getRootNode && button.getRootNode() !== this.shadowRoot) return;
    switch (button?.dataset.act) {
      case "nav-back": this._emit("dialog-back"); return;
      case "nav-fwd": if (!this._forwardDisabled) this._emit("dialog-fwd"); return;
      case "close": this.closeDialog(); return;
    }
    if (event.target === this.shadowRoot.querySelector(".overlay")) this.closeDialog();
  }

  _onKey(event) {
    if (!this._open || this.inert || this._backdropHidden || event.defaultPrevented) return;
    if (event.key !== "Escape" && event.key !== "Tab") return;
    const panel = this.shadowRoot.querySelector(".panel");
    const path = event.composedPath?.() ?? [event.target];
    const dialog = path.find((node) => node?.tagName === "HA-DIALOG"
      || node?.matches?.('dialog[open], [role="dialog"], [role="alertdialog"]'));
    if (dialog && dialog !== panel) return;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      this.closeDialog();
      return;
    }
    const controls = dialogTabStops(panel, this._win);
    const active = deepestFocus(this._doc);
    if (controls.includes(active) && active !== (event.shiftKey ? controls[0] : controls.at(-1))) return;
    event.preventDefault();
    (event.shiftKey ? controls.at(-1) ?? panel : controls[0] ?? panel)?.focus({ preventScroll: true });
  }
}

if (!customElements.get("frame-curator-dialog")) {
  customElements.define("frame-curator-dialog", FrameCuratorDialog);
}

// 3.1.0: an entities-card row for the frame's Rotation interval number
// (`type: custom:frame-curator-interval-row`, `entity: number.…`, optional
// `name`). A dropdown of INTERVAL_PRESETS; a value that is not a preset shows
// as "Custom (N min)". Choosing a preset calls number.set_value (minutes).
class FrameCuratorIntervalRow extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = null;
    this._hass = null;
    this._sig = null;
    this.shadowRoot.addEventListener("change", (event) => this._onChange(event));
  }

  setConfig(config) {
    if (!config || typeof config.entity !== "string" || !config.entity) {
      throw new Error("frame-curator-interval-row needs an entity (the frame's Rotation interval number)");
    }
    this._config = { ...config };
    this._sig = null;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  get hass() {
    return this._hass;
  }

  _state() {
    const states = this._hass && this._hass.states;
    return (states && this._config && states[this._config.entity]) || null;
  }

  // The entity's value in whole minutes, or null when it has none.
  _minutes(state) {
    if (!state || EMPTY_STATES.includes(state.state)) return null;
    const value = Number(state.state);
    return Number.isFinite(value) ? Math.round(value) : null;
  }

  _render(force = false) {
    if (!this._config) return;
    const state = this._state();
    const attrs = (state && state.attributes) || {};
    const name = this._config.name || attrs.friendly_name || this._config.entity;
    const icon = this._config.icon || attrs.icon || "mdi:timer-outline";
    const minutes = this._minutes(state);
    const disabled = !state || state.state === "unavailable";
    const sig = JSON.stringify([name, icon, minutes, disabled]);
    if (!force && sig === this._sig) return;
    this._sig = sig;
    const esc = FrameCuratorCard.prototype._esc;
    const options = [...INTERVAL_PRESETS];
    if (minutes !== null && !INTERVAL_PRESETS.some(([value]) => value === minutes)) {
      options.unshift([minutes, `Custom (${minutes} min)`]);
    }
    this.shadowRoot.innerHTML = `<style>
        :host { display: flex; align-items: center; gap: 16px; min-height: 40px; }
        ha-icon { color: var(--state-icon-color, var(--paper-item-icon-color, #44739e)); flex: none; width: 40px; text-align: center; }
        .name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        select { font: inherit; color: var(--primary-text-color); background: var(--card-background-color, transparent);
          border: 1px solid var(--divider-color, #ccc); border-radius: 4px; padding: 4px 6px; }
      </style><ha-icon icon="${esc(icon)}"></ha-icon><div class="name">${esc(name)}</div><select aria-label="${esc(name)}"${disabled ? " disabled" : ""}>${
        // No value (unknown, unavailable or missing): a placeholder is
        // selected, so the first preset never looks like the current value.
        minutes === null ? '<option value="" selected disabled>—</option>' : ""
      }${options
        .map(([value, label]) => `<option value="${value}"${value === minutes && !disabled ? " selected" : ""}>${esc(label)}</option>`)
        .join("")}</select>`;
  }

  _onChange(event) {
    const field = event && event.target;
    if (!field || field.tagName !== "SELECT" || !this._hass || !this._config) return;
    const state = this._state();
    if (!state || state.state === "unavailable") return;
    const value = Number(field.value);
    if (!Number.isFinite(value) || value === this._minutes(state)) return;
    Promise.resolve()
      .then(() => this._hass.callService("number", "set_value", { entity_id: this._config.entity, value }))
      .catch(() => this._render(true));
  }

  getCardSize() {
    return 1;
  }
}

if (!customElements.get("frame-curator-interval-row")) {
  customElements.define("frame-curator-interval-row", FrameCuratorIntervalRow);
}

// An entities-card row for the frame's Rotation rule text. Keep the host
// focusable so a rule update cannot replace the window's focus return target.
class FrameCuratorRuleRow extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.shadowRoot.addEventListener("copy", (event) => {
      const element = event.target?.closest?.(".rule");
      if (element) copyStoredRule(event, element, this._storedRule(this._state()));
    });
    this.addEventListener("pointerdown", (event) => {
      if (event.isPrimary && event.button === 0) this._press = { x: event.clientX, y: event.clientY };
    });
    this.addEventListener("pointercancel", () => { this._press = null; });
    this.addEventListener("click", (event) => {
      const press = this._press;
      this._press = null;
      // A drag can fire click on release. Do not let a leftover selection block the next click.
      if (press && event.detail > 0 && Math.hypot(event.clientX - press.x, event.clientY - press.y) > 5) return;
      this._requestManage();
    });
    this.addEventListener("keydown", (event) => {
      if (event.key !== "Enter" && event.key !== " ") return;
      if (event.key === " ") event.preventDefault();
      if (!event.repeat) this._requestManage();
    });
  }

  connectedCallback() {
    this.setAttribute("tabindex", "0");
    this.setAttribute("role", "button");
    this.setAttribute("aria-haspopup", "dialog");
  }

  setConfig(config) {
    if (typeof config?.entity !== "string" || !config.entity.trim()) {
      throw new Error("frame-curator-rule-row needs an entity (the frame's Rotation rule text)");
    }
    this._config = { ...config, entity: config.entity.trim() };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  get hass() {
    return this._hass;
  }

  _requestManage() {
    if (!this._config || typeof this.dispatchEvent !== "function" || typeof Event !== "function") return;
    const frame = typeof this._config.frame === "string" ? this._config.frame.trim() : "";
    const request = frame ? { manage: true, frame } : { manage: true };
    const event = new Event("ll-custom", { bubbles: true, composed: true });
    event.detail = { action: "fire-dom-event", frame_curator: request };
    // Some browsers do not focus a control on a pointer click.
    this.focus?.({ preventScroll: true });
    this.dispatchEvent(event);
  }

  _state() {
    return this._hass?.states?.[this._config?.entity];
  }

  _storedRule(state) {
    const full = state?.attributes?.full_rule;
    if (typeof full === "string") return full;
    const value = state?.state;
    return typeof value === "string" && value !== "unavailable" && value !== "unknown" ? value : "";
  }

  _render() {
    if (!this._config || !this._hass) return;
    const state = this._state();
    const attrs = state?.attributes || {};
    const name = this._config.name || attrs.friendly_name || this._config.entity;
    const icon = this._config.icon || attrs.icon || "mdi:filter-variant";
    const styled = typeof attrs.readable_rule === "string" && attrs.readable_rule !== "";
    const text = styled ? attrs.readable_rule : this._storedRule(state);
    const sig = JSON.stringify([name, icon, styled, text]);
    if (sig === this._sig) return;
    this._sig = sig;
    // Set plain text directly so the rule is not parsed as HTML or read as entities.
    const flatRule = text.replace(/\r\n|[\n\r\v\f\x85\u2028\u2029]/g, " ");
    this.setAttribute("aria-label", flatRule ? `${name}: ${flatRule}` : name);
    this.shadowRoot.innerHTML = `<style>
        :host { display: flex; align-items: flex-start; gap: 12px; min-height: 40px; cursor: pointer;
          --rotation-red: var(--error-color, #d34539); }
        :host(:focus-visible) { outline: 2px solid var(--primary-color); outline-offset: 2px; }
        .icon { display: grid; place-items: center; flex: none; width: 38px; height: 38px; border-radius: 50%;
          color: var(--primary-color); background: var(--secondary-background-color); }
        ha-icon { --mdc-icon-size: 20px; }
        .body { flex: 1; min-width: 0; }
        .name { font-weight: 650; margin-bottom: 3px; }
        .rule { font-size: .9em; line-height: 1.35; -webkit-user-select: text; user-select: text;
          white-space: normal; }
        .rule.plain, .rule .rt { white-space: pre-wrap; overflow-wrap: anywhere; }
        .rg { display: block; }
        ${RULE_DISPLAY_STYLE}
        .hint { color: var(--secondary-text-color); font-size: .82em; margin-top: 5px; }
      </style><span class="icon" aria-hidden="true"><ha-icon icon="${escapeHtml(icon)}"></ha-icon></span>
      <div class="body"><div class="name">${escapeHtml(name)}</div>
      <div class="rule${styled ? "" : " plain"}">${styled ? ruleDisplayHtml(text) : escapeRuleText(text || "—")}</div>
      <div class="hint">Tap to open Manage Rotation</div></div>`;
  }

  getCardSize() {
    return 1;
  }
}

if (!customElements.get("frame-curator-rule-row")) {
  customElements.define("frame-curator-rule-row", FrameCuratorRuleRow);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "frame-curator-card")) {
  window.customCards.push({
    type: "frame-curator-card",
    name: "Frame Curator",
    description: "Browse the art library by tag, keep one Frame's favorites, show art now and build its rotation rule.",
    preview: false,
  });
}
