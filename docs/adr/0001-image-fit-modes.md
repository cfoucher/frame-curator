# ADR 0001: Four Image fit modes; Smart always fills the screen

- Status: accepted (2.1.3, 2026-12-05)
- Supersedes: the 2.0.4 smart-crop rule that showed some images whole

## Context

The Frame shows a 3840×2160 (16:9) image. Library images come in every
shape, so each frame needs a rule for images that are not 16:9.

Before 2.0.4 a frame had two choices: Crop (scale to fill, centre crop) and
Fit (whole image, black bars). 2.0.4 added **Smart**, the new default, and
moved frames on Crop to it once. Smart cropped a 16:9 window around the
subject box Gemini returns (`focus`), but showed an image whole with blurred,
darkened sides when Gemini marked it `keep_whole` (paintings, drawings,
posters, images with text), or when an image without a box would lose more
than 10% to a centre crop.

In use, about 346 artworks were shown whole with blurred sides. The owner
wanted the screen filled, with blurred sides only by explicit choice: per
image, or for a whole frame.

## Decision

Image fit has four modes (`const.RESIZE_MODES`), decided by `crop.place()`:

| Mode | Value | Non-16:9 image |
|---|---|---|
| Smart (default) | `smart` | The best 16:9 crop: a manual crop, else the largest window centred on the AI box (even when the box is larger), else the centre. A manual **Show whole** shows that one image whole with blurred sides. Never blurs on its own. |
| Center Crop | `crop` | A centre crop. Ignores `focus`. |
| Fit Black | `fit` | Whole image, black bars. |
| Fit Blurred | `blur` | Whole image, blurred, darkened sides. |

An image within 1% of 16:9 fills the screen essentially unchanged in every
mode.

`keep_whole` is still requested from Gemini and stored in `focus`, but no
mode reads it. No option value is migrated: `smart`, `crop` and `fit` keep
their stored values and only their labels changed ("Crop to fill" became
Center Crop, "Fit" became Fit Black).

Uploads carry `crop.fingerprint()` of the decision. TV copies made under the
old Smart rule have a different fingerprint, so each is uploaded again once,
as a crop, the next time it is shown or filled, and the old copy is trimmed.

## Consequences

- Smart never shows black or blurred bars unless a person chose Show whole.
  Composed artworks may lose their edges; the remedy is a manual crop, Show
  whole, or Fit Blurred for the frame.
- Manual crops and Show whole apply only under Smart. Center Crop and both Fit
  modes ignore `focus` entirely.
- OpenAI and Anthropic do not return `focus`, so with them Smart behaves like
  Center Crop until someone saves a crop.
- The one-time re-upload costs one TV upload per affected image, spread over
  normal rotation.
- Re-introducing an automatic whole/blurred rule would need a new mode, not a
  change to Smart.
