// Frame Curator dashboard card.
//
// Each card is pinned to one frame (`frame: media_player.<frame>`; optional
// when exactly one frame is loaded). It reads the integration's index over
// the websocket (`frame_curator/index`), sets the rotation rule
// with the `set_rule` action (its response carries the error or the count),
// and calls the integration's services for favourites and Show now.
//
// The frame's own entities are found through the entity registry: the
// display registry (`hass.entities`) lists this integration's entities, and
// one `config/entity_registry/get_entries` call returns their unique IDs
// (`<entry_id>_<suffix>`), which pin each entity to the frame's config entry.
// Neither `hass.entities` nor `config/entity_registry/list_for_display`
// carries unique IDs. If that lookup fails, entities on the media player's
// device are matched by their default entity-ID endings.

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
// Fallback lookup only: entity-ID endings besides `_<unique-ID suffix>`.
// 3.1.0 renamed these entities (the unique IDs did not change): domain and
// the 3.1 ending.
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
// A failed load (config error or index error) retries on later hass updates
// after these delays; the last one repeats.
const RETRY_DELAYS = [2000, 5000, 15000, 30000, 60000];
// ⚙ panel controls: unique-ID suffix, label and kind, in display order.
const SETTINGS = [
  ["slideshow_enabled", "Rotation", "switch"],
  ["slideshow_interval", "Rotation interval", "number"],
  ["matte_style", "Matte style", "select"],
  ["matte_color", "Matte colour", "select"],
  ["art_brightness", "Brightness", "number"],
  ["tv_window", "Cache on TV", "number"],
  ["ha_window", "Cache in HA", "number"],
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

class FrameCuratorCard extends HTMLElement {
  static ALL_VIEW = "all";
  static FAV_VIEW = "fav";
  // Not a possible tag name (tags never contain a NUL).
  static ROTATION_VIEW = "\u0000rotation";
  // The integration's TvAsleepError text (api.TV_ASLEEP_MESSAGE).
  static TV_ASLEEP = "The TV is asleep or off the network";
  // Sorts for the All, Favorites and tag views (2.1.0): [value, label].
  static SORTS = [
    ["newest", "Newest first"],
    ["oldest", "Oldest first"],
    ["name", "Name A–Z"],
    ["recent", "Recently shown on this frame"],
    ["least", "Least recently shown"],
    ["favs", "Favorites first"],
  ];
  // Page scroll lock shared by every card on the page (see _syncScrollLock).
  static _scroll = { count: 0, saved: null };
  // 2.1.0 open-from-another-card: the connected cards, and the ll-custom
  // events one of them has claimed (an event, not its detail: HA passes the
  // same action config object on every tap).
  static _cards = new Set();
  static _claimed = new WeakSet();
  // Header icons as SVG (Material Design Icons: cog, refresh) so both render
  // at one size; text glyphs differ per font. Constants, no user data.
  static ICON_SETTINGS = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path fill="currentColor" d="M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z"/></svg>';
  static ICON_REFRESH = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path fill="currentColor" d="M17.65,6.35C16.2,4.9 14.21,4 12,4A8,8 0 0,0 4,12A8,8 0 0,0 12,20C15.73,20 18.84,17.45 19.73,14H17.65C16.83,16.33 14.61,18 12,18A6,6 0 0,1 6,12A6,6 0 0,1 12,6C13.66,6 15.14,6.69 16.22,7.78L13,11H20V4L17.65,6.35Z"/></svg>';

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
    this._entities = {};      // unique-ID suffix -> entity_id, plus library_sync
    this._entitiesFor = null; // entry_id the entities were resolved for
    this._view = null;        // null | "all" | "fav" | ROTATION_VIEW | tag name
    this._tagFilter = "";     // 2.1.3: the "Filter tags" text (not stored)
    this._builder = false;
    this._groups = [{ inc: new Set(), exc: new Set(), fav: false, favExc: false }];
    this._group = 0;
    this._retryStep = 0;
    this._retryAt = 0;
    this._builderLoaded = false;
    this._lightbox = null;
    this._scroll = { view: 0, builder: 0, light: 0 };
    this._scrollView = null;
    this._visible = 60;
    this._loadedAt = 0;
    this._applying = false;
    this._applyError = "";
    this._applyOk = "";
    this._detached = false;
    this._refreshTimer = null;
    this._refreshDelay = 1500;
    this._status = "";
    this._loading = false;
    this._loadAgain = false;
    this._loadPromise = null;
    this._lastRule = null;
    this._lastWrittenRule = null;
    this._watched = {};       // watched entity key -> last state signature
    this._settingsSig = null; // ⚙ panel state signature at the last render
    this._settingsStale = false; // a re-render waits for the edited control
    this._drag = null;        // { name } while a playlist tile is dragged
    this._cropEdit = null;    // { id, window } unsaved crop in the photo popup
    this._cropDrag = null;    // the crop window being dragged
  }

  static getStubConfig() {
    return { type: "custom:frame-curator-card" };
  }

  setConfig(config) {
    const clean = { ...(config || {}) };
    for (const key of LEGACY_CONFIG_KEYS) delete clean[key];
    // 2.1.0: "Art Library" by default; `title: ""` (or null) hides the line.
    if (clean.title === undefined) delete clean.title;
    const next = { title: "Art Library", page_size: 60, ...clean };
    if (next.frame !== this._config.frame) this._resetFrame();
    this._config = next;
    this._configError = null;
    this._retryStep = 0;
    this._retryAt = 0;
    this._load();
  }

  _resetFrame() {
    clearTimeout(this._refreshTimer);
    this._frames = null;
    this._frame = null;
    this._entities = {};
    this._entitiesFor = null;
    this._index = null;
    this._view = null;
    this._lightbox = null;
    this._builder = false;
    this._syncScrollLock();
    this._builderLoaded = false;
    this._lastRule = null;
    this._lastWrittenRule = null;
    this._watched = {};
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._load();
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
    this._syncLightboxKeys();
    this._syncObserver();
    this._syncCustomAction();
    if (!this._index && !this._loading) this._load();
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
    this._detached = true;
    this._syncScrollLock();
    this._syncLightboxKeys();
    this._syncObserver();
    this._syncCustomAction();
    clearTimeout(this._refreshTimer);
    if (this._visBound && this._onVisible) {
      document.removeEventListener("visibilitychange", this._onVisible);
      this._visBound = false;
    }
  }

  // An outside edit of the rule entity reloads the builder's selection and
  // the index; the first sighting and the card's own write do not.
  _followRule(hass) {
    const id = this._entities.rotation_rule;
    const rule = id && hass ? hass.states[id] : null;
    if (!rule || rule.state === this._lastRule) return;
    const firstRule = this._lastRule === null;
    this._lastRule = rule.state;
    if (rule.state === this._lastWrittenRule) return;
    this._builderLoaded = false;
    if (!firstRule && !EMPTY_STATES.includes(rule.state)) this._scheduleRefresh();
    if (this._builder || this._lightbox) {
      this._ensureSelection();
      this._render();
    }
  }

  // The playlist sensor moves on every tick, rule or order change; the
  // library sync sensor after every sync. Either refreshes the index.
  _watchFreshness(hass) {
    if (!hass) return;
    const signatures = {
      playlist: (s) => {
        const a = s.attributes || {};
        // The counts move the tiles' "Cached TV" and "Cached HA" chips.
        return [s.state, a.cursor, a.current, a.rule, a.on_tv_count, a.cached_count].join("|");
      },
      library_sync: (s) => {
        const a = s.attributes || {};
        return [s.state, a.last_run, a.items].join("|");
      },
    };
    let changed = false;
    for (const [key, signature] of Object.entries(signatures)) {
      const id = this._entities[key];
      const state = id ? hass.states[id] : null;
      if (!state) continue;
      const value = signature(state);
      if (this._watched[key] === undefined) {
        this._watched[key] = value;
      } else if (this._watched[key] !== value) {
        this._watched[key] = value;
        changed = true;
      }
    }
    if (changed) this._scheduleRefresh();
  }

  _scheduleRefresh() {
    clearTimeout(this._refreshTimer);
    this._refreshTimer = setTimeout(() => {
      this._refreshTimer = null;
      if (!this._detached) this._load();
    }, this._refreshDelay);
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
    const el = this.shadowRoot ? this.shadowRoot.querySelector(".status") : null;
    if (!el) {
      this._render();
      return;
    }
    el.textContent = this._status || "";
    el.hidden = !this._status;
  }

  // A data change (index refresh, favourite, playlist move): patch the open
  // view in place when its shown tiles are the same ones in the same order;
  // otherwise a full render. The card behind the overlay is rendered when
  // the overlay closes.
  _update() {
    if (this._holdRender()) return;
    if (this._view && !this._builder && !this._configError && !this._error && this._patchView()) return;
    this._render();
  }

  _visibleIds() {
    if (this._view === FrameCuratorCard.ROTATION_VIEW) return this._playlist().slice(0, this._visible);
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
    const rotation = this._view === FrameCuratorCard.ROTATION_VIEW;
    const frame = this._index.frame || {};
    const cursor = Number.isInteger(frame.cursor) ? frame.cursor : -1;
    const currentName = this._currentName();
    const byId = new Map(this._index.items.map((i) => [i.id, i]));
    const onTv = this._onTvSet();
    parts.forEach(([el, head, foot], i) => {
      const name = ids[i];
      const item = byId.get(name);
      const current = rotation ? i === cursor : name === currentName;
      head.innerHTML = rotation ? this._ptileHeadInner(i, current) : this._libHeadInner(current);
      foot.innerHTML = this._tileFootInner(item, this._esc(name), onTv.has(name));
      if (rotation && el.classList) el.classList.toggle("current", current);
      this._patchThumb(el, item);
    });
    const total = this._pageTotal();
    const count = root.querySelector(".panel.viewer .panel-head .count");
    if (count) count.textContent = this._countText();
    const end = root.querySelector(".panel.viewer .pageend");
    if (end) end.innerHTML = this._pageEndInner(Math.min(this._visible, total), total);
    if (this._lightbox) this._rerenderLightbox();
    this._applyTagFilter(); // 2.1.3
    return true;
  }

  // 2.1.1: thumbnail URLs are signed for 12 h (index.py SIGN_EXPIRY). A view
  // left open gets the re-signed URL from the next index refresh; write it
  // only when it changed, so an unchanged tile does not reload its image.
  _patchThumb(el, item) {
    if (!item || !item.thumb || !el || typeof el.querySelector !== "function") return;
    // The tile's thumbnail only (both tile kinds render it as img.thumb).
    const img = el.querySelector("img.thumb");
    if (!img || typeof img.getAttribute !== "function") return;
    if (img.getAttribute("src") !== item.thumb) img.setAttribute("src", item.thumb);
    // Lazy loaders that keep the real URL in data-src (none in this card yet).
    const lazy = img.getAttribute("data-src");
    if (lazy !== null && lazy !== item.thumb) img.setAttribute("data-src", item.thumb);
  }

  _countText() {
    if (this._view === FrameCuratorCard.ROTATION_VIEW) {
      const playlist = this._playlist();
      const frame = (this._index && this._index.frame) || {};
      const cursor = Number.isInteger(frame.cursor) ? frame.cursor : -1;
      return `${playlist.length} artworks${cursor >= 0 && cursor < playlist.length ? ` · now ${cursor + 1}` : ""}`;
    }
    return `${this._viewItems().length} artworks`;
  }

  _cur() {
    if (!this._groups.length) {
      this._groups = [{ inc: new Set(), exc: new Set(), fav: false, favExc: false }];
      this._group = 0;
    }
    if (this._group >= this._groups.length) this._group = this._groups.length - 1;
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
    if (err && typeof err === "object" && err.message) return String(err.message);
    return String(err);
  }

  _frameEntity() {
    return (this._frame && this._frame.media_player) || this._config.frame;
  }

  _cacheKey() {
    return `frame_curator.index.v2:${this._frame ? this._frame.entry_id : ""}`;
  }

  _readCache() {
    if (!this._frame) return null;
    try {
      const raw = localStorage.getItem(this._cacheKey());
      if (!raw) return null;
      const data = JSON.parse(raw);
      if (!data || !Array.isArray(data.items) || !data.items.length) return null;
      if (!data.frame || data.frame.entry_id !== this._frame.entry_id) return null;
      return this._prepare(data);
    } catch (err) {
      return null;
    }
  }

  _writeCache(data) {
    try {
      localStorage.setItem(this._cacheKey(), JSON.stringify(data));
    } catch (err) {
      /* storage full or disabled */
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
      do {
        this._loadAgain = false;
        await this._loadOnce();
      } while (this._loadAgain && !this._detached);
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
    try {
      const frame = await this._resolveFrame();
      if (!frame) return;
      if (!this._index) {
        const cached = this._readCache();
        if (cached) {
          this._index = cached;
          this._render();
        }
      }
      await this._resolveEntities();
      const data = await this._fetchIndex();
      // A config change re-pinned the card meanwhile; the next pass loads it.
      if (this._frame !== frame) return;
      this._setIndex(data);
    } catch (err) {
      this._error = this._errorText(err);
      // The pinned frame's entry is gone (removed, or re-added under a new
      // entry): resolve the frame and its entities again on the next load.
      if (err && err.code === "not_found") {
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
      this._frames = await this._withTimeout(
        this._hass.callWS({ type: `${DOMAIN}/frames` }), 15000, "frame list timeout");
    }
    const frames = Array.isArray(this._frames) ? this._frames : [];
    const names = frames.map((f) => f.media_player || f.title || f.entry_id).join(", ");
    const wanted = this._config.frame;
    let frame = null;
    if (wanted) {
      frame = frames.find((f) => f.media_player === wanted) || null;
      if (!frame) {
        this._configError = frames.length
          ? `Frame "${wanted}" is not loaded. Set "frame:" to one of: ${names}`
          : `Frame "${wanted}" is not loaded, and no Frame Curator frame is.`;
      }
    } else if (frames.length === 1) {
      frame = frames[0];
    } else if (frames.length > 1) {
      this._configError = `Set "frame:" to one of: ${names}`;
    } else {
      this._configError = "No Frame Curator frame is loaded.";
    }
    if (!frame) {
      this._frames = null;
      return null;
    }
    this._frame = frame;
    return frame;
  }

  async _resolveEntities() {
    const entryId = this._frame.entry_id;
    if (this._entitiesFor === entryId) return;
    const hass = this._hass;
    let display;
    if (hass.entities && Object.keys(hass.entities).length) {
      display = Object.entries(hass.entities).map(([id, e]) => ({
        id, platform: e.platform, device: e.device_id,
      }));
    } else {
      try {
        const result = await hass.callWS({ type: "config/entity_registry/list_for_display" });
        display = ((result && result.entities) || []).map((e) => ({
          id: e.ei, platform: e.pl, device: e.di,
        }));
      } catch (err) {
        display = [];
      }
    }
    const ours = display.filter((e) => e.platform === DOMAIN);
    const found = {};
    if (ours.length) {
      try {
        const entries = await hass.callWS({
          type: "config/entity_registry/get_entries",
          entity_ids: ours.map((e) => e.id),
        });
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
    if (!this._frame || this._frame.entry_id !== entryId) return;
    this._entities = found;
    this._entitiesFor = entryId;
    this._lastRule = null;
    this._watched = {};
    this._followRule(hass);
    this._watchFreshness(hass);
  }

  async _fetchIndex() {
    const data = await this._withTimeout(
      this._hass.callWS({ type: `${DOMAIN}/index`, entry_id: this._frame.entry_id }),
      20000,
      "index timeout",
    );
    if (!data || !Array.isArray(data.items)) {
      throw new Error("index payload has no items");
    }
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

  _setIndex(data) {
    this._index = this._prepare(data);
    this._writeCache(data);
    this._loadedAt = Date.now();
    this._error = null;
    if (this._lightbox) {
      const id = this._lightbox.id;
      this._lightbox = data.items.find((i) => i.id === id) || this._lightbox;
    }
  }

  _playlist() {
    return this._index && this._index.frame ? this._index.frame.playlist : [];
  }

  // The open view's items in display order: play order for Current rotation,
  // otherwise filtered, then sorted (2.1.0). Paging slices this whole list.
  _viewItems() {
    if (!this._index || !this._view) return [];
    const items = this._index.items;
    if (this._view === FrameCuratorCard.ROTATION_VIEW) {
      const byId = new Map(items.map((i) => [i.id, i]));
      return this._playlist().map((name) => byId.get(name)).filter(Boolean);
    }
    // Memoised on (index, view, sort, favourites): paging, the popup and
    // patches call this often (2.1.0). The list is shared: callers copy.
    const sort = this._sortFor();
    const memo = this._memo;
    if (memo && memo.index === this._index && memo.view === this._view
        && memo.sort === sort && memo.fav === this._favRev) {
      return memo.list;
    }
    let list;
    if (this._view === FrameCuratorCard.ALL_VIEW) list = items;
    else if (this._view === FrameCuratorCard.FAV_VIEW) list = items.filter((i) => i.fav);
    else list = items.filter((i) => i.tags.includes(this._view));
    list = this._sorted(list, sort);
    this._memo = { index: this._index, view: this._view, sort, fav: this._favRev, list };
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

  // ---- sort (2.1.0) ----
  // Remembered per view kind (all / fav / tag) and per frame. All and
  // Favorites default to newest; tag views to name order, their old order.

  _viewKind(view = this._view) {
    if (!view || view === FrameCuratorCard.ROTATION_VIEW) return null;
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
    if (!kind) return null;
    const saved = this._sortPrefs()[kind];
    if (FrameCuratorCard.SORTS.some(([value]) => value === saved)) return saved;
    return kind === "tag" ? "name" : "newest";
  }

  _setSort(value) {
    const kind = this._viewKind();
    if (!kind || !FrameCuratorCard.SORTS.some(([v]) => v === value)) return;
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

  _viewTitle() {
    if (this._view === FrameCuratorCard.ALL_VIEW) return "All art";
    if (this._view === FrameCuratorCard.FAV_VIEW) return "Favorites";
    if (this._view === FrameCuratorCard.ROTATION_VIEW) return "Current rotation";
    return this._view || "";
  }

  _call(service, data) {
    if (!this._hass || !this._frame) return Promise.resolve();
    return Promise.resolve(
      this._hass.callService(DOMAIN, service, data, { entity_id: this._frameEntity() }),
    );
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
    const wanted = !item.fav;
    this._setFav(item, wanted);
    this._update();
    this._call("toggle_favorite", { name: item.id }).catch((err) => {
      if (item.fav === wanted) {
        this._setFav(item, !wanted);
        this._update();
      }
      this._flasher(`Favorite failed: ${this._errorText(err)}`, 4000);
    });
    this._flasher(wanted ? "Added to favorites" : "Removed from favorites");
  }

  _inPlaylist(name) {
    return this._playlist().includes(name);
  }

  // The playlist sensor does not change on a pure reorder, so a successful
  // call refreshes the index itself; a failed one reloads the true order.
  _playlistAction(service, data, label) {
    return this._call(service, data).then(
      () => this._scheduleRefresh(),
      (err) => {
        this._flasher(`${label} failed: ${this._errorText(err)}`, 4000);
        this._load();
      },
    );
  }

  // Moves `name` to absolute position `index` of the full playlist, like
  // playlist.py `move`: removed, then inserted; the cursor stays on the
  // current item. The local order follows at once; a failure reloads.
  _movePlaylist(name, index) {
    const playlist = this._playlist();
    const from = playlist.indexOf(name);
    if (from === -1 || !Number.isInteger(index) || index < 0 || index >= playlist.length) return;
    if (from === index) return;
    const frame = this._index.frame;
    const head = Number.isInteger(frame.cursor) ? playlist[frame.cursor] : undefined;
    playlist.splice(from, 1);
    playlist.splice(index, 0, name);
    if (head !== undefined) frame.cursor = playlist.indexOf(head);
    this._playlistAction("playlist_move", { name, index }, "Move");
    this._update();
    this._flasher(`Moved to position ${index + 1}`);
  }

  // 2.1.0: the frame entry runs while the TV sleeps; its media player is
  // unavailable then. TV actions say so instead of calling. 2.1.5: with a
  // wake path the player stays available (off) while asleep, and says so in
  // its tv_reachable attribute.
  _tvAsleep() {
    const id = this._frameEntity();
    const state = id && this._hass && this._hass.states ? this._hass.states[id] : null;
    if (!state) return false;
    return state.state === "unavailable" || (state.attributes || {}).tv_reachable === false;
  }

  _asleepFlash() {
    if (!this._tvAsleep()) return false;
    this._flasher(FrameCuratorCard.TV_ASLEEP, 4000);
    return true;
  }

  _sendToTv(item) {
    if (this._asleepFlash()) return;
    this._call("show_now", { name: item.id }).catch((err) => {
      this._flasher(`Show now failed: ${this._errorText(err)}`, 4000);
    });
    this._flasher(`Showing ${item.name} on the Frame`, 3000);
  }

  // Must split exactly like rules.py `_split_group`: a term joins the
  // following "-" pieces when the joined name is a known tag, taking the
  // longest known join ("black-and-white" even though "black-and" is not).
  _splitGroup(text) {
    const source = this._index ? (this._index.tags || []).map((t) => t.tag) : [];
    const known = new Set(source.map((t) => String(t).toLowerCase()));
    const pieces = [];
    let op = "+";
    let word = "";
    for (const char of String(text || "")) {
      if (char === "+" || char === "-") {
        if (word.trim()) pieces.push([op, word.trim()]);
        op = char;
        word = "";
      } else {
        word += char;
      }
    }
    if (word.trim()) pieces.push([op, word.trim()]);
    const merged = [];
    let index = 0;
    while (index < pieces.length) {
      let [currentOp, currentText] = pieces[index];
      let candidate = currentText;
      let cursor = index + 1;
      let nextIndex = cursor;
      while (cursor < pieces.length && pieces[cursor][0] === "-") {
        candidate = `${candidate}-${pieces[cursor][1]}`;
        cursor += 1;
        if (known.has(candidate.toLowerCase())) {
          currentText = candidate;
          nextIndex = cursor;
        }
      }
      merged.push([currentOp, currentText]);
      index = nextIndex;
    }
    return merged;
  }

  _parseRule(value) {
    const groups = [];
    for (const raw of String(value || "").split(",")) {
      const text = raw.trim();
      if (!text) continue;
      const group = { inc: new Set(), exc: new Set(), fav: false, favExc: false };
      for (const [op, term] of this._splitGroup(text)) {
        const name = term.trim().toLowerCase().replace(/\s+/g, " ");
        if (FAV_WORDS.includes(name)) {
          if (op === "-") group.favExc = true; else group.fav = true;
        } else if (op === "-") {
          group.exc.add(name);
        } else {
          group.inc.add(name);
        }
      }
      groups.push(group);
    }
    return groups;
  }

  _ensureSelection() {
    if (this._builderLoaded) return;
    let value = "";
    const id = this._entities.rotation_rule;
    const state = id && this._hass ? this._hass.states[id] : null;
    if (state && !EMPTY_STATES.includes(state.state)) {
      value = state.state;
    } else if (this._index && this._index.frame) {
      value = this._index.frame.rule || "";
    }
    const parsed = this._parseRule(value);
    this._groups = parsed.length
      ? parsed
      : [{ inc: new Set(), exc: new Set(), fav: false, favExc: false }];
    if (this._group >= this._groups.length) this._group = 0;
    this._builderLoaded = true;
  }

  _openBuilder() {
    this._applyOk = "";
    this._applyError = "";
    this._ensureSelection();
    this._builder = true;
    this._render();
  }

  _groupText(group) {
    const parts = [...group.inc];
    if (group.fav) parts.push("favorites");
    let text = parts.join("+");
    text += [...group.exc].map((t) => `-${t}`).join("");
    if (group.favExc) text += "-favorites";
    return text;
  }

  _ruleText() {
    const parts = this._groups.map((g) => this._groupText(g)).filter(Boolean);
    return parts.length ? parts.join(", ") : "none yet";
  }

  _groupMatches(group, tags, fav) {
    if (group.fav && !fav) return false;
    if (group.favExc && fav) return false;
    for (const tag of group.inc) if (!tags.includes(tag)) return false;
    for (const tag of group.exc) if (tags.includes(tag)) return false;
    return true;
  }

  _previewCount() {
    if (!this._index) return 0;
    const groups = this._groups.filter((group) => group.inc.size || group.fav);
    if (!groups.length) return 0;
    return this._index.items.filter((item) => {
      const tags = item.tags.map((t) => t.toLowerCase());
      return groups.some((group) => this._groupMatches(group, tags, !!item.fav));
    }).length;
  }

  _groupLabel(group, index) {
    const inc = [...group.inc];
    const first = inc.length ? inc[0] : group.fav ? "favorites" : "empty";
    const extra = (inc.length > 1 ? inc.length - 1 : 0)
      + group.exc.size
      + (group.fav && inc.length ? 1 : 0)
      + (group.favExc ? 1 : 0);
    return `${index + 1} ${first}${extra ? `+${extra}` : ""}`;
  }

  _ruleLine() {
    const count = this._previewCount();
    const tail = count === 0
      ? `<span class="warn">no matches</span>`
      : `<span class="c">${count} photos</span>`;
    return `<div class="ruleline"><span class="rl-label">Current Rotation Tags:</span> <b>${this._esc(this._ruleText())}</b>${tail}</div>`;
  }

  // Sets the pinned frame's rule through set_rule; its response drives the
  // notices (error text, or the new playlist length).
  async _applyBuilder() {
    this._applyError = "";
    this._applyOk = "";
    const bad = this._groups.findIndex((group) => !group.inc.size && !group.fav);
    if (bad !== -1) {
      this._applyError = `Group ${bad + 1} needs at least one + tag or favorites.`;
      this._render();
      return;
    }
    const rule = this._ruleText();
    if (rule.length > 255) {
      this._applyError = "The rule is longer than 255 characters";
      this._render();
      return;
    }
    if (!this._hass || !this._frame) {
      this._applyError = "Not connected to Home Assistant";
      this._render();
      return;
    }
    this._applying = true;
    this._status = "Applying selection…";
    this._render();
    const previousWritten = this._lastWrittenRule;
    this._lastWrittenRule = rule;
    let error = null;
    let count = null;
    try {
      // set_rule answers {error, count}; the rule entity follows through the
      // frame listener. Writing the entity instead would add a persistent
      // notification on every rejected rule.
      const result = await this._hass.callService(
        DOMAIN, "set_rule", { rule }, { entity_id: this._frameEntity() }, false, true);
      const response = result && result.response ? result.response : null;
      if (response && response.error) error = String(response.error);
      else if (response && Number.isFinite(response.count)) count = response.count;
    } catch (err) {
      error = this._errorText(err);
    }
    if (error) {
      this._lastWrittenRule = previousWritten;
      this._applying = false;
      this._applyError = error;
      this._render();
      this._flasher(error, 4000);
      return;
    }
    this._builder = false;
    this._builderLoaded = false;
    await this._load();
    this._applying = false;
    this._applyOk = count === null ? "Rotation rule applied" : `Applied: ${count} artworks in the rotation`;
    this._render();
    this._flasher(this._applyOk, 4000);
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
    const rows = [];
    for (const [key, label, kind] of SETTINGS) {
      const id = this._entities[key];
      if (!id) continue;
      const state = states[id];
      const attrs = (state && state.attributes) || {};
      const disabled = !state || state.state === "unavailable" ? " disabled" : "";
      const value = state ? state.state : "";
      let control;
      if (kind === "switch") {
        control = `<input type="checkbox" data-set="${key}" ${value === "on" ? "checked" : ""}${disabled}>`;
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
        if (type === "range") control += `<span class="c">${this._esc(value)}</span>`;
      }
      rows.push(`<label class="setting"><span class="sl">${this._esc(label)}</span>${control}</label>`);
    }
    const buttons = [
      ["previous", "⏮ Previous"],
      ["next", "Next ⏭"],
      ["shuffle", "⤮ Shuffle"],
      ["trim_tv", "Trim TV now"],
    ]
      .filter(([key]) => this._entities[key])
      .map(([key, label]) => `<button class="pill small" data-act="press" data-key="${key}">${label}</button>`)
      .join("");
    if (!rows.length && !buttons) return "";
    const title = this._frame ? this._frame.title || this._frame.media_player : "Frame";
    return `<div class="settings">
      <div class="settings-head">${this._esc(title)} settings</div>
      <div class="sgrid">${rows.join("")}</div>
      ${buttons ? `<div class="row">${buttons}</div>` : ""}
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
    Promise.resolve()
      .then(() => this._hass.callService(domain, service, data, { entity_id: entityId }))
      .catch((err) => {
        // The control shows the value it was set to; put hass's value back.
        this._update();
        this._flasher(`${label} failed: ${this._errorText(err)}`, 4000);
      });
  }

  // ---- playlist view ----

  // One status chip per tile: on the TV wins over cached on Home Assistant.
  _statusChip(item, onTv) {
    if (onTv) return `<span class="badge tv" title="Uploaded to the TV">Cached TV</span>`;
    if (item && item.cached) return `<span class="badge cached" title="Cached on Home Assistant">Cached HA</span>`;
    return "";
  }

  // Bottom row of a tile: ♡ (left), status chip, ▣ (right).
  _tileFoot(item, id, onTv) {
    return `<div class="tfoot">${this._tileFootInner(item, id, onTv)}</div>`;
  }

  // Top rows: a library tile's centred Now badge; a playlist tile's
  // position, Now badge and drag handle.
  _libHeadInner(current) {
    return `<span></span><span class="tmid">${current ? `<span class="badge now">Now</span>` : ""}</span><span></span>`;
  }

  _ptileHeadInner(pos, current) {
    return `
        <span class="pos">${Number(pos) + 1}</span>
        <span class="tmid">${current ? `<span class="badge now">Now</span>` : ""}</span>
        <span class="handle" title="Drag to reorder">⠿</span>
      `;
  }

  _tileFootInner(item, id, onTv) {
    const fav = item
      ? `<button class="ov fav ${item.fav ? "on" : ""}" data-act="fav" data-id="${id}"
        title="${item.fav ? "Remove from favorites" : "Add to favorites"}">${item.fav ? "♥" : "♡"}</button>`
      : `<span></span>`;
    const send = item
      ? `<button class="ov tv" data-act="tv" data-id="${id}" title="Show now on the Frame">▣</button>`
      : `<span></span>`;
    return `${fav}<span class="tmid">${this._statusChip(item, onTv)}</span>${send}`;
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

  _playlistTile(name, pos, item, current, onTv) {
    const n = this._esc(name);
    const picture = item
      ? `<img class="thumb" loading="lazy" draggable="false" src="${this._esc(item.thumb)}" alt="${this._esc(item.name)}">`
      : `<div class="missing">${n}</div>`;
    return `<div class="tile ptile${current ? " current" : ""}" data-id="${n}" data-pos="${pos}" data-name="${n}" draggable="true">
      ${picture}
      <div class="thead">${this._ptileHeadInner(pos, current)}</div>
      ${this._tileFoot(item, n, onTv)}
    </div>`;
  }

  _playlistPanel() {
    const playlist = this._playlist();
    const frame = this._index && this._index.frame ? this._index.frame : {};
    const byId = new Map((this._index ? this._index.items : []).map((i) => [i.id, i]));
    const onTv = this._onTvSet();
    const cursor = Number.isInteger(frame.cursor) ? frame.cursor : -1;
    // Pages of `_visible`; data-pos is the absolute playlist position.
    const shown = playlist.slice(0, this._visible);
    const tiles = shown
      .map((name, pos) => this._playlistTile(name, pos, byId.get(name), pos === cursor, onTv.has(name)))
      .join("");
    const body = playlist.length
      ? `<div class="grid">${tiles}</div>
        ${this._pageEndHtml(shown.length, playlist.length)}
        <div class="muted pad-s">Drag a tile, or its ⠿ handle on touch, to reorder.</div>`
      : `<div class="muted pad">Nothing here yet.</div>`;
    return `<div class="overlay${this._lightbox ? " behind" : ""}" data-panel="viewer">
      <div class="panel viewer">
        <div class="panel-head">
          <strong>${this._esc(this._viewTitle())}</strong>
          <span class="muted count">${this._esc(this._countText())}</span>
          <button class="pill small" data-act="pl-previous" title="Previous">⏮ Previous</button>
          <button class="pill small" data-act="pl-next" title="Next">Next ⏭</button>
          <button class="pill small" data-act="pl-shuffle" title="Shuffle, keeping the current item first">⤮ Shuffle</button>
          <button class="close" data-act="close-panel" title="Close">✕</button>
        </div>
        <div class="scroll">${body}</div>
      </div>
    </div>`;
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
    this._movePlaylist(drag.name, Number(tile.dataset.pos));
  }

  // Ends any drag and runs a render that was held back while it was active.
  _endDrag() {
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
    // window element the drag moves (2.0.4).
    if (this._cropDrag) {
      if (Date.now() - (this._cropDrag.at || 0) > 60000) {
        this._cropDrag = null;
        return false;
      }
      this._renderHeld = true;
      return true;
    }
    if (!this._drag) return false;
    if (Date.now() - (this._drag.at || 0) > 60000) {
      this._drag = null;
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
    this._drag = { name: tile.dataset.name, pointer: true, at: Date.now() };
    if (event.preventDefault) event.preventDefault();
  }

  _onPointerUp(event) {
    const drag = this._drag;
    if (!drag || !drag.pointer) return;
    const root = this.shadowRoot;
    const el = root && root.elementFromPoint ? root.elementFromPoint(event.clientX, event.clientY) : null;
    const tile = el && el.closest ? el.closest(".ptile") : null;
    this._endDrag();
    if (!tile) return;
    if (event.preventDefault) event.preventDefault();
    this._movePlaylist(drag.name, Number(tile.dataset.pos));
  }

  // Starting an HTML5 drag fires pointercancel at the source (HTML drag and
  // drop processing model, step 10). Only a pointer (touch) drag ends here;
  // clearing a mouse drag here made every dragover refuse the drop.
  _onPointerCancel() {
    if (this._cropDrag) this._endCropDrag();
    if (this._drag && this._drag.pointer) this._endDrag();
  }

  _tile(item, onTv = this._onTvSet()) {
    const id = this._esc(item.id);
    const current = this._currentName() === item.id;
    return `<div class="tile" data-id="${id}">
      <img class="thumb" loading="lazy" src="${this._esc(item.thumb)}" alt="${this._esc(item.name)}">
      <div class="thead">${this._libHeadInner(current)}</div>
      ${this._tileFoot(item, id, onTv.has(item.id))}
    </div>`;
  }

  _grid(items, cap) {
    if (!items.length) return `<div class="muted pad">Nothing here yet.</div>`;
    const shown = cap ? items.slice(0, cap) : items;
    const onTv = this._onTvSet();
    return `
      <div class="grid">${shown.map((i) => this._tile(i, onTv)).join("")}</div>
      ${this._pageEndHtml(shown.length, items.length)}`;
  }

  // ---- paging (2.1.0) ----
  // Every view shows `_visible` items of its whole (sorted) list. One loader,
  // `_loadNextPage`, serves the sentinel's IntersectionObserver and the
  // "Show more" button (shown only without IntersectionObserver); it appends
  // the next page in place, so scroll, focus and open state are kept.
  // 2.0.4 bug: the library views rendered a constant 300 (`_grid(items,
  // 300)`), so "Show more" raised `_visible` and nothing changed on All.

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

  _pageTotal() {
    if (this._view === FrameCuratorCard.ROTATION_VIEW) return this._playlist().length;
    return this._viewItems().length;
  }

  _pageTilesHtml(from, to) {
    const onTv = this._onTvSet();
    if (this._view === FrameCuratorCard.ROTATION_VIEW) {
      const frame = this._index && this._index.frame ? this._index.frame : {};
      const cursor = Number.isInteger(frame.cursor) ? frame.cursor : -1;
      const byId = new Map((this._index ? this._index.items : []).map((i) => [i.id, i]));
      return this._playlist().slice(from, to)
        .map((name, i) => this._playlistTile(name, from + i, byId.get(name), from + i === cursor, onTv.has(name)))
        .join("");
    }
    return this._viewItems().slice(from, to).map((item) => this._tile(item, onTv)).join("");
  }

  _loadNextPage() {
    if (!this._view || !this._index) return false;
    const total = this._pageTotal();
    if (this._visible >= total) return false;
    const from = this._visible;
    this._visible = Math.min(total, from + this._config.page_size);
    const root = this.shadowRoot;
    const grid = root.querySelector(".panel.viewer .grid");
    const end = root.querySelector(".panel.viewer .pageend");
    if (grid && end && typeof grid.insertAdjacentHTML === "function") {
      grid.insertAdjacentHTML("beforeend", this._pageTilesHtml(from, this._visible));
      end.innerHTML = this._pageEndInner(this._visible, total);
      this._shownIds = this._visibleIds();
      this._reobserve(total);
    } else {
      this._render();
    }
    return true;
  }

  // The popup stepped to `id`: load the pages up to it, so the grid behind
  // the popup holds every item the popup has reached.
  _ensureLoaded(id) {
    if (!this._view || !this._index) return;
    const pos = this._view === FrameCuratorCard.ROTATION_VIEW
      ? this._playlist().indexOf(id)
      : this._viewItems().findIndex((item) => item.id === id);
    let guard = 0;
    while (pos >= this._visible && guard < 1000 && this._loadNextPage()) guard += 1;
  }

  // After every full render: a new observer on the new sentinel, rooted at
  // the viewer's scroll box, starting the next page one screen early.
  _syncObserver() {
    if (this._observer) {
      this._observer.disconnect();
      this._observer = null;
    }
    if (!this._view || this._detached || !this._index || !this._canObserve()) return;
    if (this._visible >= this._pageTotal()) return;
    const root = this.shadowRoot.querySelector(".panel.viewer .scroll");
    const sentinel = this.shadowRoot.querySelector(".panel.viewer .sentinel");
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
    const sentinel = this.shadowRoot.querySelector(".panel.viewer .sentinel");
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
    return String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // ---- the "Filter tags" input (2.1.3) ----
  // The text is card state (`_tagFilter`), not only the input's DOM value:
  // a full render (opening or closing a view, an index refresh) rebuilds the
  // header and used to drop it. It is not stored: a reload starts empty.

  _tagShown(tag) {
    const query = String(this._tagFilter || "").trim().toLowerCase();
    return !query || String(tag || "").toLowerCase().includes(query);
  }

  // Sync the live DOM with the state: the input's text, which chips show,
  // and the clear button. Runs on typing, after every render and patch.
  _applyTagFilter() {
    const root = this.shadowRoot;
    if (!root || typeof root.querySelectorAll !== "function") return;
    const filter = this._tagFilter || "";
    const input = root.querySelector(".head .search");
    if (input && input.value !== filter) input.value = filter;
    for (const chip of root.querySelectorAll(".chip.tag") || []) {
      if (chip && chip.style) chip.style.display = this._tagShown(chip.dataset && chip.dataset.tag) ? "" : "none";
    }
    const clear = root.querySelector(".head .search-clear");
    if (clear) clear.hidden = !filter;
  }

  // The focused filter's caret before a render, or null.
  _tagFilterFocus() {
    const active = this.shadowRoot ? this.shadowRoot.activeElement : null;
    if (!active || !active.classList || !active.classList.contains("search")) return null;
    return { start: active.selectionStart, end: active.selectionEnd };
  }

  _restoreTagFilterFocus(caret) {
    if (!caret) return;
    const input = this.shadowRoot.querySelector(".head .search");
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

  _render() {
    if (this._configError) {
      // A config error replaces the whole card, overlays included.
      this._syncScrollLock();
      this.shadowRoot.innerHTML = `
        <style>
          :host { display: block; }
          ha-card { padding: 12px; }
          .warn { color: #e0695f; font-size: 13px; }
        </style>
        <ha-card><div class="warn">${this._esc(this._configError)}</div></ha-card>`;
      return;
    }
    this._syncScrollLock();
    this._syncLightboxKeys();
    if (this._holdRender()) return;
    const filterFocus = this._tagFilterFocus();
    const prevView = this.shadowRoot.querySelector(".panel.viewer .scroll");
    const prevBuilder = this.shadowRoot.querySelector(".bgrid.scroll");
    const prevLight = this.shadowRoot.querySelector(".panel.light");
    if (prevView) this._scroll.view = prevView.scrollTop;
    if (prevBuilder) this._scroll.builder = prevBuilder.scrollTop;
    if (prevLight) this._scroll.light = prevLight.scrollTop;
    if (this._scrollView !== this._view) {
      this._scroll.view = 0;
      this._scrollView = this._view;
    }
    const total = this._index ? this._index.items.length : 0;
    const favCount = this._index ? this._index.items.filter((i) => i.fav).length : 0;
    const rotationCount = this._playlist().length;
    const tags = this._index
      ? [...this._index.tags].sort((a, b) => a.tag.localeCompare(b.tag))
      : [];

    const pills = [
      `<button class="chip ${this._view === FrameCuratorCard.ALL_VIEW ? "active" : ""}" data-act="all"><span class="lbl">All</span><span class="c">${total}</span></button>`,
      `<button class="chip ${this._view === FrameCuratorCard.FAV_VIEW ? "active" : ""}" data-act="favs"><span class="lbl">Favorites</span><span class="c">${favCount}</span></button>`,
      `<button class="chip marker ${this._view === FrameCuratorCard.ROTATION_VIEW ? "active" : ""}" data-act="rotation"><span class="lbl">Current Rotation</span><span class="c">${rotationCount}</span></button>`,
    ].join("");
    // 2.1.3: the filter text is card state, so a full render keeps it.
    const filter = this._tagFilter || "";
    const searchInput = `<input class="search" type="search" placeholder="Filter tags" aria-label="Filter tags"${filter ? ` value="${this._esc(filter)}"` : ""}>`
      + `<button class="search-clear" data-act="clear-tag-filter" title="Clear tag filter" aria-label="Clear tag filter"${filter ? "" : " hidden"}>×</button>`;
    const tagChips = tags
      .map((t) => `<button class="chip tag ${this._view === t.tag ? "active" : ""}" data-act="tag" data-tag="${this._esc(t.tag)}"${this._tagShown(t.tag) ? "" : ' style="display: none"'}>${this._esc(t.tag)} <span class="c">${t.count}</span></button>`)
      .join("");

    let panel = "";
    if (this._view === FrameCuratorCard.ROTATION_VIEW) {
      panel = this._playlistPanel();
    } else if (this._view) {
      const items = this._viewItems();
      panel = `<div class="overlay${this._lightbox ? " behind" : ""}" data-panel="viewer">
        <div class="panel viewer">
          <div class="panel-head">
            <strong>${this._esc(this._viewTitle())}</strong>
            ${this._sortHtml()}
            <span class="muted count">${items.length} artworks</span>
            <button class="close" data-act="close-panel" title="Close">✕</button>
          </div>
          <div class="scroll">${this._grid(items, this._visible)}</div>
        </div>
      </div>`;
    }

    let builder = "";
    if (this._builder) {
      const cur = this._cur();
      const groupChips = this._groups
        .map((g, i) => `<button class="gchip ${i === this._group ? "on" : ""}" data-act="g-select" data-i="${i}">Group ${i + 1}</button>`)
        .join("");
      const rows = tags
        .map((t) => {
          const inc = cur.inc.has(t.tag);
          const exc = cur.exc.has(t.tag);
          return `<div class="brow">
            <button class="b ${inc ? "inc" : ""}" data-act="b-inc" data-tag="${this._esc(t.tag)}" title="Require this tag">+</button>
            <button class="b ${exc ? "exc" : ""}" data-act="b-exc" data-tag="${this._esc(t.tag)}" title="Exclude this tag">−</button>
            <span class="bt">${this._esc(t.tag)}</span>
            <span class="c">${t.count}</span>
          </div>`;
        })
        .join("");
      builder = `<div class="overlay" data-panel="builder">
        <div class="panel builder">
          <div class="panel-head">
            <strong>Build current rotation</strong>
            <button class="close" data-act="close-builder" title="Close">✕</button>
          </div>
          ${this._settingsHtml()}
          ${this._ruleLine()}
          <div class="groups">
            ${groupChips}
            <button class="gchip add" data-act="g-add" title="Add a group">+ Group</button>
            ${this._groups.length > 1 ? `<button class="gchip del" data-act="g-del" title="Remove this group">× Group ${this._group + 1}</button>` : ""}
          </div>
          <div class="bgrid scroll">
            <div class="brow">
              <button class="b ${cur.fav ? "inc" : ""}" data-act="fav-inc" title="Only favorites in this group">+</button>
              <button class="b ${cur.favExc ? "exc" : ""}" data-act="fav-exc" title="Exclude favorites from this group">−</button>
              <span class="bt">favorites</span>
              <span class="c">${favCount}</span>
            </div>
            ${rows}
          </div>
          ${this._applyError ? `<div class="warn" style="margin:6px 0">${this._esc(this._applyError)}</div>` : ""}
          ${!this._applyError && this._applyOk ? `<div class="ok" style="margin:6px 0">${this._esc(this._applyOk)}</div>` : ""}
          <div class="row">
            <button class="pill" data-act="apply" ${this._applying ? "disabled" : ""}>${this._applying ? "Applying…" : "Apply"}</button>
            <button class="pill" data-act="clear">Clear group</button>
          </div>
          <div class="muted">Groups are joined with OR. Inside a group + requires a tag and − excludes it. Comma separates groups. Apply sets this Frame's rotation rule; its playlist follows the rule.</div>
        </div>
      </div>`;
    }

    const lightbox = this._lightboxHtml();

    const ready = !!this._index;
    let body;
    if (this._error) {
      body = `<div class="muted pad">${ready ? "Could not refresh" : "Could not load"} the index: ${this._esc(this._error)}</div>
              <div class="row"><button class="pill" data-act="retry">Retry</button></div>`;
    } else if (!ready) {
      body = `<div class="loading"><span class="spinner"></span>Loading art</div>`;
    } else {
      body = "";
    }

    this.shadowRoot.innerHTML = `
      <style>
        :host { display: block; container-type: inline-size; container-name: fab-card; --fab-header-h: 40px; --fab-header-gap: 8px; }
        ha-card { padding: 12px; }
        /* 2.1.0: the title is its own line, in HA's card header style (theme
           variables with HA's defaults as fallbacks). The 12px card padding
           plus 4px gives the header's 16px inset. */
        .card-header { margin: 0; padding: 0 4px 12px; color: var(--ha-card-header-color, var(--primary-text-color)); font-family: var(--ha-card-header-font-family, inherit); font-size: var(--ha-card-header-font-size, var(--ha-font-size-2xl, 24px)); font-weight: var(--ha-font-weight-normal, 400); line-height: var(--ha-line-height-expanded, 1.5); letter-spacing: -0.012em; }
        /* Header row. Narrow cards: row 1 filter, settings, refresh; row 2 the
           three view pills across the full width. Wide cards: one row. */
        .head { display: grid; grid-template-columns: 1fr auto auto; grid-template-areas: "search cfg ref" "views views views"; align-items: center; gap: var(--fab-header-gap); margin-bottom: 10px; }
        .head .views { grid-area: views; display: flex; align-items: center; gap: var(--fab-header-gap); min-width: 0; }
        .views .chip { flex: 1 1 auto; min-width: 0; box-sizing: border-box; height: var(--fab-header-h); display: inline-flex; align-items: center; justify-content: center; padding: 0 16px; border: 1px solid var(--divider-color); border-radius: 999px; font-size: 1rem; font-weight: 500; white-space: nowrap; overflow: hidden; }
        .views .chip .lbl { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
        .views .chip .c { flex: 0 0 auto; font-size: .85rem; }
        .head .search { grid-area: search; min-width: 0; width: 100%; box-sizing: border-box; height: var(--fab-header-h); padding: 0 36px 0 16px; border: 1px solid var(--divider-color); border-radius: 999px; font-size: 1rem; background: var(--card-background-color); color: var(--primary-text-color); }
        /* 2.1.3: one clear button in every browser, over the input's right end. */
        .head .search::-webkit-search-cancel-button { -webkit-appearance: none; appearance: none; }
        .head .search-clear { grid-area: search; justify-self: end; align-self: center; z-index: 1; width: 28px; height: 28px; margin-right: 6px; padding: 0; border: 0; border-radius: 50%; background: transparent; color: var(--secondary-text-color); font-size: 18px; line-height: 28px; cursor: pointer; }
        .head .search-clear:hover { background: var(--secondary-background-color); }
        .head .search-clear[hidden] { display: none; }
        .head .hbtn { box-sizing: border-box; width: var(--fab-header-h); height: var(--fab-header-h); padding: 0; border: 1px solid var(--divider-color); border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
        .head .hbtn:hover { background: var(--secondary-background-color); }
        .head .hbtn svg { pointer-events: none; }
        .head [data-act="builder"] { grid-area: cfg; }
        .head [data-act="refresh"] { grid-area: ref; }
        /* One row needs about 718px of card: pills ~450 with 4-digit counts
           (All ~92, Favorites ~140, "Current Rotation 1880" ~196, two gaps),
           filter >= 140, two 40px buttons, three 8px gaps, 24px card padding. */
        @container fab-card (min-width: 720px) {
          .head { grid-template-columns: auto minmax(140px, 1fr) auto auto; grid-template-areas: "views search cfg ref"; }
          .views .chip { flex: 0 0 auto; }
        }
        /* Very narrow cards: smaller pills rather than a third row. */
        @container fab-card (max-width: 360px) {
          .views .chip { padding: 0 8px; font-size: .9rem; }
          .views .chip .c { font-size: .75rem; margin-left: 2px; }
        }
        .muted { color: var(--secondary-text-color); font-size: 12px; }
        .pad { padding: 18px 4px; }
        .loading { display: flex; align-items: center; justify-content: center; gap: 10px;
          padding: 22px 4px; color: var(--secondary-text-color); font-size: 13px; }
        .spinner { width: 20px; height: 20px; border-radius: 50%; display: inline-block;
          border: 2.5px solid var(--divider-color); border-top-color: var(--primary-color);
          animation: fa-spin 0.9s linear infinite; }
        @keyframes fa-spin { to { transform: rotate(360deg); } }
        .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; align-items: center; }
        .chip { border: 1px solid var(--divider-color); background: var(--card-background-color);
          color: var(--primary-text-color); border-radius: 999px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
        .chip.active { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .chip.marker.active { background: var(--primary-color); color: var(--text-primary-color); }
        .chip .c { opacity: .65; font-size: 11px; margin-left: 3px; }
        .search { flex: 1 1 140px; min-width: 120px; padding: 5px 10px; border-radius: 999px; font-size: 12px;
          border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
        .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(110px, 1fr)); gap: 8px; }
        .tile { position: relative; border-radius: 8px; overflow: hidden; background: var(--secondary-background-color); cursor: zoom-in; }
        .tile img { display: block; width: 100%; aspect-ratio: 1 / 1; object-fit: cover; }
        .ov { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%; padding: 0;
          border: 0; background: rgba(0,0,0,.55); color: #fff; font-size: 15px; line-height: 1; cursor: pointer; }
        .ov.fav.on { color: #ff5a7a; }
        .thead, .tfoot { position: absolute; left: 4px; right: 4px; display: flex; align-items: center;
          justify-content: space-between; gap: 3px; pointer-events: none; }
        .thead { top: 4px; }
        .tfoot { bottom: 4px; }
        .thead > *, .tfoot > * { pointer-events: auto; }
        .tmid { flex: 1 1 auto; min-width: 0; display: flex; justify-content: center; pointer-events: none; }
        .badge { padding: 1px 5px; border-radius: 999px; font-size: 10px; line-height: 14px; white-space: nowrap;
          overflow: hidden; text-overflow: ellipsis; max-width: 100%; background: rgba(0,0,0,.6); color: #fff; }
        .badge.now { background: var(--primary-color); color: var(--text-primary-color); }
        .badge.tv { background: #2e7d32; }
        .pageend { display: flex; flex-direction: column; align-items: center; gap: 6px; padding: 10px 0 2px; text-align: center; }
        .sentinel { height: 1px; }
        .more { margin-top: 10px; width: 100%; padding: 8px; border-radius: 8px; cursor: pointer;
          border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
        .overlay { position: fixed; inset: 0; background: rgba(0,0,0,.65); z-index: 9999;
          display: flex; align-items: center; justify-content: center; padding: 16px;
          overscroll-behavior: contain; }
        .overlay .panel, .overlay .scroll { overscroll-behavior: contain; }
        .overlay.behind { visibility: hidden; }
        .panel { background: var(--card-background-color); color: var(--primary-text-color);
          border-radius: 12px; padding: 12px; width: min(1100px, 96vw); max-height: 90vh; overflow: auto; }
        .panel-head { display: flex; align-items: center; gap: 10px; margin-bottom: 10px;
          padding: 4px 2px 8px; border-bottom: 1px solid var(--divider-color); z-index: 2; }
        .panel-head strong { flex: 1; }
        /* 2.1.0 sort: the header controls' height and pill shape. */
        .panel-head .sort { box-sizing: border-box; height: var(--fab-header-h); max-width: 46%; padding: 0 12px; border: 1px solid var(--divider-color); border-radius: 999px; font-size: 1rem; background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
        .close { border: 0; background: transparent; color: var(--primary-text-color); font-size: 18px;
          cursor: pointer; padding: 4px 8px; border-radius: 8px; }
        .close:hover { background: var(--secondary-background-color); }
        .light { width: min(1500px, 97vw); text-align: center; }
        .light-head { position: static; }
        .big { max-width: 100%; max-height: 78vh; border-radius: 8px; cursor: default; object-fit: contain; }
        /* 2.0.4 smart crop: the 16:9 window over the photo; outside it is dimmed. */
        .cropbox { position: relative; margin: 0 auto; width: min(100%, calc(78vh * var(--crop-ratio))); aspect-ratio: var(--crop-ratio); overflow: hidden; border-radius: 8px; }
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
        .tags { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 6px; justify-content: center; }
        .tchip { display: inline-flex; align-items: center; gap: 2px; border: 1px solid var(--divider-color);
          border-radius: 999px; padding: 2px 4px 2px 10px; font-size: 12px; color: var(--secondary-text-color); }
        .tchip.inc { border-color: var(--primary-color); color: var(--primary-color); }
        .tchip.exc { border-color: #b3261e; color: #e0695f; }
        .tb { width: 20px; height: 20px; border: 0; border-radius: 50%; cursor: pointer;
          background: var(--secondary-background-color); color: var(--primary-text-color); line-height: 1; }
        .status[hidden] { display: none; }
        .status { font-size: 12px; color: var(--primary-color); min-height: 16px; margin-top: 8px; }
        .warn { color: #e0695f; }
        .ok { color: var(--success-color, #43a047); }
        .ruleline { display: flex; flex-wrap: wrap; align-items: center; justify-content: center;
          gap: 6px; font-size: 13px; margin: 10px 0 4px; color: var(--primary-text-color); }
        .ruleline .rl-label { color: var(--secondary-text-color); }
        .ruleline .c { color: var(--secondary-text-color); font-size: 12px; }
        .ruleline .warn { color: #e0695f; font-size: 12px; }
        .groups { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-bottom: 8px; }
        .light-groups { justify-content: center; margin: 10px 0 6px; }
        .gchip { border: 1px solid var(--divider-color); background: var(--card-background-color);
          color: var(--primary-text-color); border-radius: 999px; padding: 4px 10px; font-size: 12px; cursor: pointer; }
        .gchip.on { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .gchip.add { border-style: dashed; }
        .gchip.del { color: #e0695f; border-color: #b3261e; }
        .favtoggle { display: inline-flex; align-items: center; gap: 4px; margin-left: 8px;
          font-size: 12px; color: var(--secondary-text-color); }
        .favtoggle .bt { margin-right: 2px; }
        .bgrid { display: grid; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); gap: 4px 12px; margin-bottom: 10px; }
        .panel.builder { display: flex; flex-direction: column; overflow: hidden; }
        .panel.viewer { display: flex; flex-direction: column; overflow: hidden; }
        .scroll { flex: 1 1 auto; min-height: 0; overflow: auto; }
        .bgrid.scroll { flex: 1 1 auto; min-height: 0; overflow: auto; }
        .brow { display: flex; align-items: center; gap: 6px; font-size: 12px; }
        .brow .bt { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .brow .c { color: var(--secondary-text-color); font-size: 11px; }
        .b { width: 22px; height: 22px; border-radius: 6px; border: 1px solid var(--divider-color);
          background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; line-height: 1; }
        .b.inc { background: var(--primary-color); color: var(--text-primary-color); border-color: var(--primary-color); }
        .b.exc { background: #b3261e; color: #fff; border-color: #b3261e; }
        .ptile { cursor: grab; }
        .ptile.current { outline: 3px solid var(--primary-color); outline-offset: -3px; }
        .ptile .pos { flex: 0 0 auto; padding: 1px 6px; border-radius: 999px;
          background: rgba(0,0,0,.55); color: #fff; font-size: 11px; }
        .ptile .handle { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%;
          background: rgba(0,0,0,.55); color: #fff; font-size: 15px; line-height: 26px; text-align: center;
          cursor: grab; touch-action: none; user-select: none; }
        .missing { aspect-ratio: 1 / 1; display: flex; align-items: center; justify-content: center;
          padding: 6px; font-size: 11px; word-break: break-all; color: var(--secondary-text-color); }
        .pad-s { padding: 8px 2px 0; }
        .settings { border: 1px solid var(--divider-color); border-radius: 10px; padding: 8px 10px; margin-bottom: 8px; }
        .settings-head { font-size: 13px; font-weight: 600; margin-bottom: 6px; }
        .sgrid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 6px 14px; }
        .setting { display: flex; align-items: center; gap: 8px; font-size: 12px; }
        .setting .sl { flex: 1; color: var(--secondary-text-color); }
        .setting select, .setting input[type="number"] { max-width: 130px; }
        .settings .row { justify-content: flex-start; flex-wrap: wrap; margin-bottom: 0; }
      </style>
      <ha-card>
        ${this._titleHtml()}<div class="head">
          ${ready ? `<div class="views">${pills}</div>
          ${searchInput}
          <button class="hbtn" data-act="builder" title="Settings" aria-label="Settings">${FrameCuratorCard.ICON_SETTINGS}</button>
          <button class="hbtn" data-act="refresh" title="Refresh" aria-label="Refresh">${FrameCuratorCard.ICON_REFRESH}</button>` : ""}
        </div>
        ${ready ? `<div class="chips">${tagChips}</div>` : ""}
        ${body}
        <div class="status"${this._status ? "" : " hidden"}>${this._esc(this._status)}</div>
      </ha-card>
      ${panel}
      ${builder}
      ${lightbox}`;

    if (!this._bound) {
      this._bound = true;
      this.shadowRoot.addEventListener("click", (event) => this._onClick(event));
      this.shadowRoot.addEventListener("input", (event) => {
        const field = event.target;
        if (!field || !field.classList || !field.classList.contains("search")) return;
        this._tagFilter = String(field.value ?? "");
        this._applyTagFilter();
      });
      const root = this.shadowRoot;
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
        if (!this._onCropPointerDown(event)) this._onPointerDown(event);
      });
      root.addEventListener("pointermove", (event) => this._onCropPointerMove(event));
      root.addEventListener("pointerup", (event) => {
        if (!this._onCropPointerUp(event)) this._onPointerUp(event);
      });
      root.addEventListener("keydown", (event) => this._onCropKey(event));
      root.addEventListener("pointercancel", () => this._onPointerCancel());
      // One delegated guard for every overlay (they are re-rendered often).
      root.addEventListener("wheel", (event) => this._onOverlayWheel(event), { passive: false });
      root.addEventListener("touchstart", (event) => this._onOverlayTouchStart(event), { passive: true });
      root.addEventListener("touchmove", (event) => this._onOverlayTouchMove(event), { passive: false });
      // Swipe left / right in the photo popup (2.1.0).
      root.addEventListener("touchstart", (event) => this._onSwipeStart(event), { passive: true });
      root.addEventListener("touchmove", (event) => this._onSwipeMove(event), { passive: true });
      root.addEventListener("touchend", (event) => this._onSwipeEnd(event), { passive: true });
    }
    this._applyTagFilter();
    this._restoreTagFilterFocus(filterFocus);
    this._settingsSig = this._builder ? this._settingsSignature() : null;
    // The tiles now in the grid, for in-place patches (_patchView).
    this._shownIds = this._view && this._index ? this._visibleIds() : null;
    if (this._view) {
      const el = this.shadowRoot.querySelector(".panel.viewer .scroll");
      if (el) el.scrollTop = this._scroll.view;
    }
    this._syncObserver();
    if (this._builder) {
      const el = this.shadowRoot.querySelector(".bgrid.scroll");
      if (el) el.scrollTop = this._scroll.builder;
    }
    if (this._lightbox) {
      const el = this.shadowRoot.querySelector(".panel.light");
      if (el) el.scrollTop = this._scroll.light;
    }
  }

  _lightboxHtml() {
    if (!this._lightbox) return "";
    const item = this._lightbox;
    const cur = this._cur();
    const groupChips = this._groups
      .map((g, i) => `<button class="gchip ${i === this._group ? "on" : ""}" data-act="g-select" data-i="${i}">${this._esc(this._groupLabel(g, i))}</button>`)
      .join("");
    return `<div class="overlay" data-panel="lightbox">
      <div class="panel light">
        <div class="panel-head light-head">
          <strong class="ttl">${this._esc(item.name)}</strong>${this._lbPosHtml()}
          <button class="close round" data-act="close-light" title="Close">✕</button>
        </div>
        ${this._cropHtml(item, this._lbNavHtml())}
        <div class="row">
          <button class="pill" data-act="fav" data-id="${this._esc(item.id)}">${item.fav ? "♥ Unfavorite" : "♡ Favorite"}</button>
          <button class="pill" data-act="tv" data-id="${this._esc(item.id)}">▣ Send to Frame</button>
          ${this._inPlaylist(item.id) ? `<button class="pill" data-act="pl-play-next" data-id="${this._esc(item.id)}">⤴ Play next</button>
          <button class="pill" data-act="pl-to-end" data-id="${this._esc(item.id)}">⤓ Move to end</button>` : ""}
        </div>
        <div class="groups light-groups">
          ${groupChips}
          <button class="gchip add" data-act="g-add" title="Add a group">+ Group</button>
          ${this._groups.length > 1 ? `<button class="gchip del" data-act="g-del" title="Remove this group">× Group ${this._group + 1}</button>` : ""}
        </div>
        <div class="tags">
          <span class="tchip ${cur.fav ? "inc" : ""} ${cur.favExc ? "exc" : ""}">favorites<button class="tb" data-act="fav-inc" title="Only favorites in this group">+</button><button class="tb" data-act="fav-exc" title="Exclude favorites from this group">−</button></span>
          ${item.tags.map((t) => {
            const group = this._cur();
            const inc = group.inc.has(t);
            const exc = group.exc.has(t);
            return `<span class="tchip ${inc ? "inc" : ""} ${exc ? "exc" : ""}">${this._esc(t)}<button class="tb" data-act="b-inc" data-tag="${this._esc(t)}" title="Require this tag">+</button><button class="tb" data-act="b-exc" data-tag="${this._esc(t)}" title="Exclude this tag">−</button></span>`;
          }).join("")}
        </div>
        ${this._ruleLine()}
        ${this._applyError ? `<div class="warn" style="margin:6px 0">${this._esc(this._applyError)}</div>` : ""}
        ${!this._applyError && this._applyOk ? `<div class="ok" style="margin:6px 0">${this._esc(this._applyOk)}</div>` : ""}
        <div class="row"><button class="pill" data-act="apply" ${this._applying ? "disabled" : ""}>${this._applying ? "Applying…" : "Apply to rotation"}</button></div>
      </div>
    </div>`;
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
    if (this._cropEdit && this._cropEdit.id === item.id) return this._cropEdit.window;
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

  // The image (with its crop overlay) in a stage; `nav` puts the ‹ › buttons
  // at the stage's edges, vertically centred on the image (2.1.0).
  _cropHtml(item, nav = { prev: "", next: "" }) {
    const img = `<img class="big" src="${this._esc(item.full || item.thumb)}" alt="${this._esc(item.name)}">`;
    const stage = (inner) => `<div class="lbstage">${nav.prev}${inner}${nav.next}</div>`;
    const width = Number(item.width);
    const height = Number(item.height);
    if (!item.crop || !(width > 0) || !(height > 0)) return stage(img);
    const editable = this._cropEditable(item);
    const win = this._cropWindowFor(item);
    let overlay = "";
    if (win) {
      const s = this._cropStyle(win);
      const attrs = editable ? ' tabindex="0" role="slider" aria-label="Crop: drag, or use the arrow keys"' : "";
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
      buttons = [
        win ? `<button class="pill small" data-act="crop-save" data-id="${id}">Save crop</button>`
          : `<button class="pill small" data-act="crop-start" data-id="${id}">Crop instead</button>`,
        `<button class="pill small" data-act="crop-whole" data-id="${id}">Show whole</button>`,
        item.focus_source === "manual" ? `<button class="pill small" data-act="crop-reset" data-id="${id}">Reset to AI</button>` : "",
      ].join("");
    }
    return `${stage(`<div class="cropbox" style="--crop-ratio: ${width} / ${height}">${img}${overlay}</div>`)}
        <div class="cropnote">${this._esc(note)}</div>
        ${buttons ? `<div class="row croprow">${buttons}</div>` : ""}`;
  }

  _rerenderLightbox() {
    const old = this.shadowRoot.querySelector('[data-panel="lightbox"]');
    const tpl = document.createElement("template");
    tpl.innerHTML = this._lightboxHtml();
    const node = tpl.content.firstElementChild;
    if (!node) return;
    if (old) old.replaceWith(node);
    else this.shadowRoot.appendChild(node);
  }

  _applyCropStyle(el, w) {
    if (!el || !el.style) return;
    Object.assign(el.style, this._cropStyle(w));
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
    Promise.resolve()
      .then(() => this._hass.callService(DOMAIN, "set_crop", data))
      .then(
        () => {
          this._cropEdit = null;
          this._update();
          this._flasher(`${done}; the Frame updates the next time it shows this image`, 4000);
          this._scheduleRefresh();
        },
        (err) => this._flasher(`Crop failed: ${this._errorText(err)}`, 4000),
      );
  }

  // ---- open the popup from another card (2.1.0) ----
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

  _onCustomAction(event) {
    const detail = event ? event.detail : null;
    const spec = detail && typeof detail === "object" ? detail.frame_curator : null;
    if (!spec || typeof spec !== "object" || FrameCuratorCard._claimed.has(event)) return;
    if (spec.frame) {
      if (spec.frame !== this._frameEntity()) return;
    } else if (FrameCuratorCard._cards.size !== 1) {
      return; // no frame named and several cards: ambiguous
    }
    FrameCuratorCard._claimed.add(event); // one popup per tap
    this._openFromAction(spec.open === undefined || spec.open === null ? "current" : String(spec.open));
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

  async _openFromAction(open) {
    if (!this._index) {
      try {
        await this._load();
      } catch (err) {
        /* reported by the card */
      }
    }
    if (!this._index) {
      this._toast("The Art Library is not loaded yet");
      return;
    }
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
    this._openLightbox(item, rotation.includes(item.id) ? rotation : [item.id]);
  }

  // ---- previous / next in the photo popup (2.1.0) ----
  // The opening view's order: play order for Current rotation (names missing
  // from the index skipped), the rendered order for All, Favorites and tags.

  _lbOrder() {
    if (!this._index) return [];
    return this._viewItems().map((item) => item.id);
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
    this._cropEdit = null; // unsaved crop changes are dropped
    this._ensureLoaded(id); // the grid behind follows past the loaded pages
    this._openLightbox(item, this._lbList);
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

  // Document keys while the popup is open: ← → step, Escape closes. Keys
  // from the crop window (it nudges with the arrows) or a form field do not.
  _onLightboxKey(event) {
    if (!this._lightbox || event.defaultPrevented) return;
    if (event.key === "Escape") {
      event.preventDefault();
      this._closeLightbox();
      return;
    }
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const path = event.composedPath ? event.composedPath() : [event.target];
    const blocked = path.some((el) => el && (
      (el.classList && el.classList.contains("cropwin"))
      || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName || "")));
    if (blocked) return;
    if (this._stepLightbox(event.key === "ArrowLeft" ? -1 : 1)) event.preventDefault();
  }

  _syncLightboxKeys() {
    const want = !!this._lightbox && !this._detached;
    if (!this._onKeyBound) this._onKeyBound = (event) => this._onLightboxKey(event);
    if (want && !this._keysBound) {
      document.addEventListener("keydown", this._onKeyBound);
      this._keysBound = true;
    } else if (!want && this._keysBound) {
      document.removeEventListener("keydown", this._onKeyBound);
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
    if (!target.closest('[data-panel="lightbox"]') || target.closest(".cropwin")) return;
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

  _openLightbox(item, list) {
    if (list) this._lbList = list;
    else if (!this._lbList || !this._lbList.includes(item.id)) this._lbList = [];
    if (!this._cropEdit || this._cropEdit.id !== item.id) this._cropEdit = null;
    this._cropDrag = null;
    this._lightbox = item;
    this._syncScrollLock();
    this._syncLightboxKeys();
    this._preloadNeighbours();
    this._applyOk = "";
    this._applyError = "";
    const viewer = this.shadowRoot.querySelector('[data-panel="viewer"]');
    if (viewer) viewer.style.visibility = "hidden";
    const old = this.shadowRoot.querySelector('[data-panel="lightbox"]');
    if (old) old.remove();
    const tpl = document.createElement("template");
    tpl.innerHTML = this._lightboxHtml();
    const node = tpl.content.firstElementChild;
    if (node) this.shadowRoot.appendChild(node);
  }

  // The page behind the photo popup must not scroll. Home Assistant scrolls
  // the document, so lock <html> and <body> while the popup is open and put
  // their previous inline values back when it closes or the card goes away.
  // Several cards share one page: a count of open popups, with the page's
  // own values saved at 0 -> 1 and put back only at 1 -> 0.
  _syncScrollLock() {
    // Any overlay: a view (All, Favorites, a tag, Current rotation), the
    // builder, or the photo popup.
    // A config error renders no overlay at all.
    const want = (!!this._lightbox || !!this._view || !!this._builder)
      && !this._detached && !this._configError;
    // 2.1.0: only <html> is locked. HA sets body { height: 100% }; locking
    // <body> too clipped the page to one screen and the browser dropped the
    // dashboard scroll to the top. The window position is saved, put back if
    // a browser resets it, and put back on unlock; the scrollbar gutter stays
    // reserved so nothing shifts.
    const shared = FrameCuratorCard._scroll;
    const win = typeof window !== "undefined" ? window : null;
    const html = typeof document !== "undefined" ? document.documentElement : null;
    const scrollY = () => (win && Number.isFinite(win.scrollY) ? win.scrollY : null);
    const putBack = (y) => {
      if (y !== null && win && typeof win.scrollTo === "function" && scrollY() !== y) win.scrollTo(0, y);
    };
    if (want && !this._scrollLock) {
      this._scrollLock = true;
      shared.count += 1;
      if (shared.count === 1 && html && html.style) {
        const saved = scrollY();
        shared.saved = { overflow: html.style.overflow, gutter: html.style.scrollbarGutter, scrollY: saved };
        html.style.scrollbarGutter = "stable";
        html.style.overflow = "hidden";
        putBack(saved);
      }
    } else if (!want && this._scrollLock) {
      this._scrollLock = false;
      shared.count = Math.max(0, shared.count - 1);
      if (shared.count === 0 && shared.saved) {
        const saved = shared.saved;
        shared.saved = null;
        if (html && html.style) {
          html.style.overflow = saved.overflow;
          html.style.scrollbarGutter = saved.gutter || "";
        }
        putBack(saved.scrollY);
      }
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
    this._touchY = touch.clientY;
    this._guardOverlayScroll(event, dy);
  }

  _closeLightbox() {
    this._cropEdit = null;
    this._cropDrag = null;
    this._lightbox = null;
    this._syncScrollLock();
    this._syncLightboxKeys();
    this._applyOk = "";
    this._applyError = "";
    const node = this.shadowRoot.querySelector('[data-panel="lightbox"]');
    if (node) node.remove();
    const viewer = this.shadowRoot.querySelector('[data-panel="viewer"]');
    if (viewer) {
      viewer.classList.remove("behind");
      viewer.style.visibility = "";
    }
  }

  _onClick(event) {
    const button = event.target.closest("button[data-act]");
    if (button) {
      const act = button.dataset.act;
      if (act.startsWith("b-") || act === "fav-inc" || act === "fav-exc" || act === "clear"
          || act === "g-select" || act === "g-add" || act === "g-del") {
        this._applyError = "";
        this._applyOk = "";
      }
      if (act === "all") { this._view = FrameCuratorCard.ALL_VIEW; this._visible = this._config.page_size; this._render(); return; }
      if (act === "favs") { this._view = FrameCuratorCard.FAV_VIEW; this._visible = this._config.page_size; this._render(); return; }
      if (act === "rotation") {
        // Open on the page holding the current item.
        const page = this._config.page_size;
        const frame = this._index && this._index.frame;
        const cursor = frame && Number.isInteger(frame.cursor) ? frame.cursor : 0;
        this._view = FrameCuratorCard.ROTATION_VIEW;
        this._visible = Math.max(page, Math.ceil((cursor + 1) / page) * page);
        this._render();
        return;
      }
      if ((act === "pl-previous" || act === "pl-next") && this._asleepFlash()) return;
      if (act === "pl-previous") { this._playlistAction("playlist_previous", {}, "Previous"); this._flasher("Previous"); return; }
      if (act === "pl-next") { this._playlistAction("playlist_next", {}, "Next"); this._flasher("Next"); return; }
      if (act === "pl-shuffle") { this._playlistAction("playlist_shuffle", {}, "Shuffle"); this._flasher("Shuffled"); return; }
      if (act === "pl-play-next" || act === "pl-to-end") {
        const name = button.dataset.id;
        if (!this._inPlaylist(name)) return;
        if (act === "pl-play-next") {
          this._playlistAction("playlist_play_next", { name }, "Play next");
          this._flasher("Plays next");
        } else {
          this._playlistAction("playlist_move_to_end", { name }, "Move to end");
          this._flasher("Moved to the end");
        }
        return;
      }
      if (act === "press") { this._press(button.dataset.key); return; }
      if (act === "tag") { this._view = button.dataset.tag; this._visible = this._config.page_size; this._render(); return; }
      if (act === "close-panel") { this._view = null; this._render(); return; }
      if (act === "clear-tag-filter") { this._clearTagFilter(); return; }
      if (act === "close-light") { this._closeLightbox(); return; }
      if (act === "lb-prev") { this._stepLightbox(-1); return; }
      if (act === "lb-next") { this._stepLightbox(1); return; }
      if (act === "crop-start" && this._lightbox) {
        this._cropEdit = { id: this._lightbox.id, window: this._defaultCropWindow(this._lightbox) };
        this._rerenderLightbox();
        return;
      }
      if (act === "crop-save") { this._saveCrop("crop", button.dataset.id); return; }
      if (act === "crop-whole") { this._saveCrop("whole", button.dataset.id); return; }
      if (act === "crop-reset") { this._saveCrop("reset", button.dataset.id); return; }
      if (act === "refresh") { this._load(); return; }
      if (act === "retry") { this._load(); return; }
      if (act === "more") { this._loadNextPage(); return; }
      if (act === "builder") { this._openBuilder(); return; }
      if (act === "close-builder") {
        this._builder = false;
        this._applyOk = "";
        this._applyError = "";
        this._render();
        return;
      }
      if (act === "b-inc") {
        this._ensureSelection();
        const tag = button.dataset.tag;
        const group = this._cur();
        group.exc.delete(tag);
        if (group.inc.has(tag)) group.inc.delete(tag); else group.inc.add(tag);
        this._render();
        return;
      }
      if (act === "b-exc") {
        this._ensureSelection();
        const tag = button.dataset.tag;
        const group = this._cur();
        group.inc.delete(tag);
        if (group.exc.has(tag)) group.exc.delete(tag); else group.exc.add(tag);
        this._render();
        return;
      }
      if (act === "fav-inc") {
        this._ensureSelection();
        const group = this._cur();
        group.fav = !group.fav;
        if (group.fav) group.favExc = false;
        this._render();
        return;
      }
      if (act === "fav-exc") {
        this._ensureSelection();
        const group = this._cur();
        group.favExc = !group.favExc;
        if (group.favExc) group.fav = false;
        this._render();
        return;
      }
      if (act === "g-select") {
        this._ensureSelection();
        this._group = Number(button.dataset.i) || 0;
        this._render();
        return;
      }
      if (act === "g-add") {
        this._ensureSelection();
        this._groups.push({ inc: new Set(), exc: new Set(), fav: false, favExc: false });
        this._group = this._groups.length - 1;
        this._render();
        return;
      }
      if (act === "g-del") {
        this._ensureSelection();
        if (this._groups.length > 1) {
          this._groups.splice(this._group, 1);
          this._group = Math.max(0, this._group - 1);
        }
        this._render();
        return;
      }
      if (act === "apply") { this._applyBuilder(); return; }
      if (act === "clear") {
        this._ensureSelection();
        const group = this._cur();
        group.inc.clear();
        group.exc.clear();
        group.fav = false;
        group.favExc = false;
        this._render();
        return;
      }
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
    if (tile && this._index) {
      const item = this._index.items.find((i) => i.id === tile.dataset.id);
      if (item) {
        this._ensureSelection();
        const tags = item.tags.map((t) => t.toLowerCase());
        const hit = this._groups.findIndex((group) => (group.inc.size || group.fav) && this._groupMatches(group, tags, !!item.fav));
        if (hit !== -1) this._group = hit;
        // Step through the view the photo was opened from.
        this._openLightbox(item, this._lbOrder());
      }
      return;
    }

    if (event.target.classList && event.target.classList.contains("overlay")) {
      if (event.target.dataset.panel === "lightbox") {
        this._closeLightbox();
        return;
      }
      this._view = null;
      this._builder = false;
      this._lightbox = null;
      this._render();
    }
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

window.customCards = window.customCards || [];
window.customCards.push({
  type: "frame-curator-card",
  name: "Frame Curator",
  description: "Browse the art library by tag, keep one Frame's favourites, show art now and build its rotation rule.",
  preview: false,
});
