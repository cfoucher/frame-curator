// 2.0.4 smart crop in the photo popup: the effective 16:9 window over the
// image, dragged along its free axis, saved through set_crop.

import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

const H = (3000 * 9 / 16) / 2160; // the 16:9 window height on a 3000x2160 image

function items() {
  return [
    {
      id: "candy.jpg", title: "candy <b>", tags: ["heart"], width: 3000, height: 2160,
      crop: { kind: "crop", window: [0, 0, 1, H] }, focus_source: "ai", focus_box: [0.317, 0, 0.692, 0.706],
    },
    {
      id: "tall.jpg", title: "tall", tags: [], width: 2333, height: 2160,
      crop: { kind: "blur", window: null }, focus_source: "ai", focus_box: [0.1, 0.05, 0.9, 0.95],
    },
    {
      id: "manual.jpg", title: "manual", tags: [], width: 3000, height: 2160,
      crop: { kind: "crop", window: [0, 1 - H, 1, 1] }, focus_source: "manual", focus_box: null,
    },
    { id: "wide.jpg", title: "wide", tags: [], width: 3840, height: 2160, crop: { kind: "resize", window: null }, focus_source: null },
    { id: "nosize.jpg", title: "nosize", tags: [], width: null, height: null, crop: null, focus_source: null },
  ];
}

async function card({ cropEdit = true, fit = "smart", mount = {} } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: { entryA: makeIndex("entryA", { items: items(), frame: { crop_edit: cropEdit, fit } }) },
  });
  const { card: c } = await mountCard(hass, {}, mount);
  return { c, hass };
}

function open(c, id) {
  c._openLightbox(c._index.items.find((i) => i.id === id));
  return c._lightboxHtml();
}

function click(c, act, dataset = {}) {
  c._onClick({
    target: {
      closest: (s) => (s === "button[data-act]" ? { dataset: { act, ...dataset } } : null),
      classList: { contains: () => false },
      dataset: {},
    },
  });
}

function windowStyle(html) {
  const m = html.match(/class="cropwin"[^>]*style="left:([\d.]+)%;top:([\d.]+)%;width:([\d.]+)%;height:([\d.]+)%"/);
  return m ? m.slice(1).map(Number) : null;
}

test("the popup draws the effective window over the image (geometry, escaping)", async () => {
  const { c } = await card();
  const html = open(c, "candy.jpg");
  assert.match(html, /<div class="cropbox" style="--crop-ratio: 3000 \/ 2160">/);
  assert.match(html, /alt="candy &lt;b&gt;"/);
  const [left, top, width, height] = windowStyle(html);
  assert.equal(left, 0);
  assert.equal(top, 0);
  assert.equal(width, 100);
  assert.ok(Math.abs(height - H * 100) < 0.01);
  assert.match(html, /data-act="crop-save"/);
  assert.match(html, /data-act="crop-whole"/);
  assert.doesNotMatch(html, /data-act="crop-reset"/, "no manual choice to reset");
  // The window cannot block pinch-zoom.
  assert.match(c.shadowRoot.innerHTML, /\.cropwin \{[^}]*touch-action: pinch-zoom/);
});

test("a 16:9 image and an unknown size show no editor", async () => {
  const { c } = await card();
  let html = open(c, "wide.jpg");
  assert.doesNotMatch(html, /cropwin|crop-save/);
  assert.match(html, /Fills the screen/);
  html = open(c, "nosize.jpg");
  assert.doesNotMatch(html, /cropbox/);
  assert.match(html, /<img class="big"/);
});

test("blurred sides: say so, and offer a crop instead", async () => {
  const { c } = await card();
  let html = open(c, "tall.jpg");
  assert.match(html, /Shown whole with blurred sides/);
  assert.doesNotMatch(html, /class="cropwin"/);
  assert.deepEqual(
    [...html.matchAll(/data-act="(crop-[^"]+)" data-id="tall\.jpg">([^<]+)/g)].map((m) => m.slice(1)),
    [["crop-start", "Crop instead"], ["crop-whole", "Show whole"]],
  );
  click(c, "crop-start", { id: "tall.jpg" });
  html = c._lightboxHtml();
  // Centred largest 16:9 window on a 2333x2160 image.
  const [, top, width, height] = windowStyle(html);
  const h = (2333 * 9 / 16) / 2160;
  assert.equal(width, 100);
  assert.ok(Math.abs(height - h * 100) < 0.01);
  assert.ok(Math.abs(top - ((1 - h) / 2) * 100) < 0.01);
  assert.match(html, /data-act="crop-save"/);
});

test("moving the window clamps to the image along the free axis only", async () => {
  const { c } = await card();
  const item = c._index.items.find((i) => i.id === "candy.jpg");
  const moved = c._moveCropWindow([0, 0.1, 1, 0.1 + H], 0.5, 0.5);
  assert.deepEqual(moved.slice(0, 1), [0]);
  assert.equal(moved[2], 1);
  assert.ok(Math.abs(moved[3] - 1) < 1e-9 && Math.abs(moved[1] - (1 - H)) < 1e-9);
  const up = c._moveCropWindow([0, 0.1, 1, 0.1 + H], 0, -0.5);
  assert.ok(Math.abs(up[1]) < 1e-9);
  // A wide image moves on x.
  const wide = c._moveCropWindow([0.2, 0, 0.6, 1], -0.5, 0.3);
  assert.deepEqual(wide, [0, 0, 0.4, 1]);
  assert.ok(item);
});

test("a lost crop release frees the render without clearing a playlist drag", async () => {
  const { c } = await card();
  const now = Date.now();
  const playlist = { at: now };
  c._drag = playlist;
  c._cropDrag = { at: now };

  assert.equal(c._holdRender(), true);
  assert.equal(c._renderHeld, true);
  c._cropDrag.at = now - 61000;
  assert.equal(c._holdRender(), false, "an expired crop drag does not fall through to the playlist drag");
  assert.equal(c._cropDrag, null);
  assert.equal(c._drag, playlist);
  assert.equal(c._holdRender(), true, "the next render sees the playlist drag");
});

test("pointer drag and arrow keys move the window; save calls set_crop", async () => {
  const { c, hass } = await card();
  open(c, "candy.jpg");
  const root = c.shadowRoot;
  const win = { style: {}, classList: { contains: (k) => k === "cropwin" } };
  const box = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 300, height: 216 }) };
  win.closest = (s) => (s === ".cropwin" ? win : s === ".cropbox" ? box : null);
  const ev = (extra) => ({ target: win, pointerType: "touch", preventDefault() {}, ...extra });
  root.dispatch("pointerdown", ev({ clientX: 0, clientY: 0, pointerId: 1 }));
  root.dispatch("pointermove", ev({ clientX: 80, clientY: 21.6, pointerId: 1 }));
  root.dispatch("pointerup", ev({ clientX: 80, clientY: 21.6, pointerId: 1 }));
  // 21.6 px of 216 = 0.1 down; x is fixed.
  assert.ok(Math.abs(c._cropEdit.window[1] - 0.1) < 1e-9);
  assert.equal(c._cropEdit.window[0], 0);
  assert.match(win.style.top, /^10(\.0+)?%$/);
  // ArrowUp nudges 2% back.
  let prevented = false;
  root.dispatch("keydown", { target: win, key: "ArrowUp", preventDefault() { prevented = true; } });
  assert.ok(prevented);
  assert.ok(Math.abs(c._cropEdit.window[1] - 0.08) < 1e-9);
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  const calls = hass.calls.services.filter((s) => s.domain === DOMAIN && s.service === "set_crop");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].data.name, "candy.jpg");
  assert.equal(calls[0].data.action, "crop");
  assert.ok(Math.abs(calls[0].data.crop[1] - 0.08) < 1e-6);
  assert.equal(calls[0].target, undefined, "a library service, not a frame target");
});

test("Show whole and Reset to AI", async () => {
  const { c, hass } = await card();
  let html = open(c, "manual.jpg");
  assert.deepEqual(
    [...html.matchAll(/data-act="(crop-[^"]+)" data-id="manual\.jpg">([^<]+)/g)].map((m) => m.slice(1)),
    [["crop-save", "Save crop"], ["crop-whole", "Show whole"], ["crop-reset", "Reset to AI"]],
  );
  click(c, "crop-reset", { id: "manual.jpg" });
  click(c, "crop-whole", { id: "manual.jpg" });
  await flush();
  const calls = hass.calls.services.filter((s) => s.service === "set_crop").map((s) => s.data);
  assert.deepEqual(calls, [
    { name: "manual.jpg", action: "reset" },
    { name: "manual.jpg", action: "whole" },
  ]);
  html = open(c, "candy.jpg");
  assert.ok(html);
});

test("C11: the saved crop stays visible until the index reports it", async () => {
  const { c, hass } = await card();
  open(c, "candy.jpg");
  const window = [0, 0.1, 1, 0.1 + H];
  c._cropEdit = { id: "candy.jpg", window };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  assert.deepEqual(c._cropWindowFor(c._lightbox), window);
  await c._load();
  assert.deepEqual(c._cropWindowFor(c._lightbox), window, "an old index may still be in flight");
  const callWS = hass.callWS;
  hass.callWS = async (msg) => {
    const reply = await callWS(msg);
    if (msg.type === "frame_curator/index") {
      reply.items[0].crop.window = window.map((value) => Number(value.toFixed(4)));
      reply.items[0].focus_source = "manual";
    }
    return reply;
  };
  await c._load();
  assert.equal(c._cropEdit, null);
});

for (const action of ["whole", "reset"]) {
  test(`M6: ${action} drops a draft window while it waits for confirmation`, async () => {
    const { c } = await card();
    open(c, "manual.jpg");
    const previous = c._lightbox.crop.window;
    c._cropEdit = { id: "manual.jpg", window: [0, 0.1, 1, 0.1 + H] };
    click(c, `crop-${action}`, { id: "manual.jpg" });
    await flush();
    assert.deepEqual(c._cropWindowFor(c._lightbox), previous);
  });
}

test("M6: a failed confirming refresh restores the last index crop and reports the failure", async () => {
  const { c, hass } = await card();
  open(c, "candy.jpg");
  const previous = c._lightbox.crop.window;
  c._cropEdit = { id: "candy.jpg", window: [0, 0.1, 1, 0.1 + H] };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  hass.callWS = async () => { throw new Error("index unavailable"); };
  await c._load();
  assert.deepEqual(c._cropWindowFor(c._lightbox), previous);
  assert.equal(c._status, "The crop was saved, but the library has not shown it yet. Reload the page.");
});

test("M6: a crop that the index never confirms expires after about ten seconds", async () => {
  const timers = new Map();
  const { c } = await card({ mount: { globals: {
    setTimeout(fn, ms) { const timer = Symbol(); timers.set(timer, { fn, ms }); return timer; },
    clearTimeout(timer) { timers.delete(timer); },
  } } });
  open(c, "candy.jpg");
  const previous = c._lightbox.crop.window;
  c._cropEdit = { id: "candy.jpg", window: [0, 0.1, 1, 0.1 + H] };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  for (const { fn, ms } of [...timers.values()]) if (ms >= 9000 && ms <= 11000) fn();
  assert.deepEqual(c._cropWindowFor(c._lightbox), previous);
  assert.equal(c._status, "The crop was saved, but the library has not shown it yet. Reload the page.");
});

test("detaching after a crop save cancels its confirmation timer and index check", async () => {
  const timers = new Map();
  const { c } = await card({ mount: { globals: {
    setTimeout(fn, ms) { const timer = Symbol(); timers.set(timer, { fn, ms }); return timer; },
    clearTimeout(timer) { timers.delete(timer); },
  } } });
  open(c, "candy.jpg");
  c._cropEdit = { id: "candy.jpg", window: [0, 0.1, 1, 0.1 + H] };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  assert.match(c._status, /Crop saved/);
  assert.ok([...timers.values()].some(({ ms }) => ms === 10000));
  c.disconnectedCallback();
  const remaining = [...timers.values()].filter(({ ms }) => ms === 10000 || ms === 1500);
  for (const { fn } of remaining) fn();
  assert.doesNotMatch(c._status, /Reload the page/);
  assert.deepEqual(remaining, [], "no crop confirmation timer or check remains");
});

for (const failure of [false, true]) {
  test(`a late crop ${failure ? "error" : "success"} from before detach does not change a reattached card`, async () => {
    const { c, hass } = await card();
    let settle;
    hass.callService = () => new Promise((resolve, reject) => {
      settle = failure ? () => reject(new Error("late error")) : resolve;
    });
    open(c, "candy.jpg");
    c._cropEdit = { id: "candy.jpg", window: [0, 0.1, 1, 0.1 + H] };
    click(c, "crop-save", { id: "candy.jpg" });
    await flush();
    assert.ok(settle, "the crop service call is in flight");
    c.disconnectedCallback();
    c.connectedCallback();
    settle();
    await flush();
    assert.equal(c._status, "");
    assert.equal(c._refreshKind, null);
  });
}

test("a failed crop check from before detach cannot expire a new crop save", async () => {
  const { c, hass } = await card();
  open(c, "candy.jpg");
  c._cropEdit = { id: "candy.jpg", window: [0, 0.1, 1, 0.1 + H] };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  let failCheck;
  hass.callWS = () => new Promise((_, reject) => { failCheck = () => reject(new Error("old index read")); });
  const checking = c._load();
  await flush();
  assert.ok(failCheck, "the first confirming read is in flight");
  c.disconnectedCallback();
  c.connectedCallback();
  const newer = [0, 0.15, 1, 0.15 + H];
  c._cropEdit = { id: "candy.jpg", window: newer };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  failCheck();
  await checking;
  assert.doesNotMatch(c._status, /Reload the page/);
  assert.deepEqual(c._cropWindowFor(c._lightbox), newer);
});

test("M6: an index crop within the server normalization tolerance confirms the edit", async () => {
  const { c, hass } = await card();
  open(c, "candy.jpg");
  c._cropEdit = { id: "candy.jpg", window: [0, 0.09985, 1, 0.09985 + H] };
  click(c, "crop-save", { id: "candy.jpg" });
  await flush();
  const callWS = hass.callWS;
  hass.callWS = async (msg) => {
    const reply = await callWS(msg);
    if (msg.type === "frame_curator/index") {
      reply.items[0].focus_source = "manual";
      reply.items[0].crop.window = [0, 0.1, 1, 0.8813];
    }
    return reply;
  };
  await c._load();
  assert.equal(c._cropEdit, null);
});

test("C14: crop ARIA values follow the crop window's free axis", async () => {
  const { c } = await card();
  const html = open(c, "candy.jpg");
  assert.match(html, /role="slider"[^>]*aria-orientation="vertical"[^>]*aria-valuemin="0"[^>]*aria-valuemax="100"[^>]*aria-valuenow="0"/);
  const aria = {};
  const win = { style: {}, setAttribute: (name, value) => { aria[name] = String(value); } };
  c.shadowRoot.dispatch("keydown", {
    target: { closest: (s) => s === ".cropwin" ? win : null },
    key: "ArrowDown",
    preventDefault() {},
  });
  assert.equal(aria["aria-valuenow"], "9");
});

test("read-only on a client library and outside Smart fit", async () => {
  for (const options of [{ cropEdit: false }, { fit: "crop" }]) {
    const { c } = await card(options);
    const html = open(c, "candy.jpg");
    assert.match(html, /class="cropwin ro"/, "the window is shown");
    const crop = c._cropHtml(c._lightbox, c._lbNavHtml());
    assert.doesNotMatch(crop, /crop-save|crop-whole|crop-reset|crop-start|tabindex/);
    // No drag either.
    const win = { style: {}, classList: { contains: () => true } };
    win.closest = (s) => (s === ".cropwin" ? win : null);
    c.shadowRoot.dispatch("pointerdown", { target: win, pointerType: "mouse", clientX: 0, clientY: 0, preventDefault() {} });
    assert.equal(c._cropDrag, null);
  }
});

test("a render during a crop drag waits until the drop, so the window keeps moving", async () => {
  const { c } = await card();
  open(c, "candy.jpg");
  const root = c.shadowRoot;
  const win = { style: {}, classList: { contains: (k) => k === "cropwin" } };
  const box = { getBoundingClientRect: () => ({ left: 0, top: 0, width: 300, height: 216 }) };
  win.closest = (s) => (s === ".cropwin" ? win : s === ".cropbox" ? box : null);
  const ev = (extra) => ({ target: win, pointerType: "mouse", preventDefault() {}, ...extra });
  root.dispatch("pointerdown", ev({ clientX: 0, clientY: 0 }));
  const before = root.innerHTML;
  c._status = "an index refresh arrived";
  c._render();
  assert.equal(root.innerHTML, before, "no re-render while the window is held");
  root.dispatch("pointermove", ev({ clientX: 0, clientY: 21.6 }));
  assert.match(win.style.top, /^10(\.0+)?%$/, "the held element still moves");
  root.dispatch("pointerup", ev({ clientX: 0, clientY: 21.6 }));
  assert.notEqual(root.innerHTML, before, "the held render ran at the drop");
  assert.match(root.innerHTML, /an index refresh arrived/);
  // A cancelled drag flushes too.
  root.dispatch("pointerdown", ev({ clientX: 0, clientY: 0 }));
  c._status = "second";
  c._render();
  root.dispatch("pointercancel", ev({}));
  assert.match(root.innerHTML, /second/);
});

// 2.1.3: no mode keeps artworks whole any more; the note names what causes
// the blurred sides: the user's Show whole, or Image fit: Fit Blurred.
async function blurCard(fit) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: {
      entryA: makeIndex("entryA", {
        items: [
          { id: "art.jpg", title: "art", tags: [], width: 3000, height: 2160, crop: { kind: "blur", window: null }, focus_source: "manual", keep_whole: true },
          { id: "tall.jpg", title: "tall", tags: [], width: 2333, height: 2160, crop: { kind: "blur", window: null }, focus_source: "ai", keep_whole: true },
          { id: "box.jpg", title: "box", tags: [], width: 3000, height: 2160, crop: { kind: "letterbox", window: null }, focus_source: null },
        ],
        frame: { crop_edit: true, fit },
      }),
    },
  });
  const { card: c } = await mountCard(hass);
  return c;
}

test("the blurred-sides note never says 'Kept whole (artwork)'", async () => {
  const smart = await blurCard("smart");
  const manual = open(smart, "art.jpg");
  assert.doesNotMatch(manual, /Kept whole/);
  assert.match(manual, /Shown whole with blurred sides \(your choice\)/);
  const blurred = await blurCard("blur");
  for (const id of ["art.jpg", "tall.jpg"]) {
    const html = open(blurred, id);
    assert.doesNotMatch(html, /Kept whole/);
    assert.match(html, /Shown whole with blurred sides \(Image fit: Fit Blurred\)/);
  }
  const black = await blurCard("fit");
  assert.match(open(black, "box.jpg"), /Shown whole with black bars \(Image fit: Fit Black\)/);
});
