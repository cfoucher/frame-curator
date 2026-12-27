// The title and the group strip of Manage Rotation, and the names on the card.
import assert from "node:assert/strict";
import test from "node:test";
import { FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard } from "./helpers.mjs";

export const ITEMS = [
  { id: "a.jpg", title: "a", pid: "aaaaaaaa", tags: ["snow", "winter"] },
  { id: "b.jpg", title: "b", pid: "bbbbbbbb", tags: ["snow", "mountains"] },
  { id: "c.jpg", title: "c", pid: "cccccccc", tags: ["snow"] },
  { id: "d.jpg", title: "d", pid: "dddddddd", tags: ["summer"] },
];
const TAGS = ["mountains", "snow", "summer", "winter"].map((tag) => ({ tag, count: 1 }));

async function card(rule = "winter, snow+mountains", { items = ITEMS, favorites = [], load = {} } = {}) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const hass = makeHass({ display: a.display, full: a.full,
    indexes: { entryA: () => makeIndex("entryA", { items, tags: TAGS, frame: { rule, favorites, playlist: ["a.jpg"] } }) } });
  const { card: c } = await mountCard(hass, {}, load);
  return { c, hass };
}
function act(c, name, dataset = {}) {
  c._onClick({ target: { closest: (s) => (s === "button[data-act]" ? { dataset: { act: name, ...dataset } } : null), classList: { contains: () => false }, dataset: {} } });
}
const html = (c) => c.shadowRoot.innerHTML;
const win = (c) => html(c).slice(html(c).indexOf('data-panel="window"'));

test("the manager is named Manage Rotation on every width", async () => {
  const { c } = await card();
  act(c, "builder");
  assert.match(win(c), /role="dialog" aria-modal="true" aria-label="Manage Rotation"/);
  assert.match(win(c), /<strong>Manage Rotation<\/strong>/);
  assert.doesNotMatch(win(c), /compact-only/);
  assert.equal(c._windowLabel(), "Manage Rotation");
});

test("no visible text says Manage rotation or Current rotation", async () => {
  const { c } = await card();
  const seen = [html(c)];
  for (const open of ["rotation", "builder"]) {
    act(c, open);
    await flush();
    seen.push(html(c));
    act(c, "close");
  }
  act(c, "tag", { tag: "snow" });
  act(c, "gallery-expand");
  seen.push(html(c));
  for (const page of seen) assert.doesNotMatch(page.replace(/<style>[\s\S]*?<\/style>/, ""), /Manage rotation|Current rotation/);
  assert.match(seen[0], /<span class="lbl">Current Rotation<\/span>/);
  assert.match(seen[1], /<strong>Current Rotation<\/strong>/);
  assert.match(seen[3], /<span class="rl-label">Current Rotation:<\/span>/);
});

test("the status lines of the manager say Current Rotation", async () => {
  const { c } = await card();
  act(c, "builder");
  c._saved = [];
  assert.match(c._managerStatusHtml(c._rotationComparison()), /^Current Rotation isn't saved /);
});
