---
schema_version: 1
kind: entity
resource:
  id: scene/harbor
  revision: 2
  type: scene
  body: null
  field_visibility: {}
  tags: []
  updated_at: '2026-10-15T00:00:00Z'
  universe_id: universe/lantern-coast
  created_at: '2026-10-15T00:00:00Z'
  name:
    en: Ask at the harbor
    fr: Enquête au port
  visibility: gm
  data:
    act_id: act/arrival
    position: 0
    location_id: location/harbor
    npc_ids:
    - npc/mara
    issues:
    - id: follow
      text:
        en: null
        fr: Suivre la piste du phare.
      next_scene_id: scene/lighthouse
  sources: []
extensions: {}
body_field: body
body_lang: en
body_hash: e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
wikilinks:
- '[[entities/act/arrival]]'
- '[[entities/location/harbor]]'
- '[[entities/npc/mara]]'
- '[[entities/scene/lighthouse]]'
---
<!-- codex:body:start -->

<!-- codex:body:end -->
