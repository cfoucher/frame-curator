import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, FRAME_A, flush, frameRegistry, makeHass, makeIndex, mountCard, serviceCalls } from "./helpers.mjs";

async function openPhoto(tagEdit, service) {
  const a = frameRegistry(FRAME_A, "living_room_frame", "devA");
  const index = makeIndex("entryA", { frame: { tag_edit: tagEdit } });
  index.items.find((item) => item.id === "b.jpg").revision = 1;
  const hass = makeHass({
    display: a.display,
    full: a.full,
    indexes: { entryA: index },
    service,
  });
  const { card } = await mountCard(hass);
  card._openLightbox(card._index.items.find((item) => item.id === "b.jpg"));
  return { card, hass };
}

function click(card, act, tag) {
  card._onClick({
    target: { closest: (selector) => selector === "button[data-act]" ? { dataset: { act, tag } } : null },
  });
}

test("primary photo actions edit visible tags with Library suggestions and save only the changes", async () => {
  const { card, hass } = await openPhoto(true, async ({ data }) => ({
    response: { name: "b.jpg", tags: data.add ? ["winter", "summer"] : ["winter", "snow"] },
  }));
  assert.match(card._lightboxHtml(), /data-act="photo-tag-edit".*Edit tags/);
  click(card, "photo-tag-edit");
  await flush();
  assert.match(card._lightboxHtml(), /aria-label="Remove snow"/);
  assert.match(card._lightboxHtml(), /<option value="summer">/);
  assert.match(card._lightboxHtml(), /<label for="photo-tag-input">New tag<\/label>/);
  click(card, "photo-tag-remove", "snow");
  card._photoTagInput("  Summer  ");
  click(card, "photo-tag-save");
  await flush();
  assert.deepEqual(serviceCalls(hass, DOMAIN, "update_tags"), [
    { domain: DOMAIN, service: "update_tags", data: { name: "b.jpg" }, target: undefined, returnResponse: true },
    {
      domain: DOMAIN, service: "update_tags", data: { name: "b.jpg", add: ["summer"], remove: ["snow"] },
      target: undefined, returnResponse: true,
    },
  ]);
  assert.deepEqual([...card._lightbox.tags], ["winter", "summer"]);
  assert.doesNotMatch(card._lightboxHtml(), /data-act="photo-tag-save"/);
  card.disconnectedCallback();
});

test("client photo actions do not offer tag editing", async () => {
  const { card, hass } = await openPhoto(false);
  assert.doesNotMatch(card._lightboxHtml(), /Edit tags/);
  click(card, "photo-tag-edit");
  assert.equal(serviceCalls(hass, DOMAIN, "update_tags").length, 0);
  card.disconnectedCallback();
});

for (const change of ["deleted", "replaced", "revised"]) test(`an index refresh discards the draft for a ${change} photo`, async () => {
  const { card, hass } = await openPhoto(true, async () => ({ response: { tags: ["winter"] } }));
  click(card, "photo-tag-edit");
  await flush();
  card._photoTagInput("collection");
  const original = card._lightbox;
  const items = {
    deleted: [],
    replaced: [{ ...original, processed_at: "2026-12-21T00:00:00+00:00" }],
    revised: [{ ...original, revision: 2 }],
  }[change];
  const refreshed = makeIndex("entryA", { frame: { tag_edit: true }, items });
  card._setIndex(refreshed);
  assert.doesNotMatch(card._lightboxHtml(), /Save tags/);
  click(card, "photo-tag-save");
  await flush();
  assert.equal(serviceCalls(hass, DOMAIN, "update_tags").length, 1);
  card.disconnectedCallback();
});
