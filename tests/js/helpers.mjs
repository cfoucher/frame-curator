// Loads the dashboard card into Node with just enough of a browser to run it.
//
// The card is a plain custom element. It is evaluated with `new Function`, so
// its objects share this realm's prototypes (deepStrictEqual works on them),
// and the browser globals it uses are passed in as parameters instead of being
// put on globalThis.

import { readFileSync } from "node:fs";

// FAB_CARD_PATH runs the tests against another copy of the card (for
// example main's, to reproduce a bug before the fix).
export const CARD_PATH = process.env.FAB_CARD_PATH || new URL(
  "../../custom_components/frame_curator/www/frame-curator-card.js",
  import.meta.url,
);
export const DOMAIN = "frame_curator";

export class FakeNode {
  constructor() {
    this.innerHTML = "";
    this.children = [];
    this.listeners = {};
    this.listenerOptions = {};
  }
  addEventListener(type, fn, options) {
    (this.listeners[type] = this.listeners[type] || []).push(fn);
    this.listenerOptions[type] = options;
  }
  removeEventListener(type, fn) {
    this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn);
  }
  // Deliver an event that bubbled up to this root.
  dispatch(type, event) {
    for (const fn of this.listeners[type] || []) fn(event);
    return event;
  }
  querySelector() {
    return null;
  }
  querySelectorAll() {
    return [];
  }
  appendChild(node) {
    this.children.push(node);
    return node;
  }
}

export function copyEvent(selector, clipboardData, { rendered, selected = rendered, inside = true, after = "", getComposedRanges } = {}) {
  const range = { startContainer: {}, endContainer: { getRootNode: () => root }, endOffset: after.length };
  const selection = {
    rangeCount: 1, isCollapsed: !selected,
    getComposedRanges, getRangeAt: () => range, toString: () => selected ?? "",
  };
  const root = { getSelection: () => selection };
  const element = {
    innerText: rendered,
    contains: (node) => node === range.startContainer || (inside && node === range.endContainer),
    getRootNode: () => root,
    ownerDocument: { createRange() {
      let end = 0;
      return { setStartAfter() {}, setEnd(_node, offset) { end = offset; }, toString: () => after.slice(0, end) };
    } },
  };
  return {
    target: { closest: (query) => query === selector ? element : null },
    clipboardData,
    defaultPrevented: false,
    preventDefault() { this.defaultPrevented = true; },
  };
}

export function makeStorage(initial = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    get length() { return data.size; },
    key: (index) => [...data.keys()][index] ?? null,
    getItem: (key) => (data.has(key) ? data.get(key) : null),
    setItem: (key, value) => data.set(key, String(value)),
    removeItem: (key) => data.delete(key),
  };
}

// Timers never hold the test process open.
function unrefTimeout(fn, ms, ...args) {
  const timer = setTimeout(fn, ms, ...args);
  if (timer && timer.unref) timer.unref();
  return timer;
}

// `globals` adds or replaces browser globals (IntersectionObserver, window, ...).
export function loadCard({ storage = makeStorage(), globals = {} } = {}) {
  const source = readFileSync(CARD_PATH, "utf8");
  const defined = {};
  const env = {
    HTMLElement: class {
      attachShadow() {
        this.shadowRoot = new FakeNode();
        return this.shadowRoot;
      }
    },
    customElements: {
      define(name, cls) {
        defined[name] = cls;
      },
      get(name) {
        return defined[name];
      },
    },
    window: {},
    document: {
      visibilityState: "visible",
      documentElement: { style: { overflow: "" } },
      body: { style: { overflow: "" } },
      addEventListener() {},
      removeEventListener() {},
      createElement() {
        return { innerHTML: "", content: { firstElementChild: null } };
      },
    },
    localStorage: storage,
    setTimeout: unrefTimeout,
    clearTimeout,
    IntersectionObserver: undefined,
    ...globals,
  };
  const names = Object.keys(env);
  const factory = new Function(...names, `${source}\n;return FrameCuratorCard;`);
  const Card = factory(...names.map((name) => env[name]));
  return { Card, env, defined, storage };
}

// Let queued promise chains and zero-delay timers run.
export async function flush(rounds = 12) {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

export const FRAME_A = {
  entry_id: "entryA",
  title: "Living Room",
  media_player: "media_player.living_room_frame",
};
export const FRAME_B = {
  entry_id: "entryB",
  title: "Parents",
  media_player: "media_player.parents_frame",
};

// Registry for one frame: display entries (hass.entities) and full entries.
export function frameRegistry(frame, slug, device) {
  const suffixes = {
    rotation_rule: `text.${slug}_rotation_rule`,
    next: `button.${slug}_next`,
    previous: `button.${slug}_previous`,
    shuffle: `button.${slug}_shuffle`,
    trim_tv: `button.${slug}_trim_tv_now`,
    tv_window: `number.${slug}_cache_on_tv`,
    ha_window: `number.${slug}_cache_in_ha`,
    playlist: `sensor.${slug}_playlist`,
    slideshow_enabled: `switch.${slug}_rotation`,
    slideshow_interval: `number.${slug}_rotation_interval`,
    matte_style: `select.${slug}_matte_style`,
    matte_color: `select.${slug}_matte_color`,
    art_brightness: `number.${slug}_art_brightness`,
  };
  const display = {
    [frame.media_player]: { entity_id: frame.media_player, platform: DOMAIN, device_id: device },
  };
  const full = {
    [frame.media_player]: {
      entity_id: frame.media_player,
      platform: DOMAIN,
      device_id: device,
      config_entry_id: frame.entry_id,
      unique_id: `duid-${frame.entry_id}`,
    },
  };
  for (const [suffix, entityId] of Object.entries(suffixes)) {
    display[entityId] = { entity_id: entityId, platform: DOMAIN, device_id: device };
    full[entityId] = {
      entity_id: entityId,
      platform: DOMAIN,
      device_id: device,
      config_entry_id: frame.entry_id,
      unique_id: `${frame.entry_id}_${suffix}`,
    };
  }
  return { display, full, ids: suffixes };
}

export function librarySyncRegistry() {
  const entityId = "sensor.frame_curator_library_library_sync";
  return {
    display: { [entityId]: { entity_id: entityId, platform: DOMAIN, device_id: "libdev" } },
    full: {
      [entityId]: {
        entity_id: entityId,
        platform: DOMAIN,
        device_id: "libdev",
        config_entry_id: "libentry",
        unique_id: "libentry_library_sync",
      },
    },
    entityId,
  };
}

export function makeIndex(entryId, overrides = {}) {
  const frame = {
    entry_id: entryId,
    rule: "winter",
    cursor: 0,
    playlist: ["b.jpg"],
    favorites: ["c.jpg"],
    on_tv: ["b.jpg"],
    ...(overrides.frame || {}),
  };
  const items = overrides.items || [
    { id: "a.jpg", title: "a", tags: ["summer"] },
    { id: "b.jpg", title: "b", tags: ["winter", "snow"] },
    { id: "c.jpg", title: "c", tags: ["black-and-white"] },
  ];
  return {
    generated: overrides.generated || "2026-12-01T10:00:00+00:00",
    frame,
    items: items.map((item) => ({
      processed_at: "2026-11-01T00:00:00",
      cached: true,
      thumb: `/thumb/${item.id}`,
      full: `/full/${item.id}`,
      description: "",
      width: 3840,
      height: 2160,
      ...item,
    })),
    tags: overrides.tags || [
      { tag: "black-and-white", count: 1 },
      { tag: "snow", count: 1 },
      { tag: "summer", count: 1 },
      { tag: "winter", count: 1 },
    ],
  };
}

// A fake `hass` recording every websocket message and service call.
export function makeHass({
  frames = [FRAME_A],
  display = {},
  full = {},
  states = {},
  indexes = {},
  getEntries,
  service,
} = {}) {
  const calls = { ws: [], services: [] };
  const hass = {
    states,
    entities: display,
    calls,
    async callWS(msg) {
      calls.ws.push(msg);
      if (msg.type === `${DOMAIN}/frames`) return frames;
      if (msg.type === `${DOMAIN}/index`) {
        const index = indexes[msg.entry_id];
        if (!index) throw { code: "not_found", message: "No loaded frame with that entry_id" };
        return typeof index === "function" ? index() : JSON.parse(JSON.stringify(index));
      }
      if (msg.type === "config/entity_registry/get_entries") {
        if (getEntries) return getEntries(msg);
        const result = {};
        for (const id of msg.entity_ids) result[id] = full[id] || null;
        return result;
      }
      if (msg.type === "config/entity_registry/list_for_display") {
        return {
          entity_categories: {},
          entities: Object.values(display).map((e) => ({ ei: e.entity_id, pl: e.platform, di: e.device_id })),
        };
      }
      throw { code: "unknown_command", message: msg.type };
    },
    async callService(domain, name, data, target, notifyOnError, returnResponse) {
      calls.services.push({ domain, service: name, data, target, returnResponse });
      if (service) return service({ domain, service: name, data, target, notifyOnError, returnResponse });
      return { context: {} };
    },
  };
  return hass;
}

export function serviceCalls(hass, domain, name) {
  return hass.calls.services.filter((c) => c.domain === domain && (!name || c.service === name));
}

// A card pinned and loaded against the given hass.
export async function mountCard(hass, config = {}, options = {}) {
  const loaded = loadCard(options);
  const card = new loaded.Card();
  card.setConfig({ type: "custom:frame-curator-card", ...config });
  card.hass = hass;
  card.connectedCallback();
  await flush();
  return { card, ...loaded };
}

// A fake DOM for the open viewer: tiles parsed from the last full render.
export function viewDom(c) {
  const dom = {
    status: { textContent: "" },
    scroll: { scrollTop: 4321 },
    grid: { added: "", insertAdjacentHTML(_w, html) { this.added += html; } },
    end: { innerHTML: "" },
    count: { textContent: "" },
    tiles: [],
  };
  const parse = () => {
    const markup = /<div class="(tile[^"]*)" data-id="([^"]+)"[^>]*data-foot="([^"]+)"[^>]*>[\s\S]*?<div class="thead">([\s\S]*?)<\/div>\s*<div class="tfoot">([\s\S]*?)<\/div>/g;
    dom.tiles = [...c.shadowRoot.innerHTML.matchAll(markup)].map(([, cls, id, footState, headHtml, footHtml]) => {
      const head = { innerHTML: headHtml };
      const foot = { innerHTML: footHtml };
      const classes = new Set(cls.split(" "));
      return {
        dataset: { id, foot: footState },
        classes,
        classList: { toggle: (k, on) => (on ? classes.add(k) : classes.delete(k)), contains: (k) => classes.has(k) },
        querySelector: (s) => (s === ".thead" ? head : s === ".tfoot" ? foot : null),
        head,
        foot,
      };
    });
  };
  const map = {
    ".status": dom.status,
    ".panel.viewer .scroll": dom.scroll,
    ".panel.viewer .grid": dom.grid,
    ".panel.viewer .pageend": dom.end,
    ".panel.viewer .panel-head .count": dom.count,
  };
  c.shadowRoot.querySelector = (s) => map[s] || null;
  c.shadowRoot.querySelectorAll = (s) => (s === ".panel.viewer .grid .tile" ? dom.tiles : []);
  return { dom, parse };
}
