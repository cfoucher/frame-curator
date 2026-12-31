// 3.0.0: the card is `custom:frame-curator-card`, and nothing else (spec A10).

import assert from "node:assert/strict";
import test from "node:test";

import { DOMAIN, loadCard } from "./helpers.mjs";

// 3.1.0 adds the frame-curator-interval-row element (interval-row.test.mjs).
test("the card registers only as frame-curator-card", () => {
  const window = {};
  const { Card, defined } = loadCard({ globals: { window } });
  assert.equal(DOMAIN, "frame_curator");
  assert.deepEqual(Object.keys(defined), ["frame-curator-card", "frame-curator-interval-row", "frame-curator-rule-row"]);
  assert.equal(defined["frame-curator-card"], Card);
  assert.deepEqual(window.customCards.map((c) => c.type), ["frame-curator-card"]);
  assert.equal(window.customCards[0].name, "Frame Curator");
  assert.deepEqual(Card.getStubConfig(), { type: "custom:frame-curator-card" });
});
