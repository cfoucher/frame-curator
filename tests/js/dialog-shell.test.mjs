import assert from "node:assert/strict";
import test from "node:test";

import { loadCard, FakeNode } from "./helpers.mjs";

class Host extends EventTarget {
  attachShadow() {
    this.shadowRoot = new FakeNode();
    return this.shadowRoot;
  }
}

function fixture() {
  const listeners = new Map();
  const panelVars = new Map();
  const toggles = [];
  const historyCalls = [];
  const scroller = { scrollTop: 240 };
  const panel = { style: { setProperty: (k, v) => panelVars.set(k, v) } };
  const overlay = { classList: { toggle: (...args) => toggles.push(args) } };
  const launcher = { focusCalls: 0, focus() { this.focusCalls++; } };
  const doc = {
    activeElement: launcher,
    documentElement: { style: { overflow: "auto", scrollbarGutter: "" }, append() {} },
    createElement: () => ({ style: {}, offsetWidth: 50, clientWidth: 35, remove() {} }),
    addEventListener: (type, listener) => listeners.set(type, listener),
    removeEventListener: (type, listener) => {
      if (listeners.get(type) === listener) listeners.delete(type);
    },
  };
  const win = { history: { pushState: () => historyCalls.push("push"), back: () => historyCalls.push("back") } };
  const { Card, defined } = loadCard({ globals: { HTMLElement: Host, document: doc, window: win } });
  return {
    Card, doc, listeners, panelVars, scroller, toggles, launcher, historyCalls,
    shell() {
      const Shell = defined["frame-curator-dialog"];
      assert.ok(Shell, "the public dialog is registered");
      const shell = new Shell();
      shell.shadowRoot.querySelector = (s) => shell.shadowRoot.innerHTML
        ? ({ ".panel": panel, ".overlay": overlay, ".scroll.dlg-body": scroller })[s]
        : null;
      return shell;
    },
  };
}

function click(shell, act) {
  shell.shadowRoot.dispatch("click", {
    target: { closest: (selector) => selector === "button[data-act]" ? { dataset: { act } } : null },
    composedPath: () => [],
  });
}

function escape(f) {
  const event = {
    key: "Escape", composedPath: () => [],
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() {},
  };
  f.listeners.get("keydown")?.(event);
}

test("the shell renders generic sized chrome with safe labels and slotted content", () => {
  const f = fixture();
  const shell = f.shell();
  assert.equal(shell.label, "Dialog");
  assert.equal(shell.forwardDisabled, true);
  for (const removed of ["setContent", "backCloses", "backDisabled"]) assert.ok(!(removed in shell));
  shell.label = 'Gallery "A"';
  shell.title = "<b>Title</b>";
  shell.backdropHidden = true;
  shell.openDialog();
  const html = shell.shadowRoot.innerHTML;
  assert.match(html, /class="overlay bare"/);
  assert.match(html, /class="panel window[^"]*" role="dialog" aria-modal="true" aria-label="Gallery &quot;A&quot;"/);
  assert.match(html, /class="panel-head whead sized"/);
  assert.match(html, /data-act="nav-back" title="Close this window" aria-label="Close this window">/);
  assert.match(html, /data-act="nav-fwd" title="Forward" aria-label="Forward" disabled>/);
  assert.match(html, /data-act="nav-back"[\s\S]*data-act="nav-fwd"[\s\S]*class="heading"[\s\S]*class="dlg-title">&lt;b&gt;Title&lt;\/b&gt;[\s\S]*data-act="close"[\s\S]*class="scroll dlg-body"><slot><\/slot><\/div>/);
  for (const icon of [f.Card.ICON_BACK, f.Card.ICON_FORWARD, f.Card.ICON_CLOSE]) assert.ok(html.includes(icon));
  assert.match(html, /\.panel-head\.sized \{[^}]*padding: 0 var\(--dlg-pad, 8px\) 12px;/);
  assert.match(html, /\.sized \.close \{ order: 1; justify-content: end; width: 36px; height: 36px; padding: 0; \}/);
  shell.closeDialog();
});

test("Back delegates to the owner, Forward respects disabled, and Close emits once", () => {
  const f = fixture();
  const shell = f.shell();
  const events = [];
  for (const name of ["dialog-back", "dialog-fwd", "dialog-close"]) {
    shell.addEventListener(name, (event) => events.push(event));
  }
  shell.openDialog();
  click(shell, "nav-back");
  click(shell, "nav-fwd");
  assert.match(shell.shadowRoot.innerHTML, /class="overlay"/);
  assert.deepEqual(events.map((e) => e.type), ["dialog-back"]);
  shell.forwardDisabled = false;
  click(shell, "nav-fwd");
  click(shell, "close");
  shell.closeDialog();
  assert.deepEqual(events.map((e) => e.type), ["dialog-back", "dialog-fwd", "dialog-close"]);
  assert.ok(events.every((e) => e.bubbles && e.composed));
  assert.deepEqual(events.at(-1).detail, {});
  assert.equal(f.launcher.focusCalls, 1);
  assert.equal(f.doc.documentElement.style.overflow, "auto");
  assert.deepEqual(f.historyCalls, []);
});

test("an overlaid viewer preserves the same scroller and handles its own Escape", () => {
  const f = fixture();
  const shell = f.shell();
  shell.openDialog();
  const html = shell.shadowRoot.innerHTML;
  shell.backdropHidden = true;
  escape(f);
  shell.backdropHidden = false;
  shell.inert = true;
  escape(f);
  assert.equal(shell.shadowRoot.innerHTML, html);
  assert.equal(shell.shadowRoot.querySelector(".scroll.dlg-body"), f.scroller);
  assert.equal(f.scroller.scrollTop, 240);
  assert.deepEqual(f.toggles, [["bare", true], ["bare", false]]);
  assert.equal(f.panelVars.get("--dlg-pad"), "17px");
  shell.inert = false;
  escape(f);
  assert.equal(shell.shadowRoot.innerHTML, "");
  assert.equal(f.listeners.has("keydown"), false);
});

test("the page remains locked until both the shell and gallery close", () => {
  const f = fixture();
  const shell = f.shell();
  const gallery = new f.Card();
  shell.openDialog();
  gallery._view = "all";
  gallery._syncScrollLock();
  shell.closeDialog();
  assert.equal(f.doc.documentElement.style.overflow, "hidden");
  gallery._view = null;
  gallery._syncScrollLock();
  assert.equal(f.doc.documentElement.style.overflow, "auto");
});

test("the popup inset counts one gutter with a minimum total of eight pixels", () => {
  const { Card } = fixture();
  for (const [width, sbw, scrollerPad, totalInset] of [
    [15, 15, 2, 17], [0, 0, 8, 8], [6, 6, 2, 8], [-1, 0, 8, 8],
  ]) assert.deepEqual(Card.popupGapForScrollbar(width), { sbw, scrollerPad, totalInset });
});
