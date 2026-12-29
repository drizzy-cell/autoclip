# Modular video-category architecture

## Goal

Extend AutoClip from a set of specialized workflows into a category-aware video
highlight system without replacing the existing subtitle, visual, gaming, or
Studio pipelines. The same uploaded video can be analyzed with different
evidence strategies; category selection changes detector routing and ranking,
not the media-ingest or export engine.

## Design rule

**Do not use one detector for every video.** Each detector emits bounded,
timestamped evidence. A category profile weights those evidence families and
chooses clip padding. A verifier must confirm that a nominated moment is
meaningful before it becomes a final clip. Loudness, motion, scene cuts, and
speech are discovery signals, not proof of a highlight.

## Evidence families

| Evidence family | Useful for | Notes |
| --- | --- | --- |
| Speech / transcript | Podcasts, interviews, lectures, commentary | Reuse existing subtitle and ASR routes; never require speech for silent footage. |
| Audio energy / events | Sports, gaming, music, live events | RMS and spectral features nominate moments; a loud sound alone is not a highlight. |
| Visual motion | Sports, gaming, action, travel | Low-rate frame difference / optical flow; camera pans must be distinguished from subject action. |
| Scene changes | Music, edits, performances, travel | Useful for pacing and boundaries, not semantic importance by itself. |
| Semantic verification | All categories | Existing visual/text analysis can verify candidates when configured; no paid service is assumed. |

## Initial category profiles

The first profile set is general, podcast, interview, gaming, sports, music,
travel, and education. Aliases such as football/soccer map to sports, lecture
maps to education, and vlog maps to travel. Unknown categories safely use
general. The weights in `backend/services/studio/media_categories.py` are
starting priors and must be tuned against representative, licensed test media.

## Recommended implementation order

1. Keep ingestion, project storage, queue, and FFmpeg export shared.
2. Add category selection and persist it with the project generation request.
3. Build independent, optional evidence extractors (audio, speech, motion,
   scene changes) with bounded CPU, memory, duration, and cancellation budgets.
4. Fuse evidence into timestamped candidate windows using category profiles.
5. Verify candidates and deduplicate overlaps before creating existing Studio
   `Scene` / `Draft` objects.
6. Add resumable uploads and Safari-safe media delivery as a separate platform
   layer; category logic must not depend on iPhone-specific UI code.
7. Add acceptance fixtures per category and verify full output playback.

## Constraints

- No paid model/API calls are made by the local detector layer.
- No dependency is added by this foundation; optional computer-vision runtimes
  must remain optional and have explicit readiness/error states.
- Existing gaming and subtitle/visual flows remain intact until a category
  route has regression coverage and measured output quality.
- Do not claim football, general-purpose, or iPhone support is complete until
  real authorized footage has passed the end-to-end acceptance matrix.
